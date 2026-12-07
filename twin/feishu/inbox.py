import json
import re
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from twin.models import Task

RECORDING_TASK = "feishu.recording"
LINK_TASK = "feishu.link"
IMAGE_TASK = "feishu.image"
CHAT_TASK = "feishu.chat"
CHAT_RESET_TASK = "feishu.chat.reset"
TAG_TASK = "feishu.tag"
TEXT_TASK = "feishu.text"
PUBLISH_TASK = "feishu.publish"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".tiff", ".tif", ".bmp", ".gif"}
MEDIA_SUFFIXES = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".opus", ".amr", ".mp4", ".mov", ".webm", ".mkv"}
RESOURCE_KEY = re.compile(r"[a-zA-Z0-9_-]{1,180}")
URL_PATTERN = re.compile(r"https?://[^\s\u3000<>\"'）)】]+")


RESET_COMMANDS = {"/新对话", "/清空", "/重置", "/reset", "/new", "/clear", "新对话", "清空上下文"}
HELP_COMMANDS = {"/帮助", "/help", "/?"}
PUBLISH_COMMANDS = {"/文档", "/导出", "/doc"}
# 打标指令：草稿灵感 / 我的创作。可以单独发（标最近一条），也可以跟在链接后面（转写完成后自动打标）。
TAG_WORDS = {"草稿": "draft", "原创": "creation"}
TAG_TOKEN = re.compile(r"(?:^|(?<=\s))[/#](草稿|原创)(?=\s|$)")


def split_tags(text: str) -> tuple:
    """把 /草稿、/原创 从正文里摘出来，返回 (剩余文本, 集合 key 列表)。"""
    keys: list = []

    def replace(match):
        key = TAG_WORDS[match.group(1)]
        if key not in keys:
            keys.append(key)
        return ""

    cleaned = TAG_TOKEN.sub(replace, text or "")
    return " ".join(cleaned.split()), keys


def is_reset_command(text: str) -> bool:
    return (text or "").strip() in RESET_COMMANDS


def is_publish_command(text: str) -> bool:
    return (text or "").strip() in PUBLISH_COMMANDS


def is_help_command(text: str) -> bool:
    return (text or "").strip() in HELP_COMMANDS


def extract_url(text: str) -> str:
    match = URL_PATTERN.search(text or "")
    return match.group(0) if match else ""


def post_text(content: dict) -> str:
    """飞书富文本(post)消息：标题 + 各段落里的文字与链接。"""
    parts = [content.get("title") or ""]
    for line in content.get("content") or []:
        for node in line if isinstance(line, list) else []:
            if isinstance(node, dict):
                parts.append(str(node.get("href") or node.get("text") or ""))
    return " ".join(part for part in parts if part)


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
    if kind in {"text", "post"}:
        text = content.get("text") if kind == "text" else post_text(content)
        if not isinstance(text, str) or not text.strip():
            return None
        text, tags = split_tags(text)
        if tags and not text:
            return Task(id=task_id, type=TAG_TASK, stage="tag", title="飞书打标",
                        input_json=json.dumps({"message_id": message_id, "keys": tags},
                                              ensure_ascii=False))
        if not text:
            return None
        if tags and not extract_url(text):
            # /草稿 或 /原创 后面跟的是一段文字：直接存成内容并打标。
            return Task(id=task_id, type=TEXT_TASK, stage="store", title="飞书文字入库",
                        input_json=json.dumps({"message_id": message_id, "text": text[:20000],
                                               "tags": tags}, ensure_ascii=False))
        url = extract_url(text)
        if url:
            return Task(id=task_id, type=LINK_TASK, stage="acknowledge", title="飞书链接转写",
                        input_json=json.dumps({"message_id": message_id, "url": url,
                                               "text": text[:500], "tags": tags},
                                              ensure_ascii=False))
        if kind == "text" and is_publish_command(text):
            return Task(id=task_id, type=PUBLISH_TASK, stage="publish", title="飞书草稿发布",
                        input_json=json.dumps({"message_id": message_id}, ensure_ascii=False))
        if kind == "text" and is_help_command(text):
            return Task(id=task_id, type=CHAT_TASK, stage="help", title="飞书指令帮助",
                        input_json=json.dumps({"message_id": message_id, "text": text},
                                              ensure_ascii=False))
        if kind == "text" and is_reset_command(text):
            return Task(id=task_id, type=CHAT_RESET_TASK, stage="reset", title="飞书对话重置",
                        input_json=json.dumps({"message_id": message_id}, ensure_ascii=False))
        return Task(id=task_id, type=CHAT_TASK, stage="chat", title="飞书对话",
                    input_json=json.dumps({"message_id": message_id, "text": text.strip()[:4000]},
                                          ensure_ascii=False))

    if kind == "image":
        image_key = content.get("image_key")
        if not isinstance(image_key, str) or not RESOURCE_KEY.fullmatch(image_key):
            return None
        return Task(id=task_id, type=IMAGE_TASK, stage="acknowledge", title="飞书图片转文字",
                    input_json=json.dumps({"message_id": message_id, "resource_key": image_key,
                                           "resource_kind": "image", "filename": "image.png"},
                                          ensure_ascii=False))

    if kind not in {"file", "audio", "media"}:
        return None
    file_key = content.get("file_key")
    if not isinstance(file_key, str) or not RESOURCE_KEY.fullmatch(file_key):
        return None
    filename = content.get("file_name")
    suffix = Path(filename).suffix.lower() if isinstance(filename, str) else ""
    if suffix in IMAGE_SUFFIXES:
        return Task(id=task_id, type=IMAGE_TASK, stage="acknowledge", title="飞书图片转文字",
                    input_json=json.dumps({"message_id": message_id, "resource_key": file_key,
                                           "resource_kind": "file", "filename": f"image{suffix}"},
                                          ensure_ascii=False))
    if suffix not in MEDIA_SUFFIXES:
        if kind == "file":
            return None
        suffix = ".opus" if kind == "audio" else ".mp4"
    return Task(id=task_id, type=RECORDING_TASK, stage="acknowledge", title="飞书录音转写", input_json=json.dumps({
        "message_id": message_id, "file_key": file_key, "filename": f"recording{suffix}",
        "display_name": Path(filename).name[:160] if isinstance(filename, str) and filename else f"录音{suffix}",
        "tags": [],
    }, ensure_ascii=False))
