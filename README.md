# Twin — 数字分身内容平台

[![CI](https://github.com/Sansel-GitHub/Twin/actions/workflows/ci.yml/badge.svg)](https://github.com/Sansel-GitHub/Twin/actions/workflows/ci.yml)

把「我」的作品、阅读与思考数字化，让一个越来越懂我的分身，持续产出能获客、能建立影响力的内容。

完整设计见 [PRD.md](PRD.md)。

## 当前状态

已有管理首页、内置模型网关、任务路由、Skill 判断层与异步执行。飞书录音、视频链接和图片经本机 MCP 转成文字后，会进入「内容管理」，由本地千问自动分析它在自媒体流量上好在哪。

## 运行要求

- **macOS**（Intel 与 Apple Silicon 都行）。OCR 走系统 Vision，常驻服务可用 launchd 托管；Windows / Linux 暂不支持。
- 内存 8 GB 起（16 GB 更稳），磁盘约 6 GB。
- 本地模型服务：任何 OpenAI 兼容端点。`install.sh` 默认装 Ollama，也可以用 LM Studio / Bionic 或只用云端模型。
- 不需要 Node、Docker；Python 由 uv 自动准备。

## 快速开始

```bash
git clone https://github.com/Sansel-GitHub/Twin.git content-twin && cd content-twin
./install.sh
```

脚本会装 uv、虚拟环境、ffmpeg、Ollama，拉 `qwen3:4b-instruct-2507-q4_K_M`（约 2.5 GB）和
`bge-m3`（约 1.2 GB），生成 `.env`，接好 infomcp，跑自检，然后启动管理后台。
可重复运行：已经装好的步骤会跳过，已有的 `.env` 不会被覆盖。

常用参数：`--cloud-only`（不装本地模型，走 DeepSeek）、`--deepseek-key KEY`、`--no-ollama`
（用 LM Studio / Bionic 或别的服务）、`--no-models`、`--no-start`、`--infomcp-dir DIR`、
`--port N`；`./install.sh --help` 看全部。

转写与 OCR 由仓库里的 [mcp-servers/](mcp-servers/) 提供（`info-mcp`、`douyin-mcp`、`xinfo` 三个独立 MCP 服务），
`install.sh` 会一次装好并自动登记；也可以用 `--infomcp-pypi` 只装 PyPI 上的 `infomcp`。
只想要 MCP、不要 Twin 时，按 [mcp-servers/README](mcp-servers/README.md) 单独取那个目录。

### 手动安装

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
cp -n .env.example .env
python -m twin.doctor                                  # 先自检
uvicorn twin.main:app --host 127.0.0.1 --port 2345
```

`python -m twin.doctor` 逐项检查 Python、数据目录、模型服务、模型名、ffmpeg 和 infomcp，
失败时直接告诉你下一条命令该敲什么。

### 模型服务怎么选

Twin 只依赖 OpenAI 兼容的三件套：`/v1/models`、`/v1/chat/completions`、`/v1/embeddings`。
**模型权重文件本身不是服务**，得有一个运行时把它加载成 HTTP 接口；这个运行时可以很小。

| 选择 | 要装什么 | 说明 |
|---|---|---|
| **Ollama**（默认） | 一个安装包 | `install.sh` 自动装好；模型 ID 与 `.env.example` 一致 |
| LM Studio / Bionic | 桌面 App | 地址改 `http://127.0.0.1:1235/v1`，模型 ID 用 App 里显示的名字（如 `qwen3-4b-instruct-2507`、`text-embedding-bge-m3`）；只有它认请求级的 `ttl` 闲置卸载 |
| 只用云端 | 一个 DeepSeek key | `./install.sh --cloud-only --deepseek-key sk-...`；聊天与分析走云端，内容会出网，不再是全本地 |

启动后：

- 管理后台：[http://127.0.0.1:2345](http://127.0.0.1:2345)
- AI 对话：[http://127.0.0.1:2345/chat](http://127.0.0.1:2345/chat)
- 内容管理：`GET http://127.0.0.1:2345/content`
- MCP 接入：`GET http://127.0.0.1:2345/mcp`
- 内置 OpenAI 兼容模型接口：`GET http://127.0.0.1:2345/v1/models`
- 健康检查：`GET http://127.0.0.1:2345/healthz`
- 服务管理：`.venv/bin/python -m twin.service start|restart|status|stop|install`
- 任务列表：`GET http://127.0.0.1:2345/api/tasks`
- 模型路由：`GET http://127.0.0.1:2345/api/routes`
- 事件流（SSE）：`GET http://127.0.0.1:2345/api/events`
- API 目录：`GET http://127.0.0.1:2345/api`（Swagger 调试仍在 `/docs`）
- 转写任务与失败重试：`GET http://127.0.0.1:2345/feishu/tasks`

## 飞书机器人

Twin 启动时会自动拉起飞书连接器（`TWIN_FEISHU_SUPERVISOR=0` 可关掉）。打开 `/setup` 用飞书扫码接入（自动创建应用、预置完整权限与事件）；飞书只有这一个接入入口。转写走本机 infomcp（SenseVoice / Paraformer），不依赖 Whisper。

| 你发 | 它做什么 |
|---|---|
| 纯文字 | 本地模型对话（`TWIN_LOCAL_CHAT_MODEL`，默认 `qwen3-4b-instruct-2507`），带最近 8 轮上下文 |
| `/新对话`（也认 `/清空`、`/reset`、`新对话`） | 清空上下文，之后从新对话开始 |
| `/帮助`（也认 `/help`） | 回一份当前能力清单 |
| `/草稿` | 把最近入库的一条标成「草稿灵感」，自动跑 `draft.spark`，拆闪光点并出初稿 |
| `/草稿 一段文字` | 这段文字直接存成内容（来源「文字」）并标成草稿灵感，同样触发拆解 |
| `/原创` | 把最近入库的一条标成「我的创作」 |
| `/文档`（也认 `/导出`） | 把最近一条草稿初稿发布成云文档（默认飞书文档，未配置就导出到 `data/exports/`），回你链接或路径 |
| 链接后面接 `/草稿` 或 `/原创` | 链接转写完成后自动打标（图片/录音没有文字说明，转写完再发一条 `/草稿`） |
| 图片（照片或图片文件） | OCR 提取文字，直接把文字回在消息下 |
| 视频链接（B站/YouTube/抖音，含分享卡片） | 下载 + 转写 + 回传带时间戳逐字稿 |
| 录音/音频文件 | 转写 + 回传逐字稿 |

服务由 launchd 托管（开机自启、崩溃重启），内存与运维说明见 [运行与运维](docs/ops.md)。

## 内容管理与流量分析

飞书里的录音、视频链接、图片，由 Twin 通过 MCP Client 调 infomcp 变成一份本机文字（逐字稿或 OCR）。
Twin 把这些文字统一收进 [内容管理](http://127.0.0.1:2345/content)，并用本地千问
（`TWIN_LOCAL_CHAT_MODEL`，默认 `qwen3-4b-instruct-2507`）逐条分析：

- 来源时间、内容属性（录音 / 视频链接 / 图片 OCR）
- 预览：点「全文」看完整文字；在任意一行右键可直接打开逐字稿所在文件夹
- 删除：网页上删一条，会同时删掉逐字稿、分析结果、原文件和相关任务记录
- 分析结果：评分、一句话结论、钩子、好在哪（引用原文）、目标人群、可延展选题、风险
- 归类：同一套集合配置支持「我的创作」和「草稿灵感」；顶部可切换未归类 / 全部 / 两个集合

分析由第一个 Skill `content.traffic` 完成，只在有新内容时排队，一次跑一条，不并发抢本地模型。
判断标准、输出契约和模型参数在 `skills/content.traffic/`；换「怎么判断」只改 Markdown，
不需要改 Python。打开 <http://127.0.0.1:2345/skills> 可以看完整提示词、版本和输出字段。

```bash
curl -s localhost:2345/api/skills
curl -s -X POST localhost:2345/api/skills/content.traffic/run \
  -H 'Content-Type: application/json' \
  -d '{"text":"要分析的正文","input":{"title":"可选标题"}}'
```

不想自动分析时，在 `.env` 里设 `TWIN_CONTENT_ANALYSIS=0`。
字段与执行链路见 [内容管理与流量分析](docs/content-analysis.md)。

## 管理后台

导航固定为「管理首页 / AI 对话 / 内容管理 / Skills / MCP / API」，所有页面共用同一套头部。

- **内容管理**：`我的创作` 和 `草稿灵感` 共用[内容集合](docs/collections.md)，没有独立页面；在 `/content` 打标、按集合筛选。
- **Skills**：Twin 的判断方法注册表。第一个 Skill 是 `content.traffic`（内容流量拆解）；提示词、输出契约和版本都在 `skills/` 目录。
- **MCP**：同时管理两个方向——Twin 作为 MCP Server 接入 DSH / Claude / Trae，以及 Twin 作为 MCP Client 接入 `mcp-servers/` 下的三个本地服务。页面可测试连接、发现工具、直接调用；用 `install.sh` 装过之后首次启动自动登记，不用手填路径。
- **API**：按标签分组的接口目录，支持筛选；底部有鉴权说明。需要在线调试时再进 FastAPI 自带的 Swagger `/docs`。

所有页面共用 [管理后台前端规范](docs/admin-ui.md)：1240px 内容宽度、20px 左右留白、62px 头部，避免不同标签页边距不一致。

## MCP

Twin 的 MCP 服务是独立 stdio 进程，只调用 Twin 的本机 HTTP API：

```bash
.venv/bin/python -m twin.mcp_server
```

暴露 `twin_health`、`content_list`、`content_get`、`content_analyze`、`skills_list`、`skill_run`、`skill_result`、`collections_list`、`collection_items`、`collection_tag`、`task_list`、`creation_list`、`creation_tag`、`creation_metrics` 十四个工具。Twin 同时作为 MCP Client 接入了 infomcp，可在 `/mcp` 页测试连接、发现 `process/submit/wait/result/list_jobs/cancel` 并直接调用。

三条边界：

- Skills 承载判断方法。
- MCP Server 让外部 Agent 用 Twin，包括列出和运行 Skill。
- MCP Client 让 Twin 用外部 MCP 服务；转写/OCR 现在就走 infomcp，新增服务不需要改代码。

详细说明、工具读取方式和 DSH bundle 示例见 [Twin 与 MCP](docs/mcp.md)。

## AI 对话

网页版对话在 `/chat`，支持多会话、流式回复、Markdown、停止生成、重命名/删除和模型选择，`/帮助` 会列出网页端能做的事；也可以直接贴链接、上传图片/音频/视频，Twin 会通过 MCP 调 infomcp 转写/OCR 后再回答。

它和飞书对话解耦：飞书继续走任务化的消息处理，网页使用独立的 `conversations` / `chat_messages` 表；但两边共享模型网关、MCP 配置和 `ContentIngestService`。网页里解析出的链接、图片、音视频会生成 `mcp.transcribe` 任务，和飞书内容一样进入内容管理与分析。详见 [Web AI 对话](docs/chat.md)。

## 我的创作数据

「我的创作」是内容集合之一，没有独立页面。在内容管理点「☆ 我的创作」，它会从默认收件箱切到
「我的创作」筛选；再点一次移出。平台数据仍通过接口回写：

- 发布时间
- 播放、点赞、收藏、评论
- 自动计算互动率 =（点赞 + 收藏 + 评论）/ 播放

这一层刻意和内容分析解耦：`GET /api/collections/creation` 返回内容资产和指标，未来 Agent/Skill
可以自己决定怎么做增长分析；MCP Server 也暴露了 `creation_list`、`creation_tag`、`creation_metrics`。
字段和调用方式见 [我的创作数据](docs/creation.md)。

## 网关与迁移到另一台 Mac

1. 克隆 Twin，在目标 Mac 上跑 `./install.sh`（或按手动安装建虚拟环境、写 `.env`）。
2. 同一个 Twin 服务提供管理页与 `/v1/models`、`/v1/chat/completions`、`/v1/embeddings`。本地推理交给 Ollama / LM Studio / Bionic，云端交给 DeepSeek；按实际安装情况设置模型 ID 和服务地址，再在首页点「检测连接」。
3. 用 `python -m scripts.gateway_check` 查看模型清单。页面「测试」或脚本的 `--inference` 会向所选模型发送固定样例。调用记录保存模型、状态、延时和可用的 token 数。

更细的配置、验证和迁移边界见 [内置模型网关](docs/model-gateway.md)。

## 语料（P0）

目录即标签：一级目录名决定「来源 + 性质」，不需要填表单。

```bash
# 先看计划：只扫描，不写库、不调模型
python -m twin.corpus import ~/Desktop/语料实验 --dry-run

# 正式导入：清洗 → 分块 → 本地向量化 → SQLite + Qdrant
python -m twin.corpus import ~/Desktop/语料实验

# 按来源/性质统计，缺哪层一眼可见
python -m twin.corpus stats

# 语义检索，可限定来源与性质
python -m twin.corpus search "护城河" --source me --kind story --limit 3
```

目录映射（见 `twin/corpus/importer.py` 的 `LAYOUT`）：

| 目录名 | 来源 | 性质 |
|---|---|---|
| `我的判断` / `判断` | `me` | `stance` |
| `我的故事` / `故事` / `随笔` | `me` | `story` |
| `品牌通识口播稿` / `口播` | `me` | `fact` |
| `品牌建构书籍卡片` / `方法论` | `method` | `fact` |
| `划线` / `读书` | `books` | `fact` |
| `对标` / `benchmark` | `benchmark` | `fact` |

含「客户 / 报价 / 私密 / 未公开 / 合同」的路径默认标记为 `local`，不参与任何云端调用。

导入是幂等的：同一份内容重复导入只会报「跳过重复文档」。向量化只走本地模型服务，全程不出网。

## 写作简报（P1）

Twin 不写稿，它装配一份简报，交给云端 agent 写。简报内容：任务、人格档案、
我的历史立场（防自相矛盾）、带编号的可用证据、结构卡的硬约束、红线。

```bash
# 装配一份简报（自动落盘到 data/briefs/）
python -m twin.brief "咨询为什么贵" --goal trust

# 目标层级：reach 拉新 / trust 信任 / convert 转化
python -m twin.brief "定位要不要一直改" --goal reach --stances 2

# 看结构卡
python -m twin.brief --cards
```

两条硬规则：

- **库里没有相关判断时，简报会直接告警，不会拿不相干的判断充数。**
- **`benchmark` 的任何片段都不会进入简报**，这条由测试兜住（`tests/test_brief.py`）。

人格档案是配置不是语料，首次运行会生成 `data/profile.md`，直接改那个文件。

## 目录

```
twin/
├── config.py        # 环境配置
├── db.py            # SQLite 引擎
├── models.py        # Task / Item / ModelRoute
├── events.py        # 事件总线
├── tasks.py         # 任务状态机
├── gateway.py       # OpenAI 兼容网关客户端
├── model_gateway.py # 内置模型发现、转发与调用记录
├── knowledge.py     # Qdrant 四命名空间（me/books/method/benchmark）
├── artifacts.py     # 任务产物：上传、写入与取回（data/artifacts）
├── task_types.py    # 任务类型常量（飞书/入库/Skills 共用）
├── text.py          # 链接与逐字稿的共享文本规则
├── clock.py         # 统一 UTC 时间
├── skills/          # Skill 注册表、通用执行器与 skill.run 任务队列
├── feishu/          # 长连接接收、附件下载与录音回传
├── collections.py   # 内容集合配置（我的创作 / 草稿灵感）
├── collection_service.py # 集合成员关系、打标与统一读取
├── chat.py          # Web AI 对话（独立会话、流式模型调用）
├── chat_media.py    # 对话附件/链接的 MCP 转写与 OCR
├── ingest.py         # Feishu/Web 共用的内容入库（mcp.transcribe）
├── content.py       # 内容收拢、排队 content.traffic Skill、打开文件夹
├── mcp_server.py    # 对外 MCP stdio 服务（内容/任务/Skill）
├── mcp_client.py    # Twin 作为 MCP Client 连接外部服务
├── service.py       # 本机服务管理：独立会话启动、状态/停止、launchd 安装
├── doctor.py        # 安装自检：模型服务、模型名、ffmpeg、infomcp
├── api/             # HTTP 接口
└── main.py          # 应用装配
install.sh           # 一条命令装依赖、模型与服务
mcp-servers/         # 三个本地 MCP：info-mcp 转写/OCR、douyin-mcp、xinfo
LICENSE / NOTICE.md  # MIT 许可与第三方组件说明
docs/modules.yaml    # 模块地图（check_conventions 会检查覆盖）
scripts/gateway_check.py
skills/              # Skill 包（content.traffic/...）
tests/
```

## 许可与第三方

代码以 MIT 发布，见 [LICENSE](LICENSE)。运行时用到的模型与组件（Qwen3、bge-m3、SenseVoice、
Paraformer、ffmpeg 等）不随仓库分发，各自许可与归属见 [NOTICE.md](NOTICE.md)。
语音模型适用 FunASR Model License v1.1，要求保留模型名与作者信息。

## 测试

换一台新机器、或想逐项验收安装结果时，按 [新机器验收](docs/fresh-install.md) 走一遍。

```bash
pip install -r requirements-dev.txt   # 含 ruff、mypy 与测试依赖
pytest -q
```

`pytest` 同时执行约定检查（`tests/test_conventions.py`，规则在 `scripts/check_conventions.py`）和共享前端的行为测试（`tests/test_admin_scripts.py`，需要 `node`）。新增管理页前先读 `AGENTS.md` 的工程约束一节。

推送前的门禁装一次：

```bash
git config core.hooksPath .githooks
```

之后 `git push` 会先跑全量检查，失败即拦下；`auto:` 开头的自动保存提交不拦，备份链路不受影响。急事用 `git push --no-verify` 绕过。
