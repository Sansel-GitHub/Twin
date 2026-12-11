#!/bin/bash
# 双击运行（或在终端里执行 ./发布.command）：
#   1. 把本地改动提交到 main
#   2. 推到 GitHub（pre-push 钩子会先跑一遍测试，约 1~2 分钟），再同步到 Gitee
#   3. infomcp 的版本号比 PyPI 上高时，打 tag 推上去，CI 自动发布到 PyPI
# 推送 main 本身不会发 PyPI：只有 infomcp-v* 的 tag 才会触发发布。

set -uo pipefail
cd "$(dirname "$0")" || exit 1

REMOTE=github
MIRROR=origin   # Gitee 镜像，https://gitee.com/sansel/Twin
BRANCH=main
PYPI_PACKAGE=infomcp
VERSION_FILE=mcp-servers/info-mcp/infomcp/__init__.py

step() { printf '\n==> %s\n' "$*"; }
warn() { printf '[!] %s\n' "$*" >&2; }

finish() {
  printf '\n完成。按任意键关闭这个窗口（30 秒后自动关）…'
  read -r -t 30 -n 1 -s || true
  printf '\n'
  exit "${1:-0}"
}

die() {
  printf '\n[x] %s\n' "$*" >&2
  finish 1
}

ask() {
  # ask "问题" 默认值(y/n)
  local prompt="$1" default="$2" answer=""
  if [ ! -t 0 ]; then
    [ "$default" = "y" ]
    return
  fi
  read -r -p "$prompt " answer
  answer="${answer:-$default}"
  [ "${answer:0:1}" = "y" ] || [ "${answer:0:1}" = "Y" ]
}

[ -d .git ] || die "这里不是 Twin 仓库：$(pwd)"
git remote get-url "$REMOTE" >/dev/null 2>&1 || die "没有名为 $REMOTE 的远程仓库"

step "当前状态"
git status --short
printf '仓库 %s，分支 %s\n' "$(pwd)" "$BRANCH"

# ---------- 1. 提交 ----------
step "提交改动"
if [ -z "$(git status --porcelain)" ]; then
  echo "没有新改动，跳过提交。"
else
  changed=$(git status --porcelain | wc -l | tr -d ' ')
  git add -A
  default_message="更新：$(date '+%Y-%m-%d %H:%M')（${changed} 个文件）"
  message="$default_message"
  if [ -t 0 ]; then
    read -r -p "提交说明（直接回车用「${default_message}」）：" typed
    [ -n "${typed:-}" ] && message="$typed"
  fi
  git commit -q -m "$message" || die "提交失败"
  echo "已提交：$(git log -1 --oneline)"
fi

# ---------- 2. 推送 ----------
step "推送到 $REMOTE/${BRANCH}（测试通过后才会推上去）"
echo "pre-push 钩子会先跑一遍测试，通常 1~2 分钟，别关窗口。"
if ! git push "$REMOTE" "$BRANCH"; then
  warn "推送被拒（远端有新提交），先变基再试一次。"
  git fetch "$REMOTE" "$BRANCH" || die "拉取失败，检查网络或 SSH key"
  git rebase "$REMOTE/$BRANCH" || die "变基冲突，请在终端里手动解决后再跑一次"
  git push "$REMOTE" "$BRANCH" || die "推送仍然失败，检查网络或 SSH key"
fi
head_sha=$(git rev-parse --short HEAD)
echo "已推送：${REMOTE} $head_sha"

step "同步到 Gitee（$MIRROR）"
# 测试已经在上面那一轮跑过了，这里不再跑钩子。
if git push --no-verify "$MIRROR" "$BRANCH"; then
  echo "Gitee 已同步：https://gitee.com/sansel/Twin"
else
  warn "Gitee 没推上去（多半是登录状态）。GitHub 已经是新的；在你自己的终端里跑一次："
  warn "  git push $MIRROR $BRANCH"
  warn "登录过一次之后，双击脚本就能一直同步了。"
fi

# ---------- 3. PyPI（可选） ----------
step "检查 infomcp 是否需要发 PyPI"
local_version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$VERSION_FILE" | head -1)
pypi_version=$(curl -fsS -m 15 "https://pypi.org/pypi/${PYPI_PACKAGE}/json" 2>/dev/null |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])' 2>/dev/null || true)

if [ -z "$local_version" ]; then
  warn "读不到 $VERSION_FILE 里的版本号，跳过 PyPI。"
elif [ -z "$pypi_version" ]; then
  warn "查不到 PyPI 上的 ${PYPI_PACKAGE}（网络？），跳过。要发就手动：git tag infomcp-v${local_version} && git push $REMOTE infomcp-v${local_version}"
else
  newer=$(python3 - "$local_version" "$pypi_version" <<'PY'
import sys
def key(text):
    return tuple(int(part) for part in text.split(".") if part.isdigit())
print("yes" if key(sys.argv[1]) > key(sys.argv[2]) else "no")
PY
)
  tag="infomcp-v${local_version}"
  if [ "$newer" != "yes" ]; then
    echo "PyPI 上已经是 ${pypi_version}，本地 ${local_version} 没更高，不发布。"
    echo "要发新版：改 ${VERSION_FILE} 里的 __version__ 再双击本脚本。"
  elif git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
    warn "tag $tag 已经存在，但 PyPI 上还没有 ${local_version}；去 GitHub 看那次发布为什么失败。"
  elif ask "本地 ${local_version} 高于 PyPI ${pypi_version}，现在发布 ${tag}？(y/N)" n; then
    git tag "$tag" || die "打 tag 失败"
    git push "$REMOTE" "$tag" || die "推 tag 失败，删掉本地 tag 再试：git tag -d $tag"
    echo "已推 tag ${tag}：CI 会在几分钟内发布到 https://pypi.org/project/${PYPI_PACKAGE}/"
  else
    echo "跳过发布。以后要发：git push $REMOTE $tag"
  fi
fi

step "结果"
printf 'GitHub  %s %s\n' "$REMOTE" "$head_sha"
printf 'Gitee   https://gitee.com/sansel/Twin\n'
printf '待发布  https://github.com/Sansel-GitHub/Twin/actions\n'
printf 'PyPI    https://pypi.org/project/%s/\n' "$PYPI_PACKAGE"
finish 0
