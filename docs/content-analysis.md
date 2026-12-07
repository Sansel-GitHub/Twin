# 内容管理与流量分析

「内容管理」取代了原来的「飞书录音」页。它不按任务列进度，而是按**内容**列结果：
一段录音、一个视频链接、一张图片，只要本机 MCP 工具把它变成了文字，就会出现在这里，
并由 `content.traffic` Skill 补一份「好在哪」的分析。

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
              content.traffic Skill（一次一条，本地千问）
                              ▼
               content_records 表 + /content 页面
```

- 转写/OCR 由 Twin 的 MCP Client 调 infomcp 完成，不再注册三份本地工具包。
- 飞书和 Web 对话共用 `ContentIngestService`：两个入口只负责收件，入库、`mcp.transcribe` 任务和文字产物走同一条链路。
- 链接入库时会保存页面标题；标题比 ASR 逐字稿更可靠，分析时以标题为正式名称。
- 识别对象只包括 `mcp.transcribe` 任务产出的文字：录音转写、视频链接转写、图片 OCR。
- **转写和分析是解耦的两步**：MCP 转写任务成功后，内容表先出现（此时分析可能是「等待」或「分析中」）；
  分析由后台另起一个 `skill.run` 任务补上，不会等分析完才显示内容。
  即使关闭自动分析，内容表也照常收内容。
- 分析是自动排队，不重复分析同一条内容；失败可在页面点「重试分析」。
- 内容管理默认只显示未归类内容；顶部可切换「全部 / 我的创作 / 草稿灵感」。打上「我的创作」或「草稿灵感」后都留在内容管理，只是从默认收件箱切到对应筛选；移出后会回收件箱。两个集合共用一套配置与打标接口，见 [内容集合](collections.md)。
- 逐字稿仍是工具产物，存在 `data/tools/artifacts/results/<任务ID>/<尝试>/<槽位>/`，
  页面的「打开文件夹」指向的就是这里。分析结果同时写成对应 `skill.run` 任务目录下的 `analysis.json`。

## 草稿灵感：从「收着」到「能开写」

「草稿灵感」不是另一个页面，而是同一条内容上的第二个判断方法。打上这个标签后，
`draft.spark` Skill 会自动跑一次：先找出草稿里真正值得继续做的闪光点，再给出一份
可以直接开写的初稿骨架（标题、钩子、大纲、开头）。

```txt
打上「草稿灵感」标签
        │  CollectionService 标签变化回调
        ▼
 DraftService 入队（同版本不重复入队）
        ▼
 draft.spark Skill（workflow 调用方，读同一份文字产物）
        ▼
 content_drafts 表 → 内容页「草稿闪光点」区块 →「完整初稿」弹窗
```

- 触发只有一个入口：`CollectionService` 的标签变化回调。HTTP、MCP、Skill 打标都会经过它，不需要各自记得触发。
- 纯文字草稿走 `ContentService.add_text()`：写成普通产物并直接建内容行（没有 MCP 任务，所以不经 sync 发现），`analysis_status` 仍是 pending，流量分析照常排队。
- 结果单独存 `content_drafts`（一条内容一行），不往 `content_records` 再加一组 `analysis_*` 列：两套判断方法各自有自己的状态、版本和重试节奏。
- 移出「草稿灵感」不会删除已有拆解；重新加入也不会重复消耗模型（版本没变时）。要重跑用 `POST /api/content/<内容ID>/draft/analyze` 或页面上的「重试拆草稿」。
- `draft.spark` 改提示词后要把 `skill.json` 的 `version` 提一档。版本变化后，同一条内容再次打标才会自动重跑，旧结果不会被静默覆盖。
- 内容删除时，`content_drafts` 行与对应的 `skill.run` 任务一起删掉。

读取接口：

```bash
curl -s localhost:2345/api/drafts                       # 一次取全部，内容页用这个
curl -s localhost:2345/api/content/<内容ID>/draft        # 单条
curl -s -X POST localhost:2345/api/content/<内容ID>/draft/analyze
```

## 发布初稿：文档系统是可替换的一层

草稿拆解完成后可以发布成一份文档，但不把飞书写死在流程里：

```text
DraftService（content_drafts）
        │  render_draft()：初稿 → Markdown
        ▼
PublishService（调用方只认识 Publisher）
        ├─ FeishuDocsPublisher  → 飞书云文档，回 https://feishu.cn/docx/<id>
        └─ LocalPublisher       → data/exports/<时间>-<标题>.md
