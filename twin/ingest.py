"""共享的内容入库：Feishu 和 Web 对话都通过这里把 MCP 文字变成内容任务。"""

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from twin.artifacts import ArtifactError, ArtifactStore
from twin.mcp_client import McpClientError
from twin.models import Task
from twin.task_types import MCP_TRANSCRIBE_TASK
from twin.text import TIMESTAMP_PATTERN

KIND = {"recording": "audio", "image": "image", "link": "url"}
SLOT = {"recording": "transcript", "link": "transcript", "image": "text"}
# 抖音音轨被 yt-dlp 判成 403，只有 douyin MCP 的 Chrome 回退拿得到；按域名分流，别的链接仍走默认服务。
DOUYIN_HOSTS = ("douyin.com", "iesdouyin.com")
DOUYIN_TOOL = "douyin_asr"
# X 长文是图文而不是音视频：x.com 本身不给匿名抓取标题，只有 xinfo 的 FxEmbed 接口拿得到正文和配图。
XINFO_HOSTS = ("x.com", "twitter.com")
XINFO_TOOL = "x_article"


def _host_in(url: str, domains: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def douyin_link(url: str) -> bool:
    return _host_in(url, DOUYIN_HOSTS)


def x_link(url: str) -> bool:
    return _host_in(url, XINFO_HOSTS)


def has_images(images) -> int:
    return len(images) if isinstance(images, list) else 0


class IngestError(Exception):
    pass


@dataclass
class IngestResult:
    task: Task
    text: str
    formatted: str
    artifact_id: str
    title: str = ""
    images: int = 0


class ContentIngestService:
    def __init__(self, sessions, artifacts: ArtifactStore, tasks, mcp,
                 server_name: str = "infomcp", douyin_server: str = "douyin",
                 xinfo_server: str = "xinfo"):
        self.sessions = sessions
        self.artifacts = artifacts
        self.tasks = tasks
        self.mcp = mcp
        self.server = server_name
        self.douyin_server = douyin_server
        self.xinfo_server = xinfo_server

    def _call_spec(self, source_type: str, source: str, kind: str) -> tuple[str, str, dict]:
        if source_type == "link" and douyin_link(source):
            return self.douyin_server, DOUYIN_TOOL, {"share": source}
        if source_type == "link" and x_link(source):
            return self.xinfo_server, XINFO_TOOL, {"share": source}
        arguments = {"input": source, "kind": kind or KIND[source_type],
                     "language": "auto", "translate": False, "max_wait": 3600}
        return self.server, "process", arguments

    async def transcribe(self, *, source_type: str, source: str, title: str,
                         filename: str = "", source_url: str = "", kind: str = "",
                         task_id: str = "", origin: str = "") -> IngestResult:
        if source_type not in KIND:
            raise IngestError("不支持的来源类型")
        task_id = task_id or uuid4().hex
        with self.sessions() as session:
            task = session.get(Task, task_id)
            if task is not None and task.status == "succeeded":
                return self._existing(task)
            if task is not None and task.status in {"running", "queued", "retrying"}:
                raise IngestError("这次内容已经在转写中")
            if task is not None and task.status in {"failed", "cancelled"}:
                raise IngestError("这次内容上次处理失败，请重试")
            if source_type in {"recording", "image"}:
                try:
                    source_input = str(self.artifacts.path(source))
                except ArtifactError as exc:
                    raise IngestError("找不到源文件，请重新上传") from exc
            else:
                source_input = source
            server, tool, arguments = self._call_spec(source_type, source_input, kind)
            task = self.tasks.create(
                session, MCP_TRANSCRIBE_TASK, title=title or "MCP 转写",
                payload={"source_type": source_type, "source": source,
                         "server": server, "origin": origin},
                task_id=task_id,
            )
            task = await self.tasks.transition(session, task, "running", stage="mcp")

        try:
            call = await self.mcp.call_named(server, tool, arguments, timeout=3700)
            if not isinstance(call, dict) or not call.get("ok"):
                result = (call or {}).get("result") if isinstance(call, dict) else None
                raise IngestError(str(result or "MCP 转写失败"))
            result = call.get("result")
            if not isinstance(result, dict):
                raise IngestError("MCP 转写返回了无法识别的结果")
            if result.get("state") not in (None, "done"):
                raise IngestError(result.get("error") or "MCP 转写未完成")
            plain, formatted = self._text(result)
            if not plain:
                raise IngestError("没有识别到可用的文字")
            # X 的标题来自 FxEmbed 文章元数据；调用方给的标题（域名或分享文案）只是兜底。
            title = str(result.get("title") or title).strip() or title
            images = has_images(result.get("images"))
            duration = self._duration(result.get("duration_sec"))
            slot = SLOT[source_type]
            artifact_id = self.artifacts.write_text(task_id, task.attempts, slot, formatted)
            detail = self._detail(source_type, filename, source_url, duration, images)
            output = {
                "artifacts": {slot: artifact_id},
                "content": {
                    "source_type": source_type,
                    "title": title,
                    "detail": detail,
                    "source_url": source_url,
                    "duration_seconds": duration,
                    "images": images,
                    "origin": origin,
                },
            }
            with self.sessions() as session:
                current = session.get(Task, task_id)
                current = await self.tasks.transition(
                    session, current, "succeeded", stage="done", output=output)
                return IngestResult(current, plain, formatted, artifact_id, title, images)
        except (IngestError, McpClientError, OSError, ValueError) as exc:
            with self.sessions() as session:
                current = session.get(Task, task_id)
                if current is not None and current.status == "running":
                    await self.tasks.transition(
                        session, current, "failed", stage="mcp", error=str(exc)[:500])
            raise IngestError(str(exc)[:500]) from exc


    def import_text(self, *, source_type: str, title: str, text: str,
                    filename: str = "", source_url: str = "",
                    task_id: str = "", origin: str = "chat") -> IngestResult:
        """把已经存在的文字补登成内容任务（用于旧聊天附件回填，不重新调 MCP）。"""
        if source_type not in KIND:
            raise IngestError("不支持的来源类型")
        task_id = task_id or uuid4().hex
        formatted = text.strip()
        if not formatted:
            raise IngestError("没有可入库的文字")
        plain = TIMESTAMP_PATTERN.sub("", formatted).strip()
        with self.sessions() as session:
            task = session.get(Task, task_id)
            if task is not None and task.status == "succeeded":
                return self._existing(task)
            if task is None:
                task = self.tasks.create(
                    session, MCP_TRANSCRIBE_TASK, title=title or "内容入库",
                    payload={"source_type": source_type, "source": source_url,
                             "server": self.server, "origin": origin, "backfill": True},
                    task_id=task_id,
                )
            task.status = "running"
            task.stage = "done"
            task.attempts = max(1, task.attempts + 1)
            session.commit()
            attempts = task.attempts
        slot = SLOT[source_type]
        artifact_id = self.artifacts.write_text(task_id, attempts, slot, formatted)
        detail = self._detail(source_type, filename, source_url, 0)
        output = {
            "artifacts": {slot: artifact_id},
            "content": {"source_type": source_type, "title": title, "detail": detail,
                        "source_url": source_url, "duration_seconds": 0, "origin": origin},
        }
        with self.sessions() as session:
            current = session.get(Task, task_id)
            current.status = "succeeded"
            current.stage = "done"
            current.output_json = json.dumps(output)
            current.error = None
            session.commit()
            return IngestResult(current, plain, formatted, artifact_id)

    def _existing(self, task: Task) -> IngestResult:
        output = json.loads(task.output_json or "{}")
        content = output.get("content") or {}
        slot = SLOT.get(str(content.get("source_type") or ""), "transcript")
        artifact_id = (output.get("artifacts") or {}).get(slot)
        if not artifact_id:
            raise IngestError("历史内容缺少文字产物")
        try:
            formatted = self.artifacts.path(artifact_id).read_text(encoding="utf-8", errors="replace")
        except (ArtifactError, OSError) as exc:
            raise IngestError("历史内容的文字文件丢失") from exc
        plain = TIMESTAMP_PATTERN.sub("", formatted).strip()
        return IngestResult(task, plain, formatted, artifact_id,
                            str(content.get("title") or ""), has_images(content.get("images")))

    @staticmethod
    def _text(result: dict) -> tuple[str, str]:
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
        if not lines:
            raw = str(result.get("text") or "").strip()
            lines = [raw] if raw else []
        formatted = "\n".join(lines) + ("\n" if lines else "")
        plain = TIMESTAMP_PATTERN.sub("", formatted).strip()
        return plain, formatted

    @staticmethod
    def _duration(value) -> int:
        try:
            return max(0, round(float(value or 0)))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _detail(source_type: str, filename: str, source_url: str, duration: int,
                images: int = 0) -> str:
        if source_type == "link":
            host = urlsplit(source_url).hostname or "链接"
            return " · ".join(part for part in (
                host, "图文" if images else "", f"{images} 张图" if images else "",
                f"{duration} 秒" if duration else "", "链接转写") if part)
        if source_type == "image":
            return " · ".join(part for part in (filename, "图片 OCR") if part)
        return " · ".join(part for part in (filename, f"{duration} 秒" if duration else "", "录音转写") if part)
