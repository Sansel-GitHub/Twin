"""把草稿初稿发布到外部文档系统。

飞书云文档只是当前的第一个实现：调用方只依赖 `Publisher` 协议，
将来换自有内容系统时新增一个 Publisher 并改配置即可，不需要改调用方。
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from twin.content import ContentNotFound
from twin.drafts import DraftNotFound, DraftService
from twin.text import clean_line

PUBLISH_TARGETS = ("feishu_docs", "local")
logger = logging.getLogger(__name__)


class PublishError(Exception):
    """发布失败，消息可以直接给用户看。"""


class PublishUnavailable(PublishError):
    """当前配置不足以发布（缺凭据、缺目录、缺权限）。"""


@dataclass(frozen=True)
class DraftDocument:
    title: str
    markdown: str


@dataclass(frozen=True)
class PublishedDoc:
    provider: str
    url: str
    title: str
    doc_id: str = ""

    def public(self) -> dict:
        return {"provider": self.provider, "url": self.url, "title": self.title, "doc_id": self.doc_id}


RAW_OPEN = "<!-- raw -->"
RAW_CLOSE = "<!-- /raw -->"


def render_draft(item: dict, draft: dict, original_text: str = "") -> DraftDocument:
    """把一条草稿拆解渲染成可发布的 Markdown。

    原文整段附在最后：拿到的文档必须是能直接续写、改写的稿子，而不是一份评论。
    """
    result = draft.get("result") or {}
    creation = result.get("creation") or {}
    sparks = result.get("sparks") or []
    title = clean_line(creation.get("title")) or clean_line(item.get("title")) or "草稿初稿"

    lines = [f"# {title}", ""]
    hook = clean_line(creation.get("hook"))
    if hook:
        lines.extend([f"> {hook}", ""])
    summary = clean_line(result.get("summary"))
    if summary:
        lines.extend(["## 这段草稿值什么", summary, ""])

    if sparks:
        lines.append("## 闪光点")
        for index, spark in enumerate(sparks, start=1):
            point = clean_line(spark.get("point")) or f"闪光点 {index}"
            lines.append(f"### {index}. {point}")
            evidence = clean_line(spark.get("evidence"))
            if evidence:
                lines.append(f"- 原文证据：{evidence}")
            worth = clean_line(spark.get("why_worth"))
            if worth:
                lines.append(f"- 为什么值得做：{worth}")
            angle = clean_line(spark.get("angle"))
            if angle:
                lines.append(f"- 切口：{angle}")
            lines.append("")

    outline = creation.get("outline") or []
    if outline:
        lines.append("## 大纲")
        for index, part in enumerate(outline, start=1):
            section = clean_line(part.get("section")) or f"第 {index} 段"
            purpose = clean_line(part.get("purpose"))
            lines.append(f"{index}. **{section}**" + (f"：{purpose}" if purpose else ""))
        lines.append("")

    opening = clean_line(creation.get("opening"))
    if opening:
        lines.extend(["## 开头正文", opening, ""])

    source = f"来源：{clean_line(item.get('title')) or '未命名内容'}"
    url = clean_line(item.get("source_url"))
    if url:
        source += f"（{url}）"
    meta = ["---", "", f"- {source}"]
    skill = " ".join(part for part in [clean_line(draft.get("skill")),
                                       f"v{clean_line(draft.get('skill_version'))}" if draft.get("skill_version") else ""]
                     if part)
    if skill:
        meta.append(f"- 产出：{skill}")
    meta.append(f"- 生成时间：{datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M')}")
    lines.extend(meta)

    text = (original_text or "").strip()
    if text:
        lines.extend(["", "## 原文", "", RAW_OPEN, text, RAW_CLOSE])
    return DraftDocument(title=title, markdown="\n".join(lines).rstrip() + "\n")


class Publisher(Protocol):
    name: str

    def status(self) -> dict:
        ...

    async def publish(self, document: DraftDocument) -> PublishedDoc:
        ...


class LocalPublisher:
    """不依赖任何外部系统：写成本地 Markdown，自有内容系统就绪前的兜底。"""

    name = "local"

    def __init__(self, directory: Path):
        self.directory = directory

    def status(self) -> dict:
        return {"provider": self.name, "available": True, "detail": f"导出到 {self.directory}"}

    async def publish(self, document: DraftDocument) -> PublishedDoc:
        self.directory.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", document.title).strip("-")[:60] or "draft"
        path = self.directory / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{slug}.md"
        path.write_text(document.markdown, encoding="utf-8")
        return PublishedDoc(provider=self.name, url=str(path), title=document.title, doc_id=path.name)


# 飞书 docx 的 block_type 编号：2 文本、3-11 标题 1-9、12 无序列表、13 有序列表、15 引用。
# 这份映射没有在真实租户里验证过（发布需要 docx 权限），第一次发布时请核对渲染结果。
class Notifier(Protocol):
    async def send(self, text: str) -> None:
        ...


class AutoPublisher:
    """草稿拆解成功 → 自动发布 → 私聊告诉用户。任一步失败都只记日志。"""

    def __init__(self, service: "PublishService", notifier: Notifier, enabled: bool = True):
        self.service = service
        self.notifier = notifier
        self.enabled = enabled

    async def on_draft_ready(self, content_id: str) -> None:
        if not self.enabled or not self.service.status().get("available"):
            return
        try:
            published = await self.service.publish_content(content_id)
        except PublishError as exc:
            # 自动发布失败必须让用户知道；静默失败会让人以为草稿没生成。
            try:
                await self.notifier.send(
                    f"草稿初稿已生成，但发布失败：{str(exc)[:300]}\n可在内容页手动重试发布。")
            except Exception:
                logger.exception("could not notify publish failure for %s", content_id)
            return
        try:
            await self.notifier.send(f"草稿初稿已发布：{published['title']}\n{published['url']}")
        except Exception:
            logger.exception("could not notify published draft for %s", content_id)


class PublishService:
    """把「草稿初稿」交给当前发布目标；调用方只认识这一个入口。"""

    def __init__(self, drafts: DraftService, content, publisher: Publisher):
        self.drafts = drafts
        self.content = content
        self.publisher = publisher
        # 自动发布与手动 /文档 可能同时触发；按内容串行，避免同一份初稿建出两份文档。
        self._locks: dict = {}

    def status(self) -> dict:
        return self.publisher.status()

    async def publish_content(self, content_id: str, force: bool = False) -> dict:
        lock = self._locks.setdefault(content_id, asyncio.Lock())
        async with lock:
            return await self._publish_locked(content_id, force)

    async def _publish_locked(self, content_id: str, force: bool) -> dict:
        try:
            draft = self.drafts.get(content_id)
        except DraftNotFound as exc:
            raise PublishUnavailable(str(exc)) from exc
        if draft.get("status") != "succeeded" or not draft.get("result"):
            raise PublishUnavailable("这条内容还没有可发布的草稿初稿")
        if draft.get("published_url") and not force:
            # 同一份拆解只发布一次：重跑会在入队时清掉记录，手动强制发布可以传 force。
            creation = (draft.get("result") or {}).get("creation") or {}
            return {"provider": draft.get("published_provider") or self.publisher.name,
                    "url": draft["published_url"], "title": creation.get("title", ""), "doc_id": ""}
        item = self.content.get_item(content_id)
        original = self._original_text(content_id, item)
        published = await self.publisher.publish(render_draft(item, draft, original))
        self.drafts.mark_published(content_id, published.url, published.provider)
        return published.public()

    def _original_text(self, content_id: str, item: dict) -> str:
        try:
            return self.content.read_text(content_id)
        except (ContentNotFound, OSError) as exc:
            # 产物文件不在时，至少把预览留下，并说明这是节选。
            logger.warning("草稿原文不可读：%s（%s）", content_id, exc)
            preview = clean_line(item.get("preview"))
            return f"（原文文件不可读，以下是节选）\n{preview}" if preview else ""

    async def publish_latest(self) -> dict:
        latest = self.drafts.latest_result()
        if latest is None:
            raise PublishUnavailable("还没有拆解完成的草稿")
        return await self.publish_content(latest["content_id"])
