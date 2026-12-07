"""Skill 任务队列与执行入口。

所有 Skill 运行都是 task（type=skill.run），和工具任务一样可查询、可重试；
但执行的是通用 SkillRunner，具体判断标准来自磁盘上的 Skill 包。
"""

import asyncio
import fcntl
import json
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from twin.models import Task
from twin.skills.registry import (
    SkillError,
    SkillNotFound,
    SkillRegistry,
    validate_input,
)
from twin.skills.runner import SkillExecutionError, SkillRunner
from twin.tasks import TaskService
from twin.tools.artifacts import ArtifactStore
from twin.tools.registry import ToolError

SKILL_TASK_TYPE = "skill.run"
MAX_INLINE_TEXT = 2_000_000
logger = logging.getLogger(__name__)


class SkillService:
    def __init__(self, root: Path, session_factory, tasks: TaskService,
                 runner: SkillRunner, artifacts: ArtifactStore, data_dir: Path):
        self.registry = SkillRegistry(root)
        self.sessions = session_factory
        self.tasks = tasks
        self.runner = runner
        self.artifacts = artifacts
        self.lock_path = data_dir / ".skill-worker.lock"

    def submit(self, session: Session, skill_id: str, inputs: Optional[Dict[str, Any]],
               *, caller: str, text: str = "", artifact_id: str = "",
               content_id: str = "", task_id: Optional[str] = None) -> Task:
        skill = self.registry.require(skill_id, caller)
        values = inputs or {}
        validate_input(skill.manifest.input_schema, values)
        if text and len(text) > MAX_INLINE_TEXT:
            raise SkillError("skill input text is too large; use an artifact instead")
        if artifact_id:
            try:
                self.artifacts.path(artifact_id)
            except ToolError as exc:
                raise SkillError("skill input artifact is missing") from exc
        payload = {
            "skill_id": skill_id,
            "version": skill.manifest.version,
            "caller": caller,
            "input": values,
            "text": text if not artifact_id else "",
            "artifact_id": artifact_id,
            "content_id": content_id,
        }
        return self.tasks.create(
            session, SKILL_TASK_TYPE, title=skill.manifest.name,
            payload=payload, stage="queued", task_id=task_id,
        )

    def get_task(self, session: Session, task_id: str) -> Task:
        task = session.get(Task, task_id)
        if task is None or task.type != SKILL_TASK_TYPE:
            raise SkillNotFound("skill task not found")
        return task

    async def retry(self, session: Session, task: Task) -> Task:
        payload = json.loads(task.input_json)
        self.registry.require(payload["skill_id"], payload["caller"], payload["version"])
        task.error = None
        return await self.tasks.transition(session, task, "retrying", stage="queued")

    @staticmethod
    def serialize_task(task: Task) -> Dict[str, Any]:
        try:
            payload = json.loads(task.input_json)
        except (TypeError, ValueError):
            payload = {}
        try:
            result = json.loads(task.output_json) if task.status == "succeeded" else {}
        except (TypeError, ValueError):
            result = {}
        return {
            "id": task.id,
            "type": task.type,
            "status": task.status,
            "stage": task.stage,
            "title": task.title,
            "attempts": task.attempts,
            "error": task.error,
            "skill_id": payload.get("skill_id", ""),
            "skill_version": payload.get("version", ""),
            "content_id": payload.get("content_id", ""),
            "created_at": task.created_at.isoformat(),
            "updated_at": task.updated_at.isoformat(),
            **result,
        }

    @asynccontextmanager
    async def worker(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logger.info("Twin skill worker is already running for this data directory")
                yield
                return
            with self.sessions() as session:
                active = session.scalars(
                    select(Task).where(Task.type == SKILL_TASK_TYPE, Task.status == "running")
                )
                for task in active:
                    task.status = "retrying"
                    task.stage = "queued"
                session.commit()

            loop = asyncio.create_task(self._serve(), name="twin-skill-worker")
            try:
                yield
            finally:
                loop.cancel()
                with suppress(asyncio.CancelledError):
                    await loop

    async def _serve(self) -> None:
        while True:
            try:
                task = await self._claim()
                if task is not None:
                    await self._execute(task)
                    continue
            except Exception:
                logger.exception("skill worker could not complete its current step")
            await asyncio.sleep(0.15)

    async def _claim(self):
        with self.sessions() as session:
            task = session.scalars(
                select(Task).where(Task.type == SKILL_TASK_TYPE,
                                   Task.status.in_(("queued", "retrying")))
                .order_by(Task.created_at, Task.id).limit(1)
            ).first()
            if task is not None:
                await self.tasks.transition(session, task, "running", stage="skill")
            return task

    async def _execute(self, task: Task) -> None:
        status: str
        stage: str
        output: Optional[dict]
        error: Optional[str]
        try:
            payload = json.loads(task.input_json)
            skill = self.registry.require(
                payload["skill_id"], payload["caller"], payload.get("version", "")
            )
            text = payload.get("text") or ""
            artifact_id = payload.get("artifact_id") or ""
            if artifact_id:
                path = self.artifacts.path(artifact_id)
                text = path.read_text(encoding="utf-8", errors="replace")[:MAX_INLINE_TEXT]
            result = await self.runner.run(skill, text, payload.get("input") or {})
        except (SkillError, SkillExecutionError, OSError, ValueError, KeyError) as exc:
            status, stage, output, error = "failed", "skill", None, str(exc)[:500]
        except Exception:
            logger.exception("skill execution failed for task %s", task.id)
            status, stage, output, error = "failed", "skill", None, "skill execution failed"
        else:
            status, stage, error = "succeeded", "done", None
            artifacts = {}
            try:
                artifacts["result"] = self.artifacts.write_text(
                    task.id, task.attempts, "result",
                    json.dumps(result, ensure_ascii=False, indent=2),
                    filename="analysis.json",
                )
            except (ToolError, OSError):
                logger.warning("could not write skill result artifact for %s", task.id, exc_info=True)
            output = {
                "output": result,
                "artifacts": artifacts,
                "skill": {
                    "id": skill.manifest.id,
                    "version": skill.manifest.version,
                    "prompt_sha256": skill.prompt_sha256,
                },
            }
        with self.sessions() as session:
            current = self.get_task(session, task.id)
            await self.tasks.transition(session, current, status, stage=stage,
                                        output=output, error=error)
