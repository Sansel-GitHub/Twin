from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse

from twin.api.tools import require_owner
from twin.content import ContentConflict, ContentError, ContentNotFound
from twin.drafts import DraftConflict, DraftError, DraftNotFound
from twin.publish import PublishError, PublishUnavailable

router = APIRouter(tags=["content"], dependencies=[Depends(require_owner)])


def service(request: Request):
    return request.app.state.content


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ContentNotFound):
        status = 404
    elif isinstance(exc, ContentConflict):
        status = 409
    else:
        status = 422
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/content", include_in_schema=False)
def content_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "content.html",
                        media_type="text/html")


@router.get("/api/content")
def list_content(request: Request, include_creation: bool = False, collection: str = ""):
    try:
        return service(request).items(include_creation=include_creation, collection=collection)
    except ContentError as exc:
        raise http_error(exc) from exc


@router.get("/api/content/{content_id}")
def get_content(content_id: str, request: Request):
    try:
        return service(request).get_item(content_id)
    except ContentError as exc:
        raise http_error(exc) from exc


@router.get("/api/content/{content_id}/text", response_class=PlainTextResponse)
def read_text(content_id: str, request: Request):
    try:
        return service(request).read_text(content_id)
    except ContentError as exc:
        raise http_error(exc) from exc


@router.post("/api/content/{content_id}/analyze", status_code=202)
def analyze(content_id: str, request: Request):
    try:
        return service(request).requeue(content_id)
    except ContentError as exc:
        raise http_error(exc) from exc


def draft_error(exc: Exception) -> HTTPException:
    if isinstance(exc, DraftNotFound):
        status = 404
    elif isinstance(exc, DraftConflict):
        status = 409
    else:
        status = 422
    return HTTPException(status_code=status, detail=str(exc))


@router.get("/api/drafts")
def list_drafts(request: Request):
    """一次取回全部草稿拆解，内容页用一次请求就能整表渲染。"""
    return {"drafts": request.app.state.drafts.for_contents()}


@router.get("/api/content/{content_id}/draft")
def get_draft(content_id: str, request: Request):
    try:
        return request.app.state.drafts.get(content_id)
    except DraftError as exc:
        raise draft_error(exc) from exc


@router.post("/api/content/{content_id}/draft/analyze", status_code=202)
def analyze_draft(content_id: str, request: Request):
    try:
        return request.app.state.drafts.requeue(content_id)
    except DraftError as exc:
        raise draft_error(exc) from exc


@router.get("/api/publish/status")
def publish_status(request: Request):
    return request.app.state.publish.status()


@router.post("/api/content/{content_id}/publish")
async def publish_content(content_id: str, request: Request):
    try:
        return await request.app.state.publish.publish_content(content_id)
    except PublishUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PublishError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/content/{content_id}/reveal")
def reveal(content_id: str, request: Request, folder: bool = False):
    try:
        return service(request).reveal(content_id, folder=folder)
    except ContentError as exc:
        raise http_error(exc) from exc


@router.delete("/api/content/{content_id}")
def delete_content(content_id: str, request: Request):
    try:
        return service(request).delete(content_id)
    except ContentError as exc:
        raise http_error(exc) from exc
