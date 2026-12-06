"""内容集合的共用配置。

「我的创作」和「草稿灵感」不是两套功能，而是同一套集合配置的两个条目：
同一张内容、同一个打标入口、同一份读取契约。以后新增集合只加一条配置。
"""

import json
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional


@dataclass(frozen=True)
class ContentCollection:
    key: str
    tag: str
    label: str
    description: str
    metrics: bool = False
    order: int = 0

    def public(self) -> dict:
        return {
            "key": self.key,
            "tag": self.tag,
            "label": self.label,
            "description": self.description,
            "metrics": self.metrics,
        }


COLLECTIONS = (
    ContentCollection(
        key="creation",
        tag="我的创作",
        label="我的创作",
        description="已经发布或准备发布的作品，补齐平台数据后用于复盘。",
        metrics=True,
        order=10,
    ),
    ContentCollection(
        key="draft",
        tag="草稿灵感",
        label="草稿灵感",
        description="还没成稿的想法、片段、选题和素材，先收着，等 Agent 或 Skill 继续处理。",
        metrics=False,
        order=20,
    ),
)

BY_KEY: Dict[str, ContentCollection] = {item.key: item for item in COLLECTIONS}
COLLECTION_KEYS = tuple(item.key for item in COLLECTIONS)
COLLECTION_TAGS = tuple(item.tag for item in COLLECTIONS)


def get(key: str) -> Optional[ContentCollection]:
    return BY_KEY.get(key)


def keys_for_tags(tags: Iterable[str]) -> List[str]:
    present = {item.strip() for item in tags if isinstance(item, str)}
    return [item.key for item in COLLECTIONS if item.tag in present]


def public_config() -> List[dict]:
    return [item.public() for item in COLLECTIONS]


def read_tags(raw: str) -> List[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def normalize_tags(tags) -> List[str]:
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
