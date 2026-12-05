"""image.ocr：把图片交给本机 infomcp 做 OCR（macOS Vision），返回纯文本产物。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_INFOMCP = Path("/Users/sanselbot/Desktop/mcp-collection/info-mcp/.venv/bin/infomcp")


class OcrError(Exception):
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
    raise OcrError("未找到 infomcp 可执行文件，请在 run.py 的 DEFAULT_INFOMCP 里配置绝对路径。")


def ocr(request: dict) -> dict:
    image = request["files"]["image"]
    if not Path(image).is_file():
        raise OcrError("找不到图片文件，请重新上传后再试。")

    output = Path(request["output_dir"])
    output.mkdir(parents=True, exist_ok=True)

    command = [str(infomcp_bin()), "run", image, "--kind", "image", "--json"]
    try:
        completed = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240,
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError("图片识别超时，请换一张更小的图片。") from exc
    except OSError as exc:
        raise OcrError("无法启动 infomcp，请检查工具依赖与路径。") from exc

    if completed.returncode != 0:
        raise OcrError("图片识别失败，请确认图片可正常打开。")

    line = ""
    for line in reversed((completed.stdout or "").strip().splitlines()):
        if line.strip().startswith("{"):
            break
    try:
        result = json.loads(line)
    except ValueError as exc:
        raise OcrError("识别工具没有返回可解析的结果。") from exc

    if result.get("state") != "done":
        raise OcrError(result.get("error") or "图片识别未完成，请重试。")

    text = (result.get("text") or "").strip()
    lines = [row for row in text.splitlines() if row.strip()]
    payload = text if text else "没有识别到文字。"

    (output / "text.txt").write_text(payload + "\n", encoding="utf-8")
    return {
        "output": {"char_count": len(text), "line_count": len(lines)},
        "artifacts": {"text": "text.txt"},
    }


if __name__ == "__main__":
    try:
        response = ocr(json.load(sys.stdin))
    except OcrError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(response, ensure_ascii=False))
