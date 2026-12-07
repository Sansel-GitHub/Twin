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
from twin.tasks import TaskService
from twin.tools.artifacts import ArtifactStore
from twin.tools.registry import ToolError, ToolNotFound, ToolRegistry, validate_value
from twin.tools.runner import ToolRunner, json_bytes

TOOL_TASK_TYPE = "tool.run"
logger = logging.getLogger(__name__)


class ToolService:
    def __init__(self, root: Path, session_factory, tasks: TaskService):
        self.registry = ToolRegistry(root)
        self.artifacts = ArtifactStore(root / "artifacts")
        self.runner = ToolRunner(root, self.artifacts)
        self.session_factory = session_factory
        self.tasks = tasks
        self.lock_path = root / ".worker.lock"

    def submit(self, session: Session, tool_id: str, inputs: Dict[str, Any],
               files: Dict[str, str], *, caller: str, task_id: Optional[str] = None) -> Task:
        tool = self.registry.require(tool_id, caller)
        if set(files) != set(tool.manifest.file_inputs):
            raise ToolError("file slots must match the registered file_inputs")
        for artifact_id in files.values():
            self.artifacts.path(artifact_id)
        validate_value(tool.manifest.input_schema, inputs, "tool input")
        payload = {
            "tool_id": tool_id, "version": tool.manifest.version, "caller": caller,
            "input": inputs, "files": files,
        }
        json_bytes(payload)
        return self.tasks.create(session, TOOL_TASK_TYPE, title=tool.manifest.name, payload=payload, task_id=task_id)

    def get_task(self, session: Session, task_id: str) -> Task:
        task = session.get(Task, task_id)
        if task is None or task.type != TOOL_TASK_TYPE:
            raise ToolNotFound("tool task not found")
        return task

    async def retry(self, session: Session, task: Task) -> Task:
        payload = json.loads(task.input_json)
        self.registry.require(payload["tool_id"], payload["caller"], payload["version"])
        task.error = None
        return await self.tasks.transition(session, task, "retrying", stage="queued")

    @asynccontextmanager
    async def worker(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logger.info("Twin tool worker is already running for this data directory")
                yield
                return
            with self.session_factory() as session:
                active = session.scalars(select(Task).where(Task.type == TOOL_TASK_TYPE, Task.status == "running"))
                for task in active:
                    self.artifacts.discard_attempt(task.id, task.attempts)
                    task.status = "retrying"
                    task.stage = "queued"
                session.commit()

            loop = asyncio.create_task(self._serve(), name="twin-tool-worker")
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
                logger.exception("tool worker could not complete its current step")
            await asyncio.sleep(0.15)

    async def _claim(self):
        with self.session_factory() as session:
            task = session.scalars(
                select(Task).where(Task.type == TOOL_TASK_TYPE, Task.status.in_(("queued", "retrying")))
                .order_by(Task.created_at, Task.id).limit(1)
            ).first()
            if task is not None:
                await self.tasks.transition(session, task, "running", stage="tool")
            return task

    async def _execute(self, task: Task) -> None:
        status: str
        stage: str
        output: Optional[dict]
        error: Optional[str]
        try:
            payload = json.loads(task.input_json)
            tool = self.registry.require(payload["tool_id"], payload["caller"], payload["version"])
            output = await self.runner.execute(tool, task.id, task.attempts, payload["input"], payload["files"])
        except ToolError as exc:
            status, stage, output, error = "failed", "tool", None, str(exc)
        except Exception:
            logger.exception("tool execution failed for task %s", task.id)
            status, stage, output, error = "failed", "tool", None, "local tool execution failed"
        else:
            status, stage, error = "succeeded", "done", None
        with self.session_factory() as session:
            current = self.get_task(session, task.id)
            await self.tasks.transition(session, current, status, stage=stage, output=output, error=error)
