"""Web AI 对话：独立于飞书的会话、消息与流式模型调用。"""

import asyncio
import codecs
import json
from datetime import datetime, timezone
from typing import AsyncIterator, Optional

from sqlalchemy import delete, select

from twin.gateway import GatewayError
from twin.models import ChatMessage, Conversation

SYSTEM_PROMPT = (
    "你是 Twin，用户的数字分身助手。用简体中文回答，具体、不啰嗦；不确定就说不确定。"
    "可以帮用户梳理想法、起草内容、解释概念、复盘数据。遇到需要事实的地方，先说明依据。"
    "用户消息里以 [audio：…]、[image：…]、[link：…] 开头的块，是本机 MCP 转写/OCR 出来的内容，"
    "必须当作用户已经提供的内容阅读、引用和回答，不要声称用户没有提供附件或文字。"
    "逐字稿可能有同音、断句或英文转写错误；如果带了链接标题，要结合标题纠正，不要照抄明显错误的词。"
    "链接标题是正式名称；标题和逐字稿冲突时，以标题为准，不要根据 ASR 生造英文专名。"
    "回答链接内容时，第一句先说明链接标题的主题，再使用逐字稿细节。"
)
MAX_HISTORY_MESSAGES = 20
MAX_HISTORY_CHARS = 6000
MAX_TOKENS = 1200


class ChatError(Exception):
    pass


