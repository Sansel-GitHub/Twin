# 内置模型网关

启动 Twin 后，从 [管理首页](http://127.0.0.1:2345/) 查看模型服务、任务路由和最近调用。网关与 Twin 共用同一个入口和 SQLite，模型推理由配置的服务运行。

## 在管理后台新增模型

1. 打开「模型服务」里的「新增或编辑模型服务」。填写名称、服务 ID 和供应商提供的 OpenAI 兼容地址。有鉴权要求时填写该服务的 API Key。保存后可以点「检测连接」查看服务能否返回模型列表。
2. 打开「新增或编辑模型」，选择所属服务，填写供应商的模型 ID 和你想在 Twin 使用的模型 ID，再选聊天或向量化。已有模型可以用「编辑模型」调整目标。
3. 到「功能接口」给已有功能换模型，或用下一节的方式建一个新功能。模型和接口保存后立即生效，重启后继续生效。

改动服务地址时请填写新地址对应的密钥。保存在管理页的密钥只供本机服务读取，页面只显示密钥是否已配置。

## 在管理后台新增功能接口

打开「新增或编辑功能接口」，填写显示名称和长期使用的接口 ID，例如 `clip-ideas`。选择类型与调用目标，并按需填写模型指令，例如「从用户发来的录音转写里选出 3 个可写成口播稿的片段」。保存后，列表会展示接口地址。点击「测试」可提交一段样例；调用云端模型按上游计费。

| 类型 | 调用目标 | `POST /api/features/{接口 ID}/run` 的请求格式 |
|---|---|---|
| 聊天与文本处理 | 聊天模型，可附模型指令 | `{"text":"需要处理的文本"}` |
| 文本向量化 | 向量模型 | `{"input":["第一段","第二段"]}` |

配置列表可通过 `GET /api/features` 查询。需要新的处理能力时，优先做成 Skill；外部可插拔能力接成 MCP Client，而不是再引入本地工具包。

## 初次安装的默认值

| 配置 | 用途 |
|---|---|
| `TWIN_GATEWAY_MODE=embedded` | 随 Twin 启动，默认方式 |
| `TWIN_LOCAL_MODEL_BASE_URL` | 本地 OpenAI 兼容服务的版本地址，默认 `http://127.0.0.1:11434/v1`（Ollama） |
| `TWIN_LOCAL_CHAT_UPSTREAM_MODEL`、`TWIN_LOCAL_EMBED_UPSTREAM_MODEL` | 本地服务实际加载的模型 ID，默认 `qwen3:4b-instruct-2507-q4_K_M` 与 `bge-m3` |
| `TWIN_MODEL_TTL` | 只有 LM Studio / Bionic（端口 1234/1235）会收到这个请求级卸载参数；Ollama 忽略它，用 `OLLAMA_KEEP_ALIVE` |
| `TWIN_DEEPSEEK_API_KEY` | 启用 DeepSeek，保存在本机 `.env` |
| `TWIN_CLOUD_CHAT_UPSTREAM_MODEL` | DeepSeek 实际模型 ID，当前模板使用 `deepseek-flash` |

三种本地服务只需换地址和模型 ID：

| 服务 | `TWIN_LOCAL_MODEL_BASE_URL` | 聊天模型 | 向量模型 |
|---|---|---|---|
| Ollama | `http://127.0.0.1:11434/v1` | `qwen3:4b-instruct-2507-q4_K_M` | `bge-m3` |
| LM Studio / Bionic | `http://127.0.0.1:1235/v1` | `qwen3-4b-instruct-2507` | `text-embedding-bge-m3` |
| 任意 OpenAI 兼容服务 | 服务自己的地址 | 服务里显示的 ID | 服务里显示的 ID |

`python -m twin.doctor` 会读取这份配置，直接告诉你服务是否可达、模型名是否对得上。

### 只用云端

`TWIN_MODEL_PROFILE=cloud` 时，网页对话、飞书、内容分析和 Skill 默认都用 `TWIN_CLOUD_CHAT_MODEL`；
本地聊天模型不再注册进路由，避免同一个 ID 分不清请求发去了哪。此时不需要本地聊天模型，
但**向量模型仍取 `TWIN_LOCAL_EMBED_MODEL`**：语料导入和写作简报要本地向量化，DeepSeek 没有
embeddings 接口。`./install.sh --cloud-only --deepseek-key sk-...` 会自动写好这几项。

`TWIN_LOCAL_CHAT_MODEL`、`TWIN_LOCAL_EMBED_MODEL` 和 `TWIN_CLOUD_CHAT_MODEL` 是 Twin 路由使用的初始 ID。管理页保存的配置优先。比如现有配置用 `deepseek-v3` 作为路由 ID，页面会同时显示实际转发的 `deepseek-flash`。

已有独立网关时，可把模式设为 `external`，再填写 `TWIN_GATEWAY_BASE_URL` 和上游所需的 `TWIN_GATEWAY_API_KEY`。从旧配置升级时，自定义的网关地址继续作为外置网关使用。旧默认地址 `127.0.0.1:2333` 默认切入内置模式，显式指定模式可以覆盖这项行为。

## 验证

- 「检测连接」请求上游模型列表，可分辨上游未配置、连接失败、鉴权失败和模型可用。样例测试针对选定的主模型执行，DeepSeek 样例用非思考模式，云端样例按上游计费。[DeepSeek 模式设置](https://api-docs.deepseek.com/guides/thinking_mode/)
- 内置 `/v1/chat/completions` 支持普通响应与 SSE。`/v1/embeddings` 转发文本向量请求。服务端调用记录可在管理首页查看，流式请求在结束时写入状态和耗时。
- 路由更新和内置推理接口使用已有的本机同源校验。需要远程访问工具 API 时，用 `TWIN_TOOLS_TOKEN` 作为 Bearer 凭据，并经私有网络访问。

## 迁移边界

Gitee 仓库包含应用、管理页、内置网关和配置模板。目标 Mac 的 `.env` 需要按部署现场填写。后台新增的模型服务与模型保存在 `TWIN_DATA_DIR/gateway-registry.json`，功能接口和路由保存在 SQLite。迁移到另一台 Mac 时，可把这两项随数据目录私下备份和恢复。该 JSON 可能含密钥。Ollama、FFmpeg 和 Whisper 等运行组件按启用的工具安装。飞书长连接的启动方式见联调手册。[飞书联调手册](feishu-recordings.md)
