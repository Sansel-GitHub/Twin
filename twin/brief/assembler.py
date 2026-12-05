"""装配写作简报。

Twin 不写稿，它装配上下文。这份简报是 Twin 的核心产物：

- 检索来的证据（带出处）
- 我的历史立场（防自相矛盾）
- 结构卡的硬约束（不是范文）
- 红线与语言习惯

**红线之一：`benchmark` 的任何片段都不进入简报。** 对标只提供结构，不提供文字。
这条在 `_search_evidence` 里用断言兜住，改代码时会被测出来。
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from uuid import NAMESPACE_URL, uuid5

from twin.brief.cards import constraints, ensure_seed_cards, pick_card
from twin.brief.profile import load_profile
from twin.config import Settings
from twin.gateway import GatewayClient
from twin.knowledge import NAMESPACES, KnowledgeStore
from twin.models import Brief

# 允许进入写作上下文的来源。benchmark 永远不在这个集合里。
WRITABLE_SOURCES = ("me", "method", "books")

GOAL_TEXT = {
    "reach": "让第一次看到我的人停下滑动",
    "trust": "让看过的人相信我是真的做过这些事",
    "convert": "让有需求的人想找我聊一次",
}

DESCRIPTION = {
    "reach": "拉新",
    "trust": "信任",
    "convert": "转化",
}

STANCE_FLOOR = 0.50

HEAD_LINE = re.compile(r"^##\s*(S\d+)\s+(.+)$", re.M)
META_LINE = re.compile(r"^-\s*(主题|确立|来源|印证|状态|机制|后果)[：:]")


@dataclass
class StanceItem:
    ident: str
    title: str
    body: str
    path: str
    score: float


@dataclass
class Evidence:
    rank: int
    source: str
    kind: str
    title: str
    path: str
    text: str
    score: float


@dataclass
class Assembled:
    topic: str
    markdown: str
    stance_ids: List[str]
    evidence_count: int
    card_slug: str
    stance_top_score: float
    warnings: List[str] = field(default_factory=list)


def parse_stance(text: str) -> Optional[tuple]:
    """从 chunk 文本里剥出 (编号, 标题, 判断正文)。元信息行丢弃。"""
    match = HEAD_LINE.search(text)
    if not match:
        return None
    body_lines = []
    started = False
    for line in text[match.end():].splitlines():
        stripped = line.strip()
        if not stripped:
            started = True
            continue
        if META_LINE.match(stripped):
            continue
        if not started:
            continue
        body_lines.append(stripped)
    body = "\n".join(body_lines).strip()
    if not body:
        return None
    return match.group(1), match.group(2).strip(), body


class QdrantReader:
    """检索器。只吃本地向量，不调用任何云端模型。"""

    def __init__(self, settings: Settings, embed_model: str = "") -> None:
        self.settings = settings
        self.embed_model = embed_model or settings.local_embed_model
        self.knowledge = KnowledgeStore(settings.qdrant_path)
        self._gateway = GatewayClient(
            _openai_root(settings.local_model_base_url),
            settings.local_model_api_key,
            timeout=120.0,
        )

    async def close(self) -> None:
        await self._gateway.close()
        self.knowledge.close()

    async def search(
        self,
        query: str,
        sources: Sequence[str],
        kinds: Optional[Sequence[str]] = None,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        vector = (await self._gateway.embed(self.embed_model, [query]))[0]
        results: List[Dict[str, Any]] = []
        for source in sources:
            if source not in NAMESPACES:
                raise ValueError("unknown source: %s" % source)
            if not self.knowledge.client.collection_exists(NAMESPACES[source]):
                continue
            query_filter = None
            if kinds:
                from qdrant_client.models import FieldCondition, Filter, MatchAny

                query_filter = Filter(must=[
                    FieldCondition(key="kind", match=MatchAny(any=list(kinds)))
                ])
            points = self.knowledge.client.query_points(
                collection_name=NAMESPACES[source],
                query=vector,
                limit=limit,
                query_filter=query_filter,
            ).points
            for point in points:
                payload = dict(point.payload or {})
                payload["_source"] = source
                payload["_score"] = float(point.score)
                results.append(payload)
        return results


def _plain_excerpt(text: str, limit: int) -> str:
    """去掉块首重复的文档标题，并在句末截断，不要在句中断开。"""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    # markdown 标题在引文里没有意义，只留文字
    lines = [line[3:].strip() if line.startswith("## ") else line for line in lines]
    body = " ".join(lines).strip()
    if len(body) <= limit:
        return body
    window = body[:limit]
    cut = max(window.rfind("。"), window.rfind("！"), window.rfind("？"), window.rfind("；"))
    return (window[:cut + 1] if cut >= limit // 2 else window).strip() + "…"


def _openai_root(url: str) -> str:
    url = url.rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


class BriefAssembler:
    def __init__(self, settings: Settings, reader, session_factory) -> None:
        self.settings = settings
        self.reader = reader
        self.session_factory = session_factory

    async def assemble(
        self,
        topic: str,
        goal_level: str = "trust",
        platform: str = "douyin",
        stance_limit: int = 3,
        evidence_per_source: int = 2,
        save: bool = True,
        content_type: str = "auto",
    ) -> Assembled:
        if goal_level not in GOAL_TEXT:
            raise ValueError("goal_level 只能是 %s" % "/".join(GOAL_TEXT))
        topic = topic.strip()
        if not topic:
            raise ValueError("选题不能为空")

        stances, raw_stances = await self._search_stances(topic, stance_limit)
        evidence = await self._search_evidence(topic, evidence_per_source)
        top = stances[0].score if stances else 0.0
        if content_type == "auto":
            prefer = "stance" if top >= STANCE_FLOOR else "story"
        elif content_type in ("story", "stance", "teach"):
            prefer = content_type
        else:
            raise ValueError("content_type 只能是 auto / story / stance / teach")

        with self.session_factory() as session:
            ensure_seed_cards(session)
            card = pick_card(session, prefer)

        warnings = []
        if not stances:
            warnings.append("库里没有与这个选题相关的判断。这样写出来会像科普，不像你。"
                            "建议先往 me/判断/ 补 1–3 条。")
        elif top < STANCE_FLOOR:
            warnings.append("相关判断的匹配度偏低（最高 %.2f）。用之前先确认真的对题。" % top)

        markdown = self._render(
            topic=topic, goal_level=goal_level, platform=platform,
            stances=stances, evidence=evidence, card=card,
            warnings=warnings, raw_stance_hits=len(raw_stances),
        )

        assembled = Assembled(
            topic=topic,
            markdown=markdown,
            stance_ids=[s.ident for s in stances],
            evidence_count=len(evidence),
            card_slug=card.slug,
            stance_top_score=top,
            warnings=warnings,
        )
        if save:
            self._persist(assembled, goal_level, platform, card.id)
        return assembled

    async def _search_stances(self, topic: str, limit: int):
        raw = await self.reader.search(topic, ["me"], kinds=["stance"], limit=max(limit, 5))
        items: List[StanceItem] = []
        for payload in raw:
            parsed = parse_stance(payload.get("text") or "")
            if not parsed:
                continue
            ident, title, body = parsed
            if any(item.ident == ident for item in items):
                continue
            items.append(StanceItem(
                ident=ident, title=title, body=body,
                path=payload.get("path") or "", score=payload["_score"],
            ))
        # 不设"退回前几条"的兜底：宁可承认没有判断，也不能拿不相干的判断充数。
        passed = [item for item in items if item.score >= STANCE_FLOOR][:limit]
        return passed, raw

    async def _search_evidence(self, topic: str, per_source: int):
        collected: List[Evidence] = []
        for source in WRITABLE_SOURCES:
            assert source != "benchmark", "对标原文不允许进入写作上下文"
            # 多取一些再按文档去重：否则同一篇长文的多个 chunk 会吃掉整个来源的预算
            payloads = await self.reader.search(
                topic, [source], kinds=["story", "fact"], limit=max(per_source * 3, 6)
            )
            seen_paths = set()
            kept = 0
            for payload in payloads:
                path = payload.get("path") or ""
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                collected.append(Evidence(
                    rank=0,
                    source=source,
                    kind=payload.get("kind") or "",
                    title=payload.get("title") or "",
                    path=path,
                    text=(payload.get("text") or "").strip(),
                    score=payload["_score"],
                ))
                kept += 1
                if kept >= per_source:
                    break
        collected.sort(key=lambda item: item.score, reverse=True)
        # 同一篇文档全局只能出现一次，避免重复占用证据位
        seen = set()
        unique = []
        for item in collected:
            if item.path in seen:
                continue
            seen.add(item.path)
            unique.append(item)
        for index, item in enumerate(unique, start=1):
            item.rank = index
        return unique

    def _render(self, *, topic, goal_level, platform, stances, evidence, card,
                warnings, raw_stance_hits) -> str:
        profile = load_profile(self.settings.data_dir)
        lines: List[str] = []
        add = lines.append

        add("# 写作简报 · %s" % topic)
        add("")
        add("> 由 Twin 装配。用法：照着写，不要自由发挥第 3、5、6 节。")
        add("")
        add("## 1. 任务")
        add("")
        add("- 题目：%s" % topic)
        add("- 目标层级：%s（%s）" % (DESCRIPTION[goal_level], GOAL_TEXT[goal_level]))
        add("- 平台：%s" % platform)
        add("- 字数：%d 字 ±10%%" % card.word_count)
        add("- 时长：约 %d 秒" % card.duration_sec)
        add("")

        add("## 2. 我是谁")
        add("")
        for line in profile.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("# "):
                continue
            if stripped.startswith("## "):
                add("**%s**" % stripped[3:].strip())
                add("")
                continue
            add(line)
        add("")

        add("## 3. 我的立场（按你的历史判断，不许沉默改口）")
        add("")
        if stances:
            top_score = stances[0].score
            for item in stances:
                weak = "（较弱，用之前先确认对题）" if item.score < top_score - 0.12 else ""
                add("### %s %s%s" % (item.ident, item.title, weak))
                add("")
                add("> %s" % item.body.replace("\n", "\n> "))
                add("")
                add("出处：%s" % item.path)
                add("")
            add("**要求**：如果新稿的结论与以上任一条冲突，必须在正文里显式说明"
                "「我以前觉得……现在觉得……」，不许装作一直这么想。")
        else:
            add("（本选题没有对应判断。这本身就是信号：写之前先想清楚你站哪儿。）")
        add("")

        add("## 4. 可用证据（带编号，只许用这些和个人公共知识）")
        add("")
        add("**证据是弹药，不是清单。用不上就别用，不许为了用满编号硬塞。**")
        add("")
        if evidence:
            for item in evidence:
                add("### [%d] %s　（%s / %s）" % (item.rank, item.title, item.source, item.kind))
                add("")
                body = _plain_excerpt(item.text, 400)
                add("> %s" % body)
                add("")
                add("出处：%s" % item.path)
                add("")
        else:
            add("（没有检索到可用证据。这时不要编，直接告诉我要补什么材料。）")
        add("")

        add("## 5. 结构约束（结构卡 `%s`，只给形状，不给范文）" % card.slug)
        add("")
        for rule in constraints(card):
            add("- %s" % rule)
        add("")
        add("卡的状态：%s。假设：%s" % (card.status, card.hypothesis))
        add("")

        add("## %d. 红线" % (_section := 6))
        add("")
        for line in (
            "不模仿任何对标账号的原文、句式、口头禅。",
            "引用书籍必须标明书名与作者。",
            "不编造经历、数字、客户名。",
            "不写「作为 AI」「综上所述」「总的来说」。",
            "不代发、不代互动。",
        ):
            add("- %s" % line)
        add("")

        _section += 1
        if warnings:
            add("## %d. 警告" % _section)
            add("")
            for warning in warnings:
                add("- ⚠ %s" % warning)
            add("")
            _section += 1

        add("## %d. 交付" % _section)
        add("")
        add("返回一张三列表格，不要标题、不要额外解释：")
        add("")
        add("| 时间 | 口播 | 画面 / 配图 |")
        add("|---|---|---|")
        add("")
        add("- 「口播」写能直接念出来的句子，不要书面语。")
        add("- 「画面 / 配图」写具体拍什么、截什么图。看得出画面就写得出来，看不出就别写。")
        add("- 口播总字数按第 1 节。教学型可以到 3–4 字/秒，故事型 5 字/秒左右。")
        add("- 用到我的材料，在句末标 [1][2]；用到我的判断，标编号（如 S13）。")
        add("")
        return "\n".join(lines)

    def _persist(self, assembled: Assembled, goal_level: str, platform: str, card_id: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^\w\u4e00-\u9fa5]+", "-", assembled.topic)[:40].strip("-")
        folder = self.settings.data_dir / "briefs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("%s-%s.md" % (stamp, slug or "brief"))
        path.write_text(assembled.markdown, encoding="utf-8")

        with self.session_factory() as session:
            session.add(Brief(
                topic=assembled.topic,
                goal_level=goal_level,
                platform=platform,
                card_id=card_id,
                stance_ids=json.dumps(assembled.stance_ids, ensure_ascii=False),
                evidence_count=assembled.evidence_count,
                content=assembled.markdown,
                path=str(path),
            ))
            session.commit()
