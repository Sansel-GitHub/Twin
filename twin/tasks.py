import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from twin.events import EventBus
from twin.models import Task

TRANSITIONS: Dict[str, set] = {
    "queued": {"running", "cancelled"},
    "running": {"succeeded", "failed", "cancelled"},
    "failed": {"retrying", "cancelled"},
    "retrying": {"running", "cancelled"},
    "succeeded": set(),
    "cancelled": set(),
}


class InvalidTransition(ValueError):
    pass


class TaskService:
    """任务创建与状态流转。所有运行皆任务（PRD 第三节）。"""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus

    def create(
        self,
        session: Session,
        task_type: str,
        title: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        stage: str = "queued",
        *,
        task_id: Optional[str] = None,
    ) -> Task:
        task = Task(
            id=task_id,
            type=task_type,
            title=title or "",
            stage=stage,
            input_json=json.dumps(payload or {}, ensure_ascii=False),
        )
        session.add(task)
        session.commit()
        session.refresh(task)
        return task

    async def transition(
        self,
        session: Session,
        task: Task,
        status: str,
        stage: Optional[str] = None,
        output: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> Task:
        if status not in TRANSITIONS.get(task.status, set()):
            raise InvalidTransition(
                "task %s cannot move %s → %s" % (task.id, task.status, status)
            )

        task.status = status
        if stage is not None:
            task.stage = stage
        if output is not None:
            task.output_json = json.dumps(output, ensure_ascii=False)
        if error is not None:
            task.error = error
        if status == "running":
            task.attempts += 1
        task.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        session.commit()
        session.refresh(task)

        event = {
            "type": "task.transitioned",
            "task_id": task.id,
            "task_type": task.type,
            "status": task.status,
            "stage": task.stage,
        }
        await self.bus.publish("task.%s" % task.type, event)
        await self.bus.publish("task", event)
        return task
