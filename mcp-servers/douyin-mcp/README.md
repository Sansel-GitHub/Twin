# Douyin MCP

输入抖音视频短链、作品页链接或整段分享文案，返回本地 SenseVoice 的原始转写。独立的 MCP stdio 服务，只需 Python 3.10+、Google Chrome、FFmpeg 和 SenseVoice 模型。

## 安装

在本目录执行：

```bash
uv venv
uv pip install -e .
```

模型目录默认找本目录的 `models/`，没有再自动复用同级 `info-mcp/models/`（Twin 仓库里的默认布局）。
也可以用 `DOUYIN_MCP_MODEL_DIR` 指定别处。目录里需要 `model.int8.onnx` 或 `model.onnx`，以及同目录的 `tokens.txt`。

也可以单独下载模型到本目录：

```bash
mkdir -p models
curl -fL https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2 | tar -xj -C models
```

在 MCP 客户端将启动命令设为本目录下 `.venv/bin/douyin-mcp` 的绝对路径。调用 `douyin_asr`，传入 `{"share":"https://v.douyin.com/tXdCvOQAywA/"}`。客户端需等待音轨获取和转写完成，建议为调用预留至少 120 秒。

许可：MIT，见 [LICENSE](LICENSE)。语音模型权重不随仓库分发，适用 FunASR Model License v1.1，
使用处保留模型名与作者信息。Twin 用 `./install.sh` 装好三个 MCP 后，首次启动会自动登记本服务。

## 这条短链怎么跑通的

1. 从分享文案中提取 URL，把复制内容里的 `https\://` 还原为 `https://`。
2. `yt-dlp` 尝试下载最佳音轨。测试链接返回 HTTP 403，进入 Chrome 回退。
3. Playwright 启动 Chrome 打开公开作品页，监听播放器成功请求的抖音 CDN 媒体。
4. 把候选媒体下载到临时目录，优先尝试独立音轨。FFmpeg 转为 16 kHz 单声道 WAV，并核对音轨与播放器时长。
5. SenseVoice 在本机识别 WAV。MCP 返回 `text`、语言和时长，任务结束时清理临时媒体。

Chrome 路径依赖当前网络能够访问作品及其音轨。匿名会话打开作品页时，抖音有时会把它换成精选页（`/jingxuan`）或首次不给播放器，
所以回退会重开作品页，最多试 3 次（每次 15 秒内没等到就重来）；超过 3 次才报失败。ASR 返回原始结果，可能包含错词。
