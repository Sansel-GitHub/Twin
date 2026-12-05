from pathlib import Path

from twin.corpus.importer import classify
from twin.corpus.text import (char_count, chunk_by_heading, chunk_text,
                              clean_markdown, embed_input)


def test_clean_strips_frontmatter_and_markdown_noise():
    raw = (
        "---\ncreated: 2026-05-22\ntags:\n  - 品牌\n---\n"
        "# 品牌定位\n\n"
        "见 [原文](https://example.com/a)。\n"
        "![配图](local.png)\n"
        "<div>噪音</div>\n"
    )
    text = clean_markdown(raw)
    assert "created:" not in text
    assert "https://example.com" not in text
    assert "原文" in text
    assert "配图" in text
    assert "<div>" not in text
    assert text.startswith("# 品牌定位")


def test_clean_is_idempotent():
    raw = "---\na: 1\n---\n\n正文一段。\n\n\n\n正文二段。\n"
    once = clean_markdown(raw)
    assert clean_markdown(once) == once


def test_clean_keeps_spoken_fillers():
    # 口播转写里的填充词是口吻样本，不能被清洗掉
    raw = "呃，这个事儿啊，我觉得吧，就是这样的。"
    assert "呃" in clean_markdown(raw)
    assert "啊" in clean_markdown(raw)


def test_chunk_overlaps_between_adjacent_chunks():
    # 每个单元 20 字，块上限 200 → 相邻块应带 overlap=60 的尾部重叠
    sentence = "这是一句正好二十个字的测试句子啊。"
    text = "".join(sentence for _ in range(40))
    chunks = chunk_text(text, min_chars=100, max_chars=200, overlap=60)
    assert len(chunks) > 1
    assert all(len(chunk) <= 200 for chunk in chunks)
    assert chunks[0][-40:] in chunks[1][:80], "相邻块缺少重叠，跨块语义会被切断"


def test_chunk_keeps_short_text_whole():
    text = "# 标题\n\n只有一句话，但没到最小长度。"
    chunks = chunk_text(text, min_chars=400, max_chars=800)
    assert len(chunks) == 1
    assert chunks[0].strip() == text.strip()


def test_chunk_rejects_bad_bounds():
    for bad in ((0, 100), (200, 100)):
        try:
            chunk_text("内容", min_chars=bad[0], max_chars=bad[1])
        except ValueError:
            continue
        raise AssertionError("应当抛出 ValueError: %r" % (bad,))


def test_embed_input_prefixes_title():
    assert embed_input("品牌定位", "正文").startswith("品牌定位\n")
    assert embed_input("", "正文") == "正文"


def test_char_count_ignores_whitespace():
    assert char_count("a b\nc") == 3


def test_classify_maps_current_folders():
    cases = {
        "语料实验/我的故事/2014年.md": ("me", "story", "cloud"),
        "语料实验/品牌通识口播稿/03-定位.md": ("me", "fact", "cloud"),
        "语料实验/品牌建构书籍卡片/心法篇/品牌定位.md": ("method", "fact", "cloud"),
        "语料实验/me/判断/护城河.md": ("me", "stance", "cloud"),
        "语料实验/对标/李尚龙-001.md": ("benchmark", "fact", "cloud"),
        "语料实验/客户材料/报价单.md": ("me", "fact", "local"),
    }
    for raw, expected in cases.items():
        assert classify(Path(raw)) == expected, raw


def test_classify_unknown_folder_falls_back_to_me_fact():
    assert classify(Path("随手的/杂项.md")) == ("me", "fact", "cloud")


def test_chunk_by_heading_splits_one_stance_per_chunk():
    text = (
        "> 这是元信息，不入库\n\n"
        "## S1 定位是战略的缓存\n\n定位是战略的缓存。\n\n- 状态：已确认\n\n"
        "## S2 品牌资产是接口\n\n用户只认接口。\n\n- 状态：已确认\n\n"
        "## 待确认\n\n- S1 的措辞要不要改？\n"
    )
    chunks = chunk_by_heading(text)
    assert len(chunks) == 2
    assert chunks[0].startswith("## S1")
    assert chunks[1].startswith("## S2")
    # 元信息与待确认小节都不能进检索
    joined = "".join(chunks)
    assert "元信息" not in joined
    assert "措辞要不要改" not in joined


def test_chunk_by_heading_keeps_single_heading_whole():
    text = "## S1 只有一条\n\n正文。\n"
    assert chunk_by_heading(text) == ["## S1 只有一条\n\n正文。"]
