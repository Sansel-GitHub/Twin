"""跨通道命令词表。

飞书和网页对同一句话要有同样的判断，否则用户会以为「功能坏了」。
这里只放识别规则与网页端文案；飞书的收件箱动作仍留在 feishu 适配器里。
"""

from typing import Optional

RESET_COMMANDS = {"/新对话", "/清空", "/重置", "/reset", "/new", "/clear", "新对话", "清空上下文"}
HELP_COMMANDS = {"/帮助", "/help", "/?"}

WEB_HELP = (
    "网页端能做的：\n"
    "• 直接说话 → 本地模型对话（离线，不花 token）\n"
    "• 贴链接（B站/YouTube/抖音/X）→ 先在本机转写或解析，再回答\n"
    "• 传图片 → 提取文字；传音视频 → 转写\n"
    "• 左侧「新对话」开新会话，「停止」中断生成\n"
    "• /帮助 → 再看这份说明\n"
    "飞书的收件箱命令（/草稿、/原创、/文档）在网页端没有对应入口。"
)

WEB_RESET_HINT = "网页端每个会话是独立的：点左上角「新对话」就会清空上下文，重新开始。"
WEB_UNKNOWN = ("网页端没有这个命令。发 /帮助 看能用的命令；"
               "飞书的收件箱命令（/草稿、/原创、/文档）只在飞书里有效。")


def is_command(text: str) -> bool:
    return (text or "").strip().startswith("/")


def is_help(text: str) -> bool:
    return (text or "").strip() in HELP_COMMANDS


def is_reset(text: str) -> bool:
    return (text or "").strip() in RESET_COMMANDS


def web_reply(text: str) -> Optional[str]:
    """网页端能直接回答的命令返回文案，其余（含普通消息）返回 None 交给模型。"""
    if not is_command(text):
        return None
    if is_help(text):
        return WEB_HELP
    if is_reset(text):
        return WEB_RESET_HINT
    return WEB_UNKNOWN
