"""跨模块共用的文本规则：链接提取与逐字稿时间戳。

这两个正则在内容管理、聊天附件、入库和飞书收件里各写过一遍，
规则一旦不一致，同一条消息在不同入口就会被识别成不同东西。
"""

import re

URL_PATTERN = re.compile(r"https?://[^\s\u3000<>\"'）)】]+")
TIMESTAMP_PATTERN = re.compile(r"^\s*\[[0-9:.]+\s*-\s*[0-9:.]+\]\s*", re.MULTILINE)


def extract_url(text: str) -> str:
    match = URL_PATTERN.search(text or "")
    return match.group(0) if match else ""


def strip_timestamps(text: str) -> str:
    return TIMESTAMP_PATTERN.sub("", text or "")


def clean_line(value: object) -> str:
    """外部接口的字段经常是 None/数字；统一成能直接拼进 Markdown 的一行字符串。"""
    return str(value or "").strip()
