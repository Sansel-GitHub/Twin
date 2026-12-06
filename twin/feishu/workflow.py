import asyncio
import fcntl
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import select, update

from twin.feishu.client import FeishuClient, FeishuError, MAX_RECORDING_BYTES
from twin.content import MCP_TRANSCRIBE_TASK, link_title
from twin.feishu.inbox import CHAT_RESET_TASK, CHAT_TASK, IMAGE_TASK, LINK_TASK, RECORDING_TASK
from twin.models import Task
from twin.tools.registry import ToolError, ToolNotFound
from twin.tools.service import ToolService

logger = logging.getLogger(__name__)
ACTIVE_LIMIT = 4


class RecordingWorkflow:
    SYSTEM_PROMPT = ("你是 Twin，用户的数字分身助手。用简体中文直接回答，具体、不啰嗦；"
                     "不确定就说不确定。可以帮用户梳理想法、起草内容、解释概念。")
    MAX_REPLY_CHARS = 2500
    HELP_TEXT = ("我现在能做的：\n"
                 "• 直接说话 → 本地模型对话（离线，不花 token）\n"
                 "• 发图片 → 提取文字\n"
                 "• 发视频链接（B站/YouTube/抖音）→ 下载并转写\n"
                 "• 发录音/音频文件 → 转写\n"
                 "• /新对话 或 新对话 → 清空上下文，重新开始\n"
                 "• #记 内容 → 存成语料（只入库，不回复）\n"
                 "• /帮助 → 再看这份说明")

    def __init__(self, data_dir: Path, tools: ToolService, client: FeishuClient):
        self.gateway = None
        self.mcp = None
        self.mcp_server = os.getenv("TWIN_TRANSCRIBE_SERVER", "infomcp")
        self.chat_model = "qwen3-4b-instruct-2507"
        self.lock_path = data_dir / ".feishu-recordings.lock"
        self.tools = tools
        self.client = client
        self.sessions = tools.session_factory
        self.tasks = tools.tasks

    @asynccontextmanager
    async def worker(self):
        if not self.client.configured:
            yield
            return

        with self.lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield
                return
            with self.sessions() as session:
                session.execute(update(Task).where(Task.type.in_((RECORDING_TASK, LINK_TASK, IMAGE_TASK, CHAT_TASK, CHAT_RESET_TASK)),
                                                   Task.status == "running").values(status="retrying"))
                session.execute(update(Task).where(Task.type == MCP_TRANSCRIBE_TASK,
                                                   Task.status == "running").values(
                    status="failed", error="Twin 重启，MCP 转写中断；父任务会重新发起。"))
                session.commit()
            loop = asyncio.create_task(self._serve(), name="twin-feishu-recordings")
            try:
                yield
            finally:
                loop.cancel()
                with suppress(asyncio.CancelledError):
                    await loop

    async def _serve(self) -> None:
        active = set()
        try:
            while True:
                active = {job for job in active if not job.done()}
                if len(active) < ACTIVE_LIMIT:
                    with self.sessions() as session:
                        queued = session.scalars(select(Task).where(
                            Task.type.in_((RECORDING_TASK, LINK_TASK, IMAGE_TASK, CHAT_TASK, CHAT_RESET_TASK)), Task.status.in_(("queued", "retrying")),
                        ).order_by(Task.created_at, Task.id).limit(ACTIVE_LIMIT - len(active))).all()
                        for task in queued:
                            await self.tasks.transition(session, task, "running")
                            active.add(asyncio.create_task(self._run(task)))
                await asyncio.sleep(0.15)
        finally:
            for job in active:
                job.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def _run(self, task: Task) -> None:
        try:
            await self._advance(task)
        except (FeishuError, ToolError, httpx.HTTPError, OSError) as exc:
            error = str(exc) if isinstance(exc, (FeishuError, ToolError)) else "飞书连接或文件读写失败，可从 Twin 重试。"
            await self._fail(task, error)
        except Exception:
            logger.exception("recording workflow failed for %s", task.id)
            await self._fail(task, "录音处理遇到内部错误，可在 Twin 查看任务后重试。")

    async def _fail(self, task: Task, error: str) -> None:
        with self.sessions() as session:
            current = session.get(Task, task.id)
            await self.tasks.transition(session, current, "failed", error=error[:500])
        payload = json.loads(task.input_json)
        try:
            await self.client.reply(payload["message_id"], reply_uuid(task.id, f"failure-{task.attempts}"), "text",
                                    {"text": f"处理失败。{error[:300]}\nTwin 任务：{task.id}"})
        except (FeishuError, httpx.HTTPError):
            logger.warning("could not send recording failure reply for %s", task.id)

    async def _advance(self, task: Task) -> None:
        info = json.loads(task.input_json)
        data = json.loads(task.output_json)
        message_id = info["message_id"]
        if task.type == CHAT_RESET_TASK:
            await self.client.reply(info["message_id"], reply_uuid(task.id, "reset"), "text",
                                    {"text": "好，上下文已清空，我们重新开始。\n"
                                             "发「/帮助」可以看我现在能做什么。"})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output={})
            return

        if task.type == CHAT_TASK and task.stage == "help":
            await self.client.reply(info["message_id"], reply_uuid(task.id, "help"), "text",
                                    {"text": self.HELP_TEXT})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output={})
            return

        if task.type == CHAT_TASK:
            await self._chat(task, info)
            return

        is_link = task.type == LINK_TASK
        is_image = task.type == IMAGE_TASK
        if task.stage == "acknowledge":
            if is_image:
                text, next_stage = "已收到图片，正在识别文字。", "download_image"
            elif is_link:
                text, next_stage = "已收到链接，正在本机下载并转写。", "transcribe_link"
            else:
                text, next_stage = "已收到，正在本机转写。", "download"
            await self.client.reply(message_id, reply_uuid(task.id, "received"), "text", {"text": text})
            self._checkpoint(task, next_stage, data)

        if is_image and task.stage == "download_image":
            try:
                self.tools.artifacts.path(task.id)
            except ToolNotFound:
                async with self.client.download(message_id, info["resource_key"],
                                                kind=info.get("resource_kind", "image")) as chunks:
                    await self.tools.artifacts.upload(info["filename"], chunks, artifact_id=task.id,
                                                      max_bytes=MAX_RECORDING_BYTES)
            data["source_artifact_id"] = task.id
            self._checkpoint(task, "transcribe_image", data)

        if is_image and task.stage == "transcribe_image":
            child = await self._image_task(task, data["source_artifact_id"])
            data["tool_task_id"] = child.id
            data["ocr_artifacts"] = json.loads(child.output_json)["artifacts"]
            self._checkpoint(task, "reply_image", data)

        if is_image and task.stage == "reply_image":
            text = self.tools.artifacts.path(data["ocr_artifacts"]["text"]).read_text(encoding="utf-8").strip()
            await self.client.reply(message_id, reply_uuid(task.id, "ocr"), "text",
                                    {"text": (text or "没有识别到文字。")[:3000]})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output=data)
            return

        if is_link and task.stage == "transcribe_link":
            child = await self._link_task(task, info["url"])
            data["tool_task_id"] = child.id
            data["transcript_artifacts"] = json.loads(child.output_json)["artifacts"]
            if "transcript" not in data["transcript_artifacts"]:
                raise ToolError("链接转写工具未交付 transcript 文件。")
            self._checkpoint(task, "upload_reply", data)

        if not is_link and task.stage == "download":
            # 下载成功后即使进程退出，原文件也能按稳定 ID 找回。
            try:
                self.tools.artifacts.path(task.id)
            except ToolNotFound:
                async with self.client.download(message_id, info["file_key"]) as chunks:
                    await self.tools.artifacts.upload(info["filename"], chunks, artifact_id=task.id,
                                                      max_bytes=MAX_RECORDING_BYTES)
            data["source_artifact_id"] = task.id
            self._checkpoint(task, "transcribe", data)

        if not is_link and task.stage == "transcribe":
            child = await self._transcription_task(task, data)
            data["tool_task_id"] = child.id
            data["transcript_artifacts"] = json.loads(child.output_json)["artifacts"]
            if "transcript" not in data["transcript_artifacts"]:
                raise ToolError("转写工具未交付 transcript 文件。")
            self._checkpoint(task, "upload_reply", data)

        if task.stage == "upload_reply":
            transcript = self.tools.artifacts.path(data["transcript_artifacts"]["transcript"])
            data["reply_file_key"] = await self.client.upload_transcript(transcript)
            self._checkpoint(task, "reply", data)

        if task.stage == "reply":
            await self.client.reply(message_id, reply_uuid(task.id, "transcript"), "file", {"file_key": data["reply_file_key"]})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output=data)

    def _checkpoint(self, task: Task, stage: str, data: dict) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        with self.sessions() as session:
            current = session.get(Task, task.id)
            current.stage = stage
            current.output_json = payload
            current.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.commit()
        task.stage = stage
        task.output_json = payload

    async def _transcription_task(self, parent: Task, data: dict) -> Task:
        info = json.loads(parent.input_json)
        filename = str(info.get("display_name") or "录音")
        return await self._mcp_source_task(parent, "recording", data["source_artifact_id"],
                                           title=filename, filename=filename)

    async def _mcp_source_task(self, parent: Task, source_type: str, source: str, *,
                               title: str, filename: str = "", source_url: str = "") -> Task:
        if self.mcp is None:
            raise ToolError("MCP Client 未启用：请先在 /mcp 页接入 infomcp。")
        if source_type in {"recording", "image"}:
            try:
                media = str(self.tools.artifacts.path(source))
            except ToolNotFound as exc:
                raise ToolError("找不到源文件，请重新发送后再试。") from exc
            source_input = media
        else:
            source_input = source

        child_id = uuid5(NAMESPACE_URL,
                         f"twin:mcp-transcribe:{parent.id}:{parent.attempts}:{source_type}").hex
        with self.sessions() as session:
            child = session.get(Task, child_id)
            if child is not None and child.status == "succeeded":
                return child
            if child is None:
                child = self.tasks.create(
                    session, MCP_TRANSCRIBE_TASK, title=title or "MCP 转写",
                    payload={"source_type": source_type, "source": source,
                             "server": self.mcp_server}, task_id=child_id)
            if child.status in {"queued", "retrying"}:
                child = await self.tasks.transition(session, child, "running", stage="mcp")
            elif child.status == "running":
                raise ToolError("这次转写已经在运行，请稍后重试。")
            elif child.status in {"failed", "cancelled"}:
                raise ToolError("这次转写上次失败了，请重新发送或重试。")

        try:
            call = await self.mcp.call_named(
                self.mcp_server, "process",
                {"input": source_input, "kind": {"recording": "audio", "image": "image", "link": "url"}[source_type],
                 "language": "auto", "translate": False, "max_wait": 3600},
                timeout=3700,
            )
        except Exception as exc:
            await self._fail_mcp_child(child_id, str(exc))
            raise ToolError("MCP 转写失败：%s" % str(exc)[:300]) from exc
        if not isinstance(call, dict) or not call.get("ok"):
            error = (call or {}).get("result") if isinstance(call, dict) else None
            await self._fail_mcp_child(child_id, "MCP 工具返回错误")
            raise ToolError("MCP 转写失败：%s" % str(error)[:300])

        try:
            text, _segments = self._mcp_text(call.get("result"))
            slot = "text" if source_type == "image" else "transcript"
            artifact_id = self.tools.artifacts.write_text(child_id, child.attempts, slot, text)
        except (ToolError, ValueError, OSError) as exc:
            await self._fail_mcp_child(child_id, str(exc))
            raise ToolError(str(exc)[:300]) from exc

        result = call.get("result") if isinstance(call.get("result"), dict) else {}
        duration = result.get("duration_sec") or 0
        try:
            duration_seconds = max(0, round(float(duration)))
        except (TypeError, ValueError):
            duration_seconds = 0
        if source_type == "link":
            host = urlsplit(source_url).hostname or "链接"
            detail = " · ".join(part for part in (host, f"{duration_seconds} 秒" if duration_seconds else "", "链接转写") if part)
        elif source_type == "image":
            detail = " · ".join(part for part in (filename, "图片 OCR") if part)
        else:
            detail = " · ".join(part for part in (filename, f"{duration_seconds} 秒" if duration_seconds else "", "录音转写") if part)
        output = {
            "artifacts": {slot: artifact_id},
            "content": {
                "source_type": source_type,
                "title": title,
                "detail": detail,
                "source_url": source_url,
                "duration_seconds": duration_seconds,
            },
        }
        with self.sessions() as session:
            current = session.get(Task, child_id)
            return await self.tasks.transition(session, current, "succeeded", stage="done", output=output)

    async def _fail_mcp_child(self, child_id: str, error: str) -> None:
        with self.sessions() as session:
            child = session.get(Task, child_id)
            if child is not None and child.status == "running":
                await self.tasks.transition(session, child, "failed", stage="mcp", error=error[:500])

    @staticmethod
    def _mcp_text(result) -> tuple[str, int]:
        if not isinstance(result, dict):
            raise ToolError("MCP 转写返回了无法识别的结果。")
        if result.get("state") not in (None, "done"):
            raise ToolError(result.get("error") or "MCP 转写未完成，请重试。")
        segments = []
        text_path = result.get("text_path")
        if text_path:
            segment_file = Path(text_path).with_name("segments.json")
            if segment_file.is_file():
                try:
                    segments = json.loads(segment_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    segments = []
        lines = []
        for segment in segments:
            text = (segment.get("text") or "").strip()
            if text:
                lines.append(f"[{segment.get('start')} - {segment.get('end')}] {text}")
        if not lines and str(result.get("text") or "").strip():
            lines = [result["text"].strip()]
        if not lines:
            lines = ["未识别到人声。"]
        return "\n".join(lines) + "\n", len(segments)

    def _chat_history(self, limit: int = 8):
        """最近几轮飞书对话，给模型一点上下文。"""
        with self.sessions() as session:
            reset = session.scalars(select(Task).where(Task.type == CHAT_RESET_TASK)
                                    .order_by(Task.created_at.desc()).limit(1)).first()
            query = select(Task).where(Task.type == CHAT_TASK, Task.status == "succeeded")
            if reset is not None:
                query = query.where(Task.created_at > reset.created_at)
            rows = session.scalars(query.order_by(Task.created_at.desc()).limit(limit)).all()
        messages = []
        for row in reversed(rows):
            try:
                question = json.loads(row.input_json).get("text", "")
                answer = json.loads(row.output_json).get("reply", "")
            except (ValueError, TypeError):
                continue
            if question:
                messages.append({"role": "user", "content": question})
            if answer:
                messages.append({"role": "assistant", "content": answer})
        return messages

    @classmethod
    def _split_reply(cls, text: str):
        chunks, current = [], ""
        for line in text.splitlines(True):
            if current and len(current) + len(line) > cls.MAX_REPLY_CHARS:
                chunks.append(current.rstrip())
                current = line
            else:
                current += line
        if current.strip():
            chunks.append(current.rstrip())
        return chunks or [text[:cls.MAX_REPLY_CHARS]]

    async def _chat(self, task: Task, info: dict) -> None:
        if self.gateway is None:
            raise ToolError("对话功能未启用：没有可用的模型网关。")
        messages = [{"role": "system", "content": self.SYSTEM_PROMPT}]
        messages.extend(self._chat_history())
        messages.append({"role": "user", "content": info["text"]})
        data = await self.gateway.chat(self.chat_model, messages, temperature=0.7, max_tokens=900)
        try:
            reply = (data["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise ToolError("模型返回格式异常，请稍后重试。") from exc
        if not reply:
            raise ToolError("模型没有返回内容，请再试一次。")
        for index, chunk in enumerate(self._split_reply(reply)):
            await self.client.reply(info["message_id"], reply_uuid(task.id, f"chat-{index}"),
                                    "text", {"text": chunk})
        with self.sessions() as session:
            current = session.get(Task, task.id)
            await self.tasks.transition(session, current, "succeeded", stage="done",
                                        output={"reply": reply})

    async def _image_task(self, parent: Task, artifact_id: str) -> Task:
        info = json.loads(parent.input_json)
        filename = str(info.get("filename") or "图片")
        return await self._mcp_source_task(parent, "image", artifact_id,
                                           title=filename, filename=filename)

    async def _link_task(self, parent: Task, url: str) -> Task:
        info = json.loads(parent.input_json)
        title = link_title(str(info.get("text") or ""), url)
        return await self._mcp_source_task(parent, "link", url, title=title, source_url=url)


def reply_uuid(task_id: str, purpose: str) -> str:
    return uuid5(NAMESPACE_URL, f"twin:feishu:reply:{task_id}:{purpose}").hex
