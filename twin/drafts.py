"""草稿灵感拆解：被标成草稿的内容，自动做一次「闪光点 + 初稿」分析。

触发点只有一个：内容标签变化后由 CollectionService 回调，标签里含「草稿灵感」才入队。
执行仍然复用 Skills 执行器（`twin/skills/`），这里只负责状态机与产物存放。
"""

import asyncio
import fcntl
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from twin.collections import BY_KEY, read_tags
from twin.models import ContentCreation, ContentDraft, ContentRecord, Task
from twin.skills.registry import SkillError
from twin.skills.service import SkillService
from twin.task_types import SKILL_TASK_TYPE

logger = logging.getLogger("twin.drafts")

DRAFT_SKILL = "draft.spark"
DRAFT_COLLECTION = "draft"


class DraftError(Exception):
    """草稿拆解的错误基类。"""


class DraftNotFound(DraftError):
    """这条内容还没有草稿拆解结果。"""


class DraftConflict(DraftError):
    """当前状态不允许这个操作。"""


def _loads(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _draft_tag() -> str:
    collection = BY_KEY[DRAFT_COLLECTION]
    return collection.tag


class DraftService:
    def __init__(self, sessions, skills: SkillService, data_dir: Path):
        self.sessions = sessions
        self.skills = skills
        self.lock_path = data_dir / ".draft-analysis.lock"
        self.enabled = os.getenv("TWIN_DRAFT_ANALYSIS", "1").lower() not in ("0", "false", "no")
        # 拆解成功的唯一扩展点：发布、通知等外部动作挂在这里，不写进状态机。
        self.on_ready: Optional[Callable[[str], Awaitable[None]]] = None


    def for_contents(self) -> dict:
        with self.sessions() as session:
            rows = session.scalars(select(ContentDraft)).all()
            return {row.content_id: self.serialize(row) for row in rows}

    def mark_published(self, content_id: str, url: str, provider: str) -> None:
        with self.sessions() as session:
            row = session.get(ContentDraft, content_id)
            if row is None:
                return
            row.published_url = url[:1000]
            row.published_provider = provider[:40]
            row.published_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.commit()

    def latest_result(self) -> Optional[dict]:
        with self.sessions() as session:
            row = session.scalars(
                select(ContentDraft).where(ContentDraft.status == "succeeded")
                .order_by(ContentDraft.updated_at.desc()).limit(1)
            ).first()
            if row is None:
                return None
            return {"content_id": row.content_id, "draft": self.serialize(row)}

    def get(self, content_id: str) -> dict:
        with self.sessions() as session:
            row = session.get(ContentDraft, content_id)
            if row is None:
                raise DraftNotFound("这条内容还没有草稿拆解")
            return self.serialize(row)

    @staticmethod
    def serialize(row: ContentDraft) -> dict:
        output = _loads(row.output_json)
        return {
            "status": row.status,
            "error": row.error,
            "attempts": row.attempts,
            "skill": row.skill_id,
            "skill_version": row.skill_version,
            "updated_at": row.updated_at.isoformat() + "Z",
            "published_url": row.published_url or "",
            "published_provider": row.published_provider or "",
            "result": output if row.status == "succeeded" else None,
        }


    def on_tags_changed(self, content_id: str) -> None:
        """标签变化后的回调：只有草稿标签才启动，其余标签什么都不做。"""
        if not self.enabled:
            return
        with self.sessions() as session:
            creation = session.get(ContentCreation, content_id)
            tags = read_tags(creation.tags_json) if creation is not None else []
            if _draft_tag() not in tags:
                return
            self._enqueue(session, content_id)
            session.commit()

    def requeue(self, content_id: str) -> dict:
        """手动重跑：不要求标签仍是草稿，但正在跑的时候拒绝。"""
        if not self.enabled:
            raise DraftConflict("草稿拆解已关闭")
        with self.sessions() as session:
            row = session.get(ContentDraft, content_id)
            if row is not None and row.status == "running":
                raise DraftConflict("这条草稿正在拆解，请稍后再试")
            if session.get(ContentRecord, content_id) is None:
                raise DraftNotFound("内容不存在")
            self._enqueue(session, content_id, force=True)
            session.commit()
            current = session.get(ContentDraft, content_id)
            assert current is not None
            return self.serialize(current)

    def _enqueue(self, session: Session, content_id: str, force: bool = False) -> Optional[ContentDraft]:
        try:
            skill = self.skills.registry.require(DRAFT_SKILL, "workflow")
        except SkillError as exc:
            row = session.get(ContentDraft, content_id)
            if row is None:
                row = ContentDraft(content_id=content_id, attempts=0)
                session.add(row)
            row.status = "failed"
            row.error = f"草稿 Skill {DRAFT_SKILL} 未就绪：{exc}"[:500]
            return row

        version = skill.manifest.version
        row = session.get(ContentDraft, content_id)
        if row is None:
            row = ContentDraft(content_id=content_id, attempts=0,
                               skill_id=skill.manifest.id, skill_version=version)
            session.add(row)
        elif not force:
            if row.status in {"pending", "running"}:
                return row
            if row.status == "succeeded" and row.skill_version == version:
                return row
        row.status = "pending"
        row.published_url = ""
        row.published_provider = ""
        row.published_at = None
        row.attempts = (row.attempts or 0) + 1
        row.error = None
        row.task_id = ""
        row.skill_id = skill.manifest.id
        row.skill_version = version
        return row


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
            loop = asyncio.create_task(self._serve(), name="twin-draft-analysis")
            try:
                yield
            finally:
                loop.cancel()
                with suppress(asyncio.CancelledError):
                    await loop

    async def _notify_ready(self, content_id: str) -> None:
        if self.on_ready is None:
            return
        try:
            await self.on_ready(content_id)
        except Exception:  # 发布/通知失败不能把已经成功的拆解拖回失败
            logger.exception("draft ready hook failed for %s", content_id)

    async def _serve(self) -> None:
        while True:
            try:
                await self._advance()
            except Exception:
                logger.exception("draft analysis worker could not complete its current step")
            await asyncio.sleep(2)

    async def _advance(self) -> None:
        with self.sessions() as session:
            running = session.scalars(
                select(ContentDraft).where(ContentDraft.status == "running")
            ).all()
            still_running = False
            ready = []
            for row in running:
                task = session.get(Task, row.task_id) if row.task_id else None
                if task is None or task.type != SKILL_TASK_TYPE:
                    row.status = "pending"
                    row.task_id = ""
                    row.error = "拆解任务丢失，已重新排队"
                    continue
                if task.status == "succeeded":
                    envelope = _loads(task.output_json)
                    output = envelope.get("output")
                    meta = envelope.get("skill")
                    row.output_json = json.dumps(output if isinstance(output, dict) else {},
                                                 ensure_ascii=False)
                    if isinstance(meta, dict):
                        row.skill_id = str(meta.get("id") or DRAFT_SKILL)
                        row.skill_version = str(meta.get("version") or row.skill_version)
                    row.status = "succeeded"
                    row.error = None
                    ready.append(row.content_id)
                elif task.status in {"failed", "cancelled"}:
                    row.status = "failed"
                    row.error = (task.error or "草稿拆解失败")[:500]
                else:
                    still_running = True
            session.commit()
            for content_id in ready:
                await self._notify_ready(content_id)
            if still_running:
                return

            row = session.scalars(
                select(ContentDraft).where(ContentDraft.status == "pending")
                .order_by(ContentDraft.updated_at, ContentDraft.content_id).limit(1)
            ).first()
            if row is None:
                return
            record = session.get(ContentRecord, row.content_id)
            if record is None:
                session.delete(row)
                session.commit()
                return
            try:
                skill = self.skills.registry.require(DRAFT_SKILL, "workflow")
            except SkillError as exc:
                row.status = "failed"
                row.error = f"草稿 Skill {DRAFT_SKILL} 未就绪：{exc}"[:500]
                session.commit()
                return
            child_id = uuid5(
                NAMESPACE_URL,
                f"twin:draft-analysis:{row.content_id}:{skill.manifest.version}:{row.attempts}",
            ).hex
            child = session.get(Task, child_id)
            if child is None:
                try:
                    child = self.skills.submit(
                        session, DRAFT_SKILL,
                        {"max_chars": skill.manifest.max_chars, "title": record.title or "",
                         "source_url": record.source_url or ""},
                        caller="workflow", artifact_id=record.text_artifact_id,
                        content_id=record.id, task_id=child_id,
                    )
                except SkillError as exc:
                    row.status = "failed"
                    row.error = f"无法提交草稿拆解：{exc}"[:500]
                    session.commit()
                    return
            row.status = "running"
            row.task_id = child.id
            row.skill_id = skill.manifest.id
            row.skill_version = skill.manifest.version
            row.error = None
            session.commit()
