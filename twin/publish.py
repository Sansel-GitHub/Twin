"""把草稿初稿发布到外部文档系统。

飞书云文档只是当前的第一个实现：调用方只依赖 `Publisher` 协议，
将来换自有内容系统时新增一个 Publisher 并改配置即可，不需要改调用方。
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol

from twin.drafts import DraftNotFound, DraftService
from twin.feishu.client import API, FeishuClient, FeishuError, response_data

PUBLISH_TARGETS = ("feishu_docs", "local")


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


def _line(value: object) -> str:
    return str(value or "").strip()


RAW_OPEN = "<!-- raw -->"
RAW_CLOSE = "<!-- /raw -->"


def render_draft(item: dict, draft: dict, original_text: str = "") -> DraftDocument:
    """把一条草稿拆解渲染成可发布的 Markdown。

    原文整段附在最后：拿到的文档必须是能直接续写、改写的稿子，而不是一份评论。
    """
    result = draft.get("result") or {}
    creation = result.get("creation") or {}
    sparks = result.get("sparks") or []
    title = _line(creation.get("title")) or _line(item.get("title")) or "草稿初稿"

    lines = [f"# {title}", ""]
    hook = _line(creation.get("hook"))
    if hook:
        lines.extend([f"> {hook}", ""])
    summary = _line(result.get("summary"))
    if summary:
        lines.extend(["## 这段草稿值什么", summary, ""])

    if sparks:
        lines.append("## 闪光点")
        for index, spark in enumerate(sparks, start=1):
            point = _line(spark.get("point")) or f"闪光点 {index}"
            lines.append(f"### {index}. {point}")
            evidence = _line(spark.get("evidence"))
            if evidence:
                lines.append(f"- 原文证据：{evidence}")
            worth = _line(spark.get("why_worth"))
            if worth:
                lines.append(f"- 为什么值得做：{worth}")
            angle = _line(spark.get("angle"))
            if angle:
                lines.append(f"- 切口：{angle}")
            lines.append("")

    outline = creation.get("outline") or []
    if outline:
        lines.append("## 大纲")
        for index, part in enumerate(outline, start=1):
            section = _line(part.get("section")) or f"第 {index} 段"
            purpose = _line(part.get("purpose"))
            lines.append(f"{index}. **{section}**" + (f"：{purpose}" if purpose else ""))
        lines.append("")

    opening = _line(creation.get("opening"))
    if opening:
        lines.extend(["## 开头正文", opening, ""])

    source = f"来源：{_line(item.get('title')) or '未命名内容'}"
    url = _line(item.get("source_url"))
    if url:
        source += f"（{url}）"
    meta = ["---", "", f"- {source}"]
    skill = " ".join(part for part in [_line(draft.get("skill")),
                                       f"v{_line(draft.get('skill_version'))}" if draft.get("skill_version") else ""]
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
def _block(kind: str, content: str) -> dict:
    element = {"text_run": {"content": content}}
    mapping = {
        "h1": (3, "heading1"), "h2": (4, "heading2"), "h3": (5, "heading3"),
        "bullet": (12, "bullet"), "ordered": (13, "ordered"), "quote": (15, "quote"),
    }
    block_type, key = mapping.get(kind, (2, "text"))
    return {"block_type": block_type, key: {"elements": [element], "style": {}}}


def to_blocks(markdown: str, limit: int = 1500) -> list:
    """把渲染好的 Markdown 拆成飞书文档块；只认标题、列表、引用、正文。"""
    blocks = []
    in_raw = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.strip() == RAW_OPEN:
            in_raw = True
            continue
        if line.strip() == RAW_CLOSE:
            in_raw = False
            continue
        if not line:
            continue
        if in_raw:
            for start in range(0, len(line), limit):
                blocks.append(_block("text", line[start:start + limit]))
            continue
        if line.strip() in {"---", "\\"}:
            continue
        stripped = line.strip().replace("**", "")
        kind = "text"
        if stripped.startswith("### "):
            kind, stripped = "h3", stripped[4:]
        elif stripped.startswith("## "):
            kind, stripped = "h2", stripped[3:]
        elif stripped.startswith("# "):
            kind, stripped = "h1", stripped[2:]
        elif stripped.startswith("> "):
            kind, stripped = "quote", stripped[2:]
        elif stripped.startswith("- "):
            kind, stripped = "bullet", stripped[2:]
        elif re.match(r"^\d+\. ", stripped):
            kind, stripped = "ordered", re.sub(r"^\d+\. ", "", stripped)
        for start in range(0, len(stripped), limit):
            blocks.append(_block(kind, stripped[start:start + limit]))
    return blocks


def blocks_for_document(document: DraftDocument) -> list:
    """首块若和文档标题重复就丢掉：飞书的页面块已经显示标题。"""
    blocks = to_blocks(document.markdown)
    if blocks and blocks[0]["block_type"] == 3:
        head = blocks[0]["heading1"]["elements"][0]["text_run"]["content"]
        if head.strip() == document.title.strip():
            blocks = blocks[1:]
    return blocks


class FeishuDocsPublisher:
    name = "feishu_docs"

    def __init__(self, client: Optional[FeishuClient], folder_token: str = "",
                 share_open_id: str = ""):
        self.client = client
        self.folder_token = folder_token
        self.share_open_id = share_open_id

    def status(self) -> dict:
        if self.client is None or not self.client.configured:
            return {"provider": self.name, "available": False,
                    "detail": "缺少 FEISHU_APP_ID / FEISHU_APP_SECRET"}
        where = "指定文件夹" if self.folder_token else "应用自己的云空间（建好后会把权限授给你）"
        return {"provider": self.name, "available": True, "detail": f"就绪，文档建在{where}"}

    async def publish(self, document: DraftDocument) -> PublishedDoc:
        status = self.status()
        if not status["available"]:
            raise PublishUnavailable(status["detail"])
        assert self.client is not None
        headers = await self.client.headers()
        body = {"title": document.title}
        if self.folder_token:
            body["folder_token"] = self.folder_token
        response = await self.client.http.post(f"{API}/docx/v1/documents", headers=headers, json=body)
        try:
            data = response_data(response, "飞书文档创建").get("data") or {}
        except FeishuError as exc:
            raise self._translate(exc) from exc
        document_id = _line((data.get("document") or {}).get("document_id"))
        if not document_id:
            raise PublishError("飞书没有返回 document_id，文档可能没有创建成功")

        blocks = blocks_for_document(document)
        for start in range(0, len(blocks), 40):
            response = await self.client.http.post(
                f"{API}/docx/v1/documents/{document_id}/blocks/{document_id}/children",
                headers=headers, json={"children": blocks[start:start + 40], "index": -1},
            )
            try:
                response_data(response, "飞书文档写入")
            except FeishuError as exc:
                raise self._translate(exc) from exc

        if self.share_open_id:
            response = await self.client.http.post(
                f"{API}/drive/v1/permissions/{document_id}/members",
                headers=headers, params={"type": "docx", "need_notification": "false"},
                json={"member_type": "openid", "member_id": self.share_open_id, "perm": "full_access"},
            )
            try:
                response_data(response, "飞书文档授权")
            except FeishuError as exc:
                raise self._translate(exc) from exc

        return PublishedDoc(provider=self.name, url=f"https://feishu.cn/docx/{document_id}",
                            title=document.title, doc_id=document_id)

    @staticmethod
    def _translate(exc: FeishuError) -> PublishError:
        message = str(exc)
        if "99991672" in message or "99991663" in message or "permission" in message.lower():
            return PublishUnavailable(
                "飞书应用缺少文档权限：需要 docx:document:create、docx:document、drive:drive 三类权限，"
                "并把云空间文件夹共享给应用。")
        return PublishError(message)


def build_publisher(settings, feishu_client: Optional[FeishuClient]) -> Publisher:
    """按配置选择发布目标；没配就退回本地导出，不把飞书写死在调用方。"""
    target = (getattr(settings, "publish_target", "") or "").strip()
    if not target:
        configured = feishu_client is not None and feishu_client.configured
        target = "feishu_docs" if configured else "local"
    if target == "local":
        return LocalPublisher(Path(settings.data_dir) / "exports")
    if target == "feishu_docs":
        return FeishuDocsPublisher(feishu_client, getattr(settings, "feishu_doc_folder_token", ""),
                                   getattr(settings, "feishu_owner_open_id", ""))
    raise PublishError(f"未知的发布目标：{target}（可选 {'、'.join(PUBLISH_TARGETS)}）")


class Notifier(Protocol):
    async def send(self, text: str) -> None:
        ...


class FeishuNotifier:
    def __init__(self, client: Optional[FeishuClient], open_id: str):
        self.client = client
        self.open_id = open_id

    async def send(self, text: str) -> None:
        if self.client is None or not self.client.configured or not self.open_id:
            return
        await self.client.send_text(self.open_id, text)


class AutoPublisher:
    """草稿拆解成功 → 自动发布 → 私聊告诉用户。任一步失败都只记日志。"""

    def __init__(self, service: "PublishService", notifier: Notifier, enabled: bool = True):
        self.service = service
        self.notifier = notifier
        self.enabled = enabled

    async def on_draft_ready(self, content_id: str) -> None:
        if not self.enabled or not self.service.status().get("available"):
            return
        published = await self.service.publish_content(content_id)
        await self.notifier.send(f"草稿初稿已发布：{published['title']}\n{published['url']}")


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
        except Exception:
            # 产物文件不在时，至少把预览留下，并说明这是节选。
            preview = _line(item.get("preview"))
            return f"（原文文件不可读，以下是节选）\n{preview}" if preview else ""

    async def publish_latest(self) -> dict:
        latest = self.drafts.latest_result()
        if latest is None:
            raise PublishUnavailable("还没有拆解完成的草稿")
        return await self.publish_content(latest["content_id"])
