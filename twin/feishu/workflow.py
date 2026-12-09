import asyncio
import fcntl
import json
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import select, update

from twin.artifacts import ArtifactNotFound, ArtifactStore
from twin.content import ContentNotFound, link_title
from twin.feishu.client import MAX_RECORDING_BYTES, FeishuClient, FeishuError
from twin.ingest import IngestError
from twin.models import Task
from twin.publish import PublishError
from twin.task_types import (
    CHAT_RESET_TASK,
    CHAT_TASK,
    IMAGE_TASK,
    LINK_TASK,
    MCP_TRANSCRIBE_TASK,
    PUBLISH_TASK,
    RECORDING_TASK,
    TAG_TASK,
    TEXT_TASK,
)
from twin.tasks import TaskService

logger = logging.getLogger(__name__)


class WorkflowError(Exception):
    """飞书工作流失败；消息会原样回给用户。"""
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
                 "• /草稿 → 把最近一条标成草稿灵感，自动拆闪光点、出初稿\n"
                 "• /草稿 一段文字 → 这段文字直接存成内容并标成草稿灵感\n"
                 "• /原创 → 把最近一条标成我的创作\n"
                 "• 链接后面加 /草稿 或 /原创 → 转写完成后自动打标\n"
                 "• /文档 → 把最近一条草稿初稿发布成云文档，回你链接\n"
                 "• /帮助 → 再看这份说明")

    def __init__(self, data_dir: Path, artifacts: ArtifactStore, sessions, tasks: TaskService,
                 client: FeishuClient):
        self.gateway = None
        self.mcp = None
        self.ingest = None
        self.collections: Optional[Any] = None
        self.content: Optional[Any] = None
        self.publish: Optional[Any] = None
        self.mcp_server = os.getenv("TWIN_TRANSCRIBE_SERVER", "infomcp")
        self.chat_model = "qwen3-4b-instruct-2507"
        self.lock_path = data_dir / ".feishu-recordings.lock"
        self.artifacts = artifacts
        self.client = client
        self.sessions = sessions
        self.tasks = tasks

    @asynccontextmanager
    async def worker(self):
        # 不在启动时因为「没凭据」就退出：扫码接入后凭据会热生效，worker 需要还在跑。
        with self.lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield
                return
            with self.sessions() as session:
                session.execute(update(Task).where(Task.type.in_((RECORDING_TASK, LINK_TASK, IMAGE_TASK, CHAT_TASK, CHAT_RESET_TASK, TAG_TASK, TEXT_TASK, PUBLISH_TASK)),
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
        active: set[asyncio.Task] = set()
        try:
            while True:
                if not self.client.configured:
                    await asyncio.sleep(0.5)
                    continue
                active = {job for job in active if not job.done()}
                if len(active) < ACTIVE_LIMIT:
                    with self.sessions() as session:
                        queued = session.scalars(select(Task).where(
                            Task.type.in_((RECORDING_TASK, LINK_TASK, IMAGE_TASK, CHAT_TASK, CHAT_RESET_TASK, TAG_TASK, TEXT_TASK, PUBLISH_TASK)), Task.status.in_(("queued", "retrying")),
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
        except (FeishuError, WorkflowError, httpx.HTTPError, OSError) as exc:
            error = str(exc) if isinstance(exc, (FeishuError, WorkflowError)) else "飞书连接或文件读写失败，可从 Twin 重试。"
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

        if task.type == TAG_TASK:
            await self._tag(task, info)
            return

        if task.type == TEXT_TASK:
            await self._store_text(task, info)
            return

        if task.type == PUBLISH_TASK:
            await self._publish(task, info)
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
                self.artifacts.path(task.id)
            except ArtifactNotFound:
                async with self.client.download(message_id, info["resource_key"],
                                                kind=info.get("resource_kind", "image")) as chunks:
                    await self.artifacts.upload(info["filename"], chunks, artifact_id=task.id,
                                                      max_bytes=MAX_RECORDING_BYTES)
            data["source_artifact_id"] = task.id
            self._checkpoint(task, "transcribe_image", data)

        if is_image and task.stage == "transcribe_image":
            child = await self._image_task(task, data["source_artifact_id"])
            data["tool_task_id"] = child.id
            data["ocr_artifacts"] = json.loads(child.output_json)["artifacts"]
            self._checkpoint(task, "reply_image", data)

        if is_image and task.stage == "reply_image":
            text = self.artifacts.path(data["ocr_artifacts"]["text"]).read_text(encoding="utf-8").strip()
            note = await self._apply_tags(task, info, data)
            reply = (text or "没有识别到文字。")[:3000]
            await self.client.reply(message_id, reply_uuid(task.id, "ocr"), "text",
                                    {"text": f"{reply}\n\n{note}" if note else reply})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output=data)
            return

        if is_link and task.stage == "transcribe_link":
            child = await self._link_task(task, info["url"])
            data["tool_task_id"] = child.id
            data["transcript_artifacts"] = json.loads(child.output_json)["artifacts"]
            if "transcript" not in data["transcript_artifacts"]:
                raise WorkflowError("链接转写工具未交付 transcript 文件。")
            self._checkpoint(task, "upload_reply", data)

        if not is_link and task.stage == "download":
            # 下载成功后即使进程退出，原文件也能按稳定 ID 找回。
            try:
                self.artifacts.path(task.id)
            except ArtifactNotFound:
                async with self.client.download(message_id, info["file_key"]) as chunks:
                    await self.artifacts.upload(info["filename"], chunks, artifact_id=task.id,
                                                      max_bytes=MAX_RECORDING_BYTES)
            data["source_artifact_id"] = task.id
            self._checkpoint(task, "transcribe", data)

        if not is_link and task.stage == "transcribe":
            child = await self._transcription_task(task, data)
            data["tool_task_id"] = child.id
            data["transcript_artifacts"] = json.loads(child.output_json)["artifacts"]
            if "transcript" not in data["transcript_artifacts"]:
                raise WorkflowError("转写工具未交付 transcript 文件。")
            self._checkpoint(task, "upload_reply", data)

        if task.stage == "upload_reply":
            transcript = self.artifacts.path(data["transcript_artifacts"]["transcript"])
            data["reply_file_key"] = await self.client.upload_transcript(transcript)
            self._checkpoint(task, "reply", data)

        if task.stage == "reply":
            await self.client.reply(message_id, reply_uuid(task.id, "transcript"), "file", {"file_key": data["reply_file_key"]})
            note = await self._apply_tags(task, info, data)
            if note:
                await self.client.reply(message_id, reply_uuid(task.id, "tagged"), "text", {"text": note})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output=data)

    def _ingest_state(self) -> tuple:
        """(还有内容在转写, 刚刚转写完)。打标要避开这两个时刻，否则会标到上一条。"""
        ingest_types = (LINK_TASK, RECORDING_TASK, IMAGE_TASK)
        with self.sessions() as session:
            pending = session.scalars(
                select(Task).where(Task.type.in_(ingest_types),
                                   Task.status.in_(("queued", "running", "retrying")))
            ).first()
            if pending is not None:
                return True, False
            recent = session.scalars(
                select(Task).where(Task.type.in_(ingest_types), Task.status == "succeeded")
                .order_by(Task.updated_at.desc()).limit(1)
            ).first()
            if recent is not None:
                age = datetime.now(timezone.utc).replace(tzinfo=None) - recent.updated_at
                return False, age.total_seconds() < 10
        return False, False

    async def _publish(self, task: Task, info: dict) -> None:
        if self.publish is None:
            text = "发布功能没有启用。"
        else:
            try:
                published = await self.publish.publish_latest()
                text = f"已发布：{published['title']}\n{published['url']}"
            except PublishError as exc:
                text = str(exc)
        await self.client.reply(info["message_id"], reply_uuid(task.id, "published"), "text", {"text": text})
        with self.sessions() as session:
            current = session.get(Task, task.id)
            await self.tasks.transition(session, current, "succeeded", stage="done", output={})

    async def _store_text(self, task: Task, info: dict) -> None:
        keys = info.get("tags") or []
        if self.content is None:
            text = "文字入库功能没有启用。"
        else:
            item = self.content.add_text(info.get("text") or "")
            lines = [f"已存成内容：{item['title'][:60]}"]
            if self.collections is not None:
                for key in keys:
                    self.collections.add(item["id"], key)
                if "draft" in keys:
                    lines.append("已标成「草稿灵感」，正在拆解闪光点，稍后可在内容页看初稿。")
                if "creation" in keys:
                    lines.append("已标成「我的创作」。")
            text = "\n".join(lines)
        await self.client.reply(info["message_id"], reply_uuid(task.id, "stored"), "text", {"text": text})
        with self.sessions() as session:
            current = session.get(Task, task.id)
            await self.tasks.transition(session, current, "succeeded", stage="done", output={})

    async def _tag(self, task: Task, info: dict) -> None:
        keys = info.get("keys") or []
        lines = []
        if self.collections is None:
            await self.client.reply(info["message_id"], reply_uuid(task.id, "tag"), "text",
                                    {"text": "打标功能没有启用。"})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output={})
            return
        busy, just_finished = self._ingest_state()
        if busy:
            await self.client.reply(info["message_id"], reply_uuid(task.id, "tag-busy"), "text",
                                    {"text": "还有内容在转写，等逐字稿回来后再发一次 /草稿 或 /原创。"})
            with self.sessions() as session:
                current = session.get(Task, task.id)
                await self.tasks.transition(session, current, "succeeded", stage="done", output={})
            return
        if just_finished:
            # 内容记录由内容服务异步发现，等一拍再标，避免标到上一条。
            await asyncio.sleep(2)
        for key in keys:
            try:
                item = self.collections.tag_latest(key)
            except ContentNotFound:
                lines.append("还没有可打标的内容。先发一段录音、图片或链接，再发 /草稿 或 /原创。")
                break
            lines.append(self._tag_line(key, item.get("title") or "未命名内容"))
        text = "\n".join(lines) or "没有识别到要打的标签。"
        await self.client.reply(info["message_id"], reply_uuid(task.id, "tag"), "text", {"text": text})
        with self.sessions() as session:
            current = session.get(Task, task.id)
            await self.tasks.transition(session, current, "succeeded", stage="done", output={"keys": keys})

    async def _apply_tags(self, task: Task, info: dict, data: dict) -> str:
        """转写完等内容入库后自动打标；返回一句给用户看的确认，失败也要说清楚。"""
        keys = info.get("tags") or []
        content_id = data.get("tool_task_id")
        if not keys or self.collections is None or not content_id:
            return ""
        deadline = time.monotonic() + 20
        while True:
            try:
                for key in keys:
                    self.collections.add(content_id, key)
                break
            except ContentNotFound:
                if time.monotonic() >= deadline:
                    return "内容已入库，但自动打标超时；可在内容页手动打标。"
                await asyncio.sleep(0.5)
        return "\n".join(self._tag_line(key, "本条内容") for key in keys)

    @staticmethod
    def _tag_line(key: str, title: str) -> str:
        if key == "draft":
            return f"已标成「草稿灵感」：{title}\n正在拆解闪光点，稍后可在内容页看初稿。"
        return f"已标成「我的创作」：{title}"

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
        if self.ingest is None:
            raise WorkflowError("内容入库服务未启用。")
        child_id = uuid5(NAMESPACE_URL,
                         f"twin:mcp-transcribe:{parent.id}:{parent.attempts}:{source_type}").hex
        try:
            result = await self.ingest.transcribe(
                source_type=source_type, source=source, title=title,
                filename=filename, source_url=source_url,
                task_id=child_id, origin="feishu")
        except IngestError as exc:
            raise WorkflowError("MCP 转写失败：%s" % str(exc)[:300]) from exc
        return result.task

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
            raise WorkflowError("对话功能未启用：没有可用的模型网关。")
        messages = [{"role": "system", "content": self.SYSTEM_PROMPT}]
        messages.extend(self._chat_history())
        messages.append({"role": "user", "content": info["text"]})
        data = await self.gateway.chat(self.chat_model, messages, temperature=0.7, max_tokens=900)
        try:
            reply = (data["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise WorkflowError("模型返回格式异常，请稍后重试。") from exc
        if not reply:
            raise WorkflowError("模型没有返回内容，请再试一次。")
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
