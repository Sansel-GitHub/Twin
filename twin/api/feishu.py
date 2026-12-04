import json
import logging
from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from twin.db import get_session
from twin.models import Item

logger = logging.getLogger("twin.feishu")

router = APIRouter(prefix="/feishu", tags=["feishu"])


def _extract_text(message: Dict[str, Any]) -> str:
    if message.get("message_type") != "text":
        return ""
    try:
        return json.loads(message.get("content") or "{}").get("text", "").strip()
    except (TypeError, ValueError):
        return ""


@router.post("/events")
async def receive_event(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    session: Session = Depends(get_session),
):
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    settings = request.app.state.settings
    token = payload.get("header", {}).get("token") or payload.get("token")
    if settings.feishu_verification_token and token != settings.feishu_verification_token:
        raise HTTPException(status_code=403, detail="invalid verification token")

    header = payload.get("header", {})
    if header.get("event_type") == "im.message.receive_v1":
        message = payload.get("event", {}).get("message", {})
        text = _extract_text(message)
        if text:
            item = Item(
                kind="thought",
                namespace="me",
                title=text[:60],
                source="feishu",
                status="received",
                meta_json=json.dumps({"text": text}, ensure_ascii=False),
            )
            session.add(item)
            session.commit()
            session.refresh(item)

            service = request.app.state.task_service
            service.create(
                session,
                "ingest",
                title="飞书投喂：%s" % text[:40],
                payload={"item_id": item.id, "source": "feishu"},
                stage="received",
            )

    return {"code": 0, "msg": "ok"}
