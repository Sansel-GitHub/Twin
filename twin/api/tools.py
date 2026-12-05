import json
import secrets
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from twin.api.tasks import serialize
from twin.tasks import InvalidTransition
from twin.tools.registry import ToolError, ToolForbidden, ToolNotFound, ToolUnavailable

OWNER_CALLER = "owner_api"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def require_owner(request: Request) -> None:
    token = request.app.state.settings.tools_token
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if token and scheme.lower() == "bearer" and secrets.compare_digest(value.encode(), token.encode()):
        return
    origin = request.headers.get("origin")
    if (request.client and request.client.host in LOCAL_HOSTS and request.url.hostname in LOCAL_HOSTS
            and (origin is None or origin == f"{request.url.scheme}://{request.url.netloc}")):
        return
    raise HTTPException(status_code=403, detail="tools require a local owner request or a configured bearer token")


router = APIRouter(tags=["tools"], dependencies=[Depends(require_owner)])


class ToolRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Dict[str, Any] = Field(default_factory=dict)
    files: Dict[str, str] = Field(default_factory=dict)


def http_tool_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ToolNotFound):
        status = 404
    elif isinstance(exc, ToolForbidden):
        status = 403
    elif isinstance(exc, (ToolUnavailable, InvalidTransition)):
        status = 409
    else:
        status = 422
    return HTTPException(status_code=status, detail=str(exc))


def serialize_run(task) -> Dict[str, Any]:
    request = json.loads(task.input_json)
    result = json.loads(task.output_json) if task.status == "succeeded" else {}
    return {**serialize(task), "tool_id": request["tool_id"], "tool_version": request["version"], **result}


@router.get("/tools", include_in_schema=False)
def tools_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "tools.html", media_type="text/html")


@router.get("/api/tools")
def list_tools(request: Request):
    return request.app.state.tools.registry.list()


@router.get("/api/tools/catalog/{tool_id}")
def get_tool(tool_id: str, request: Request):
    try:
        return request.app.state.tools.registry.get(tool_id).public()
    except ToolError as exc:
        raise http_tool_error(exc) from exc


@router.post("/api/tools/run/{tool_id}", status_code=202)
def run_tool(tool_id: str, body: ToolRun, request: Request):
    service = request.app.state.tools
    try:
        with service.session_factory() as session:
            return serialize_run(service.submit(session, tool_id, body.input, body.files, caller=OWNER_CALLER))
    except ToolError as exc:
        raise http_tool_error(exc) from exc


@router.get("/api/tools/tasks/{task_id}")
def get_run(task_id: str, request: Request):
    service = request.app.state.tools
    try:
        with service.session_factory() as session:
            return serialize_run(service.get_task(session, task_id))
    except ToolError as exc:
        raise http_tool_error(exc) from exc


@router.post("/api/tools/tasks/{task_id}/retry", status_code=202)
async def retry_run(task_id: str, request: Request):
    service = request.app.state.tools
    try:
        with service.session_factory() as session:
            task = await service.retry(session, service.get_task(session, task_id))
            return serialize_run(task)
    except (ToolError, InvalidTransition) as exc:
        raise http_tool_error(exc) from exc


@router.post("/api/tools/artifacts", status_code=201)
async def upload_artifact(filename: str, request: Request):
    try:
        artifact_id = await request.app.state.tools.artifacts.upload(filename, request.stream())
    except ToolError as exc:
        raise http_tool_error(exc) from exc
    return {"artifact_id": artifact_id}


@router.get("/api/tools/artifacts/{artifact_id}")
def download_artifact(artifact_id: str, request: Request):
    try:
        path = request.app.state.tools.artifacts.path(artifact_id)
    except ToolError as exc:
        raise http_tool_error(exc) from exc
    return FileResponse(path, media_type="application/octet-stream", filename=path.name,
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
