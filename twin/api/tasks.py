from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from twin.db import get_session
from twin.feishu.inbox import RECORDING_TASK
from twin.models import Task
from twin.skills.service import SKILL_TASK_TYPE
from twin.tasks import InvalidTransition
from twin.tools.service import TOOL_TASK_TYPE

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskCreate(BaseModel):
    type: str
    title: str = ""
    payload: Dict[str, Any] = Field(default_factory=dict)
    stage: str = "queued"


class TransitionRequest(BaseModel):
    status: str
    stage: Optional[str] = None
    output: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


def serialize(task: Task) -> Dict[str, Any]:
    return {
        "id": task.id,
        "type": task.type,
        "status": task.status,
        "stage": task.stage,
        "title": task.title,
        "attempts": task.attempts,
        "error": task.error,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


@router.post("", status_code=201)
def create_task(
    body: TaskCreate, request: Request, session: Session = Depends(get_session)
):
    if body.type in {TOOL_TASK_TYPE, RECORDING_TASK, SKILL_TASK_TYPE}:
        raise HTTPException(status_code=422, detail="use the corresponding integration to create this task")
    service = request.app.state.task_service
    task = service.create(
        session, body.type, title=body.title, payload=body.payload, stage=body.stage
    )
    return serialize(task)


@router.get("")
def list_tasks(
    request: Request,
    status: Optional[str] = None,
    limit: int = 50,
    session: Session = Depends(get_session),
):
    statement = select(Task).order_by(Task.created_at.desc()).limit(min(limit, 200))
    if status:
        statement = statement.where(Task.status == status)
    tasks = session.execute(statement).scalars().all()
    return [serialize(task) for task in tasks]


@router.get("/{task_id}")
def get_task(task_id: str, session: Session = Depends(get_session)):
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return serialize(task)


@router.post("/{task_id}/transition")
async def transition(
    task_id: str,
    body: TransitionRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if task.type in {TOOL_TASK_TYPE, RECORDING_TASK, SKILL_TASK_TYPE}:
        raise HTTPException(status_code=409, detail="this task is managed by a background worker")
    service = request.app.state.task_service
    try:
        task = await service.transition(
            session,
            task,
            body.status,
            stage=body.stage,
            output=body.output,
            error=body.error,
        )
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return serialize(task)
