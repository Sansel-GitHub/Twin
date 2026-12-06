from typing import Dict, List, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from twin.api.tools import require_owner
from twin.mcp_client import McpClientError

router = APIRouter(prefix="/api/mcp", tags=["mcp"], dependencies=[Depends(require_owner)])


class ServerInput(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    label: str = Field(default="", max_length=160)
    transport: Literal["stdio", "http"] = "stdio"
    command: str = Field(default="", max_length=500)
    args: List[str] = Field(default_factory=list)
    cwd: str = Field(default="", max_length=500)
    env: Dict[str, str] = Field(default_factory=dict)
    url: str = Field(default="", max_length=1000)
    enabled: bool = True


class CallInput(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    arguments: Dict = Field(default_factory=dict)


def service(request: Request):
    return request.app.state.mcp_servers


def http_error(exc: Exception, status: int = 422) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="mcp server not found")
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/servers")
def list_servers(request: Request):
    return service(request).list()


@router.post("/servers", status_code=201)
def create_server(request: Request, body: ServerInput):
    try:
        return service(request).create(body.model_dump())
    except McpClientError as exc:
        raise http_error(exc) from exc


@router.put("/servers/{server_id}")
def update_server(server_id: str, request: Request, body: ServerInput):
    try:
        return service(request).update(server_id, body.model_dump())
    except McpClientError as exc:
        raise http_error(exc) from exc


@router.delete("/servers/{server_id}")
def delete_server(server_id: str, request: Request):
    try:
        return service(request).delete(server_id)
    except (McpClientError, KeyError) as exc:
        raise http_error(exc) from exc


@router.post("/servers/{server_id}/test")
async def test_server(server_id: str, request: Request):
    try:
        return await service(request).test(server_id)
    except McpClientError as exc:
        raise http_error(exc, 502) from exc
    except KeyError as exc:
        raise http_error(exc) from exc


@router.get("/servers/{server_id}/tools")
def server_tools(server_id: str, request: Request):
    try:
        return service(request).get(server_id)["tools"]
    except KeyError as exc:
        raise http_error(exc) from exc


@router.post("/servers/{server_id}/call")
async def call_tool(server_id: str, request: Request, body: CallInput):
    try:
        return await service(request).call(server_id, body.tool, body.arguments)
    except McpClientError as exc:
        raise http_error(exc, 502) from exc
    except KeyError as exc:
        raise http_error(exc) from exc
