# Twin — 数字分身内容平台

把「我」的作品、阅读与思考数字化，让一个越来越懂我的分身，持续产出能获客、能建立影响力的内容。

完整设计见 [PRD.md](PRD.md)。

## 当前状态

已有管理首页、内置模型网关、任务路由、本地工具注册与异步执行。P0 支持飞书录音收件、后台转写、原消息回传及失败重试。

## 快速开始

```bash
# 1. 环境
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

# 2. 配置
cp -n .env.example .env
# 按需填写本地模型服务地址、DeepSeek 密钥和飞书应用凭据

# 3. 启动 Twin 与内置网关
uvicorn twin.main:app --host 127.0.0.1 --port 2345
```

- 管理后台：[http://127.0.0.1:2345](http://127.0.0.1:2345)
- 内置 OpenAI 兼容模型接口：[http://127.0.0.1:2345/v1/models](http://127.0.0.1:2345/v1/models)
- 健康检查：`GET http://127.0.0.1:2345/healthz`
- 任务列表：`GET http://127.0.0.1:2345/api/tasks`
- 模型路由：`GET http://127.0.0.1:2345/api/routes`
- 事件流（SSE）：`GET http://127.0.0.1:2345/api/events`
- 飞书录音进度：`GET http://127.0.0.1:2345/feishu/inbox`

## 飞书机器人

按 [P0 飞书录音联调](docs/feishu-recordings.md) 创建自建应用、配好 `.env` 并开启长连接；转写走本机 infomcp（SenseVoice / Paraformer），不依赖 Whisper。

| 你发 | 它做什么 |
|---|---|
| 纯文字 | 本地模型对话（`TWIN_LOCAL_CHAT_MODEL`，默认 `qwen3-4b-instruct-2507`），带最近 8 轮上下文 |
| `/新对话`（也认 `/清空`、`/reset`、`新对话`） | 清空上下文，之后从新对话开始 |
| `/帮助`（也认 `/help`） | 回一份当前能力清单 |
| `#记 内容` 或 `记：内容` | 只入库成语料，不回复 |
| 图片（照片或图片文件） | OCR 提取文字，直接把文字回在消息下 |
| 视频链接（B站/YouTube/抖音，含分享卡片） | 下载 + 转写 + 回传带时间戳逐字稿 |
| 录音/音频文件 | 转写 + 回传逐字稿 |

服务由 launchd 托管（开机自启、崩溃重启），内存与运维说明见 [运行与运维](docs/ops.md)。

## 网关与迁移到 Mac mini

1. 从 Gitee 克隆 Twin，在目标 Mac 按快速开始建虚拟环境并创建自己的 `.env`。
2. 同一个 Twin 服务提供管理页与 `/v1/models`、`/v1/chat/completions`、`/v1/embeddings`。Ollama 或 Bionic 提供本地推理，DeepSeek 提供按需云端推理。按实际安装情况设置模型 ID 和服务地址，再在首页点「检测连接」。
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

## 本地工具

```bash
python -m twin.tools register examples/tools/text-stats --enable
```

打开 `http://127.0.0.1:2345/tools` 查看实际注册和可用状态。用户可把 [工具开发与注册规范](docs/tool-development.md) 交给另一个 AI 开发视频转写、下载或其他工具。文档包含清单示例、API 调用和文件交接的方式。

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
├── tools/           # 本地工具登记、文件产物与后台执行
├── feishu/          # 长连接接收、附件下载与录音回传
├── api/             # HTTP 接口
└── main.py          # 应用装配
docs/modules.yaml    # 模块清单（维护员与后台的共同依据）
scripts/gateway_check.py
tests/
```

## 测试

```bash
pytest -q
```
