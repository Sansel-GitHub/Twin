"""语料导入：目录 → 清洗 → 分块 → 本地向量化 → SQLite + Qdrant。

三条约束（PRD v0.3）：

1. **目录即标签**。一级目录名映射到 `source`（来源）与 `kind`（性质），
   用户不需要填任何表单。
2. **幂等**。同一份内容重复导入不会产生重复文档或重复向量。
3. **只用本地模型**。向量化走 `TWIN_LOCAL_MODEL_BASE_URL`，全程不出网。

`Item` 承担 corpus_doc 的角色，`Chunk` 承担 corpus_chunk。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from qdrant_client.models import PointIdsList, PointStruct
from sqlalchemy import delete, select

from twin import db as db_module
from twin.config import Settings
from twin.corpus.text import (char_count, chunk_by_heading, chunk_text,
                              clean_markdown, embed_input)
from twin.gateway import GatewayClient
from twin.knowledge import NAMESPACES, KnowledgeStore
from twin.models import Chunk, Item

logger = logging.getLogger("twin.corpus")

# 目录名 → (来源, 性质)。按路径从深到浅匹配，第一个命中生效。
# 前三个覆盖"语料实验"现状，其余是 PRD v0.3 §4.2 的目标结构。
LAYOUT: List[Tuple[str, str, str]] = [
    ("我的判断", "me", "stance"),
    ("判断", "me", "stance"),
    ("我的故事", "me", "story"),
    ("故事", "me", "story"),
    ("随笔", "me", "story"),
    ("品牌通识口播稿", "me", "fact"),
    ("口播", "me", "fact"),
    ("品牌建构书籍卡片", "method", "fact"),
    ("方法论", "method", "fact"),
    ("划线", "books", "fact"),
    ("读书", "books", "fact"),
    ("对标", "benchmark", "fact"),
    ("benchmark", "benchmark", "fact"),
]

# 命中这些词的目录默认不出本机（PRD v0.3 §4.1 的唯一一条隐私规则）
LOCAL_ONLY_HINTS = ("客户", "报价", "私密", "未公开", "合同")

SOURCE_ORDER = ("me", "method", "books", "benchmark")
DOC_SUFFIXES = (".md", ".markdown", ".txt")


def classify(path: Path) -> Tuple[str, str, str]:
    """返回 (source, kind, permission)。匹配不到时退回 me/fact 并告警。"""
    parts = [part for part in path.parts]
    for part in reversed(parts[:-1]):
        for name, source, kind in LAYOUT:
            if part == name:
                return source, kind, _permission(parts)
    return "me", "fact", _permission(parts)


def _permission(parts: List[str]) -> str:
    joined = "/".join(parts)
    return "local" if any(hint in joined for hint in LOCAL_ONLY_HINTS) else "cloud"


@dataclass
class DocPlan:
    path: Path
    title: str
    source: str
    kind: str
    permission: str
    text: str
    chunks: List[str]

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.text.encode("utf-8")).hexdigest()

    @property
    def chars(self) -> int:
        return char_count(self.text)


@dataclass
class Report:
    files: int = 0
    docs_new: int = 0
    docs_duplicate: int = 0
    chunks_new: int = 0
    chunks_duplicate: int = 0
    chars: int = 0
    failed: List[Tuple[str, str]] = field(default_factory=list)
    by_group: Dict[str, Dict[str, int]] = field(default_factory=dict)

    def add_group(self, source: str, kind: str, chunks: int, chars: int) -> None:
        key = "%s/%s" % (source, kind)
        bucket = self.by_group.setdefault(key, {"docs": 0, "chunks": 0, "chars": 0})
        bucket["docs"] += 1
        bucket["chunks"] += chunks
        bucket["chars"] += chars


def openai_root(url: str) -> str:
    """GatewayClient 自己拼 /v1/xxx，所以 base_url 不能带 /v1 后缀。"""
    url = url.rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


class CorpusImporter:
    def __init__(
        self,
        settings: Settings,
        embed_model: str,
        dry_run: bool = False,
        batch_size: int = 16,
    ) -> None:
        self.settings = settings
        self.embed_model = embed_model
        self.dry_run = dry_run
        self.batch_size = batch_size
        self.knowledge = KnowledgeStore(settings.qdrant_path, enabled=not dry_run)
        self._gateway: Optional[GatewayClient] = None

    @property
    def gateway(self) -> GatewayClient:
        if self._gateway is None:
            self._gateway = GatewayClient(
                openai_root(self.settings.local_model_base_url),
                self.settings.local_model_api_key,
                timeout=180.0,
            )
        return self._gateway

    async def close(self) -> None:
        if self._gateway is not None:
            await self._gateway.close()
        self.knowledge.close()

    # ---------- 扫描 ----------

    def scan(self, root: Path, limit: Optional[int] = None) -> List[DocPlan]:
        if not root.is_dir():
            raise NotADirectoryError("语料目录不存在：%s" % root)
        plans: List[DocPlan] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in DOC_SUFFIXES:
                continue
            if any(part.startswith(".") for part in path.parts):
                continue
            raw = path.read_text(encoding="utf-8", errors="ignore")
            text = clean_markdown(raw)
            if char_count(text) < 40:
                logger.info("跳过（正文过短）：%s", path)
                continue
            source, kind, permission = classify(path)
            chunks = chunk_by_heading(text) if kind == "stance" else chunk_text(text)
            plans.append(DocPlan(
                path=path,
                title=_title(path, text),
                source=source,
                kind=kind,
                permission=permission,
                text=text,
                chunks=chunks,
            ))
            if limit and len(plans) >= limit:
                break
        return plans

    # ---------- 入库 ----------

    async def run(self, root: Path, limit: Optional[int] = None,
                  reindex: bool = False) -> Report:
        if reindex and not self.dry_run:
            removed = self.purge(root)
            if removed:
                logger.info("已清除 %d 篇旧文档，准备重建索引", removed)
        plans = self.scan(root, limit=limit)
        report = Report(files=len(plans))
        if not self.dry_run:
            self.knowledge.ensure_namespaces()

        session_factory = db_module.SessionLocal
        if session_factory is None:
            raise RuntimeError("init_engine() 必须先调用")

        for plan in plans:
            try:
                await self._import_one(plan, report, session_factory)
            except Exception as exc:  # 单篇失败不影响整体
                logger.exception("导入失败：%s", plan.path)
                report.failed.append((str(plan.path), str(exc)))
        return report

    def purge(self, root: Path) -> int:
        """删除该目录下已入库的文档、分块与向量，供 --reindex 重建。"""
        prefix = str(root.expanduser().resolve()) + "/"
        session_factory = db_module.SessionLocal
        if session_factory is None:
            raise RuntimeError("init_engine() 必须先调用")
        removed = 0
        with session_factory() as session:
            items = session.scalars(
                select(Item).where(Item.source_url.startswith(prefix))
            ).all()
            for item in items:
                point_ids = [row.point_id for row in session.scalars(
                    select(Chunk).where(Chunk.item_id == item.id)
                ).all() if row.point_id]
                if point_ids:
                    self.knowledge.client.delete(
                        collection_name=NAMESPACES[item.namespace],
                        points_selector=PointIdsList(points=point_ids),
                    )
                session.execute(delete(Chunk).where(Chunk.item_id == item.id))
                session.delete(item)
                removed += 1
            session.commit()
        return removed

    async def _import_one(self, plan: DocPlan, report: Report, session_factory) -> None:
        with session_factory() as session:
            existing = session.scalars(
                select(Item).where(Item.content_hash == plan.digest).limit(1)
            ).first()

        if existing is not None:
            report.docs_duplicate += 1
            logger.info("跳过重复文档：%s", plan.path)
            return

        vectors = await self._embed(plan) if not self.dry_run else []
        point_ids = [_point_id(self.embed_model, chunk) for chunk in plan.chunks]

        if self.dry_run:
            report.docs_new += 1
            report.chunks_new += len(plan.chunks)
            report.chars += plan.chars
            report.add_group(plan.source, plan.kind, len(plan.chunks), plan.chars)
            return

        with session_factory() as session:
            item = Item(
                kind=plan.kind,
                namespace=plan.source,
                title=plan.title,
                source=_source_tag(plan.path),
                source_url=str(plan.path),
                status="indexed",
                content_hash=plan.digest,
                meta_json=json.dumps({
                    "chars": plan.chars,
                    "chunks": len(plan.chunks),
                    "permission": plan.permission,
                    "embed_model": self.embed_model,
                }, ensure_ascii=False),
            )
            session.add(item)
            session.flush()

            rows = []
            for ordinal, (chunk, vector, point_id) in enumerate(
                zip(plan.chunks, vectors, point_ids)
            ):
                rows.append(Chunk(
                    item_id=item.id,
                    ordinal=ordinal,
                    text=chunk,
                    content_hash=_point_id("", chunk),
                    char_count=char_count(chunk),
                    embedding_model=self.embed_model,
                    point_id=point_id,
                ))
            session.add_all(rows)
            session.commit()

        self.knowledge.client.upsert(
            collection_name=NAMESPACES[plan.source],
            points=[
                PointStruct(
                    id=point_id,
                    vector=vector,
                    payload={
                        "text": chunk,
                        "item_id": item.id,
                        "title": plan.title,
                        "source": plan.source,
                        "kind": plan.kind,
                        "permission": plan.permission,
                        "ordinal": ordinal,
                        "path": str(plan.path),
                    },
                )
                for ordinal, (chunk, vector, point_id) in enumerate(
                    zip(plan.chunks, vectors, point_ids)
                )
            ],
        )

        report.docs_new += 1
        report.chunks_new += len(plan.chunks)
        report.chars += plan.chars
        report.add_group(plan.source, plan.kind, len(plan.chunks), plan.chars)

    async def _embed(self, plan: DocPlan) -> List[List[float]]:
        inputs = [embed_input(plan.title, chunk) for chunk in plan.chunks]
        vectors: List[List[float]] = []
        for start in range(0, len(inputs), self.batch_size):
            vectors.extend(
                await self.gateway.embed(self.embed_model, inputs[start:start + self.batch_size])
            )
        if len(vectors) != len(plan.chunks):
            raise RuntimeError("向量数量与分块数量不一致：%d vs %d"
                               % (len(vectors), len(plan.chunks)))
        return vectors


def _title(path: Path, text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip() or path.stem
        if stripped:
            break
    return path.stem


def _source_tag(path: Path) -> str:
    return "corpus"


def _point_id(model: str, text: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "%s:%s" % (model, text)).hex
