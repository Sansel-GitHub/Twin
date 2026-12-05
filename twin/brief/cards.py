"""结构卡：把"一条内容为什么有效"变成可复用的一组约束。

两条硬规则（PRD v0.3 §7）：

1. **只出约束，不出范文**。范文会让模型连腔带调一起学，约束不会。
2. **对标原文永不进入简报**。`benchmark` 的任何片段都不允许出现在写作上下文里，
   只允许出现在撞句检查里。

首版两张卡来自本人已发布样本的归纳，`status=candidate`——按 PRD 规定，
没有实测数据的卡不能进 `active`，只能当假设用。
"""

from __future__ import annotations

import json

from sqlalchemy import select

from twin.models import StructureCard

# 卡一：代价叙事。来自《我的故事》12 篇的标题与结构共性
# （年份 + 具体金额 + 反常识转折 + 降维收尾）。
STORY_CARD = {
    "slug": "own-story-cost",
    "name": "代价叙事（故事线）",
    "source_kind": "own",
    "platform": "douyin",
    "duration_sec": 90,
    "word_count": 450,
    "hook_type": "结果前置",
    "hook_text": "2022年，老板看完我所有视频后，给了我18.8万",
    "beats": 5,
    "evidence_types": ["本人真实经历", "具体金额", "具体年份"],
    "ending_type": "降维",
    "hypothesis": "具体金额 + 反常识转折能让人停下来；降维收尾让个人经历变成群体处境。",
}

# 卡二：反常识断言。来自口播稿里唯一一条接近爆款结构的开场（06-品牌营销）。
STANCE_CARD = {
    "slug": "own-stance-contrarian",
    "name": "反常识断言（观点线）",
    "source_kind": "own",
    "platform": "douyin",
    "duration_sec": 90,
    "word_count": 450,
    "hook_type": "反常识断言",
    "hook_text": "战略不是奇门巧技",
    "beats": 5,
    "evidence_types": ["本人判断", "可查事实", "生活类比"],
    "ending_type": "回响",
    "hypothesis": "先否定一个流行说法，再给出自己的定义，能在前 3 秒建立权威。",
}

# 卡三：教学型。主力内容形态——观众带走一个能用的东西，才会收藏和关注。
# 区别于故事型：故事让人看完就走，方法让人留下来。
TEACH_CARD = {
    "slug": "own-teach-method",
    "name": "教学型（方法线）",
    "source_kind": "own",
    "platform": "douyin",
    "duration_sec": 90,
    "word_count": 450,
    "hook_type": "错误点名",
    "hook_text": "",
    "beats": 5,
    "evidence_types": ["公共可验证案例", "本人反证一句", "具体动作"],
    "ending_type": "行动",
    "hypothesis": "先点名一个具体做法错在哪，再给三件可执行的事，观众会收藏关注。"
                  "本人经历只当一句反证，不占主线。",
}

SEEDS = (STORY_CARD, STANCE_CARD, TEACH_CARD)


def ensure_seed_cards(session) -> int:
    """幂等写入两张种子卡。返回新建数量。"""
    created = 0
    for seed in SEEDS:
        exists = session.scalars(
            select(StructureCard).where(StructureCard.slug == seed["slug"]).limit(1)
        ).first()
        if exists:
            continue
        session.add(StructureCard(
            slug=seed["slug"],
            name=seed["name"],
            source_kind=seed["source_kind"],
            platform=seed["platform"],
            duration_sec=seed["duration_sec"],
            word_count=seed["word_count"],
            hook_type=seed["hook_type"],
            hook_text=seed["hook_text"],
            beats=seed["beats"],
            evidence_types=json.dumps(seed["evidence_types"], ensure_ascii=False),
            ending_type=seed["ending_type"],
            hypothesis=seed["hypothesis"],
            status="candidate",
        ))
        created += 1
    session.commit()
    return created


CARD_SLUGS = {
    "story": "own-story-cost",
    "stance": "own-stance-contrarian",
    "teach": "own-teach-method",
}


def pick_card(session, prefer: str) -> StructureCard:
    """prefer = story | stance | teach。找不到时退回任意一张。"""
    slug = CARD_SLUGS.get(prefer, CARD_SLUGS["stance"])
    card = session.scalars(
        select(StructureCard).where(StructureCard.slug == slug).limit(1)
    ).first()
    if card is None:
        card = session.scalars(select(StructureCard).limit(1)).first()
    if card is None:
        raise RuntimeError("没有可用结构卡，先运行 ensure_seed_cards()")
    return card


def constraints(card: StructureCard) -> list:
    """把结构卡翻译成给写作 agent 的硬约束。**不放范文**，只放形状。"""
    evidence = "、".join(json.loads(card.evidence_types or "[]")) or "本人真实经历"
    hook_rules = {
        "反常识断言": "开头必须是一句反常识断言，≤18 字，不许用问句，不许铺垫背景",
        "结果前置": "开头先抛结果和数字，再回头讲过程；第一句必须含一个具体金额或年份",
        "身份点名": "开头直接点名一个具体身份（如「做包装的」），再说他遇到的困境",
        "错误点名": "开头直接指出一个具体做法错在哪，不许用「很多人不知道」「90%的人」这类空转",
        "冲突悬念": "开头抛一个未解的矛盾，不许马上解释",
    }
    ending_rules = {
        "降维": "结尾要把具体事件升到一个更大的处境，落到读者身上，不总结、不喊口号",
        "回响": "结尾回扣开头那句话，但含义要变一次，形成闭环",
        "反转": "结尾要推翻正文中间给出的那个结论，并说明为什么",
        "号召": "结尾给一个具体到能立刻做的动作，不许说「关注我」",
    }
    if card.slug == "own-teach-method":
        return [
            hook_rules["错误点名"],
            "90 秒只讲一件讲透。另外两件最多各给一句，作为系列预告，不许展开",
            "全片 %d 个节拍：错误 → 原因 → 三件可执行的事 → 一句本人反证 → 收尾" % card.beats,
            "每件事必须能让人明天就用，不许出现「要重视」「要建立」这类空话",
            "案例必须是公共可验证的（别人真能刷到），不许拿自己的无名客户举例",
            "本人经历只占一句，用来承认「我也犯过」，不许展开成故事",
            "结尾给一个具体动作，或一句能被截出来转发的话",
            "字数 %d 字 ±10%%，约 %d 分钟口播" % (card.word_count, max(1, card.duration_sec // 60)),
        ]
    return [
        hook_rules.get(card.hook_type, "开头前 3 秒必须有一个具体事实，不许自我介绍"),
        "全片 %d 个节拍，第 2 拍必须出现代价或损失" % card.beats,
        "证据只用这几类：%s。不许出现「某某说过」「研究表明」" % evidence,
        ending_rules.get(card.ending_type, "结尾给一句能被单独截出来转发的话"),
        "字数 %d 字 ±10%%，约 %d 分钟口播" % (card.word_count, max(1, card.duration_sec // 60)),
        "每一处用到我的材料，必须在句末用 [1][2] 标出对应的证据编号",
    ]
