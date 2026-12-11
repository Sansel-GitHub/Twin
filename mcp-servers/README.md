# mcp —— Twin 用到的本地 MCP 服务

三个独立的 MCP stdio 服务，Twin 通过 `/mcp` 页或安装脚本接入。每个都能单独安装、单独给别的
MCP 客户端用（Claude Desktop、Trae、DSH 都行）。

| 目录 | 能力 | 额外依赖 |
|---|---|---|
| [info-mcp](info-mcp/) | 录音/音频/视频、B站/YouTube/抖音链接、截图转文字；英文自动译中 | ffmpeg、SenseVoice 模型（脚本自动下载） |
| [douyin-mcp](douyin-mcp/) | 抖音分享链接转写（直接下载被 403 时用 Chrome 回退拿音轨） | Chrome、ffmpeg、SenseVoice 模型 |
| [xinfo](xinfo/) | 公开 X/Twitter 帖子与长文导出为带图片的 Markdown | 无 |

## 只要 MCP，不要 Twin

把整个目录拿走即可，不用装 Twin：

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/Sansel-GitHub/Twin.git
cd Twin && git sparse-checkout set mcp
```

只想装转写能力、连仓库都不用克隆：

```bash
pip install infomcp     # 或 uv tool install infomcp
infomcp models          # 首次下载 SenseVoice 与英中翻译模型
```

douyin 与 xinfo 目前只以源码分发，进对应目录 `uv venv && uv pip install -e .` 即可。

## 从 Twin 一键装

仓库根目录的 `./install.sh` 会为三个服务各建独立 venv、装依赖、下载模型，并写入
`TWIN_*_PYTHON` / `TWIN_*_CWD`；Twin 首次启动会自动在 `/mcp` 页登记，不需要手填路径。

## 许可

三个服务都是 MIT，各自目录下有 LICENSE。语音模型权重不随仓库分发，适用 FunASR Model
License v1.1（要求保留模型名与作者信息），详见 [NOTICE.md](../NOTICE.md)。