```

- 选哪个由 `TWIN_PUBLISH_TARGET` 决定：`feishu_docs` / `local`；留空时能配飞书就飞书，否则本地导出。
- 飞书实现需要应用具备 `docx:document:create`、`docx:document`、`drive:drive` 权限。`FEISHU_DOC_FOLDER_TOKEN` 可选：
  填了就把文档建进那个文件夹；留空则建在应用云空间，建完自动把 `full_access` 授给 `FEISHU_OWNER_OPEN_ID`，你在「与我共享」里能看到。
- 换自有内容系统时，只需要新增一个实现 `Publisher` 协议的类，并在 `build_publisher()` 里加一条分支；`DraftService`、飞书命令和 HTTP 接口都不用改。
- 状态自检：`GET /api/publish/status` 返回当前 provider、是否可用、缺什么配置。

调用方式：

```bash
curl -s localhost:2345/api/publish/status
curl -s -X POST localhost:2345/api/content/<内容ID>/publish
```

飞书里发 `/文档` 等价于发布最近一条已拆解完成的草稿。

## Skill 与工具的区别

以前流量分析是一个本地工具 `content.analyze`：判断标准、模型调用、JSON 解析和任务执行都写在
`run.py` 里。现在它们被拆成两层：

| 层 | 位置 | 负责 |
|---|---|---|
| Skill | `skills/content.traffic/` | 怎么判断、输入输出契约、模型参数 |
| 执行器 | `twin/skills/` | 调模型、重试、解析 JSON、按契约校验、任务队列、产物 |

换「怎么判断一条内容值得学、值得讲」只改 Skill 包里的 Markdown；换模型只改平台配置或
`skill.json` 的 `model` 字段。执行器不包含任何流量判断标准。

### `content.traffic` 包

```text
skills/content.traffic/
  skill.json     # id / version / 输入输出 schema / 温度 / 截取长度
  prompt.md      # 判断方法（system prompt）
  request.md     # 用户消息模板，{{text}}、{{title}} 等
  README.md
```

输入：

| 字段 | 说明 |
|---|---|
| `text` | 正文；自动去掉 ASR 时间戳 |
| `title` / `source_url` | 可选；标题会作为正式名称，提示词会优先采用 |
| `focus` | 可选，默认「自媒体流量（抖音、视频号、小红书、B站）」 |
| `max_chars` | 可选，默认 6000；超长会保留开头 70% 和结尾 30% |

输出保留页面需要的全部字段：

```text
score, verdict, summary,
hook { text, type, why },
strengths [{ point, evidence, traffic }],
audience, angles, risks, model, char_count
```

`model` 和 `char_count` 由执行器补。改提示词或输出契约后提升 `skill.json` 的 `version`；
内容页会显示 `content.traffic v1.0.0`，旧分析不会被静默覆盖。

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

## Skill 注册表

打开 <http://127.0.0.1:2345/skills> 可以看到已注册 Skill、版本、状态、输出字段和完整提示词。
注册表直接扫描 `skills/` 目录，不需要重启；改完 Markdown 刷新页面即可。

```bash
curl -s localhost:2345/api/skills
curl -s localhost:2345/api/skills/content.traffic
```

运行一个 Skill（异步任务）：

```bash
curl -s -X POST localhost:2345/api/skills/content.traffic/run \
  -H 'Content-Type: application/json' \
  -d '{"text":"要分析的正文","input":{"title":"可选标题"}}'

curl -s localhost:2345/api/skills/tasks/<task_id>
```

外部 Agent 也可以通过 Twin MCP 的 `skills_list`、`skill_run`、`skill_result` 调用。

## 状态与开关

| 状态 | 含义 |
|---|---|
| 等待分析 | 已发现内容，还没轮到；若显示「分析 Skill 未就绪」，检查 `skills/content.traffic/skill.json` 是否 `enabled` |
| 分析中 | 已提交 `skill.run` 任务，本地千问正在读 |
| 已完成 | 分析结果已写入，页面展示 |
| 分析失败 | 模型服务不可用、内容过短或返回格式异常；点重试 |

- `TWIN_CONTENT_ANALYSIS=0`：关闭自动分析，只做内容收拢。
- 自动分析一次只跑一条，避免和飞书对话抢本地模型内存。
- 页面每 4 秒刷新一次。
- 模型地址和模型 ID 仍由 `TWIN_LOCAL_MODEL_BASE_URL`、`TWIN_LOCAL_CHAT_MODEL` 控制；
  执行器走 Twin 的模型网关，超时会按 Skill 的 `timeout_seconds` 放宽。

## API

```bash
curl -s localhost:2345/api/content
curl -s localhost:2345/api/content/<内容ID>/text
curl -s -X POST localhost:2345/api/content/<内容ID>/analyze
curl -s -X POST 'localhost:2345/api/content/<内容ID>/reveal?folder=true'
```

接口沿用本机 Owner 校验：浏览器同源访问可用；非本机请求需要 `TWIN_TOOLS_TOKEN`。

## 旧工具

`content.analyze` 工具包已从仓库移除，内容分析不再经过 Tools 广场。
数据目录里可能还留着历史安装版本；它不会再被自动调用，已有分析结果和历史任务仍然保留。
如果希望 Tools 广场不再显示它，可在 Mac mini 上执行：

```bash
.venv/bin/python -m twin.tools disable content.analyze
```
