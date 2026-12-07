"""语料清洗与分块。纯函数，无 IO，方便单测。

设计取舍（PRD v0.3 §4.2）：

* 清洗只做"去格式噪音"，不做"改内容"。markdown 语法、图片链接、frontmatter
  是噪音；口语填充词（呃/啊）不是噪音，它是口吻样本，必须保留。
* 分块优先保留段落与句子边界，宁可块长不齐，也不切断句子。
* 向量化时把标题拼在正文前面（提升检索命中），但入库的正文不含标题。
"""

from __future__ import annotations

import re

FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)
HTML_TAG = re.compile(r"<[^<>]{1,200}>")
IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\ufeff]")
BLANK_LINES = re.compile(r"\n{3,}")
SPACES = re.compile(r"[ \t\u3000]{2,}")
SENTENCE_END = re.compile(r"(?<=[。！？；!?;\n])")


def clean_markdown(raw: str) -> str:
    """去掉格式噪音，保留可读正文。幂等。"""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = ZERO_WIDTH.sub("", text)
    text = FRONTMATTER.sub("", text, count=1)
    text = IMAGE.sub(lambda m: "[图片: %s]" % m.group(1) if m.group(1).strip() else "", text)
    text = LINK.sub(r"\1", text)
    text = HTML_TAG.sub("", text)
    text = SPACES.sub(" ", text)
    text = BLANK_LINES.sub("\n\n", text)
    return text.strip()


def _units(text: str, max_chars: int) -> list:
    """切成"不可再分"的单元。

    整段保留原文的段落分隔（`\\n\\n`），超长段才拆成句子。
    单元自带分隔符，拼接时直接 "".join，段落结构因此不会被打平。
    """
    units = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if len(block) <= max_chars:
            units.append(block + "\n\n")
            continue
        for piece in SENTENCE_END.split(block):
            piece = piece.strip()
            if piece:
                units.append(piece)
    return units


def chunk_text(
    text: str,
    min_chars: int = 400,
    max_chars: int = 800,
    overlap: int = 50,
) -> list:
    """把正文切成 min_chars~max_chars 的块，块间重叠约 overlap 字。"""
    if min_chars <= 0 or max_chars < min_chars:
        raise ValueError("需要 0 < min_chars <= max_chars")
    units = _units(text, max_chars)
    if not units:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for unit in units:
        if current and current_len + len(unit) > max_chars and current_len >= min_chars:
            chunks.append("".join(current).strip())
            tail: list[str] = []
            tail_len = 0
            for previous in reversed(current):
                if tail_len + len(previous) > overlap:
                    break
                tail.insert(0, previous)
                tail_len += len(previous)
            current, current_len = tail, tail_len
        current.append(unit)
        current_len += len(unit)

    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk.strip()]


HEADING = re.compile(r"(?m)^(?=## )")
STANCE_HEAD = re.compile(r"^## S\d+\b")


def chunk_by_heading(text: str, min_chars: int = 400, max_chars: int = 800) -> list:
    """按 `## 标题` 切分，一条判断一块。

    适用 `stance`：一个文件里放多条判断时，按段落混切会把不同判断塞进同一块，
    检索精度直接下降。第一个标题之前的内容和「待确认」小节都是元信息，不入库。
    """
    sections = []
    for part in HEADING.split(text):
        part = part.strip()
        if part.startswith("## "):
            sections.append(part)

    # 文件里一旦出现「## S1」这类编号，只收编号小节。
    # 这样「待确认」「已删除」「内部一致性」这类元信息不会污染检索。
    numbered = [section for section in sections if STANCE_HEAD.match(section)]
    if numbered:
        sections = numbered
    else:
        sections = [s for s in sections if "待确认" not in s.split("\n", 1)[0]]

    chunks = []
    for section in sections:
        if len(section) <= max_chars:
            chunks.append(section)
        else:
            chunks.extend(chunk_text(section, min_chars=min_chars, max_chars=max_chars))
    return chunks


def embed_input(title: str, chunk: str) -> str:
    """向量化的输入：标题 + 正文。标题往往就是主题词，对召回帮助很大。"""
    title = (title or "").strip()
    return "%s\n%s" % (title, chunk) if title else chunk


def char_count(text: str) -> int:
    """去掉空白后计字，用于统计与 token 预算估算。"""
    return len(re.sub(r"\s+", "", text))
