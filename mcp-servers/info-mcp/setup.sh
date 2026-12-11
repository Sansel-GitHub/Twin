#!/usr/bin/env bash
# 一次性安装：uv + 虚拟环境 + 依赖 + 模型。可重复运行（幂等）。macOS / Linux 都可用。
set -euo pipefail
cd "$(dirname "$0")"

echo "==> [1/4] 准备 uv"
if ! command -v uv >/dev/null 2>&1; then
  echo "    安装 uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> [2/4] 创建虚拟环境 + 安装依赖（Python 3.12）"
uv venv --python 3.12 --allow-existing .venv
uv pip install --python .venv/bin/python -e .

echo "==> [3/4] 检查并下载模型（SenseVoice 约 163 MB、英中翻译约 67 MB，首次）"
# 下载逻辑只在 infomcp/models.py 里维护一份；GitHub 不通时它会回退到 HF 镜像。
.venv/bin/python -m infomcp.models

echo "==> [4/4] 检查 ffmpeg（转写需要；OCR 不需要）"
if command -v ffmpeg >/dev/null 2>&1 || [ -x /opt/homebrew/bin/ffmpeg ] || [ -x /usr/local/bin/ffmpeg ]; then
  echo "    ffmpeg OK"
elif command -v brew >/dev/null 2>&1; then
  echo "    安装 ffmpeg..."
  brew install ffmpeg
else
  echo "    [警告] 未找到 ffmpeg，请执行： brew install ffmpeg"
fi

echo ""
echo "✅ 完成。试试："
echo "   .venv/bin/infomcp run \"<音频/视频/链接/截图>\" --json"
echo "   .venv/bin/infomcp models --check                     # 看模型是否齐全"
echo "启动 MCP： .venv/bin/python -m infomcp.mcp_server"
echo "启动 HTTP：.venv/bin/infomcp serve --http --port 8765"
