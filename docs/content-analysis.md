# 内容管理与流量分析

「内容管理」取代了原来的「飞书录音」页。它不按任务列进度，而是按**内容**列结果：
一段录音、一个视频链接、一张图片，只要本机 MCP 工具把它变成了文字，就会出现在这里，
并由本地千问补一份「好在哪」的分析。

## 数据怎么流动

```text
飞书录音 / 音频文件 ─┐
飞书视频链接 ────────┤
飞书图片 / 图片文件 ─┤
Web 对话音频/图片 ───┤─> ContentIngestService ─> MCP Client ─> infomcp process
Web 对话链接 ────────┘                              │
                                                    ▼
                                    Twin artifact 里的文字（mcp.transcribe 任务）
                              │
                   ContentService 发现并去重
                              ▼
              content.analyze（本地千问，一次一条）
                              ▼
               content_records 表 + /content 页面
```

- 转写/OCR 由 Twin 的 MCP Client 调 infomcp 完成，不再注册三份本地工具包。
- 飞书和 Web 对话共用 `ContentIngestService`：两个入口只负责收件，入库、`mcp.transcribe` 任务和文字产物走同一条链路。
- 链接入库时会保存页面标题；标题比 ASR 逐字稿更可靠，分析时以标题为正式名称。
- 识别对象只包括 `mcp.transcribe` 任务产出的文字：录音转写、视频链接转写、图片 OCR。
- **转写和分析是解耦的两步**：MCP 转写任务成功后，内容表先出现（此时分析可能是「等待」或「分析中」）；
  分析由后台另起一个 `content.analyze` 任务补上，不会等分析完才显示内容。
  即使关闭自动分析，内容表也照常收内容。
- 分析是自动排队，不重复分析同一条内容；失败可在页面点「重试分析」。
- 打上「我的创作」的内容会从内容管理移到 `/creation`；内容管理默认只显示未打标的内容，移出后会回来。
- 逐字稿仍是工具产物，存在 `data/tools/artifacts/results/<任务ID>/<尝试>/<槽位>/`，
  页面的「打开文件夹」指向的就是这里。

## 页面

打开 <http://127.0.0.1:2345/content>。

| 列 | 内容 |
|---|---|
| 来源时间 | 飞书消息时间、Web 对话附件时间；没有父任务时是 MCP 转写任务创建时间 |
| 内容属性 | 录音 / 视频链接 / 图片 OCR，附文件名、时长或链接、字数 |
| 预览 | 标题 + 前 240 字；点「全文」看完整文字 |
| 分析结果（好在哪） | 评分、一句话结论、钩子、前两条强项、可延展选题；点「完整分析」看全部 |

在任意一行上**点右键**会打开菜单，可以直接：

- 打开所在文件夹
- 在 Finder 中显示逐字稿文件
- 查看完整文字
- 重新分析
- 删除内容与文件

「打开文件夹」调用本机 `open`，因此只在 Mac 本机、且通过本机回环地址访问时有效。
原来的任务列表仍在 `/feishu/tasks`，保留给失败重试和原始录音下载。

## 删除

预览区的「删除」按钮或右键菜单的「删除内容与文件」会做一次真删除：

- 删除逐字稿/OCR 文字产物和分析 JSON/Markdown
- 删除对应的原录音/图片上传文件
- 删除内容记录、转写任务、分析任务记录
- 正在转写或正在分析时返回 409，等任务结束后再删

删除后无法恢复。文件先删、记录后删；如果文件删除失败，接口会报错并保留记录，方便重试。

## 分析工具

```bash
python -m twin.tools validate examples/tools/content-analyze
python -m twin.tools register examples/tools/content-analyze --enable --allow owner_api workflow
```

工具包在 `examples/tools/content-analyze/`，协议与其它工具一致：

- 文件槽：`text`（必填，传文字产物的 artifact ID）
- 输入：`focus`（可选，默认「自媒体流量」）、`max_chars`（默认 6000）、
  `title` / `source_url`（可选，由内容记录传入；有标题时提示词会以标题为准）
- 输出：`score`、`verdict`、`summary`、`hook`、`strengths`、`audience`、`angles`、`risks`、
  `model`、`char_count`
- 产物：`analysis`（JSON）、`analysis_md`（Markdown）

它只读下面几个环境变量，Twin 从 `.env` 注入；飞书密钥不会进入工具进程：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `TWIN_LOCAL_MODEL_BASE_URL` | `http://127.0.0.1:1235/v1` | 本地 OpenAI 兼容服务 |
| `TWIN_LOCAL_CHAT_MODEL` | `qwen3-4b-instruct-2507` | 千问模型 ID |
| `TWIN_LOCAL_MODEL_API_KEY` | 空 | 本地服务要求鉴权时才填 |
| `TWIN_MODEL_TTL` | `120` | 分析完闲置多久卸载模型 |

工具直接请求本地模型服务，不经过云端。超长逐字稿会保留开头 70% 和结尾 30%，并在提示词里说明。默认截取 6000 字以适配本地 8192 token 上下文；超限会自动缩小截取范围重试。
分析请求带 JSON Schema 约束；输出被截断或格式不完整时会自动重试。

## 状态与开关

| 状态 | 含义 |
|---|---|
| 等待分析 | 已发现内容，还没轮到；若显示「分析工具未就绪」，先注册并启用 `content.analyze` |
| 分析中 | 已提交工具任务，本地千问正在读 |
| 已完成 | 分析结果已写入，页面展示 |
| 分析失败 | 模型服务不可用、内容过短或返回格式异常；点重试 |

- `TWIN_CONTENT_ANALYSIS=0`：关闭自动分析，只做内容收拢。
- 自动分析一次只跑一条，避免和飞书对话抢本地模型内存。
- 页面每 4 秒刷新一次。

## API

```bash
curl -s localhost:2345/api/content
curl -s localhost:2345/api/content/<内容ID>/text
curl -s -X POST localhost:2345/api/content/<内容ID>/analyze
curl -s -X POST 'localhost:2345/api/content/<内容ID>/reveal?folder=true'
```

接口沿用本机 Owner 校验：浏览器同源访问可用；非本机请求需要 `TWIN_TOOLS_TOKEN`。
