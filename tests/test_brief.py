from twin.brief.assembler import parse_stance
from twin.brief.cards import constraints
from twin.brief.profile import DEFAULT_PROFILE, load_profile


SAMPLE_STANCE = """## S8 咨询卖的是判断，执行可以很便宜

品牌咨询卖的不是设计，也不是方案，是判断。执行是可以很便宜的；判断不行。

- 主题：咨询
- 确立：2026-12-05
- 来源：本人访谈原话
- 状态：已确认"""


def test_parse_stance_strips_metadata():
    parsed = parse_stance(SAMPLE_STANCE)
    assert parsed is not None
    ident, title, body = parsed
    assert ident == "S8"
    assert title == "咨询卖的是判断，执行可以很便宜"
    assert "品牌咨询卖的不是设计" in body
    assert "状态" not in body
    assert "确立" not in body


def test_parse_stance_rejects_text_without_heading():
    assert parse_stance("一段没有编号的普通正文。") is None
    assert parse_stance("## 没有编号的小节\n\n正文") is None


class FakeCard:
    slug = "fake"
    hook_type = "反常识断言"
    beats = 5
    ending_type = "降维"
    word_count = 450
    duration_sec = 90
    status = "candidate"
    hypothesis = "测试用"
    evidence_types = '["本人真实经历"]'


def test_constraints_are_rules_not_examples():
    rules = constraints(FakeCard())
    joined = " ".join(rules)
    assert "反常识断言" in joined
    assert "≤18 字" in joined
    assert "5 个节拍" in joined
    assert "450 字" in joined
    # 约束不许带范文：不出现引号包裹的示例句
    assert "参考" not in joined


def test_profile_is_created_on_first_load(tmp_path):
    text = load_profile(tmp_path)
    assert "禁用表达" in text
    assert (tmp_path / "profile.md").is_file()
    assert text == DEFAULT_PROFILE.strip()


# ---------- 装配器集成测试 ----------

import pytest

from twin import db as db_module
from twin.brief.assembler import BriefAssembler


class FakeReader:
    """记录被查询的来源，用于验证 benchmark 从未进入写作上下文。"""

    def __init__(self, stance_score=0.72):
        self.stance_score = stance_score
        self.queried = []

    async def search(self, query, sources, kinds=None, limit=3):
        self.queried.extend(sources)
        payloads = []
        if "me" in sources and kinds == ["stance"]:
            payloads.append({
                "text": SAMPLE_STANCE, "path": "me/判断/行业观.md",
                "kind": "stance", "title": "行业观", "_source": "me",
                "_score": self.stance_score,
            })
        if kinds == ["story", "fact"]:
            for source in sources:
                payloads.append({
                    "text": "2022年，老板看完我所有视频后，给了我18.8万。",
                    "path": "%s/x.md" % source, "kind": "story",
                    "title": "sample", "_source": source, "_score": 0.6,
                })
        return payloads


@pytest.mark.asyncio
async def test_assembler_never_touches_benchmark(settings):
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    reader = FakeReader()
    assembler = BriefAssembler(settings, reader, db_module.SessionLocal)

    result = await assembler.assemble("咨询为什么贵", save=True)

    assert "benchmark" not in reader.queried
    assert result.stance_ids == ["S8"]
    assert result.evidence_count > 0
    assert "## 1. 任务" in result.markdown
    assert "## 3. 我的立场" in result.markdown
    assert "## 5. 结构约束" in result.markdown
    assert "S8" in result.markdown
    assert result.warnings == []


@pytest.mark.asyncio
async def test_assembler_warns_when_stance_is_weak(settings):
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    reader = FakeReader(stance_score=0.31)
    assembler = BriefAssembler(settings, reader, db_module.SessionLocal)

    result = await assembler.assemble("怎么给脐橙取名字", save=False)

    assert result.warnings, "匹配度低时必须给出警告，不能装作有判断"
    assert "匹配度偏低" in result.warnings[0] or "没有与这个选题相关" in result.warnings[0]
    assert result.card_slug == "own-story-cost", "没有可用判断时应退回故事线结构"


@pytest.mark.asyncio
async def test_assembler_persists_brief_and_file(settings):
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    assembler = BriefAssembler(settings, FakeReader(), db_module.SessionLocal)

    result = await assembler.assemble("咨询为什么贵", save=True)

    from sqlalchemy import select
    from twin.models import Brief, StructureCard

    with db_module.SessionLocal() as session:
        brief = session.scalars(select(Brief)).one()
        cards = session.scalars(select(StructureCard)).all()
    assert brief.topic == "咨询为什么贵"
    assert brief.content == result.markdown
    assert len(cards) == 3, "三张种子卡必须幂等写入"
    assert {card.slug for card in cards} == {
        "own-story-cost", "own-stance-contrarian", "own-teach-method"}
    assert all(card.status == "candidate" for card in cards)


@pytest.mark.asyncio
async def test_assembler_does_not_pad_with_irrelevant_stances(settings):
    """低于阈值的判断必须丢弃，不能拿不相干的判断充数。"""
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    reader = FakeReader(stance_score=0.38)
    assembler = BriefAssembler(settings, reader, db_module.SessionLocal)

    result = await assembler.assemble("怎么给一款脐橙做包装", save=False)

    assert result.stance_ids == [], "低相关度判断不许进入简报"
    assert "没有与这个选题相关的判断" in " ".join(result.warnings)


@pytest.mark.asyncio
async def test_evidence_is_deduped_by_document(settings):
    """同一篇文档的多个 chunk 不能重复占用证据位。"""
    db_module.init_engine(settings.db_url)
    db_module.create_all()

    class DupReader(FakeReader):
        async def search(self, query, sources, kinds=None, limit=3):
            if kinds == ["stanza"]:
                return []
            return [{
                "text": "同一篇的两个片段。", "path": "same.md", "kind": "story",
                "title": "same", "_source": sources[0], "_score": 0.6 - index * 0.01,
            } for index in range(2)]

    assembler = BriefAssembler(settings, DupReader(), db_module.SessionLocal)
    result = await assembler.assemble("测试去重", save=False)
    assert result.evidence_count == 1, "同一文档应只保留一条证据"
