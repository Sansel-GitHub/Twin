import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select

from twin.api.auth import require_owner
from twin.api.tasks import serialize
from twin.models import Task
from twin.task_types import RECORDING_TASK

router = APIRouter(prefix="/feishu", tags=["feishu"])


@router.get("/recordings/{task_id}", dependencies=[Depends(require_owner)])
def recording_status(task_id: str, request: Request):
    with request.app.state.sessions() as session:
        return serialize_recording(get_recording(session, task_id))


@router.get("/recordings", dependencies=[Depends(require_owner)])
def list_recordings(request: Request):
    with request.app.state.sessions() as session:
        rows = session.scalars(select(Task).where(Task.type == RECORDING_TASK).order_by(Task.created_at.desc()).limit(50))
        return [serialize_recording(task) for task in rows]


@router.get("/inbox", include_in_schema=False, dependencies=[Depends(require_owner)])
def recordings_page():
    """旧书签统一指向内容管理。"""
    return RedirectResponse(url="/content", status_code=307)


@router.get("/tasks", include_in_schema=False, dependencies=[Depends(require_owner)])
def recording_tasks_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "recordings.html", media_type="text/html")


@router.post("/recordings/{task_id}/retry", status_code=202, dependencies=[Depends(require_owner)])
async def retry_recording(task_id: str, request: Request):
    workflow = request.app.state.recordings
    if not workflow.client.configured:
        raise HTTPException(status_code=409, detail="Feishu credentials are not configured")
    with workflow.sessions() as session:
        task = get_recording(session, task_id)
        if task.status != "failed":
            raise HTTPException(status_code=409, detail="only failed recordings can be retried")
        task.error = None
        return serialize(await workflow.tasks.transition(session, task, "retrying"))


def get_recording(session, task_id):
    task = session.get(Task, task_id)
    if task is None or task.type != RECORDING_TASK:
        raise HTTPException(status_code=404, detail="recording task not found")
    return task


def serialize_recording(task: Task) -> dict:
    data = json.loads(task.output_json)
    display_name = json.loads(task.input_json).get("display_name", task.title)
    return {**serialize(task), "display_name": display_name, "source_artifact_id": data.get("source_artifact_id"),
            "tool_task_id": data.get("tool_task_id"), "artifacts": data.get("transcript_artifacts", {})}
