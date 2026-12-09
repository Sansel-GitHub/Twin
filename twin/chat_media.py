"""Web 对话的附件与链接处理：图片 OCR、音视频转写、链接转写。"""

import html as html_module
import logging
import re
from pathlib import Path
from typing import AsyncIterable
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import delete, select

from twin.artifacts import ArtifactStore
from twin.ingest import ContentIngestService, IngestError, x_link
from twin.models import ChatAttachment
from twin.text import strip_timestamps

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".tiff", ".tif", ".bmp", ".gif"}
AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".opus", ".amr"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv"}


logger = logging.getLogger(__name__)


class ChatMediaError(Exception):
    pass


def kind_for(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    raise ChatMediaError("只支持图片、音频、视频文件")


def clean_transcript(text: str) -> str:
    return strip_timestamps(text).strip()


class ChatMediaService:
    def __init__(self, sessions, artifacts: ArtifactStore, ingest: ContentIngestService):
        self.sessions = sessions
        self.artifacts = artifacts
        self.ingest = ingest

    def serialize(self, row: ChatAttachment) -> dict:
        preview = " ".join(clean_transcript(row.transcript).split())
        return {
            "id": row.id,
            "kind": row.kind,
            "filename": row.filename,
            "source_url": row.source_url,
            "status": row.status,
            "error": row.error,
            "preview": preview[:300] + ("…" if len(preview) > 300 else ""),
            "file_url": f"/api/chat/attachments/{row.id}/file" if row.artifact_id else "",
            "content_id": row.content_id or "",
            "created_at": row.created_at.isoformat() + "Z",
        }

    def get(self, attachment_id: str) -> ChatAttachment:
        with self.sessions() as session:
            row = session.get(ChatAttachment, attachment_id)
            if row is None:
                raise ChatMediaError("attachment not found")
            return row

    def file(self, attachment_id: str) -> Path:
        row = self.get(attachment_id)
        if not row.artifact_id:
            raise ChatMediaError("attachment has no file")
        try:
            return self.artifacts.path(row.artifact_id)
        except Exception as exc:
            raise ChatMediaError("attachment file is missing") from exc

    async def upload(self, conversation_id: str, filename: str,
                     chunks: AsyncIterable[bytes]) -> dict:
        kind = kind_for(filename)
        upload_id = await self.artifacts.upload(filename, chunks)
        row = ChatAttachment(conversation_id=conversation_id, kind=kind,
                             filename=filename[:255], artifact_id=upload_id, status="pending")
        with self.sessions() as session:
            session.add(row)
            session.commit()
            row_id = row.id
        source_type = "image" if kind == "image" else "recording"
        await self._process(row_id, source_type=source_type, source=upload_id,
                            kind=kind, title=filename, filename=filename)
        return self._serialize_by_id(row_id)

    async def process_url(self, conversation_id: str, message_id: str, url: str) -> dict:
        title = await self._link_title(url)
        row = ChatAttachment(conversation_id=conversation_id, message_id=message_id,
                             kind="link", filename=title[:255], source_url=url[:1000], status="pending")
        with self.sessions() as session:
            session.add(row)
            session.commit()
            row_id = row.id
        await self._process(row_id, source_type="link", source=url, kind="url",
                            title=title, filename=title, source_url=url)
        return self._serialize_by_id(row_id)

    @staticmethod
    async def _link_title(url: str) -> str:
        # x.com 对匿名 HTML 请求一律超时（实测 8 秒），标题只能由 xinfo 的接口给。
        if x_link(url):
            return urlsplit(url).hostname or "链接"
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=8.0,
                                         headers={"User-Agent": "Mozilla/5.0 Twin/1.0"}) as client:
                response = await client.get(url)
            if response.status_code < 400:
                match = re.search(r"<title[^>]*>(.*?)</title>", response.text, re.I | re.S)
                if match:
                    title = " ".join(html_module.unescape(match.group(1)).split())
                    if title:
                        return title[:200]
        except (httpx.HTTPError, ValueError, OSError) as exc:
            logger.info("链接标题不可用，退回主机名：%s（%s）", url, exc)
        return urlsplit(url).hostname or "链接"

    async def _process(self, attachment_id: str, *, source_type: str, source: str,
                       kind: str, title: str, filename: str, source_url: str = "") -> None:
        task_id = uuid5(NAMESPACE_URL, f"twin:chat-content:{attachment_id}").hex
        try:
            result = await self.ingest.transcribe(
                source_type=source_type, source=source, kind=kind, title=title,
                filename=filename, source_url=source_url, task_id=task_id, origin="chat")
            with self.sessions() as session:
                row = session.get(ChatAttachment, attachment_id)
                row.transcript = result.text[:200_000]
                if result.title:
                    row.filename = result.title[:255]
                row.status = "done"
                row.error = None
                row.content_id = result.task.id
                session.commit()
        except (IngestError, OSError, ValueError) as exc:
            with self.sessions() as session:
                row = session.get(ChatAttachment, attachment_id)
                if row is not None:
                    row.status = "error"
                    row.error = str(exc)[:500]
                    session.commit()


    def backfill_content(self) -> int:
        """旧聊天附件没有 content_id 时，把已有逐字稿补登进内容管理。"""
        count = 0
        with self.sessions() as session:
            rows = session.scalars(
                select(ChatAttachment).where(ChatAttachment.status == "done",
                                             ChatAttachment.content_id == "")
            ).all()
        for row in rows:
            text = clean_transcript(row.transcript)
            if not text:
                continue
            source_type = "link" if row.kind == "link" else "image" if row.kind == "image" else "recording"
            task_id = uuid5(NAMESPACE_URL, f"twin:chat-content:{row.id}").hex
            try:
                result = self.ingest.import_text(
                    source_type=source_type, title=row.filename or row.source_url,
                    text=text, filename=row.filename, source_url=row.source_url,
                    task_id=task_id, origin="chat")
                with self.sessions() as session:
                    current = session.get(ChatAttachment, row.id)
                    current.content_id = result.task.id
                    session.commit()
                count += 1
            except (IngestError, OSError, ValueError) as exc:
                logger.warning("旧聊天附件回填失败：%s（%s）", row.id, exc)
                continue
        return count

    def _serialize_by_id(self, attachment_id: str) -> dict:
        with self.sessions() as session:
            row = session.get(ChatAttachment, attachment_id)
            if row is None:
                raise ChatMediaError("attachment not found")
            return self.serialize(row)

    def check(self, conversation_id: str, attachment_ids: list[str]) -> list[dict]:
        rows = []
        with self.sessions() as session:
            for attachment_id in attachment_ids:
                row = session.get(ChatAttachment, attachment_id)
                if row is None or row.conversation_id != conversation_id:
                    raise ChatMediaError("附件不属于这个对话")
                if row.status != "done":
                    raise ChatMediaError(f"附件「{row.filename}」还没有处理完成")
                rows.append(self.serialize(row))
        return rows

    def attach(self, conversation_id: str, message_id: str, attachment_ids: list[str]) -> list[dict]:
        if not attachment_ids:
            return []
        rows = []
        with self.sessions() as session:
            for attachment_id in attachment_ids:
                row = session.get(ChatAttachment, attachment_id)
                if row is None or row.conversation_id != conversation_id:
                    raise ChatMediaError("附件不属于这个对话")
                if row.status != "done":
                    raise ChatMediaError(f"附件「{row.filename}」还没有处理完成")
                row.message_id = message_id
                rows.append(row)
            session.commit()
            return [self.serialize(row) for row in rows]

    def for_messages(self, conversation_id: str) -> dict[str, list[dict]]:
        with self.sessions() as session:
            rows = session.scalars(
                select(ChatAttachment).where(ChatAttachment.conversation_id == conversation_id,
                                             ChatAttachment.message_id != "")
                .order_by(ChatAttachment.created_at)
            ).all()
        result: dict[str, list[dict]] = {}
        for row in rows:
            result.setdefault(row.message_id, []).append(self.serialize(row))
        return result

    def contexts(self, message_ids: list[str]) -> dict[str, list[str]]:
        if not message_ids:
            return {}
        with self.sessions() as session:
            rows = session.scalars(
                select(ChatAttachment).where(ChatAttachment.message_id.in_(message_ids),
                                             ChatAttachment.status == "done")
            ).all()
        result: dict[str, list[str]] = {}
        for row in rows:
            text = clean_transcript(row.transcript)
            if text:
                label = row.filename or row.source_url or row.kind
                if row.kind == "link":
                    header = (
                        f"[link：{label}]\n链接：{row.source_url}\n"
                        "重要：标题是准确名称；下面是本机 ASR 逐字稿，可能有同音/断句/英文错误。"
                        "回答这个链接时，第一句先说明链接标题的主题，再总结；标题优先于逐字稿，"
                        "不要使用 ASR 生造的英文专名。"
                    )
                else:
                    header = f"[{row.kind}：{label}]"
                result.setdefault(row.message_id, []).append(f"{header}\n{text[:18000]}")
        return result

    def delete_conversation(self, conversation_id: str) -> None:
        with self.sessions() as session:
            rows = session.scalars(select(ChatAttachment).where(
                ChatAttachment.conversation_id == conversation_id)).all()
            # 已入库的附件归内容管理长期持有；删聊天不删源文件。
            artifact_ids = [row.artifact_id for row in rows
                            if row.artifact_id and not row.content_id]
            session.execute(delete(ChatAttachment).where(ChatAttachment.conversation_id == conversation_id))
            session.commit()
        for artifact_id in artifact_ids:
            try:
                self.artifacts.remove_upload(artifact_id)
            except Exception as exc:
                logger.warning("聊天附件源文件清理失败：%s（%s）", artifact_id, exc)

    def delete(self, attachment_id: str) -> dict:
        self.get(attachment_id)  # 不存在时由 get 抛 404，这里不取它的返回值
        with self.sessions() as session:
            current = session.get(ChatAttachment, attachment_id)
            artifact_id = current.artifact_id
            session.delete(current)
            session.commit()
        if artifact_id:
            try:
                self.artifacts.remove_upload(artifact_id)
            except Exception as exc:
                logger.warning("聊天附件源文件清理失败：%s（%s）", artifact_id, exc)
        return {"deleted": True, "id": attachment_id}
