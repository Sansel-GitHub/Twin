"""我的创作：内容集合之一，额外承载平台数据。

成员关系不在这里实现：打标、移出、列表都复用 CollectionService。
这里只做「我的创作」特有的指标校验与回写。
"""

from datetime import datetime, timezone
from typing import Any

from twin.collection_service import CollectionService
from twin.content import ContentService, describe_profile
from twin.models import ContentCreation

CREATION_KEY = "creation"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CreationService:
    def __init__(self, sessions, content: ContentService, collections: CollectionService):
        self.sessions = sessions
        self.content = content
        self.collections = collections

    def set_tags(self, content_id: str, tags) -> dict:
        return self.collections.set_tags(content_id, tags)

    def add_tag(self, content_id: str, tag: str) -> dict:
        return self.collections.add_tag(content_id, tag)

    def remove_tag(self, content_id: str, tag: str) -> dict:
        return self.collections.remove_tag(content_id, tag)

    def set_metrics(self, content_id: str, values: dict) -> dict:
        fields: dict[str, Any] = {}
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
            fields["published_at"] = (
                published_at.astimezone(timezone.utc).replace(tzinfo=None)
                if published_at.tzinfo else published_at
            )
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row: ContentCreation = self.collections.ensure(session, content_id, CREATION_KEY)
            for key, value in fields.items():
                setattr(row, key, value)
            row.metrics_updated_at = _now()
            session.commit()
            return self.content.serialize(content, describe_profile(row))
