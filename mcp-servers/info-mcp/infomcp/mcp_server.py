"""MCP stdio 服务。工具：process / submit / wait / result / list_jobs / cancel。

长任务策略：process 有 max_wait(默认55s) 上限，超时返回 task_id；
agent 用 wait(task_id, timeout) 长轮询，结果落盘，避免反复轮询与上下文膨胀。
"""

import logging
import sys
from typing import Optional

from .service import get_service

log = logging.getLogger("infomcp.mcp")


def build():
    from mcp.server.mcpserver import MCPServer

    svc = get_service()
    mcp = MCPServer("infomcp")

    @mcp.tool()
    def process(input: str, kind: str = "auto", language: str = "auto",
                cookies: Optional[str] = None, translate: bool = False,
                max_wait: int = 55) -> dict:
        """处理一个源并返回文字：本地音频/视频文件、B站/YouTube/抖音链接、或截图图片。
        kind: auto|audio|video|url|image；language: auto|zh|en|ja|ko|yue。
        translate=True 时若内容是外文会自动翻成中文（附 translation 字段）。
        若 max_wait 秒内完成直接返回全文；否则返回 task_id，再用 wait(task_id) 取。"""
        return svc.process(input, kind, language, cookies, translate_=translate, max_wait=max_wait)

    @mcp.tool()
    def submit(input: str, kind: str = "auto", language: str = "auto",
               cookies: Optional[str] = None, translate: bool = False) -> dict:
        """提交转写/OCR 任务，立即返回 task_id（不阻塞）。长音频/长视频请用这个。
        translate=True 时外文自动翻成中文。"""
        jid = svc.submit(input, kind, language, cookies, translate_=translate)
        return {"task_id": jid, "state": "queued"}

    @mcp.tool()
    def wait(task_id: str, timeout: int = 120) -> dict:
        """长轮询等待任务，最多 timeout 秒。完成返回结果快照（含 text_path），
        未完成返回进行中状态与 progress（0~1）。"""
        return svc.wait(task_id, timeout=timeout)

    @mcp.tool()
    def result(task_id: str) -> dict:
        """取任务完整结果（含全文 text）。"""
        return svc.result(task_id)

    @mcp.tool()
    def list_jobs(limit: int = 20) -> list:
        """列出最近的任务。"""
        return svc.list(limit=limit)

    @mcp.tool()
    def cancel(task_id: str) -> dict:
        """取消一个排队中或进行中的任务。"""
        return svc.cancel(task_id)

    return mcp


def run():
    # 确保日志走 stderr，绝不污染 stdio 协议
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s", stream=sys.stderr)
    build().run()


def run_streamable_http(host="127.0.0.1", port=8766, path="/mcp"):
    """MCP over Streamable HTTP：Trae / 支持 URL 的远程客户端用这个（stdio 只能本机拉起）。"""
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s", stream=sys.stderr)
    log.info("infomcp MCP (streamable-http): http://%s:%s%s", host, port, path)
    build().run(transport="streamable-http", host=host, port=port, streamable_http_path=path)


if __name__ == "__main__":
    run()
