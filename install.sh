#!/usr/bin/env bash
# 一条命令装好 Twin：uv 与虚拟环境、ffmpeg、Ollama、聊天与向量模型、infomcp，然后自检并启动。
# 可重复运行：已经装好的步骤会跳过，已有的 .env 不会被覆盖。
set -euo pipefail
cd "$(dirname "$0")"

PORT=2345
MODEL="qwen3:4b-instruct-2507-q4_K_M"
EMBED_MODEL="bge-m3"
BASE_URL="http://127.0.0.1:11434/v1"
WITH_MODELS=1
WITH_OLLAMA=1
WITH_START=1
WITH_DOCTOR=1
CLOUD_ONLY=0
DEEPSEEK_KEY=""
INFOMCP_DIR=""
INFOMCP_REPO=""
INFOMCP_REF="main"
INFOMCP_PYPI=0
MODEL_SET=0
EMBED_SET=0
BASE_SET=0

usage() {
  cat <<'EOF'
用法：./install.sh [选项]

  --model NAME        聊天模型（默认 qwen3:4b-instruct-2507-q4_K_M）
  --embed-model NAME  向量模型（默认 bge-m3）
  --base-url URL      本地 OpenAI 兼容服务地址（默认 http://127.0.0.1:11434/v1）
  --infomcp-dir DIR   info-mcp 的路径（默认是仓库里的 mcp-servers/info-mcp）
  --infomcp-repo URL  找不到 infomcp 时从该 git 仓库克隆到 vendor/infomcp
  --infomcp-ref REF   克隆用的分支或 tag（默认 main）
  --infomcp-pypi      从 PyPI 安装 infomcp 到 Twin 的 venv（不用克隆仓库）
  --port N            Twin 端口（默认 2345）
  --no-ollama         不安装/启动 Ollama（你已经用 LM Studio、Bionic 或别的服务）
  --no-models         不下载模型
  --no-start          装完不启动 Twin
  --no-doctor         跳过自检
  --cloud-only        不装本地模型，聊天与分析走 DeepSeek（向量仍需要本地服务）
  --deepseek-key KEY  写入 TWIN_DEEPSEEK_API_KEY（云模式必需）
  -h, --help          显示这段说明
EOF
}

log() { printf '==> %s\n' "$*"; }
warn() { printf '[!] %s\n' "$*" >&2; }
die() { printf '[x] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --model|--embed-model|--base-url|--infomcp-dir|--infomcp-repo|--infomcp-ref|--port|--deepseek-key)
      [ $# -ge 2 ] || die "$1 需要一个值"
      ;;
  esac
  case "$1" in
    --model) MODEL="$2"; MODEL_SET=1; shift ;;
    --embed-model) EMBED_MODEL="$2"; EMBED_SET=1; shift ;;
    --base-url) BASE_URL="$2"; BASE_SET=1; shift ;;
    --infomcp-dir) INFOMCP_DIR="$2"; shift ;;
    --infomcp-repo) INFOMCP_REPO="$2"; shift ;;
    --infomcp-pypi) INFOMCP_PYPI=1 ;;
    --infomcp-ref) INFOMCP_REF="$2"; shift ;;
    --port) PORT="$2"; shift ;;
    --no-ollama) WITH_OLLAMA=0 ;;
    --no-models) WITH_MODELS=0 ;;
    --no-start) WITH_START=0 ;;
    --no-doctor) WITH_DOCTOR=0 ;;
    --cloud-only) CLOUD_ONLY=1 ;;
    --deepseek-key) DEEPSEEK_KEY="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：${1}（用 --help 看用法）" ;;
  esac
  shift
done

[ "$(uname -s)" = "Darwin" ] || die "Twin 目前只支持 macOS：OCR 用系统 Vision，服务用 launchd 托管。"

mkdir -p logs

log "[1/6] 准备 uv 与虚拟环境"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || die "uv 安装失败，请手动安装后重跑：https://docs.astral.sh/uv/"
uv venv --python 3.12 --allow-existing .venv
uv pip install --python .venv/bin/python -r requirements.txt

log "[2/6] 检查 ffmpeg"
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/ffmpeg ]; then
  if command -v brew >/dev/null 2>&1; then
    brew install ffmpeg
  else
    warn "没有 ffmpeg，也没有 Homebrew：转写音视频会失败（OCR 不受影响）。装好后再跑本脚本。"
  fi
fi

ensure_ollama() {
  if ! command -v ollama >/dev/null 2>&1; then
    command -v brew >/dev/null 2>&1 || die "没有 Ollama 也没有 Homebrew：先装 https://ollama.com/download ，或加 --no-ollama 用自己的服务。"
    brew install ollama
  fi
  if ! curl -fsS -m 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    nohup ollama serve >logs/ollama.log 2>&1 &
    for _ in $(seq 1 30); do
      curl -fsS -m 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && return 0
      sleep 1
    done
    die "Ollama 没起来，看 logs/ollama.log"
  fi
}

if [ "$CLOUD_ONLY" = "1" ]; then
  WITH_OLLAMA=0
  WITH_MODELS=0
  log "[3/6] 云模式：跳过本地模型"
elif [ "$WITH_OLLAMA" = "1" ]; then
  log "[3/6] 准备 Ollama"
  ensure_ollama
  if [ "$WITH_MODELS" = "1" ]; then
    log "[4/6] 下载模型：${MODEL}（约 2.5 GB）、${EMBED_MODEL}（约 1.2 GB）"
    ollama pull "$MODEL"
    ollama pull "$EMBED_MODEL"
  fi
