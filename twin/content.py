"""内容管理：把本机 MCP 工具产出的文字收拢成内容，并自动做流量分析。"""

import asyncio
import fcntl
import json
import logging
import os
import re
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select

from twin.collections import COLLECTION_KEYS, keys_for_tags
from twin.feishu.inbox import IMAGE_TASK, LINK_TASK, RECORDING_TASK
from twin.models import ContentCreation, ContentDraft, ContentRecord, Task
from twin.skills.registry import SkillError
from twin.skills.service import SKILL_TASK_TYPE, SkillService
from twin.tools.artifacts import UPLOAD_ID
from twin.tools.registry import ToolError
from twin.tools.service import TOOL_TASK_TYPE, ToolService

logger = logging.getLogger(__name__)

ANALYSIS_SKILL = "content.traffic"
MCP_TRANSCRIBE_TASK = "mcp.transcribe"
LEGACY_ANALYSIS_TOOL = "content.analyze"

SOURCE_LABELS = {"recording": "录音", "link": "视频链接", "image": "图片 OCR", "text": "文字"}
FEISHU_TYPES = (RECORDING_TASK, LINK_TASK, IMAGE_TASK)
URL_PATTERN = re.compile(r"https?://[^\s\u3000<>\"'）)】]+")
TIMESTAMP_PATTERN = re.compile(r"^\s*\[[0-9:.]+\s*-\s*[0-9:.]+\]\s*", re.MULTILINE)


class ContentError(Exception):
    pass


class ContentNotFound(ContentError):
    pass


