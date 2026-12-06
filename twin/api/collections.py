from fastapi import APIRouter, Depends, HTTPException, Request

from twin.api.tools import require_owner
from twin.content import ContentError, ContentNotFound

router = APIRouter(tags=["collections"], dependencies=[Depends(require_owner)])


def service(request: Request):
    return request.app.state.collections


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ContentNotFound):
        return HTTPException(status_code=404, detail="content not found")
    if isinstance(exc, (ContentError, ValueError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="collection operation failed")


@router.get("/api/collections")
def list_collections(request: Request):
    return service(request).config()


@router.get("/api/collections/{key}")
def get_collection(key: str, request: Request, sort: str = "published"):
    try:
        return service(request).list(key, sort)
    except Exception as exc:
        raise http_error(exc) from exc


@router.post("/api/content/{content_id}/collections/{key}")
def add_to_collection(content_id: str, key: str, request: Request):
    try:
        return service(request).add(content_id, key)
    except Exception as exc:
        raise http_error(exc) from exc


@router.delete("/api/content/{content_id}/collections/{key}")
def remove_from_collection(content_id: str, key: str, request: Request):
    try:
        return service(request).remove(content_id, key)
    except Exception as exc:
        raise http_error(exc) from exc
