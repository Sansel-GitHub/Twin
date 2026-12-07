"""内容集合的通用成员关系与读取。

「我的创作」「草稿灵感」共用这里：同一套打标、移出、列表和汇总逻辑。
集合本身只描述 key/label/tag/是否有平台数据；具体业务数据由各自的服务补。
"""

import json
import logging
from typing import Any, Callable, Optional

from sqlalchemy import select

from twin.collections import (
    COLLECTION_KEYS,
    ContentCollection,
    get,
    normalize_tags,
    public_config,
    read_tags,
)
from twin.content import ContentError, ContentNotFound, ContentService, describe_profile
from twin.models import ContentCreation, ContentRecord

SORTS = {"published", "views", "engagement"}

logger = logging.getLogger("twin.collections")


class CollectionService:
    def __init__(self, sessions, content: ContentService,
                 on_tags_changed: Optional[Callable[[str], None]] = None):
        self.sessions = sessions
        self.content = content
        # 标签变化后的唯一扩展点：MCP、HTTP 和 Skill 都走这里，不需要各自记得触发。
        self.on_tags_changed = on_tags_changed

    def _notify(self, content_id: str) -> None:
        if self.on_tags_changed is None:
            return
        try:
            self.on_tags_changed(content_id)
        except Exception:  # 打标本身已经提交，钩子失败不该回滚用户的操作
            logger.exception("tag change hook failed for content %s", content_id)

    def _collection(self, key: str) -> ContentCollection:
        collection = get(key)
        if collection is None:
            raise ContentError("unknown content collection")
        return collection

    def _row(self, session, content_id: str, create: bool = False) -> Optional[ContentCreation]:
        row = session.get(ContentCreation, content_id)
        if row is None and create:
            row = ContentCreation(content_id=content_id)
            session.add(row)
        return row

    def _ensure_row(self, session, content_id: str) -> ContentCreation:
        """取或建，并把"一定是新行"这件事写进类型，调用方不必再猜。"""
        row = self._row(session, content_id, create=True)
        assert row is not None
        return row

    def config(self) -> list[dict]:
        with self.sessions() as session:
            rows = session.scalars(select(ContentCreation)).all()
            counts = {key: 0 for key in COLLECTION_KEYS}
            for row in rows:
                tags = read_tags(row.tags_json)
                for key in COLLECTION_KEYS:
                    collection = get(key)
                    if collection is not None and collection.tag in tags:
                        counts[key] += 1
        return [{**item, "count": counts[item["key"]]} for item in public_config()]

    def list(self, key: str, sort: str = "published") -> dict:
        collection = self._collection(key)
        if sort not in SORTS:
            sort = "published"
        with self.sessions() as session:
            rows = [row for row in session.scalars(select(ContentCreation)).all()
                    if collection.tag in read_tags(row.tags_json)]
            ids = [row.content_id for row in rows]
            contents = {row.id: row for row in session.scalars(
                select(ContentRecord).where(ContentRecord.id.in_(ids))).all()} if ids else {}
            items = []
            for row in rows:
                content = contents.get(row.content_id)
                if content is None:
                    continue
                items.append(self.content.serialize(content, describe_profile(row)))

        if collection.metrics:
            if sort == "views":
                items.sort(key=lambda item: (item["creation"]["views"], item["source_time"]), reverse=True)
            elif sort == "engagement":
                items.sort(key=lambda item: (item["creation"]["engagement_rate"],
                                             item["creation"]["views"]), reverse=True)
            else:
                items.sort(key=lambda item: item["creation"]["published_at"] or item["source_time"],
                           reverse=True)
        else:
            items.sort(key=lambda item: item["source_time"], reverse=True)

        summary: dict[str, Any] = {"count": len(items)}
        if collection.metrics:
            views = sum(item["creation"]["views"] for item in items)
            likes = sum(item["creation"]["likes"] for item in items)
            favorites = sum(item["creation"]["favorites"] for item in items)
            comments = sum(item["creation"]["comments"] for item in items)
            interactions = likes + favorites + comments
            summary.update({
                "views": views,
                "likes": likes,
                "favorites": favorites,
                "comments": comments,
                "engagement_rate": round(interactions / views, 4) if views else 0.0,
            })
        return {
            "schema_version": 1,
            "collection": collection.public(),
            "summary": summary,
            "items": items,
        }

    def add(self, content_id: str, key: str) -> dict:
        return self.add_tag(content_id, self._collection(key).tag)

    def tag_latest(self, key: str) -> dict:
        """把最近入库的一条内容标成一个集合：飞书里发「/草稿」「/原创」走的就是这里。"""
        collection = self._collection(key)
        with self.sessions() as session:
            row = session.scalars(
                select(ContentRecord)
                .order_by(ContentRecord.source_time.desc(), ContentRecord.id.desc())
                .limit(1)
            ).first()
        if row is None:
            raise ContentNotFound("还没有可打标的内容")
        return self.add_tag(row.id, collection.tag)

    def remove(self, content_id: str, key: str) -> dict:
        return self.remove_tag(content_id, self._collection(key).tag)

    def toggle(self, content_id: str, key: str) -> dict:
        collection = self._collection(key)
        with self.sessions() as session:
            row = self._row(session, content_id)
            tags = read_tags(row.tags_json) if row is not None else []
        if collection.tag in tags:
            return self.remove(content_id, key)
        return self.add(content_id, key)

    def add_tag(self, content_id: str, tag: str) -> dict:
        text = (tag or "").strip()[:30]
        if not text:
            raise ValueError("标签不能为空")
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row = self._ensure_row(session, content_id)
            tags = read_tags(row.tags_json)
            if text not in tags:
                tags.append(text)
            row.tags_json = json.dumps(normalize_tags(tags), ensure_ascii=False)
            session.commit()
            result = self.content.serialize(content, describe_profile(row))
        self._notify(content_id)
        return result

    def remove_tag(self, content_id: str, tag: str) -> dict:
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row = self._row(session, content_id)
            tags = [item for item in (read_tags(row.tags_json) if row is not None else [])
                    if item != tag]
            if row is not None:
                row.tags_json = json.dumps(tags, ensure_ascii=False)
                session.commit()
            result = self.content.serialize(content, describe_profile(row))
        self._notify(content_id)
        return result

    def set_tags(self, content_id: str, tags) -> dict:
        normalized = normalize_tags(tags)
        with self.sessions() as session:
            content = self.content.get(session, content_id)
            row = self._row(session, content_id)
            if row is None and not normalized:
                return self.content.serialize(content, None)
            if row is None:
                row = self._ensure_row(session, content_id)
            row.tags_json = json.dumps(normalized, ensure_ascii=False)
            session.commit()
            result = self.content.serialize(content, describe_profile(row))
        self._notify(content_id)
        return result

    def ensure(self, session, content_id: str, key: str) -> ContentCreation:
        """在调用方的事务里确保某条内容属于某个集合，供写业务数据的服务使用。"""
        collection = self._collection(key)
        row = self._ensure_row(session, content_id)
        tags = read_tags(row.tags_json)
        if collection.tag not in tags:
            if len(tags) >= 8:
                raise ValueError("最多 8 个标签")
            tags.append(collection.tag)
            row.tags_json = json.dumps(tags, ensure_ascii=False)
        return row
