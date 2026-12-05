"""media.transcribe_link：把视频链接交给本机 infomcp 下载并转写。

Twin 用 sys.executable 启动本文件，stdin 传入一次请求。infomcp 自己处理平台差异
（B站/YouTube 先试字幕，否则 yt-dlp 下音频 + SenseVoice），这里只做参数与产物转换。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_INFOMCP = Path("/Users/sanselbot/Desktop/mcp-collection/info-mcp/.venv/bin/infomcp")
LANGS = {"auto", "zh", "en", "ja", "ko", "yue"}


class TranscribeError(Exception):
    pass


def infomcp_bin() -> Path:
    candidates = []
    if os.environ.get("INFOMCP_BIN"):
        candidates.append(Path(os.environ["INFOMCP_BIN"]).expanduser())
    candidates.append(DEFAULT_INFOMCP)
    found = shutil.which("infomcp")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise TranscribeError("未找到 infomcp 可执行文件，请在 run.py 的 DEFAULT_INFOMCP 里配置绝对路径。")


def transcribe(request: dict) -> dict:
    options = request.get("input") or {}
    url = (options.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise TranscribeError("这条消息里没有可下载的链接。")

    output = Path(request["output_dir"])
    output.mkdir(parents=True, exist_ok=True)
    language = options.get("language") or "auto"
    if language not in LANGS:
        language = "auto"
    want_timestamps = bool(options.get("timestamps", True))

    command = [str(infomcp_bin()), "run", url, "--json", "--language", language]
    try:
        completed = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3300,
        )
    except subprocess.TimeoutExpired as exc:
        raise TranscribeError("链接处理超时，请换更短的视频或稍后重试。") from exc
    except OSError as exc:
        raise TranscribeError("无法启动 infomcp，请检查工具依赖与路径。") from exc

    if completed.returncode != 0:
        raise TranscribeError("链接下载或转写失败（可能需要登录 cookie，或链接已失效）。")

    line = ""
    for line in reversed((completed.stdout or "").strip().splitlines()):
        if line.strip().startswith("{"):
            break
    try:
        result = json.loads(line)
    except ValueError as exc:
        raise TranscribeError("转写工具没有返回可解析的结果。") from exc

    if result.get("state") != "done":
        raise TranscribeError(result.get("error") or "链接转写未完成，请重试。")

    segments = []
    text_path = result.get("text_path")
    if text_path:
        segment_file = Path(text_path).with_name("segments.json")
        if segment_file.is_file():
            try:
                segments = json.loads(segment_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                segments = []

    lines = []
    for segment in segments:
        text = (segment.get("text") or "").strip()
        if not text:
            continue
        if want_timestamps:
            lines.append(f"[{segment.get('start')} - {segment.get('end')}] {text}")
        else:
            lines.append(text)
    if not lines and (result.get("text") or "").strip():
        lines = [result["text"].strip()]
    if not lines:
        lines = ["未识别到人声。"]
        segment_count = 0
    else:
        segment_count = len(segments) if segments else 1

    (output / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    artifacts = {"transcript": "transcript.txt"}
    if want_timestamps and segments:
        (output / "segments.json").write_text(
            json.dumps(segments, ensure_ascii=False), encoding="utf-8")
        artifacts["timestamps"] = "segments.json"

    return {
        "output": {
            "language": result.get("language") or language,
            "duration_seconds": float(result.get("duration_sec") or 0.0),
            "segment_count": segment_count,
        },
        "artifacts": artifacts,
    }


if __name__ == "__main__":
    try:
        response = transcribe(json.load(sys.stdin))
    except TranscribeError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(response, ensure_ascii=False))
