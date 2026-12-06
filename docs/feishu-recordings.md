# P0 飞书录音联调

本人在手机飞书单聊发一份录音。Twin 保存任务、回复接收确认，Mac mini 下载音频后通过 MCP Client 调用 infomcp 的 `process`，完成后在原消息下回传可打开的逐字稿附件。Mac mini 上的 [内容管理](http://127.0.0.1:2345/content) 会展示转写后的文字和流量分析；[转写任务](http://127.0.0.1:2345/feishu/tasks) 可以看进度、下载原始录音和逐字稿，以及重试失败的任务。

## 1. 准备飞书自建应用

1. 在飞书开放平台创建自建应用，打开机器人能力，把应用可用范围设为本人。
2. 开通接收单聊消息（`im:message.p2p_msg:readonly`）、读取和上传文件资源（`im:resource`）和以应用身份发送消息（`im:message:send_as_bot`）。按开放平台提示补充应用身份调用附件下载和回复所需权限。
3. 在 Mac mini 的 `.env` 中填写 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`。启动 `python -m twin.feishu --identify` 后，在开发者后台选择使用长连接接收事件，订阅 `im.message.receive_v1`，发布应用。
4. 在手机单聊给机器人发一条简单消息。终端会输出你的 `FEISHU_OWNER_OPEN_ID`。把它填进 `.env`，退出识别进程。识别模式只输出单聊发送者的 ID。

[飞书机器人权限与发布](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/guide/faq) · [飞书长连接](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/event-subscription-guide)

## 2. 接入 infomcp 并启动服务

转写不再注册本地工具包，而是走 MCP Client：

1. 按 [Twin 与 MCP](mcp.md) 在 `/mcp` 页新增 infomcp；
2. 点「测试」，确认发现 `process/submit/wait/result/list_jobs/cancel`；
3. `.env` 里保持 `TWIN_TRANSCRIBE_SERVER=infomcp`（默认值）。

安装依赖见项目 [README](../README.md)；infomcp 自己的 `ffmpeg`、模型和 venv 见 [info-mcp README](../../mcp-collection/info-mcp/README.md)。

在同一工作目录用两个终端启动，两个进程共用 `.env` 中的数据目录和 SQLite 文件。

```bash
uvicorn twin.main:app --host 127.0.0.1 --port 2345
```

```bash
python -m twin.feishu
```

长连接由 SDK 向飞书发起。`POST /feishu/events` 另支持明文 HTTP 事件回调，配置 `FEISHU_VERIFICATION_TOKEN` 后启用。两个入口都只接受配置的 `open_id` 的单聊消息。

## 3. 手机验收

1. 先发一段短 `.m4a` 或 `.mp3` 文件。确认收到接收提示和逐字稿附件，在手机打开后能看到时间戳。
2. 再发一段约 50 MB 的真实录音。比较原录音与逐字稿，记录转写总耗时，并在 [转写任务](http://127.0.0.1:2345/feishu/tasks) 确认两份文件都可下载。
3. 模拟处理途中重启后端。确认任务沿已保存的阶段接续，下载成功的原录音和已完成的转写都可复用。若回复失败，在转写任务页点「重试」继续交付。

已通过的自动化用例包括 50 MiB 流式附件、重复投递、单聊权限检查、回复失败后续跑，以及从已保存的回复阶段恢复。真实飞书账号验收以以上手机测试为准。