class ChatNotFound(ChatError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ChatService:
    def __init__(self, sessions, settings, gateway, model_gateway=None, media=None):
        self.sessions = sessions
        self.settings = settings
        self.gateway = gateway
        self.model_gateway = model_gateway
        self.media = media
        self.default_model = settings.local_chat_model

    # ---- 会话 -----------------------------------------------------------
    def list_conversations(self) -> list[dict]:
        with self.sessions() as session:
            rows = session.scalars(
                select(Conversation).order_by(Conversation.updated_at.desc(), Conversation.id)
            ).all()
            result = []
            for row in rows:
                last = session.scalar(
                    select(ChatMessage).where(ChatMessage.conversation_id == row.id)
                    .order_by(ChatMessage.created_at.desc(), ChatMessage.id).limit(1)
                )
                count = session.scalar(
                    select(ChatMessage.id).where(ChatMessage.conversation_id == row.id).limit(1)
                )
                result.append({
                    "id": row.id,
                    "title": row.title or "新对话",
                    "model": row.model or self.default_model,
                    "updated_at": row.updated_at.isoformat() + "Z",
                    "last_message": (last.content[:90] + "…") if last and len(last.content) > 90 else (last.content if last else ""),
                    "has_messages": count is not None,
                })
            return result

    def create(self, title: str = "新对话", model: Optional[str] = None) -> dict:
        row = Conversation(title=(title or "新对话")[:200], model=(model or self.default_model)[:100])
        with self.sessions() as session:
            session.add(row)
            session.commit()
            return self.serialize(row)

    def get(self, conversation_id: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, conversation_id)
            messages = session.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
                .order_by(ChatMessage.created_at, ChatMessage.id)
            ).all()
            attachments = self.media.for_messages(conversation_id) if self.media is not None else {}
            return {**self.serialize(row), "messages": [
                self.serialize_message(message, attachments.get(message.id))
                for message in messages
            ]}

    def rename(self, conversation_id: str, title: str, model: Optional[str] = None) -> dict:
        with self.sessions() as session:
            row = self._row(session, conversation_id)
            row.title = (title or row.title)[:200]
            if model:
                row.model = model[:100]
            row.updated_at = _now()
            session.commit()
            return self.serialize(row)

    def delete(self, conversation_id: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, conversation_id)
            session.execute(delete(ChatMessage).where(ChatMessage.conversation_id == conversation_id))
            session.delete(row)
            session.commit()
            return {"deleted": True, "id": conversation_id}

    def _row(self, session, conversation_id: str) -> Conversation:
        row = session.get(Conversation, conversation_id)
        if row is None:
            raise ChatNotFound("conversation not found")
        return row

    @staticmethod
    def serialize(row: Conversation) -> dict:
        return {
            "id": row.id,
            "title": row.title or "新对话",
            "model": row.model or "",
            "created_at": row.created_at.isoformat() + "Z",
            "updated_at": row.updated_at.isoformat() + "Z",
        }

    @staticmethod
    def serialize_message(row: ChatMessage, attachments=None) -> dict:
        return {
            "id": row.id,
            "role": row.role,
            "content": row.content,
            "attachments": attachments or [],
            "created_at": row.created_at.isoformat() + "Z",
        }

    # ---- 消息 -----------------------------------------------------------
    def append(self, conversation_id: str, role: str, content: str) -> dict:
        message = ChatMessage(conversation_id=conversation_id, role=role, content=content)
        with self.sessions() as session:
            row = self._row(session, conversation_id)
            session.add(message)
            row.updated_at = _now()
            if not row.title or row.title == "新对话":
                if role == "user":
                    row.title = self.title_from(content)
            session.commit()
            return self.serialize_message(message)

    @staticmethod
    def title_from(content: str) -> str:
        text = " ".join((content or "").split())
        if not text:
            return "新对话"
        return text[:30] + ("…" if len(text) > 30 else "")

    def history(self, conversation_id: str) -> list[dict]:
        with self.sessions() as session:
            rows = session.scalars(
                select(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
                .limit(MAX_HISTORY_MESSAGES)
            ).all()
        contexts = self.media.contexts([row.id for row in rows if row.role == "user"]) if self.media is not None else {}
        messages = []
        total = 0
        for row in reversed(rows):
            if row.role not in {"user", "assistant"}:
                continue
            content = row.content or ""
            if row.role == "user" and contexts.get(row.id):
                content = content + "\n\n" + "\n\n".join(contexts[row.id])
            remaining = MAX_HISTORY_CHARS - total
            if remaining <= 200:
                break
            if len(content) > remaining:
                content = content[:remaining]
            messages.append({"role": row.role, "content": content})
            total += len(content)
        if not messages:
            raise ChatError("没有可发送的消息")
        return [{"role": "system", "content": SYSTEM_PROMPT}, *messages]

    # ---- 模型 -----------------------------------------------------------
    async def ensure_model(self, model: str) -> str:
        model = (model or self.default_model).strip()
        if not model:
            raise ChatError("没有可用的聊天模型")
        if self.model_gateway is not None:
            capability = await self.model_gateway.model_capability(model)
            if capability != "chat":
                raise ChatError(f"模型 {model} 不是聊天模型")
        return model

    async def models(self) -> list[dict]:
        if self.model_gateway is not None:
            await self.model_gateway.refresh()
            items = [item for item in self.model_gateway.list_models()
                     if "chat" in item.get("capabilities", [])]
            registered = [item for item in items if item.get("registered")]
            return [
                {"id": item["id"], "label": item["id"], "provider": item.get("owned_by", "")}
                for item in (registered or items)
            ]
        try:
            models = await self.gateway.list_models(timeout=5)
        except GatewayError:
            return []
        return [{"id": item["id"], "label": item["id"], "provider": item.get("owned_by", "")}
                for item in models if isinstance(item, dict) and item.get("id")]

    async def stream(self, messages: list[dict], model: str) -> AsyncIterator[str]:
        params = {"temperature": 0.7, "max_tokens": MAX_TOKENS}
        if self.model_gateway is not None:
            emitted = False
            try:
                chunks = await self.model_gateway.open_stream(
                    {"model": model, "messages": messages, "stream": True, **params})
                buffer = ""
                decoder = codecs.getincrementaldecoder("utf-8")("ignore")
                async for chunk in chunks:
                    if isinstance(chunk, bytes):
                        buffer += decoder.decode(chunk)
                    else:
                        buffer += str(chunk)
                    buffer = buffer.replace("\r\n", "\n")
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        for text in self._parse_sse(block):
                            emitted = True
                            yield text
                buffer += decoder.decode(b"", final=True)
                for text in self._parse_sse(buffer):
                    emitted = True
                    yield text
            except (GatewayError, ValueError, KeyError, TypeError):
                if emitted:
                    raise
            if emitted:
                return
        data = await self.gateway.chat(model, messages, **params)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ChatError("模型返回格式异常") from exc
        if not text:
            raise ChatError("模型没有返回内容")
        for index in range(0, len(text), 24):
            yield text[index:index + 24]
            await asyncio.sleep(0.01)

    @staticmethod
    def _parse_sse(block: str) -> list[str]:
        texts = []
        for line in block.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            choice = (data.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if isinstance(text, str) and text:
                texts.append(text)
        return texts
