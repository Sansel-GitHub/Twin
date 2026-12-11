# Web AI 对话

网页版 AI 对话在 `/chat`。**聊天会话**和飞书对话解耦，但**转写出来的内容**统一进内容管理：

| 入口 | 会话存储 | 传输 | 内容入库 |
|---|---|---|---|
| 飞书 | `tasks`（feishu.chat） | 飞书消息 | 共享 `ContentIngestService` |
| 网页 | `conversations` + `chat_messages` | HTTP SSE | 共享 `ContentIngestService` |

两边共享模型网关、MCP 配置和内容入库服务；不共享聊天历史，也不把网页会话塞进飞书任务状态机。
网页对话里解析出的链接、图片、音视频会生成 `mcp.transcribe` 任务，和飞书内容一样进入内容管理。

## 功能

- 左侧会话列表：新对话、切换、删除、重命名
- 流式回复（SSE），支持停止
- Markdown 渲染（标题、列表、代码块、引用、链接、加粗）
- 模型选择（默认 `TWIN_LOCAL_CHAT_MODEL`）
- 自动标题：取第一条用户消息前 30 字
- 历史上下文：最近 20 条、最多 6000 字，避免挤爆本地 8192 token 上下文
- 移动端：侧栏变成抽屉
- 消息复制
- 链接：消息里出现 URL 时，先通过 MCP 调 infomcp 转写，再把逐字稿作为上下文交给模型
- 图片：上传后走 infomcp OCR，把文字作为上下文
- 音频/视频：上传后走 infomcp 转写，把文字作为上下文
- 附件会显示在消息里：图片缩略图、音视频播放器、链接卡片
- `/帮助` 返回网页端能力清单；`/新对话` 提示用侧栏按钮；其它 `/命令` 不会被丢给模型

## 命令

网页端只有识别型命令，没有飞书那套收件箱动作（打标、发云文档都要有「最近一条」的概念）。
词表在 `twin/commands.py`，飞书与网页共用同一组识别规则：

| 输入 | 网页端行为 |
|---|---|
| `/帮助`、`/help` | 返回网页端能做的事 |
| `/新对话`、`/清空`、`/reset` | 提示用左侧「新对话」按钮（每个会话本来就是独立的） |
| 其它 `/xxx` | 说明网页端没有这个命令，并指向 `/帮助` |
| 普通消息 | 交给模型；带附件或链接时命令不生效，按消息处理 |

以前 `/帮助` 会被原样发给本地模型，模型只能猜成「介绍一下你自己」；现在命令在进入模型前就拦下了。

## 数据模型

```text
conversations
  id, title, model, created_at, updated_at

chat_messages
  id, conversation_id, role(user|assistant), content, created_at

chat_attachments
  id, conversation_id, message_id, kind(image|audio|video|link),
  filename, source_url, artifact_id, content_id, transcript, status, error, created_at
```

`chat_attachments` 只保存聊天附件元数据和上下文；真正的内容记录由共享的
`ContentIngestService` 创建，`content_id` 指向对应的 `mcp.transcribe` 任务/内容记录。
附件源文件保存在 `data/artifacts/uploads`，内容文字产物保存在
`data/artifacts/results/<content_id>/...`。

## API

```text
GET    /api/chat/models
GET    /api/chat/conversations
POST   /api/chat/conversations          {"title":"新对话","model":"..."}
GET    /api/chat/conversations/{id}
PATCH  /api/chat/conversations/{id}     {"title":"...","model":"..."}
DELETE /api/chat/conversations/{id}
POST   /api/chat/conversations/{id}/attachments?filename=xxx.png
       body: 原始文件字节 -> attachment JSON
GET    /api/chat/attachments/{id}/file
DELETE /api/chat/attachments/{id}
POST   /api/chat/conversations/{id}/messages
       {"content":"...","model":"...","attachment_ids":["..."]} -> text/event-stream
```

上传接口会同步调用 infomcp 做 OCR/转写；长音频可能需要等一会儿，前端会显示「识别中」。
链接不需要先上传，消息里出现 URL 时，发送接口会在 SSE 流里先处理链接。处理时会读取页面标题，并和 ASR 逐字稿一起放进上下文；标题是正式名称，逐字稿只作参考，避免把 “speed of light / 光速工作法” 之类的同音错误当成新名词。

### SSE 事件

```text
event: meta
data: {"conversation_id":"...","user_message_id":"...","model":"..."}

event: status
data: {"text":"正在本机识别链接…"}

event: attachment
data: {"id":"...","kind":"link","filename":"b23.tv","status":"done","preview":"..."}

event: delta
data: {"text":"你"}

event: delta
data: {"text":"好"}

event: done
data: {"message_id":"...","content":"你好","model":"..."}
```

失败时发送：

```text
event: error
data: {"message":"..."}
```

停止生成时客户端 abort 请求；服务端会把已生成的部分保存为 assistant 消息。

## 代码位置

- `twin/chat.py`：会话/消息/上下文裁剪/流式模型调用
- `twin/chat_media.py`：附件、链接、MCP 转写与 OCR
- `twin/api/chat.py`：HTTP API、上传与 SSE
- `twin/static/chat.html`：前端
- `twin/models.py`：Conversation / ChatMessage / ChatAttachment

## 为什么不复用飞书对话

飞书对话是消息驱动、任务化、单人、没有会话实体；网页需要多会话、历史、流式、删除/重命名。把它们塞进同一张 `tasks` 表会让两种入口互相牵制。

现在的边界是：

- **共享**：模型网关、MCP 配置、`ContentIngestService`、内容管理和分析。
- **不共享**：飞书任务状态机、网页 Conversation/Message、两种入口的传输协议。

如果以后要做「飞书和网页看到同一段对话」，再加一个 conversation bridge 或会话迁移即可；不需要现在把两边耦合。

## 附件和链接的处理

网页对话和飞书复用同一个 `ContentIngestService`，不各写一套转写：

```text
网页上传图片/音视频 -> artifact
                    -> ContentIngestService.transcribe
                    -> infomcp process
                    -> mcp.transcribe 任务 + 文字产物
                    -> ContentService 建内容记录
                    -> chat_attachments.content_id

网页消息里的 URL     -> 抓取页面标题
                    -> ContentIngestService.transcribe
                    -> infomcp process(kind=url)
                    -> mcp.transcribe 任务 + 文字产物
                    -> ContentService 建内容记录
```

聊天上下文仍然由 `ChatService.history` 从 `chat_attachments.transcript` 拼装，
以 `[image：文件名]`、`[audio：文件名]`、`[link：标题]` 标出；系统提示词要求模型把这些内容当作用户已提供的内容。
附件卡片上的「已进入内容管理」链接指向 `/content`，可以直接去内容管理里看这条新内容。
