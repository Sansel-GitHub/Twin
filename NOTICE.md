# 第三方组件与模型

Twin 本体以 MIT 许可发布（见 LICENSE）。运行时会用到下面这些组件与模型：代码依赖通过
pip 安装，模型权重按需下载，都不随本仓库分发。它们各自的许可由上游决定。

| 组件 | 用途 | 许可 | 上游 |
|---|---|---|---|
| Ollama | 本地模型运行时（可选，默认） | MIT | https://github.com/ollama/ollama |
| LM Studio / Bionic | 本地模型运行时（可选） | 各自终端用户协议 | https://lmstudio.ai |
| Qwen3-4B-Instruct-2507 | 默认聊天模型 | Apache-2.0 | https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507 |
| bge-m3 | 默认向量模型 | MIT | https://huggingface.co/BAAI/bge-m3 |
| SenseVoice | 多语种语音识别（infomcp） | FunASR Model License v1.1 | https://github.com/FunAudioLLM/SenseVoice |
| Paraformer | 中文语音识别（infomcp） | FunASR Model License v1.1 | https://github.com/modelscope/FunASR |
| sherpa-onnx | 本地 ASR 推理 | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| FunASR / ModelScope | Paraformer 运行时与模型下载 | MIT（代码） | https://github.com/modelscope/FunASR |
| ffmpeg | 音视频转码 | LGPL-2.1+（发行版构建可能含 GPL 组件） | https://ffmpeg.org |
| yt-dlp | 视频链接下载 | Unlicense | https://github.com/yt-dlp/yt-dlp |
| CTranslate2 / Argos | 离线英中翻译 | MIT（代码）；模型许可见上游 | https://github.com/argosopentech |
| Playwright | 抖音 Chrome 回退取音轨 | Apache-2.0 | https://github.com/microsoft/playwright-python |
| FxTwitter 公开接口 | xinfo 读取 X 帖子/长文 | 第三方服务，仅读取公开数据 | https://github.com/FixTweet/FxTwitter |
| FastAPI / SQLAlchemy / Qdrant Client | Web 服务与存储 | MIT / MIT / Apache-2.0 | 见各自 PyPI 页面 |

## 模型使用说明

- **SenseVoice / Paraformer** 的权重适用 FunASR Model License v1.1：允许商用，但要求在使用处
  保留来源与作者信息（Alibaba / FunAudioLLM）以及模型名称。本文件与 `twin/doctor.py` 的输出
  都保留了模型名。
- **Qwen3 / bge-m3** 通过 Ollama 或 LM Studio 下载，权重不进入版本库。
- **ffmpeg** 由 `brew install ffmpeg` 或系统包管理器安装；Homebrew 的构建包含 GPL 组件，
  如果分发整包，请以你所分发构建的许可为准。
- 语料和用户数据只在本机处理；接入 DeepSeek 时，只有你显式选择云端模型的请求会发往该服务。
- 只有 `xinfo` 会访问外部接口（`api.fxtwitter.com`）读取公开帖子；转写、OCR 与翻译全程离线。
- `mcp-servers/` 下的三个服务（info-mcp、douyin-mcp、xinfo）都各自带 MIT LICENSE。
