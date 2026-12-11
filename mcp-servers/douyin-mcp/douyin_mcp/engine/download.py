import logging
import re
from pathlib import Path

log = logging.getLogger("infomcp.download")


_DOUYIN_SHARE_URL = re.compile(
    r"""https?\\?://(?:[a-z0-9-]+\.)*(?:douyin|iesdouyin)\.com(?::\d+)?/[^\s<>"'，。！？；、）】]+""",
    re.IGNORECASE,
)


def normalize_media_url(value: str) -> str:
    """Extract a Douyin URL from app share text."""
    match = _DOUYIN_SHARE_URL.search(value)
    if match:
        return match.group().replace(r"\://", "://", 1)
    return value


class _YdlLogger:
    """把 yt-dlp 的日志导向 logging(stderr)，绝不写到 stdout（否则污染 MCP stdio / JSON）。"""

    def debug(self, msg):
        pass

    def info(self, msg):
        log.info(msg)

    def warning(self, msg):
        log.warning(msg)

    def error(self, msg):
        log.error(msg)


def _opts(workdir: Path, cookies, extra=None):
    o = {
        "outtmpl": str(workdir / "src.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "retries": 3,
        "logger": _YdlLogger(),
    }
    if cookies:
        o["cookiefile"] = cookies
    if extra:
        o.update(extra)
    return o


def download_audio(url: str, workdir: Path, cookies=None) -> tuple[Path, dict]:
    """下载最佳音频轨，返回 (音频文件路径, info)。"""
    import yt_dlp

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    url = normalize_media_url(url)
    opts = _opts(workdir, cookies, {"format": "bestaudio/best"})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    for f in sorted(workdir.glob("src.*")):
        if f.suffix != ".part":
            return f, info
    raise RuntimeError("下载失败：未找到音频文件（可能需要登录 cookie）")


_TS = re.compile(r"\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}\s*-->")
