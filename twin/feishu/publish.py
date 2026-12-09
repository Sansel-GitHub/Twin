"""飞书云文档发布：把草稿初稿写成 docx 文档。

放在 feishu/ 下而不是 twin/publish.py：领域层只依赖 Publisher 协议，
换发布目标时不需要动领域代码，也让服务层不再反向依赖飞书适配器。
"""

import logging
import re
from pathlib import Path
from typing import Optional

from twin.feishu.client import API, FeishuClient, FeishuError, response_data
from twin.publish import (
    PUBLISH_TARGETS,
    RAW_CLOSE,
    RAW_OPEN,
    DraftDocument,
    LocalPublisher,
    PublishedDoc,
    Publisher,
    PublishError,
    PublishUnavailable,
)
from twin.text import clean_line

logger = logging.getLogger(__name__)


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
                 share_open_id: str = "", settings=None):
        self.client = client
        self._folder_token = folder_token
        self._share_open_id = share_open_id
        # 扫码接入会替换 owner，文件夹也可能换；发布时读 settings 而不是启动时的快照。
        self.settings = settings

    @property
    def folder_token(self) -> str:
        if self.settings is not None:
            return str(getattr(self.settings, "feishu_doc_folder_token", "") or "")
        return self._folder_token

    @property
    def share_open_id(self) -> str:
        if self.settings is not None:
            return str(getattr(self.settings, "feishu_owner_open_id", "") or "")
        return self._share_open_id

    def status(self) -> dict:
        if self.client is None or not self.client.configured:
            return {"provider": self.name, "available": False,
                    "detail": "还没有扫码接入飞书"}
        where = "指定文件夹" if self.folder_token else "应用自己的云空间（建好后会把权限授给你）"
        return {"provider": self.name, "available": True, "detail": f"就绪，文档建在{where}"}

    async def publish(self, document: DraftDocument) -> PublishedDoc:
        status = self.status()
        if not status["available"]:
            raise PublishUnavailable(status["detail"])
        assert self.client is not None
        headers = await self.client.headers()
        body = {"title": document.title}
        folder = self.folder_token
        if folder:
            body["folder_token"] = folder
        response = await self.client.http.post(f"{API}/docx/v1/documents", headers=headers, json=body)
        try:
            data = response_data(response, "飞书文档创建").get("data") or {}
        except FeishuError as exc:
            if not folder:
                raise self._translate(exc) from exc
            # 新扫码的应用默认拿不到旧应用被授权的文件夹；退回应用自己的云空间，至少把链接交出来。
            logger.warning("配置的飞书文件夹不可用，改在应用云空间创建：%s", exc)
            body.pop("folder_token", None)
            response = await self.client.http.post(f"{API}/docx/v1/documents", headers=headers, json=body)
            try:
                data = response_data(response, "飞书文档创建").get("data") or {}
            except FeishuError as retry_exc:
                raise self._translate(retry_exc) from retry_exc
        document_id = clean_line((data.get("document") or {}).get("document_id"))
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
        return FeishuDocsPublisher(feishu_client, settings=settings)
    raise PublishError(f"未知的发布目标：{target}（可选 {'、'.join(PUBLISH_TARGETS)}）")


class FeishuNotifier:
    def __init__(self, client: Optional[FeishuClient], open_id: str, settings=None):
        self.client = client
        self.open_id = open_id
        self.settings = settings

    async def send(self, text: str) -> None:
        open_id = str(getattr(self.settings, "feishu_owner_open_id", "") or "") if self.settings else self.open_id
        if self.client is None or not self.client.configured or not open_id:
            return
        await self.client.send_text(open_id, text)

