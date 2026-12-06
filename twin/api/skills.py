from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from twin.api.tools import require_owner
from twin.skills.registry import (
    SkillError,
    SkillForbidden,
    SkillNotFound,
    SkillUnavailable,
)
from twin.tasks import InvalidTransition

router = APIRouter(tags=["skills"], dependencies=[Depends(require_owner)])
OWNER_CALLER = "owner_api"


class SkillRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Dict[str, Any] = Field(default_factory=dict)
    text: str = ""
    artifact_id: str = ""


def http_skill_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SkillNotFound):
        status = 404
    elif isinstance(exc, SkillForbidden):
        status = 403
    elif isinstance(exc, (SkillUnavailable, InvalidTransition)):
        status = 409
    else:
        status = 422
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/skills", include_in_schema=False)
def skills_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "skills.html",
                        media_type="text/html")


@router.get("/api/skills")
def list_skills(request: Request):
    return request.app.state.skills.registry.list()


@router.get("/api/skills/{skill_id}")
def get_skill(skill_id: str, request: Request):
    try:
        return request.app.state.skills.registry.get(skill_id).public(include_prompts=True)
    except SkillError as exc:
        raise http_skill_error(exc) from exc


@router.post("/api/skills/{skill_id}/run", status_code=202)
def run_skill(skill_id: str, body: SkillRun, request: Request):
    service = request.app.state.skills
    try:
        with service.sessions() as session:
            task = service.submit(
                session, skill_id, body.input,
                caller=OWNER_CALLER, text=body.text, artifact_id=body.artifact_id,
            )
            return service.serialize_task(task)
    except (SkillError, InvalidTransition) as exc:
        raise http_skill_error(exc) from exc


@router.get("/api/skills/tasks/{task_id}")
def get_skill_run(task_id: str, request: Request):
    service = request.app.state.skills
    try:
        with service.sessions() as session:
            return service.serialize_task(service.get_task(session, task_id))
    except SkillError as exc:
        raise http_skill_error(exc) from exc


@router.post("/api/skills/tasks/{task_id}/retry", status_code=202)
async def retry_skill_run(task_id: str, request: Request):
    service = request.app.state.skills
    try:
        with service.sessions() as session:
            task = await service.retry(session, service.get_task(session, task_id))
            return service.serialize_task(task)
    except (SkillError, InvalidTransition) as exc:
        raise http_skill_error(exc) from exc
