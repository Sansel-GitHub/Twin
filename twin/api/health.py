from fastapi import APIRouter, Request

from twin import __version__

router = APIRouter(tags=["system"])


@router.get("/healthz")
async def healthz(request: Request):
    settings = request.app.state.settings
    return {
        "status": "ok",
        "version": __version__,
        "gateway": settings.gateway_base_url,
        "models": {
            "local_chat": settings.local_chat_model,
            "local_embed": settings.local_embed_model,
            "cloud_chat": settings.cloud_chat_model,
        },
        "qdrant_enabled": settings.qdrant_enabled,
    }
