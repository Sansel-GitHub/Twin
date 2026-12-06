"""我的创作：给内容打标、补平台数据，并提供给未来 Agent 的稳定接口。"""

import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select

from twin.content import ContentService, describe_creation
from twin.models import ContentCreation, ContentRecord

MY_CREATION = "我的创作"
SORTS = {"published", "views", "engagement"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _loads(raw: str) -> list:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def normalize_tags(tags) -> list[str]:
    if not isinstance(tags, list):
        raise ValueError("tags 必须是字符串数组")
    result = []
    for item in tags:
        if not isinstance(item, str):
            raise ValueError("tags 必须是字符串数组")
        text = item.strip()
        if text and text not in result:
            result.append(text[:30])
    if len(result) > 8:
        raise ValueError("最多 8 个标签")
    return result


class CreationService:
    def __init__(self, sessions, content: ContentService):
        self.sessions = sessions
        self.content = content

    def _row(self, session, content_id: str, create: bool = False) -> Optional[ContentCreation]:
        row = session.get(ContentCreation, content_id)
        if row is None and create:
            row = ContentCreation(content_id=content_id)
            session.add(row)
        return row

    @staticmethod
    def describe(row: Optional[ContentCreation]) -> Optional[dict]:
        return describe_creation(row)

    def list(self, sort: str = "published") -> dict:
        if sort not in SORTS:
            sort = "published"
        with self.sessions() as session:
            creations = [row for row in session.scalars(select(ContentCreation)).all()
                         if MY_CREATION in _loads(row.tags_json)]
            ids = [row.content_id for row in creations]
            contents = {row.id: row for row in session.scalars(
                select(ContentRecord).where(ContentRecord.id.in_(ids))).all()} if ids else {}
            items = []
            for creation in creations:
                content = contents.get(creation.content_id)
                if content is None:
                    continue
                items.append(self.content.serialize(content, self.describe(creation)))
        if sort == "views":
            items.sort(key=lambda item: (item["creation"]["views"], item["source_time"]), reverse=True)
        elif sort == "engagement":
            items.sort(key=lambda item: (item["creation"]["engagement_rate"], item["creation"]["views"]), reverse=True)
        else:
            items.sort(key=lambda item: item["creation"]["published_at"] or item["source_time"], reverse=True)
        views = sum(item["creation"]["views"] for item in items)
        likes = sum(item["creation"]["likes"] for item in items)
        favorites = sum(item["creation"]["favorites"] for item in items)
        comments = sum(item["creation"]["comments"] for item in items)
        interactions = likes + favorites + comments
        return {
            "schema_version": 1,
            "summary": {
                "count": len(items),
                "views": views,
                "likes": likes,
                "favorites": favorites,
                "comments": comments,
                "engagement_rate": round(interactions / views, 4) if views else 0.0,
            },
            "items": items,
        }

    def set_tags(self, content_id: str, tags) -> dict:
        normalized = normalize_tags(tags)
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row = self._row(session, content_id)
            if row is None and not normalized:
                session.commit()
                return self.content.serialize(content, None)
            if row is None:
                row = self._row(session, content_id, create=True)
            row.tags_json = json.dumps(normalized, ensure_ascii=False)
            session.commit()
            return self.content.serialize(content, self.describe(row))

    def add_tag(self, content_id: str, tag: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, content_id)
            tags = _loads(row.tags_json) if row is not None else []
        if tag.strip() and tag.strip() not in tags:
            tags.append(tag.strip())
        return self.set_tags(content_id, tags)

    def remove_tag(self, content_id: str, tag: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, content_id)
            tags = [item for item in (_loads(row.tags_json) if row is not None else []) if item != tag]
        return self.set_tags(content_id, tags)

    def set_metrics(self, content_id: str, values: dict) -> dict:
        fields = {}
        for key in ("views", "likes", "favorites", "comments"):
            value = values.get(key)
            if value is None:
                continue
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{key} 必须是非负整数")
            fields[key] = value
        published_at = values.get("published_at")
        if published_at is not None:
            if not isinstance(published_at, datetime):
                raise ValueError("published_at 必须是时间")
            fields["published_at"] = published_at.astimezone(timezone.utc).replace(tzinfo=None) if published_at.tzinfo else published_at
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row = self._row(session, content_id, create=True)
            if not _loads(row.tags_json):
                row.tags_json = json.dumps([MY_CREATION], ensure_ascii=False)
            for key, value in fields.items():
                setattr(row, key, value)
            row.metrics_updated_at = _now()
            session.commit()
            return self.content.serialize(content, self.describe(row))
