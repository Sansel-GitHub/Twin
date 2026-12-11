import asyncio
import json
import mimetypes
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from twin.api.auth import require_owner
from twin.chat import ChatError, ChatNotFound
from twin.chat_media import ChatMediaError
from twin.commands import web_reply
from twin.text import extract_url

router = APIRouter(tags=["chat"], dependencies=[Depends(require_owner)])


class ConversationInput(BaseModel):
    title: str = Field(default="新对话", max_length=200)
    model: Optional[str] = Field(default=None, max_length=100)


class RenameInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    model: Optional[str] = Field(default=None, max_length=100)


class MessageInput(BaseModel):
    content: str = Field(default="", max_length=8000)
    model: Optional[str] = Field(default=None, max_length=100)
    attachment_ids: List[str] = Field(default_factory=list, max_length=6)


def service(request: Request):
    return request.app.state.chat


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ChatNotFound):
        return HTTPException(status_code=404, detail="conversation not found")
    if isinstance(exc, (ChatError, ChatMediaError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="chat operation failed")


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/chat", include_in_schema=False)
def chat_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "chat.html",
                        media_type="text/html")


@router.get("/api/chat/models")
async def chat_models(request: Request):
    return await service(request).models()


@router.get("/api/chat/conversations")
def list_conversations(request: Request):
    return service(request).list_conversations()


@router.post("/api/chat/conversations", status_code=201)
def create_conversation(request: Request, body: ConversationInput):
    return service(request).create(body.title, body.model)


@router.get("/api/chat/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request):
    try:
        return service(request).get(conversation_id)
    except ChatError as exc:
        raise http_error(exc) from exc


@router.patch("/api/chat/conversations/{conversation_id}")
def rename_conversation(conversation_id: str, request: Request, body: RenameInput):
    try:
        return service(request).rename(conversation_id, body.title, body.model)
    except ChatError as exc:
        raise http_error(exc) from exc


@router.delete("/api/chat/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request):
    try:
        request.app.state.chat_media.delete_conversation(conversation_id)
        return service(request).delete(conversation_id)
    except ChatError as exc:
        raise http_error(exc) from exc


@router.post("/api/chat/conversations/{conversation_id}/attachments")
async def upload_attachment(conversation_id: str, request: Request, filename: str):
    try:
        service(request).get(conversation_id)
        attachment = await request.app.state.chat_media.upload(
            conversation_id, filename, request.stream())
        return attachment
    except ChatMediaError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ChatError as exc:
        raise http_error(exc) from exc


@router.delete("/api/chat/attachments/{attachment_id}")
def delete_attachment(attachment_id: str, request: Request):
    try:
        return request.app.state.chat_media.delete(attachment_id)
    except ChatMediaError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/chat/attachments/{attachment_id}/file")
def attachment_file(attachment_id: str, request: Request):
    try:
        path = request.app.state.chat_media.file(attachment_id)
    except ChatMediaError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type)


@router.post("/api/chat/conversations/{conversation_id}/messages")
async def send_message(conversation_id: str, request: Request, body: MessageInput):
    chat = service(request)
    media = request.app.state.chat_media
    content = body.content.strip()
    if not content and not body.attachment_ids:
        raise HTTPException(status_code=422, detail="消息不能为空")
    try:
        conversation = chat.get(conversation_id)
        model = await chat.ensure_model(body.model or conversation["model"] or chat.default_model)
        if body.attachment_ids:
            media.check(conversation_id, body.attachment_ids)
    except (ChatError, ChatMediaError) as exc:
        raise http_error(exc) from exc
    if model != conversation["model"]:
        chat.rename(conversation_id, conversation["title"], model)
    user = chat.append(conversation_id, "user", content or "（附件）")
    attachments = media.attach(conversation_id, user["id"], body.attachment_ids)
    url = extract_url(content)

    async def events():
        yield sse("meta", {"conversation_id": conversation_id, "user_message_id": user["id"], "model": model})
        for attachment in attachments:
            yield sse("attachment", attachment)
        if url:
            yield sse("status", {"text": "正在本机识别链接…"})
            try:
                attachment = await media.process_url(conversation_id, user["id"], url)
            except Exception as exc:
                attachment = {"status": "error", "error": str(exc)[:300], "kind": "link",
                              "filename": url[:120], "source_url": url}
            yield sse("attachment", attachment)
            if attachment.get("status") == "error":
                yield sse("status", {"text": "链接识别失败，按普通消息继续"})
        reply = web_reply(content) if not body.attachment_ids and not url else None
        if reply is not None:
            # 网页端没有收件箱动作，命令只做识别与提示；不能丢给模型，否则它会把 /帮助 当普通问题回答。
            assistant = chat.append(conversation_id, "assistant", reply)
            yield sse("delta", {"text": reply})
            yield sse("done", {"message_id": assistant["id"], "content": reply, "model": model})
            return
        parts = []
        try:
            messages = chat.history(conversation_id)
            async for delta in chat.stream(messages, model):
                parts.append(delta)
                yield sse("delta", {"text": delta})
            text = "".join(parts)
            if not text:
                raise ChatError("模型没有返回内容")
            assistant = chat.append(conversation_id, "assistant", text)
            yield sse("done", {"message_id": assistant["id"], "content": text, "model": model})
        except asyncio.CancelledError:
            if parts:
                chat.append(conversation_id, "assistant", "".join(parts))
            raise
        except Exception as exc:
            if parts:
                chat.append(conversation_id, "assistant", "".join(parts))
            yield sse("error", {"message": str(exc)[:300]})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
