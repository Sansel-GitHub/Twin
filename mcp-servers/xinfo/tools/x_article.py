#!/usr/bin/env python3
"""Export a public X post or Article to UTF-8 Markdown through FxEmbed."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 直接执行 tools/x_article.py 时，仓库根目录不在 sys.path，包无法导入。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xinfo.article import build_document, extract_post, fetch_payload  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("-o", "--output", type=Path, help="Markdown 文件路径")
    parser.add_argument("--input-json", type=Path, help="读取已保存的 FxEmbed 响应，无需联网")
    args = parser.parse_args()
    destination = None
    try:
        post_id, source = extract_post(args.url)
        if args.input_json:
            payload = json.loads(args.input_json.read_text(encoding="utf-8"))
        else:
            payload = fetch_payload(post_id)
        document = build_document(payload, post_id, source)
        destination = args.output or Path("exports") / f"{post_id}.md"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(document["text"], encoding="utf-8")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        parser.exit(1, f"导出失败：{error}\n")
    print(destination.resolve())


if __name__ == "__main__":
    main()