class ContentConflict(ContentError):
    pass


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _loads(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def readable_text(text: str) -> str:
    """去掉逐字稿的时间戳前缀，保留正文。"""
    return TIMESTAMP_PATTERN.sub("", text)


def preview_text(text: str, limit: int = 240) -> str:
    compact = " ".join(readable_text(text).split())
    return compact if len(compact) <= limit else compact[:limit].rstrip() + "…"


def first_sentence(text: str, limit: int = 52) -> str:
    compact = " ".join(readable_text(text).split())
    if not compact:
        return ""
    return compact if len(compact) <= limit else compact[:limit].rstrip() + "…"


def link_title(raw: str, url: str) -> str:
    title = URL_PATTERN.sub("", raw or "")
    title = re.sub(r"^(?:给我文字|帮我转写|转写|提取文字|看这个)[：:]\s*", "", title.strip())
    title = title.strip(" 【】[]（）() -—\t")  # noqa: B005 - 去的是两侧装饰字符集合，不是前缀
    if title:
        return title[:300]
    host = urlsplit(url).hostname or "链接"
    return f"视频链接 · {host}"


def _duration(value) -> int:
    try:
        return max(0, round(float(value)))
    except (TypeError, ValueError):
        return 0


def describe_profile(row: Optional[ContentCreation]) -> Optional[dict]:
    if row is None:
        return None
    try:
        tags = json.loads(row.tags_json or "[]")
    except (TypeError, ValueError):
        tags = []
    tags = [item for item in tags if isinstance(item, str)] if isinstance(tags, list) else []
    views = max(0, int(row.views or 0))
    likes = max(0, int(row.likes or 0))
    favorites = max(0, int(row.favorites or 0))
    comments = max(0, int(row.comments or 0))
    interactions = likes + favorites + comments
    memberships = keys_for_tags(tags)
    return {
        "tags": tags,
        "collections": memberships,
        "is_creation": "creation" in memberships,
        "published_at": row.published_at.isoformat() + "Z" if row.published_at else None,
        "views": views,
        "likes": likes,
        "favorites": favorites,
        "comments": comments,
        "engagement_rate": round(interactions / views, 4) if views else 0.0,
        "metrics_updated_at": row.metrics_updated_at.isoformat() + "Z" if row.metrics_updated_at else None,
    }


class ContentService:
    def __init__(self, tools: ToolService, data_dir: Path, skills: SkillService):
        self.tools = tools
        self.sessions = tools.session_factory
        self.skills = skills
        self.lock_path = data_dir / ".content-analysis.lock"
        self.enabled = os.getenv("TWIN_CONTENT_ANALYSIS", "1").lower() not in ("0", "false", "no")

    def sync(self) -> int:
        """把新完成的 MCP 文本任务收进内容表，返回新增条数。"""
        with self.sessions() as session:
            existing = set(session.scalars(select(ContentRecord.id)).all())
            tasks = session.scalars(
                select(Task).where(Task.type == MCP_TRANSCRIBE_TASK, Task.status == "succeeded")
                .order_by(Task.created_at.desc())
            ).all()
            if not tasks:
                return 0
            parents = self._parent_map(session)
            added = 0
            for task in tasks:
                if task.id in existing:
                    continue
                record = self._build_record(task, parents.get(task.id))
                if record is None:
                    continue
                session.add(record)
                added += 1
            if added:
                session.commit()
            return added

    def _parent_map(self, session) -> dict:
        rows = session.scalars(
            select(Task).where(Task.type.in_(FEISHU_TYPES)).order_by(Task.created_at.desc())
        ).all()
        parents: dict[str, Any] = {}
        for row in rows:
            child_id = _loads(row.output_json).get("tool_task_id")
            if isinstance(child_id, str) and child_id:
                parents.setdefault(child_id, row)
        return parents

    def _build_record(self, task: Task, parent: Optional[Task]) -> Optional[ContentRecord]:
        output = _loads(task.output_json)
        content = _object(output.get("content"))
        source_type = str(content.get("source_type") or "text")
        slot = "text" if source_type == "image" else "transcript"
        artifact_id = _object(output.get("artifacts")).get(slot)
        if not isinstance(artifact_id, str) or not artifact_id:
            return None
        try:
            path = self.tools.artifacts.path(artifact_id)
            text = path.read_text(encoding="utf-8", errors="replace")[:2_000_000]
        except (ToolError, OSError):
            return None
        source_time = parent.created_at if parent is not None else task.created_at
        title = str(content.get("title") or "").strip()
        if source_type == "image":
            snippet = first_sentence(text, 30)
            if snippet:
                title = f"图片文字 · {snippet}"
        if not title:
            title = first_sentence(text) or SOURCE_LABELS.get(source_type, "文字")
        detail = str(content.get("detail") or "").strip()
        if not detail:
            detail = SOURCE_LABELS.get(source_type, "文字")
        return ContentRecord(
            id=task.id,
            parent_task_id=parent.id if parent is not None else "",
            source_type=source_type,
            title=title[:500],
            detail=detail[:500],
            source_url=str(content.get("source_url") or "")[:1000],
            text_artifact_id=artifact_id,
            text_path=str(path),
            preview=preview_text(text),
            char_count=len(text.strip()),
            duration_seconds=_duration(content.get("duration_seconds")),
            source_time=source_time,
        )

    def add_text(self, text: str, *, title: str = "") -> dict:
        """手工投喂的一段文字：写成产物并直接建内容记录。

        和转写产物的唯一区别是没有 MCP 任务，所以不走 sync 发现，直接建行；
        建完的 analysis_status 仍是 pending，流量分析照常排队。
        """
        text = (text or "").strip()
        if not text:
            raise ContentError("内容不能为空")
        content_id = uuid4().hex
        artifact_id = self.tools.artifacts.write_text(content_id, 1, "text", text)
        path = self.tools.artifacts.path(artifact_id)
        heading = (title or "").strip() or first_sentence(text) or SOURCE_LABELS["text"]
        with self.sessions() as session:
            row = ContentRecord(
                id=content_id, parent_task_id="", source_type="text",
                title=heading[:500], detail="手工投喂 · 文字", source_url="",
                text_artifact_id=artifact_id, text_path=str(path),
                preview=preview_text(text), char_count=len(text), duration_seconds=0,
                analysis_status="pending",
            )
            session.add(row)
            session.commit()
            return self.serialize(row, None)

    def items(self, include_creation: bool = False, collection: str = "") -> list[dict]:
        if collection and collection not in COLLECTION_KEYS:
            raise ContentError("unknown content collection")
        with self.sessions() as session:
            rows = session.scalars(
                select(ContentRecord).order_by(ContentRecord.source_time.desc(), ContentRecord.id)
            ).all()
            profiles = {row.content_id: describe_profile(row)
                        for row in session.scalars(select(ContentCreation)).all()}
            if collection:
                rows = [row for row in rows
                        if collection in (profiles.get(row.id) or {}).get("collections", [])]
            elif not include_creation:
                # 内容管理的默认收件箱：已经归入某个集合的内容不再混在这里。
                rows = [row for row in rows
                        if not (profiles.get(row.id) or {}).get("collections")]
            return [self.serialize(row, profiles.get(row.id)) for row in rows]

    def serialize(self, row: ContentRecord, profile: Optional[dict] = None) -> dict:
        analysis = _loads(row.analysis_json)
        folder = str(Path(row.text_path).parent)
        try:
            folder = str(self.path_for(row).parent)
        except ContentNotFound:
            pass
        return {
            "id": row.id,
            "source_time": row.source_time.isoformat() + "Z",
            "source_type": row.source_type,
            "source_label": SOURCE_LABELS.get(row.source_type, row.source_type),
            "title": row.title,
            "detail": row.detail,
            "source_url": row.source_url,
            "preview": row.preview,
            "char_count": row.char_count,
            "duration_seconds": row.duration_seconds,
            "text_artifact_id": row.text_artifact_id,
            "folder": folder,
            "collections": (profile or {}).get("collections", []),
            "creation": profile,
            "analysis": {
                "status": row.analysis_status,
                "error": row.analysis_error,
                "attempts": row.analysis_attempts,
                "skill": row.analysis_skill,
                "skill_version": row.analysis_skill_version,
                "model": row.analysis_model,
                "result": analysis if row.analysis_status == "succeeded" else None,
            },
        }

    def get(self, session, content_id: str) -> ContentRecord:
        row = session.get(ContentRecord, content_id)
        if row is None:
            raise ContentNotFound("content not found")
        return row

    def get_item(self, content_id: str) -> dict:
        with self.sessions() as session:
            row = self.get(session, content_id)
            return self.serialize(row, describe_profile(session.get(ContentCreation, content_id)))

    def path_for(self, row: ContentRecord) -> Path:
        try:
            path = self.tools.artifacts.path(row.text_artifact_id)
        except ToolError as exc:
            raise ContentNotFound("content file is missing") from exc
        return path

    def read_text(self, content_id: str) -> str:
        with self.sessions() as session:
            row = self.get(session, content_id)
            path = self.path_for(row)
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ContentNotFound("content file is not readable") from exc

    def reveal(self, content_id: str, folder: bool = False) -> dict:
        if sys.platform != "darwin":
            raise ContentError("打开文件夹只支持在 macOS 本机使用")
        with self.sessions() as session:
            row = self.get(session, content_id)
            path = self.path_for(row)
        target = path.parent if folder else path
        arguments = ["open", str(target)] if folder else ["open", "-R", str(target)]
        try:
            subprocess.run(arguments, check=False, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ContentError("无法调用 Finder 打开文件夹") from exc
        return {"path": str(path), "folder": str(path.parent), "opened": "folder" if folder else "file"}

    def requeue(self, content_id: str) -> dict:
        with self.sessions() as session:
            row = self.get(session, content_id)
            if row.analysis_status == "running":
                raise ContentConflict("这条内容正在分析，请稍后再试")
            row.analysis_status = "pending"
            row.analysis_attempts += 1
            row.analysis_error = None
            row.analysis_task_id = ""
            row.analysis_skill = ""
            row.analysis_skill_version = ""
            session.commit()
            return self.serialize(row, describe_profile(session.get(ContentCreation, content_id)))

    def delete(self, content_id: str) -> dict:
        """删除内容、分析结果、原文件和相关任务记录。"""
        with self.sessions() as session:
            row = self.get(session, content_id)
            source_task = session.get(Task, row.id)
            parent = session.get(Task, row.parent_task_id) if row.parent_task_id else None
            active = {"queued", "running", "retrying"}
            if source_task is not None and source_task.status in active:
                raise ContentConflict("这条内容还在转写，请稍后再删除")
            if parent is not None and parent.status in active:
                raise ContentConflict("这条内容的飞书任务还没结束，请稍后再删除")

            analysis_tasks = []
            for task in session.scalars(select(Task).where(Task.type == SKILL_TASK_TYPE)).all():
                payload = _loads(task.input_json)
                if payload.get("content_id") == row.id:
                    analysis_tasks.append(task)
            analysis_tasks.extend(self._legacy_analysis_tasks(session, row))
            if row.analysis_task_id:
                current = session.get(Task, row.analysis_task_id)
                if current is not None and current not in analysis_tasks:
                    analysis_tasks.append(current)
            if row.analysis_status == "running" or any(
                    task.status in active for task in analysis_tasks):
                raise ContentConflict("这条内容正在分析，请稍后再删除")

            upload_ids = self._upload_ids(source_task, parent)
            files = []
            for task_id in sorted({row.id, *(task.id for task in analysis_tasks)}):
                if task_id and self.tools.artifacts.remove_task(task_id):
                    files.append(str(self.tools.artifacts.results / task_id))
            for upload_id in sorted(upload_ids):
                if self.tools.artifacts.remove_upload(upload_id):
                    files.append(str(self.tools.artifacts.uploads / upload_id))

            tasks = [task for task in (source_task, parent, *analysis_tasks) if task is not None]
            records = 0
            seen = set()
            for task in tasks:
                if task.id not in seen:
                    session.delete(task)
                    seen.add(task.id)
                    records += 1
            creation = session.get(ContentCreation, content_id)
            if creation is not None:
                session.delete(creation)
            draft = session.get(ContentDraft, content_id)
            if draft is not None:
                session.delete(draft)
            session.delete(row)
            session.commit()
            return {"deleted": True, "id": content_id, "files": files, "records": records + 1}

    @staticmethod
    def _legacy_analysis_tasks(session, row: ContentRecord) -> list[Task]:
        """历史 content.analyze 工具任务；内容删除时仍需一并清理。"""
        tasks = []
        for task in session.scalars(select(Task).where(Task.type == TOOL_TASK_TYPE)).all():
            payload = _loads(task.input_json)
            files = _object(payload.get("files"))
            if (payload.get("tool_id") == LEGACY_ANALYSIS_TOOL
                    and files.get("text") == row.text_artifact_id):
                tasks.append(task)
        return tasks

    def _upload_ids(self, source_task: Optional[Task], parent: Optional[Task]) -> set:
        upload_ids = set()
        if source_task is not None:
            payload = _loads(source_task.input_json)
            for value in _object(payload.get("files")).values():
                if isinstance(value, str) and UPLOAD_ID.fullmatch(value):
                    upload_ids.add(value)
            source = payload.get("source")
            if source_task.type == MCP_TRANSCRIBE_TASK and isinstance(source, str) and UPLOAD_ID.fullmatch(source):
                upload_ids.add(source)
        if parent is not None:
            value = _loads(parent.output_json).get("source_artifact_id")
            if isinstance(value, str) and UPLOAD_ID.fullmatch(value):
                upload_ids.add(value)
        return upload_ids

    @asynccontextmanager
    async def worker(self):
        if not self.enabled:
            yield
            return
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield
                return
            try:
                self.sync()
            except Exception:
                logger.exception("could not discover local MCP content")
            loop = asyncio.create_task(self._serve(), name="twin-content-analysis")
            try:
                yield
            finally:
                loop.cancel()
                with suppress(asyncio.CancelledError):
                    await loop

    async def _serve(self) -> None:
        while True:
            try:
                self.sync()
                await self._advance()
            except Exception:
                logger.exception("content analysis worker could not complete its current step")
            await asyncio.sleep(2)

    async def _advance(self) -> None:
        with self.sessions() as session:
            running = session.scalars(
                select(ContentRecord).where(ContentRecord.analysis_status == "running")
            ).all()
            still_running = False
            for row in running:
                task = session.get(Task, row.analysis_task_id) if row.analysis_task_id else None
                if task is None or task.type != SKILL_TASK_TYPE:
                    row.analysis_status = "pending"
                    row.analysis_task_id = ""
                    row.analysis_error = "分析任务丢失，已重新排队"
                    continue
                if task.status == "succeeded":
                    envelope = _loads(task.output_json)
                    output = _object(envelope.get("output"))
                    meta = _object(envelope.get("skill"))
                    row.analysis_skill = str(meta.get("id") or ANALYSIS_SKILL)
                    row.analysis_skill_version = str(meta.get("version") or "")
                    row.analysis_json = json.dumps(output, ensure_ascii=False)
                    row.analysis_model = str(output.get("model") or "")
                    row.analysis_status = "succeeded"
                    row.analysis_error = None
                elif task.status in {"failed", "cancelled"}:
                    row.analysis_status = "failed"
                    row.analysis_error = (task.error or "分析 Skill 执行失败")[:500]
                else:
                    still_running = True
            session.commit()
            if still_running:
                return

            row = session.scalars(
                select(ContentRecord).where(ContentRecord.analysis_status == "pending")
                .order_by(ContentRecord.source_time.desc(), ContentRecord.id).limit(1)
            ).first()
            if row is None:
                return
            try:
                skill = self.skills.registry.require(ANALYSIS_SKILL, "workflow")
            except SkillError as exc:
                row.analysis_error = f"分析 Skill {ANALYSIS_SKILL} 未就绪：{exc}"[:500]
                session.commit()
                return
            child_id = uuid5(
                NAMESPACE_URL,
                f"twin:content-analysis:{row.id}:{skill.manifest.version}:{row.analysis_attempts}",
            ).hex
            child = session.get(Task, child_id)
            if child is None:
                try:
                    child = self.skills.submit(
                        session, ANALYSIS_SKILL,
                        {"max_chars": skill.manifest.max_chars, "title": row.title or "",
                         "source_url": row.source_url or ""},
                        caller="workflow", artifact_id=row.text_artifact_id,
                        content_id=row.id, task_id=child_id,
                    )
                except SkillError as exc:
                    row.analysis_status = "failed"
                    row.analysis_error = f"无法提交分析：{exc}"[:500]
                    session.commit()
                    return
            row.analysis_status = "running"
            row.analysis_task_id = child.id
            row.analysis_skill = skill.manifest.id
            row.analysis_skill_version = skill.manifest.version
            row.analysis_error = None
            session.commit()

