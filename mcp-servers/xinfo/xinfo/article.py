"""把公开 X/Twitter 帖子或长文渲染成带图片的 Markdown。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_URL = "https://api.fxtwitter.com/2/status/{post_id}"
TIMEOUT_SECONDS = 20.0
USER_AGENT = "Xinfo/1.0"

_STATUS_URL = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/"
    r"(?:(?P<user>[A-Za-z0-9_]{1,15})/status|i/web/status)/(?P<id>\d+)",
    re.IGNORECASE,
)
_MEDIA_ID_KEYS = ("mediaId", "media_id", "mediaKey", "media_key", "id")
_MEDIA_URL_KEYS = ("original_img_url", "preview_image_url", "url")
_BLOCK_PREFIXES = {
    "header-one": "## ",
    "header-two": "### ",
    "header-three": "#### ",
    "unordered-list-item": "- ",
    "ordered-list-item": "1. ",
    "blockquote": "> ",
}
_LIST_KINDS = {"ordered-list-item", "unordered-list-item"}


def extract_post(share: str) -> tuple[str, str]:
    """从链接或分享文案里取出帖子 id 和规范化的原文地址。"""
    if not share or not share.strip():
        raise ValueError("请提供 X 或 Twitter 帖子链接或含链接的分享文案")
    # 分享文案常把链接转义成 https\://，先还原再匹配。
    text = share.replace("\\/", "/")
    match = _STATUS_URL.search(text)
    if not match:
        raise ValueError("请提供 X 或 Twitter 的 HTTPS 帖子链接或含链接的分享文案")
    post_id = match.group("id")
    user = match.group("user")
    if user:
        source = f"https://x.com/{user}/status/{post_id}"
    else:
        source = f"https://x.com/i/web/status/{post_id}"
    return post_id, source


def _entity_value(entry: Any) -> dict:
    if isinstance(entry, dict):
        value = entry.get("value")
        if isinstance(value, dict):
            return value
        return entry
    return {}


def _entity_map(content: dict) -> dict[str, dict]:
    """兼容 FxTwitter 的两种 entityMap：列表（自带 key）和字典。"""
    entries = content.get("entityMap") or {}
    if isinstance(entries, list):
        return {
            str(entry.get("key", index)): _entity_value(entry)
            for index, entry in enumerate(entries)
        }
    if isinstance(entries, dict):
        return {str(key): _entity_value(value) for key, value in entries.items()}
    return {}


def _article_media_index(article: dict) -> dict[str, str]:
    index: dict[str, str] = {}
    for media in article.get("media_entities") or []:
        if not isinstance(media, dict):
            continue
        info = media.get("media_info") or {}
        url = _first_url(info)
        if not url:
            continue
        for key in ("media_id", "media_key", "id"):
            value = media.get(key)
            if value is not None:
                index.setdefault(str(value), url)
    return index


def _first_url(container: dict) -> str:
    for key in _MEDIA_URL_KEYS:
        value = container.get(key)
        if isinstance(value, str) and value.startswith("https://"):
            return value
    return ""


def _entity_media_urls(entity: dict, media_index: dict[str, str]) -> Iterator[str]:
    data = entity.get("data") or {}
    items = data.get("mediaItems") or data.get("media_items") or []
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in _MEDIA_ID_KEYS:
            value = item.get(key)
            if value is None:
                continue
            url = media_index.get(str(value))
            if url:
                yield url
                break


def _status_media_urls(post: dict) -> list[str]:
    media = post.get("media")
    items: list = []
    if isinstance(media, dict):
        # all 是接口给出的原始顺序，photos/videos 只是分桶。
        items = list(media.get("all") or [])
        if not items:
            items = [*(media.get("photos") or []), *(media.get("videos") or [])]
    elif isinstance(media, list):
        items = media

    urls: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("type") not in (None, "photo"):
            continue
        info = item.get("media_info") or {}
        url = _first_url(item) or _first_url(info)
        if url:
            urls.append(url)
    return urls


def _image_markdown(url: str) -> str:
    return f"![]({url})"


def _article_body(article: dict) -> tuple[str, list[str]]:
    content = article.get("content") or {}
    entities = _entity_map(content)
    media_index = _article_media_index(article)

    paragraphs: list[tuple[str, str]] = []
    images: list[str] = []
    seen: set[str] = set()

    for block in content.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        line = block.get("text") or ""
        if kind == "atomic":
            for reference in block.get("entityRanges") or []:
                entity = entities.get(str(reference.get("key")))
                if not entity:
                    continue
                entity_type = entity.get("type")
                data = entity.get("data") or {}
                if entity_type == "MARKDOWN":
                    markdown = (data.get("markdown") or "").strip()
                    if markdown:
                        paragraphs.append(("atomic", markdown))
                elif entity_type == "MEDIA":
                    for url in _entity_media_urls(entity, media_index):
                        if url in seen:
                            continue
                        seen.add(url)
                        images.append(url)
                        paragraphs.append(("media", _image_markdown(url)))
        elif str(line).strip():
            paragraphs.append((str(kind), _BLOCK_PREFIXES.get(str(kind), "") + str(line)))

    body = ""
    previous = None
    for kind, paragraph in paragraphs:
        if not paragraph.strip():
            continue
        same_list = kind == previous and kind in _LIST_KINDS
        body += ("\n" if same_list else "\n\n") + paragraph
        previous = kind
    return body.strip(), images


def build_document(payload: dict, post_id: str, source_url: str) -> dict:
    """把接口响应变成完整的 Markdown 文档与元数据。"""
    post = payload.get("status") or payload.get("tweet") or {}
    if not isinstance(post, dict) or str(post.get("id")) != str(post_id):
        raise ValueError("接口未返回与链接匹配的帖子")

    article = post.get("article")
    images: list[str] = []
    if isinstance(article, dict):
        title = (article.get("title") or "X 长文").strip() or "X 长文"
        body, images = _article_body(article)
        if not body:
            raise ValueError("接口未返回文章正文，无法导出")
    else:
        title = "X 帖子"
        text = str(post.get("text") or "").strip()
        images = _status_media_urls(post)
        blocks = [text] if text else []
        blocks.extend(_image_markdown(url) for url in images)
        body = "\n\n".join(blocks)
        if not body:
            raise ValueError("接口未返回正文")

    author = post.get("author") or {}
    screen_name = author.get("screen_name") or ""
    metadata = [f"[原文]({source_url})"]
    if screen_name:
        metadata.append(f"@{screen_name}")
    created_at = str(post.get("created_at") or "")
    if created_at:
        metadata.append(created_at)

    markdown = f"# {title}\n\n{' · '.join(metadata)}\n\n{body}\n"
    return {
        "title": title,
        "author": screen_name,
        "created_at": created_at,
        "source_url": source_url,
        "text": markdown,
        "images": images,
        "char_count": len(markdown),
    }


def render(payload: dict, post_id: str, source: str) -> str:
    return build_document(payload, post_id, source)["text"]


def fetch_payload(post_id: str, timeout: float = TIMEOUT_SECONDS) -> dict:
    """请求 FxTwitter 接口，所有失败都转成中文 ValueError。"""
    request = Request(
        API_URL.format(post_id=post_id),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as error:
        raise ValueError(_http_error_message(error.code)) from error
    except TimeoutError as error:
        raise ValueError(f"请求 X 接口超时（{int(timeout)} 秒），请稍后重试") from error
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise ValueError(f"请求 X 接口超时（{int(timeout)} 秒），请稍后重试") from error
        raise ValueError(f"网络请求失败：{error.reason}") from error
    except OSError as error:
        raise ValueError(f"网络请求失败：{error}") from error

    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("X 接口返回内容无法解析") from error
    if not isinstance(payload, dict):
        raise ValueError("X 接口返回内容无法解析")

    code = payload.get("code")
    if code not in (None, 200):
        raise ValueError(_api_code_message(code))
    return payload


def _http_error_message(code: int) -> str:
    if code in (400, 404):
        return "帖子不存在或不可访问（可能已删除、受保护或链接有误）"
    if code in (401, 403):
        return "帖子不可访问（可能受保护或需要登录）"
    if code == 429:
        return "请求过于频繁，请稍后重试"
    return f"X 接口返回 HTTP {code}"


def _api_code_message(code: Any) -> str:
    if code in (400, 404):
        return "帖子不存在或不可访问（可能已删除、受保护或链接有误）"
    if code in (401, 403):
        return "帖子不可访问（可能受保护或需要登录）"
    return f"X 接口返回错误码 {code}"
