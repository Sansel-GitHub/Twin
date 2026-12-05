import json
import re
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from twin.models import Item, Task

RECORDING_TASK = "feishu.recording"
MEDIA_SUFFIXES = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".opus", ".amr", ".mp4", ".mov", ".webm", ".mkv"}
RESOURCE_KEY = re.compile(r"[a-zA-Z0-9_-]{1,180}")


def object_value(value) -> dict:
    return value if isinstance(value, dict) else {}


def direct_sender(payload: dict) -> str:
    event = object_value(payload.get("event"))
    message = object_value(event.get("message"))
    sender = object_value(event.get("sender"))
    sender_id = object_value(sender.get("sender_id")).get("open_id")
    header = object_value(payload.get("header"))
    if (header.get("event_type") == "im.message.receive_v1" and message.get("chat_type") == "p2p"
            and sender.get("sender_type") == "user" and isinstance(sender_id, str)):
        return sender_id
    return ""


def receive_message(session: Session, payload: dict, owner_open_id: str, app_id: str = "") -> None:
    header = object_value(payload.get("header"))
    if not owner_open_id or direct_sender(payload) != owner_open_id:
        return
    if app_id and header.get("app_id") != app_id:
        return
    message = payload["event"]["message"]
    message_id = message.get("message_id")
    if not isinstance(message_id, str) or not RESOURCE_KEY.fullmatch(message_id):
        return
    try:
        content = object_value(json.loads(message.get("content") or "{}"))
    except (ValueError, TypeError):
        return
    task_id = uuid5(NAMESPACE_URL, f"twin:feishu:{app_id}:{message_id}").hex
    if session.get(Task, task_id) is not None:
        return

    try:
        task = build_task(session, task_id, message_id, message.get("message_type"), content)
        if task is not None:
            session.add(task)
            session.commit()
    except IntegrityError:
        session.rollback()
        if session.get(Task, task_id) is None:
            raise


def build_task(session: Session, task_id: str, message_id: str, kind: str, content: dict):
    if kind == "text":
        text = content.get("text")
        if isinstance(text, str) and text.strip():
            item = Item(kind="thought", namespace="me", title=text[:60], source="feishu",
                        meta_json=json.dumps({"text": text, "message_id": message_id}, ensure_ascii=False))
            session.add(item)
            session.flush()
            return Task(id=task_id, type="ingest", stage="received", title="飞书文本投喂",
                        input_json=json.dumps({"item_id": item.id, "source": "feishu"}))
        return None

    if kind not in {"file", "audio", "media"}:
        return None
    file_key = content.get("file_key")
    if not isinstance(file_key, str) or not RESOURCE_KEY.fullmatch(file_key):
        return None
    filename = content.get("file_name")
    suffix = Path(filename).suffix.lower() if isinstance(filename, str) else ""
    if suffix not in MEDIA_SUFFIXES:
        if kind == "file":
            return None
        suffix = ".opus" if kind == "audio" else ".mp4"
    return Task(id=task_id, type=RECORDING_TASK, stage="acknowledge", title="飞书录音转写", input_json=json.dumps({
        "message_id": message_id, "file_key": file_key, "filename": f"recording{suffix}",
        "display_name": Path(filename).name[:160] if isinstance(filename, str) and filename else f"录音{suffix}",
    }, ensure_ascii=False))
