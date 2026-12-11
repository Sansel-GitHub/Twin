import os
import shutil
from pathlib import Path

# 项目根目录
REPO_DIR = Path(__file__).resolve().parent.parent


def _path(env: str, default: Path) -> Path:
    val = os.environ.get(env)
    return Path(val).expanduser() if val else default


MODEL_DIR = _path("DOUYIN_MCP_MODEL_DIR", _path("SENSEVOICE_MODEL_DIR", REPO_DIR / "models"))


def _model_dirs():
    """本目录没有模型时，复用同级 info-mcp 下载好的那一份（合并进 Twin 后的默认布局）。"""
    yield MODEL_DIR
    sibling = REPO_DIR.parent / "info-mcp" / "models"
    if sibling != MODEL_DIR:
        yield sibling


CHUNK_SECONDS = 30
NUM_THREADS = min(4, os.cpu_count() or 2)


def find_ffmpeg() -> str:
    """定位 ffmpeg：环境变量 → PATH → 常见 Homebrew 路径。"""
    env = os.environ.get("DOUYIN_MCP_FFMPEG") or os.environ.get("SENSEVOICE_FFMPEG")
    if env and Path(env).exists():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if Path(cand).exists():
            return cand
    raise RuntimeError("找不到 ffmpeg。请 `brew install ffmpeg`，或设置环境变量 DOUYIN_MCP_FFMPEG=/path/to/ffmpeg")


def find_model() -> tuple[Path, Path]:
    """返回 (model.onnx 或 int8, tokens.txt)。优先 int8。"""
    candidates = []
    for root in _model_dirs():
        for d in root.glob("**/"):
            for name in ("model.int8.onnx", "model.onnx"):
                m = d / name
                if m.is_file() and (d / "tokens.txt").is_file():
                    candidates.append((0 if name == "model.int8.onnx" else 1, m, d / "tokens.txt"))
    if not candidates:
        raise RuntimeError(
            f"在 {MODEL_DIR} 或其同级 info-mcp/models 未找到 SenseVoice 模型（需要 model.onnx/model.int8.onnx + tokens.txt）。"
            "请参阅 README 配置模型。"
        )
    candidates.sort(key=lambda x: x[0])
    _, model, tokens = candidates[0]
    return model, tokens
