"""产物上传与下载：录音、图片、逐字稿的实际文件通道。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from twin.api.auth import require_owner
from twin.artifacts import ArtifactError, ArtifactNotFound

router = APIRouter(tags=["artifacts"], dependencies=[Depends(require_owner)])


def http_error(exc: Exception) -> HTTPException:
    status = 404 if isinstance(exc, ArtifactNotFound) else 422
    return HTTPException(status_code=status, detail=str(exc))


@router.post("/api/artifacts", status_code=201)
async def upload_artifact(filename: str, request: Request):
    try:
        artifact_id = await request.app.state.artifacts.upload(filename, request.stream())
    except ArtifactError as exc:
        raise http_error(exc) from exc
    return {"artifact_id": artifact_id}


@router.get("/api/artifacts/{artifact_id}")
def download_artifact(artifact_id: str, request: Request):
    try:
        path = request.app.state.artifacts.path(artifact_id)
    except ArtifactError as exc:
        raise http_error(exc) from exc
    return FileResponse(path, media_type="application/octet-stream", filename=path.name,
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
