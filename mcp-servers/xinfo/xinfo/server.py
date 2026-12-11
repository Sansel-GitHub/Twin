"""xinfo 的 stdio MCP 服务。"""

from __future__ import annotations

import logging
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer

from .article import build_document, extract_post, fetch_payload

log = logging.getLogger("xinfo")
mcp = MCPServer("xinfo")


@mcp.tool()
def x_article(share: str) -> dict[str, Any]:
    """接受 X/Twitter 帖子链接或整段分享文案，返回带图片的 Markdown 全文。"""
    try:
        post_id, source_url = extract_post(share)
        payload = fetch_payload(post_id)
        document = build_document(payload, post_id, source_url)
    except ValueError as error:
        return {"state": "error", "error": str(error)}
    except Exception as error:  # 协议层不该看到 traceback，日志留在 stderr。
        log.exception("x_article 未预期失败")
        return {"state": "error", "error": f"导出失败：{error}"}

    return {
        "state": "done",
        "title": document["title"],
        "author": document["author"],
        "created_at": document["created_at"],
        "source_url": document["source_url"],
        "text": document["text"],
        "images": document["images"],
        "char_count": document["char_count"],
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
