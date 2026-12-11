"""URL → 音频 / 字幕（B站、YouTube、抖音等），基于 yt-dlp。B站/YouTube 优先取现有字幕。"""

import json
import logging
import re
from pathlib import Path

log = logging.getLogger("infomcp.download")


def platform_of(url: str) -> str:
    u = url.lower()
    if "bilibili.com" in u or "b23.tv" in u:
        return "bilibili"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "douyin.com" in u or "iesdouyin.com" in u:
        return "douyin"
    return "generic"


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


def try_subtitles(url: str, workdir: Path, cookies=None):
    """尝试下载现有字幕（含自动字幕），成功返回纯文本，否则 None。"""
    import yt_dlp

    subdir = Path(workdir) / "subs"
    subdir.mkdir(parents=True, exist_ok=True)
    opts = _opts(workdir, cookies, {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": ["zh-Hans", "zh-Hant", "zh-CN", "zh", "en"],
        "subtitlesformat": "vtt/srt/best",
        "outtmpl": str(subdir / "sub.%(ext)s"),
    })
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as exc:
        log.warning("字幕下载失败：%s", exc)
        return None

    for f in sorted(subdir.iterdir()):
        if f.suffix in (".vtt", ".srt"):
            text = _parse_vtt_srt(f.read_text(encoding="utf-8", errors="ignore"))
            if text.strip():
                return text
        elif f.suffix in (".json", ".json3"):
            text = _parse_json_caption(f)
            if text.strip():
                return text
    return None


def download_audio(url: str, workdir: Path, cookies=None) -> tuple[Path, dict]:
    """下载最佳音频轨，返回 (音频文件路径, info)。"""
    import yt_dlp

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    opts = _opts(workdir, cookies, {"format": "bestaudio/best"})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    for f in sorted(workdir.glob("src.*")):
        if f.suffix != ".part":
            return f, info
    raise RuntimeError("下载失败：未找到音频文件（可能需要登录 cookie）")


_TS = re.compile(r"\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}\s*-->")


def _parse_vtt_srt(content: str) -> str:
    out = []
    for line in content.splitlines():
        s = line.strip()
        if not s or "-->" in s or _TS.match(s):
            continue
        if s.isdigit() or s.upper().startswith("WEBVTT") or s.startswith("NOTE") or s.startswith("Kind:"):
            continue
        out.append(s)
    # 去重相邻重复（自动字幕常见滚动重复）
    dedup = []
    for s in out:
        if not dedup or dedup[-1] != s:
            dedup.append(s)
    return "".join(dedup)


def _parse_json_caption(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return ""
    # B站字幕格式：{"body":[{"content":"..."}]}
    if isinstance(data, dict) and isinstance(data.get("body"), list):
        return "".join(str(item.get("content", "")) for item in data["body"])
    # YouTube json3：{"events":[{"segs":[{"utf8":"..."}]}]}
    if isinstance(data, dict) and isinstance(data.get("events"), list):
        buf = []
        for ev in data["events"]:
            for seg in ev.get("segs", []) or []:
                buf.append(seg.get("utf8", ""))
        return "".join(buf).replace("\n", "")
    return ""
