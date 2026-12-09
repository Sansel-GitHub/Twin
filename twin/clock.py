"""统一的 UTC 时间。

数据库里一律存 naive UTC，展示层再转本地时区；四个模块各写一遍同样的
`replace(tzinfo=None)` 只会让时区约定慢慢分叉。
"""

from datetime import datetime, timezone


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
