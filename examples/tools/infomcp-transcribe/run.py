"""audio.transcribe 的 infomcp 实现。

Twin 用 sys.executable 启动本文件，并通过 stdin 传入一次请求。这里不自己解码音频，
而是调用本机 infomcp CLI（SenseVoice + macOS 本地推理），再把结果落成 Twin 要的产物。

可配置：把下面的 DEFAULT_INFOMCP 改成你机器上的路径；Twin 会过滤环境变量，
所以 INFOMCP_BIN 只在本机手动调试时生效，正式运行以常量或 PATH 为准。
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
    media = request["files"]["media"]
    if not Path(media).is_file():
        raise TranscribeError("找不到录音文件，请重新上传后再试。")

    output = Path(request["output_dir"])
    output.mkdir(parents=True, exist_ok=True)
    options = request.get("input") or {}
    language = options.get("language") or "auto"
    if language not in LANGS:
        language = "auto"
    want_timestamps = bool(options.get("timestamps", True))

    command = [str(infomcp_bin()), "run", media, "--json", "--language", language]
    try:
        completed = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3300,
        )
    except subprocess.TimeoutExpired as exc:
        raise TranscribeError("转写超时，请把长录音拆成更短的片段再试。") from exc
    except OSError as exc:
        raise TranscribeError("无法启动 infomcp，请检查工具依赖与路径。") from exc

    if completed.returncode != 0:
        raise TranscribeError("本机转写失败，请确认 infomcp 可用（详情见 Twin 日志）。")

    line = ""
    for line in reversed((completed.stdout or "").strip().splitlines()):
        if line.strip().startswith("{"):
            break
    try:
        result = json.loads(line)
    except ValueError as exc:
        raise TranscribeError("转写工具没有返回可解析的结果。") from exc

    if result.get("state") != "done":
        raise TranscribeError(result.get("error") or "转写未完成，请重试。")

    segments = []
    text_path = result.get("text_path")
    if text_path:
        # infomcp 把分段写到逐字稿旁边的 segments.json；没有就退回无时间戳模式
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

    if not lines:
        lines = ["未识别到人声。"]
        segment_count = 0
    else:
        segment_count = len(lines)

    (output / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    artifacts = {"transcript": "transcript.txt"}
    if want_timestamps:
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
