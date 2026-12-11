"""从公开抖音视频提取音轨，并在本机转写。"""

import logging
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from yt_dlp.utils import DownloadError

from .engine import asr, audio, douyin, download

log = logging.getLogger("douyin-mcp")
mcp = MCPServer("douyin-mcp")


@mcp.tool()
def douyin_asr(share: str) -> dict:
    """接受抖音视频短链、作品页链接或整段分享文案，返回原始转写 text。"""
    url = download.normalize_media_url(share.strip())
    try:
        parts = urlsplit(url)
        valid = parts.scheme == "https" and parts.hostname in douyin.PAGE_HOSTS
    except ValueError:
        valid = False
    if not valid:
        return {"state": "error", "error": "请提供 HTTPS 抖音视频链接或含链接的分享文案"}

    try:
        with TemporaryDirectory(prefix="douyin-mcp-") as directory:
            work = Path(directory)
            wav = work / "audio16k.wav"
            try:
                media, _ = download.download_audio(url, work)
            except DownloadError:
                log.info("直接下载失败，改用 Chrome 公开播放器")
                douyin.extract_wav(url, wav)
            else:
                audio.extract_wav(media, wav)
            transcript = asr.transcribe(wav)
    except (OSError, RuntimeError, ValueError) as exc:
        return {"state": "error", "error": str(exc)}

    return {
        "state": "done",
        "source": "asr",
        "text": transcript["text"],
        "language": transcript["language"],
        "duration_sec": transcript["duration_sec"],
    }


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
