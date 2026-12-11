"""集中配置。所有路径都动态解析，不写死用户名，便于拷到其他 Mac。"""

import os
import shutil
import sys
from pathlib import Path

# repo 根目录（infomcp/ 的上一级）
REPO_DIR = Path(__file__).resolve().parent.parent


def _data_root() -> Path:
    """仓库里跑就用仓库目录；pip 安装后写用户数据目录，绝不写 site-packages。"""
    if (REPO_DIR / "pyproject.toml").is_file():
        return REPO_DIR
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "infomcp"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "infomcp"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "infomcp"


def _path(env: str, default: Path) -> Path:
    val = os.environ.get(env)
    return Path(val).expanduser() if val else default


DATA_ROOT = _data_root()
MODEL_DIR = _path("INFOMCP_MODEL_DIR", _path("SENSEVOICE_MODEL_DIR", DATA_ROOT / "models"))
OUT_DIR = _path("INFOMCP_OUT_DIR", DATA_ROOT / "out")
DATA_DIR = _path("INFOMCP_DATA_DIR", DATA_ROOT / "data")
WORK_DIR = _path("INFOMCP_WORK_DIR", DATA_DIR / "work")
DB_PATH = _path("INFOMCP_DB", DATA_DIR / "infomcp.db")

CHUNK_SECONDS = float(os.environ.get("INFOMCP_CHUNK_SECONDS", "30"))
NUM_THREADS = int(os.environ.get("INFOMCP_THREADS", "0")) or min(4, os.cpu_count() or 2)
MAX_WORKERS = int(os.environ.get("INFOMCP_MAX_WORKERS", "2"))
OCR_LANGUAGES = os.environ.get("INFOMCP_OCR_LANGS", "zh-Hans,zh-Hant,en-US").split(",")

# 翻译：默认离线（CTranslate2 + Argos/OPUS-MT）；配置了 LLM 端点则可用大模型翻译（质量更高）
TRANSLATE_DIR = _path("INFOMCP_TRANSLATE_DIR", MODEL_DIR / "translate")
TRANSLATE_BACKEND = os.environ.get("INFOMCP_TRANSLATE_BACKEND", "auto")  # auto|offline|llm|none
LLM_BASE_URL = os.environ.get("INFOMCP_LLM_BASE_URL", "")   # OpenAI 兼容，如 http://localhost:11434/v1
LLM_API_KEY = os.environ.get("INFOMCP_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("INFOMCP_LLM_MODEL", "")
# 大模型翻译按句分块，避免长视频整篇一次请求（慢、且可能被端点超时截断）
LLM_CHUNK_CHARS = int(os.environ.get("INFOMCP_LLM_CHUNK_CHARS", "1500"))
# 请求里带 TTL（秒）：LM Studio 等端点会在闲置这么久后自动卸载模型、释放内存；0=不发送
LLM_TTL = int(os.environ.get("INFOMCP_LLM_TTL", "60"))

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma", ".aiff", ".aif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".m4v", ".ts", ".wmv", ".mpeg", ".mpg"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif", ".webp", ".heic", ".gif"}

SUPPORTED_LANGS = ("auto", "zh", "en", "ja", "ko", "yue")

# 语音识别引擎：auto=中文走 Paraformer（带标点、按静音分句），其它语种走 SenseVoice
ASR_ENGINE = os.environ.get("INFOMCP_ASR_ENGINE", "auto")  # auto|sensevoice|paraformer


def find_ffmpeg() -> str:
    """定位 ffmpeg：环境变量 → PATH → 常见 Homebrew 路径。"""
    env = os.environ.get("INFOMCP_FFMPEG") or os.environ.get("SENSEVOICE_FFMPEG")
    if env and Path(env).exists():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if Path(cand).exists():
            return cand
    raise RuntimeError("找不到 ffmpeg。请 `brew install ffmpeg`，或设置环境变量 INFOMCP_FFMPEG=/path/to/ffmpeg")


def find_model() -> tuple[Path, Path]:
    """返回 (model.onnx 或 int8, tokens.txt)。优先 int8。"""
    candidates = []
    for d in MODEL_DIR.glob("**/"):
        for name in ("model.int8.onnx", "model.onnx"):
            m = d / name
            if m.is_file() and (d / "tokens.txt").is_file():
                candidates.append((0 if name == "model.int8.onnx" else 1, m, d / "tokens.txt"))
    if not candidates:
        raise RuntimeError(
            f"在 {MODEL_DIR} 未找到 SenseVoice 模型（需要 model.onnx/model.int8.onnx + tokens.txt）。"
            "请先运行 ./setup.sh 下载模型。"
        )
    candidates.sort(key=lambda x: x[0])
    _, model, tokens = candidates[0]
    return model, tokens


def ensure_dirs() -> None:
    for d in (MODEL_DIR, OUT_DIR, DATA_DIR, WORK_DIR, TRANSLATE_DIR):
        d.mkdir(parents=True, exist_ok=True)
