from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from twin.api.tools import require_owner
from twin.content import ContentError, ContentNotFound

router = APIRouter(tags=["creation"], dependencies=[Depends(require_owner)])


class TagsInput(BaseModel):
    tags: List[str] = Field(default_factory=list, max_length=8)


class TagInput(BaseModel):
    tag: str = Field(min_length=1, max_length=30)


class MetricsInput(BaseModel):
    views: Optional[int] = Field(default=None, ge=0)
    likes: Optional[int] = Field(default=None, ge=0)
    favorites: Optional[int] = Field(default=None, ge=0)
    comments: Optional[int] = Field(default=None, ge=0)
    published_at: Optional[datetime] = None


def service(request: Request):
    return request.app.state.creation


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ContentNotFound):
        return HTTPException(status_code=404, detail="content not found")
    if isinstance(exc, (ContentError, ValueError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="creation operation failed")


@router.put("/api/content/{content_id}/tags")
def set_tags(content_id: str, request: Request, body: TagsInput):
    try:
        return service(request).set_tags(content_id, body.tags)
    except Exception as exc:
        raise http_error(exc) from exc


@router.post("/api/content/{content_id}/tags")
def add_tag(content_id: str, request: Request, body: TagInput):
    try:
        return service(request).add_tag(content_id, body.tag)
    except Exception as exc:
        raise http_error(exc) from exc


@router.delete("/api/content/{content_id}/tags/{tag}")
def remove_tag(content_id: str, request: Request, tag: str):
    try:
        return service(request).remove_tag(content_id, tag)
    except Exception as exc:
        raise http_error(exc) from exc


@router.put("/api/content/{content_id}/metrics")
def set_metrics(content_id: str, request: Request, body: MetricsInput):
    try:
        return service(request).set_metrics(content_id, body.model_dump(exclude_none=True))
    except Exception as exc:
        raise http_error(exc) from exc
