"""连接器接入接口：生成飞书二维码、查询注册状态、断开凭据。"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from twin.api.auth import require_owner
from twin.connectors.credentials import CredentialError

router = APIRouter(prefix="/api/connectors", tags=["connectors"], dependencies=[Depends(require_owner)])
page_router = APIRouter(dependencies=[Depends(require_owner)])


@page_router.get("/setup", include_in_schema=False)
def setup_page():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "setup.html",
                        media_type="text/html")


@router.post("/feishu/register")
async def register_feishu(request: Request):
    state = request.app.state.feishu_registration.start()
    # 二维码通常一秒内就绪；稍等一拍可以让首次响应直接带上图。
    await asyncio.sleep(0.3)
    current = request.app.state.feishu_registration.status(state["session_id"])
    return current or state


@router.post("/feishu/repair")
async def repair_feishu(request: Request):
    try:
        stored = request.app.state.credentials.load()
    except CredentialError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if stored is None or not stored.configured:
        raise HTTPException(status_code=409, detail="还没有可修复的飞书应用，请先扫码接入")
    state = request.app.state.feishu_registration.start(app_id=stored.app_id)
    await asyncio.sleep(0.3)
    current = request.app.state.feishu_registration.status(state["session_id"])
    return current or state


@router.get("/feishu/register/{session_id}")
def registration_status(session_id: str, request: Request):
    state = request.app.state.feishu_registration.status(session_id)
    if state is None:
        raise HTTPException(status_code=404, detail="注册会话不存在或已过期")
    return state


@router.get("/feishu/status")
def feishu_status(request: Request):
    try:
        stored = request.app.state.credentials.load()
    except CredentialError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if stored is None:
        return {"configured": False, "app_id": "", "owner_open_id": ""}
    return {"configured": stored.configured, "app_id": stored.app_id,
            "owner_open_id": stored.owner_open_id}


@router.delete("/feishu")
def disconnect_feishu(request: Request):
    request.app.state.credentials.clear()
    settings = request.app.state.settings
    settings.feishu_app_id = ""
    settings.feishu_app_secret = ""
    settings.feishu_owner_open_id = ""
    return {"disconnected": True, "hint": "凭据已清除（环境变量也不会再兜底）；重启飞书长连接后停止接收消息。"}