else
  log "[3/6] 跳过 Ollama"
fi

log "[5/6] 写配置与接入 infomcp"
FRESH_ENV=0
if [ ! -f .env ]; then
  cp .env.example .env
  FRESH_ENV=1
fi

set_env() {
  local key="$1" value="$2"
  if grep -q "^${key}=" .env; then
    awk -v key="$key" -v value="$value" -F= 'BEGIN{OFS="="} $1==key{print key,value; next} {print}' .env > .env.tmp
    mv .env.tmp .env
  else
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

if [ "$CLOUD_ONLY" = "1" ]; then
  set_env TWIN_MODEL_PROFILE cloud
  if [ -n "$DEEPSEEK_KEY" ]; then
    set_env TWIN_DEEPSEEK_API_KEY "$DEEPSEEK_KEY"
  elif ! grep -q '^TWIN_DEEPSEEK_API_KEY=.' .env; then
    warn "云模式需要 TWIN_DEEPSEEK_API_KEY：加 --deepseek-key，或之后手动填进 .env。"
  fi
fi
if [ "$FRESH_ENV" = "1" ] || [ "$BASE_SET" = "1" ]; then
  set_env TWIN_LOCAL_MODEL_BASE_URL "$BASE_URL"
fi
if [ "$FRESH_ENV" = "1" ] || [ "$MODEL_SET" = "1" ]; then
  set_env TWIN_LOCAL_CHAT_MODEL "$MODEL"
  set_env TWIN_LOCAL_CHAT_UPSTREAM_MODEL "$MODEL"
fi
if [ "$FRESH_ENV" = "1" ] || [ "$EMBED_SET" = "1" ]; then
  set_env TWIN_LOCAL_EMBED_MODEL "$EMBED_MODEL"
  set_env TWIN_LOCAL_EMBED_UPSTREAM_MODEL "$EMBED_MODEL"
fi

: "${INFOMCP_DIR:=mcp-servers/info-mcp}"
if [ "$INFOMCP_PYPI" = "1" ]; then
  log "从 PyPI 安装 infomcp"
  uv pip install --python .venv/bin/python infomcp
  set_env TWIN_INFOMCP_PYTHON "$(pwd)/.venv/bin/python"
  set_env TWIN_INFOMCP_CWD "$(pwd)"
  .venv/bin/python -m infomcp.models || warn "模型没下全，稍后手动跑 .venv/bin/python -m infomcp.models"
fi
if [ "$INFOMCP_PYPI" = "0" ] && [ ! -x "$INFOMCP_DIR/setup.sh" ] && [ -n "$INFOMCP_REPO" ]; then
  log "克隆 infomcp：${INFOMCP_REPO}（${INFOMCP_REF}）"
  rm -rf vendor/infomcp
  mkdir -p vendor
  git clone --depth 1 --branch "$INFOMCP_REF" "$INFOMCP_REPO" vendor/infomcp
  INFOMCP_DIR=vendor/infomcp
fi
if [ "$INFOMCP_PYPI" = "0" ] && [ -x "$INFOMCP_DIR/setup.sh" ]; then
  INFOMCP_ABS="$(cd "$INFOMCP_DIR" && pwd)"
  (cd "$INFOMCP_ABS" && ./setup.sh)
  set_env TWIN_INFOMCP_PYTHON "$INFOMCP_ABS/.venv/bin/python"
  set_env TWIN_INFOMCP_CWD "$INFOMCP_ABS"
elif [ "$INFOMCP_PYPI" = "0" ]; then
  warn "没找到 infomcp（${INFOMCP_DIR}）。转写/OCR 要它：加 --infomcp-pypi 装 PyPI 版，或用 --infomcp-dir 指目录。"
fi

install_repo_mcp() {
  local dir="$1" prefix="$2"
  [ -f "$dir/pyproject.toml" ] || return 0
  log "安装 ${dir}"
  uv venv --python 3.12 --allow-existing "$dir/.venv"
  uv pip install --python "$dir/.venv/bin/python" -e "$dir"
  set_env "TWIN_${prefix}_PYTHON" "$(cd "$dir" && pwd)/.venv/bin/python"
  set_env "TWIN_${prefix}_CWD" "$(cd "$dir" && pwd)"
}

install_repo_mcp mcp-servers/douyin-mcp DOUYIN
install_repo_mcp mcp-servers/xinfo XINFO

if [ "$WITH_DOCTOR" = "1" ]; then
  log "[6/6] 自检"
  .venv/bin/python -m twin.doctor || die "自检没通过：按上面的提示修好，再重跑 ./install.sh（已经装好的步骤会自动跳过）。"
fi

if [ "$WITH_START" = "1" ]; then
  if curl -fsS -m 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then
    log "Twin 已经在 127.0.0.1:$PORT 运行"
  else
    nohup .venv/bin/python -m uvicorn twin.main:app --host 127.0.0.1 --port "$PORT" >logs/twin.log 2>&1 &
    for _ in $(seq 1 30); do
      curl -fsS -m 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break
      sleep 1
    done
    curl -fsS -m 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 \
      || die "Twin 没起来，看 logs/twin.log"
    log "Twin 已启动：http://127.0.0.1:$PORT"
    open "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true
  fi
fi

cat <<EOF

完成。接下来：
  管理后台   http://127.0.0.1:$PORT
  飞书接入   http://127.0.0.1:$PORT/setup（可选，扫码即可）
  云端模型   需要时在 .env 填 TWIN_DEEPSEEK_API_KEY
  日志       logs/twin.log、logs/ollama.log
  停止       pkill -f "uvicorn twin.main:app"
EOF
