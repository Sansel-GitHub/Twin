# 新机器验收：从零到能用

这份清单用于一台全新的 Mac。所有命令都在仓库根目录执行。

## 0. 前提

- macOS 13 及以上，Apple Silicon 或 Intel；内存 8 GB 起（16 GB 更稳）；空闲磁盘 ≥ 10 GB。
- 需要 Homebrew（脚本用它装 ffmpeg 与 Ollama）。没有就先装：

  ```bash
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  ```

- 网络：模型约 3.7 GB（`qwen3:4b-instruct-2507-q4_K_M` 2.5 GB + `bge-m3` 1.2 GB），
  转写模型另约 230 MB。

## 1. 一键安装

```bash
git clone https://github.com/Sansel-GitHub/Twin.git
cd Twin
./install.sh
```

预期：依次打印 `[1/6]` … `[6/6]`，最后输出「完成」和本机地址。首次约 15–30 分钟，
大头是 Ollama 与两个模型。中断了直接重跑——脚本幂等，已完成的步骤会跳过，`.env` 不会被覆盖。

装完会在独立会话里启动，关掉终端不会把它带走。如果是从别的工具或 agent 会话里触发的安装，
用 `.venv/bin/python -m twin.service status` 确认，没在跑就 `start` 一次。

可选参数：

- `--cloud-only --deepseek-key sk-...`：不装本地模型，聊天与分析走 DeepSeek。
- `--port 2400`：换端口（默认 2345）。
- `--infomcp-pypi`：转写能力改用 PyPI 版 infomcp，不装仓库里的 `mcp-servers/info-mcp`。

## 2. 自检

```bash
.venv/bin/python -m twin.doctor
```

预期全部 `[ok]`，最多一两个 `[info]`（未配置飞书 / DeepSeek 属于正常）。出现 `[fail]`
时按后面的提示处理，再重跑安装脚本或手动修复。

如果 Twin 服务那一项报「运行的是旧代码」，说明代码更新过但进程没重启：
`.venv/bin/python -m twin.service restart`。

## 3. 网页验收

打开 <http://127.0.0.1:2345>：

- 状态行显示「内置网关 · /v1 · N 个服务已连接」，N ≥ 1。
- `/chat` 发一句「你好」，能看到流式中文回复。
- `/skills` 能看到 `content.traffic`。
- `/mcp` 里 `infomcp`、`douyin`、`xinfo` 三个服务逐个点「测试」，都应变成 ready 并列出工具。
- `/content` 是空列表。
- 关掉终端再刷新页面，服务仍然在（独立会话启动）。

### 常驻与开机自启

```bash
.venv/bin/python -m twin.service status
.venv/bin/python -m twin.service install     # 写 LaunchAgent 并 bootstrap
.venv/bin/python -m twin.service uninstall
```

`install` 必须在**你自己的 Terminal** 里跑：从 agent / CI 之类的非登录会话里调用
`launchctl bootstrap` 会报 `5: Input/output error`，那不是配置错。

## 4. 转写与内容分析

在 `/chat` 里上传一段 30 秒录音或一张截图：

1. 回复里先出现逐字稿 / OCR 文字；
2. `/content` 多出一条，状态从「分析中」变成「已完成」；
3. 点「全文」能看到完整文字和评分、钩子、目标人群等分析结果。

不经过网页的验收：

```bash
mcp-servers/info-mcp/.venv/bin/infomcp models --check
mcp-servers/info-mcp/.venv/bin/infomcp run 一段录音.m4a --json
```

## 5. 链接类

- B站 / YouTube 链接贴进 `/chat`：返回带时间戳的逐字稿。
- X 帖子链接：返回带图片的 Markdown（走 `xinfo`）。
- 抖音短链或分享文案：返回转写（走 `douyin`，需要本机装了 Chrome）。

## 6. 云模式（可选，建议在第二遍安装里试）

```bash
./install.sh --cloud-only --deepseek-key sk-...
```

预期：跳过 Ollama 与本地模型；doctor 不再探测本地服务，只要求云端密钥。注意语料导入与
写作简报仍需要本地向量模型，云模式不覆盖这两块。

## 7. 只取 MCP（可选）

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/Sansel-GitHub/Twin.git
cd Twin && git sparse-checkout set mcp-servers
cd mcp-servers/info-mcp && ./setup.sh
.venv/bin/infomcp run 示例.m4a --json
```

或者只装 PyPI 包：

```bash
pip install infomcp==0.1.1
infomcp models --check     # 模型落在 ~/Library/Application Support/infomcp
```

## 8. 已知的坑

| 现象 | 原因与处理 |
|---|---|
| doctor：本地模型服务连不上 | Ollama 没起来：`ollama serve`，或 `brew services start ollama` |
| doctor：服务里没有 qwen3 模型 | `ollama pull qwen3:4b-instruct-2507-q4_K_M` |
| 端口 2345 被占 | 换端口重跑 `./install.sh --port 2400`，或 `lsof -ti tcp:2345 \| xargs kill` |
| 抖音总是失败 | 没装 Chrome，或网络到不了抖音；优先用公开作品短链 |
| 飞书报 99991672 | 权限没补全，回 `/setup` 补一次 |
| 模型下载中断 | 重跑 `./install.sh`，已下载的会跳过 |
| PyPI 太慢、`uv pip install` 卡住 | 换镜像重跑：`UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple ./install.sh` |
| `brew install ollama` 卡在下载 | 国内网络到 ghcr.io 常常超时，改用官网安装包：<https://ollama.com/download/mac> |
| 装完过一会页面打不开 | 进程可能被会话回收：`.venv/bin/python -m twin.service status`，没在跑就 `start` |
| `twin.service install` 报 5: Input/output error | 不在登录会话里，换自己的 Terminal 重跑 |
| 想彻底重来 | 删 `.venv` 与 `mcp-servers/*/.venv`，保留 `.env` 和 `data/` 后重跑 |

## 验收清单

- [ ] `./install.sh` 跑完没有 `[x]`
- [ ] `python -m twin.doctor` 没有失败项
- [ ] 首页显示至少 1 个服务已连接
- [ ] `/chat` 用本地模型能正常回话
- [ ] 录音转写进入 `/content` 并自动完成分析
- [ ] 截图 OCR 能出文字
- [ ] `/mcp` 里三个服务都是 ready
- [ ] （可选）云模式能正常回话
