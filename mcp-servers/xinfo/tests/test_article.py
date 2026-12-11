from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from xinfo.article import build_document, extract_post, render

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_extract_post_from_share_text():
    share = "这篇讲得很清楚 https://x.com/yangleiocx3/status/2129571386637136371?s=20 推荐看看"
    assert extract_post(share) == (
        "2129571386637136371",
        "https://x.com/yangleiocx3/status/2129571386637136371",
    )


def test_extract_post_unescapes_share_link():
    share = "复制打开 https\\://twitter.com/alice/status/1234567890123 查看"
    assert extract_post(share) == (
        "1234567890123",
        "https://x.com/alice/status/1234567890123",
    )


def test_extract_post_from_i_web_status():
    assert extract_post("https://x.com/i/web/status/42") == (
        "42",
        "https://x.com/i/web/status/42",
    )


def test_extract_post_rejects_non_x_link():
    with pytest.raises(ValueError, match="X 或 Twitter"):
        extract_post("https://example.com/alice/status/123")
    with pytest.raises(ValueError):
        extract_post("")


def test_atomic_media_rendered_in_position():
    payload = load_fixture("article.json")
    document = build_document(payload, "1001", "https://x.com/tester/status/1001")
    text = document["text"]

    assert document["title"] == "带图长文样例"
    assert document["author"] == "tester"
    assert document["char_count"] == len(text)
    assert document["images"] == [
        "https://pbs.twimg.com/media/fixture-9001.jpg",
        "https://pbs.twimg.com/media/fixture-9002.jpg",
    ]
    assert text.count("![") == 2
    assert "![](https://pbs.twimg.com/media/fixture-9001.jpg)" in text
    assert "![](https://pbs.twimg.com/media/fixture-9002.jpg)" in text

    lines = text.splitlines()
    assert lines.index("开头。") < lines.index(
        "![](https://pbs.twimg.com/media/fixture-9001.jpg)"
    )
    image_9001 = lines.index("![](https://pbs.twimg.com/media/fixture-9001.jpg)")
    assert image_9001 < lines.index("```")
    assert lines.index("中间。") < lines.index(
        "![](https://pbs.twimg.com/media/fixture-9002.jpg)"
    )
    assert "### 小结" in text


def test_atomic_media_deduplicated():
    payload = load_fixture("article.json")
    document = build_document(payload, "1001", "https://x.com/tester/status/1001")
    assert len(document["images"]) == len(set(document["images"])) == 2


def test_status_media_rendered_in_order():
    payload = load_fixture("status_media.json")
    document = build_document(payload, "2002", "https://x.com/tester/status/2002")
    text = document["text"]

    assert document["title"] == "X 帖子"
    assert document["images"] == [
        "https://pbs.twimg.com/media/status-one.jpg",
        "https://pbs.twimg.com/media/status-two.jpg",
    ]
    assert "两张图片的帖子。" in text
    assert text.index("![](https://pbs.twimg.com/media/status-one.jpg)") < text.index(
        "![](https://pbs.twimg.com/media/status-two.jpg)"
    )
    assert "status-video-thumb" not in text


def test_mismatched_post_id_rejected():
    payload = load_fixture("status_media.json")
    with pytest.raises(ValueError, match="匹配"):
        render(payload, "9999", "https://x.com/tester/status/9999")


def test_cli_input_json_writes_markdown(tmp_path: Path):
    payload = load_fixture("article.json")
    fixture = tmp_path / "payload.json"
    fixture.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "out" / "article.md"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "x_article.py"),
            "https://x.com/tester/status/1001",
            "--input-json",
            str(fixture),
            "-o",
            str(output),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )

    assert str(output.resolve()) == result.stdout.strip()
    markdown = output.read_text(encoding="utf-8")
    assert "![](https://pbs.twimg.com/media/fixture-9001.jpg)" in markdown
    assert markdown.startswith("# 带图长文样例")
