import sys
from pathlib import Path

from fastapi import APIRouter, Request

from twin import __version__
from twin.clock import utc_now
from twin.config import ROOT

STARTED_AT = utc_now()


MODULE_MTIMES: dict = {}


def loaded_modules() -> dict:
    """进程里已加载的 twin 模块与它们的 mtime；doctor 靠它判断跑的是不是旧代码。"""
    files = {}
    for name, module in list(sys.modules.items()):
        if name != "twin" and not name.startswith("twin."):
            continue
        location = getattr(module, "__file__", None)
        if not location:
            continue
        try:
            path = Path(location).resolve()
            files[str(path.relative_to(ROOT))] = path.stat().st_mtime
        except (OSError, ValueError):
            continue
    return files


def capture_modules() -> None:
    """启动时冻结一份 mtime；之后 healthz 都用快照，才能看出进程跑的是不是旧代码。"""
    MODULE_MTIMES.clear()
    MODULE_MTIMES.update(loaded_modules())


router = APIRouter(tags=["system"])


@router.get("/healthz")
async def healthz(request: Request):
    settings = request.app.state.settings
    return {
        "status": "ok",
        "version": __version__,
        "started_at": STARTED_AT.isoformat() + "Z",
        "root": str(ROOT),
        "modules": MODULE_MTIMES or loaded_modules(),
        "gateway": "/v1" if settings.use_embedded_gateway else settings.gateway_base_url,
        "gateway_mode": "embedded" if settings.use_embedded_gateway else "external",
        "models": {
            "local_chat": settings.local_chat_model,
            "local_embed": settings.local_embed_model,
            "cloud_chat": settings.cloud_chat_model,
        },
        "qdrant_enabled": settings.qdrant_enabled,
    }
