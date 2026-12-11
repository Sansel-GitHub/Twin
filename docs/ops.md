# 运行与运维（本机）

## 由 launchd 托管（可选）

`install.sh` 用 `nohup` 起后台进程，重启机器就没了。想开机自启、崩溃自动重启，给 Twin
装一个用户级 LaunchAgent。把下面模板里的 `<仓库路径>` 换成实际路径，存成
`~/Library/LaunchAgents/ai.twin.server.plist`：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>ai.twin.server</string>
  <key>ProgramArguments</key>
  <array>
    <string><仓库路径>/.venv/bin/python</string>
    <string>-m</string><string>uvicorn</string>
    <string>twin.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>2345</string>
  </array>
  <key>WorkingDirectory</key><string><仓库路径></string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string><仓库路径>/logs/twin-server.log</string>
  <key>StandardErrorPath</key><string><仓库路径>/logs/twin-server.log</string>
</dict></plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ai.twin.server.plist
launchctl list | grep twin
launchctl kickstart -k gui/$(id -u)/ai.twin.server
launchctl bootout gui/$(id -u)/ai.twin.server
```

注意：`ProgramArguments` 用 `.venv/bin/python -m uvicorn`，不要用 `.venv/bin/uvicorn`——
用 console script 启动时 launchd 会因 macOS 的 venv 权限检查报 `PermissionError: pyvenv.cfg`。

飞书长连接不用单独托管：Twin 启动时会拉一个监督子进程，凭据变化自动重连。
本地模型服务由 Ollama / LM Studio / Bionic 各自托管，Twin 不负责拉起。

## 内存策略

| 场景 | 峰值 | 释放时机 |
|---|---|---|
| 飞书对话（本地模型） | ≈3.5 GB | LM Studio/Bionic 请求带 `ttl=120`；Ollama 按 `OLLAMA_KEEP_ALIVE` |
| 内容流量分析（本地千问） | ≈3.5 GB | 同上，分析完闲置后卸载 |
| 外文翻译 | ≈3.6 GB | infomcp 请求带 `ttl=60`（LM Studio/Bionic） |
| 中文转写（Paraformer） | ≈2.3 GB | 模型闲置 300 秒释放；torch 运行时约 1.2 GB 常留 |
| 图片 OCR / 链接下载 | 极小 | 立即 |

- `TWIN_MODEL_TTL`（`.env`）：本地模型闲置多少秒后卸载，默认 120。**只对 LM Studio / Bionic
  （端口 1234/1235）生效**；Ollama 忽略这个字段，用 `OLLAMA_KEEP_ALIVE` 控制。
- `INFOMCP_LLM_TTL`：infomcp 翻译请求的 TTL，默认 60 秒。
- `INFOMCP_PARA_IDLE`：Paraformer 闲置释放秒数，默认 300。
- 想彻底不加载 torch：`INFOMCP_ASR_ENGINE=sensevoice`。

## 常见排查

```bash
curl -s localhost:2345/healthz     # Twin 是否活着
python -m twin.doctor              # 逐项检查模型服务、模型名、ffmpeg、infomcp
ollama ps                          # 当前加载的模型（Ollama）
~/.lmstudio/bin/lms ps             # 当前加载的模型与 TTL（LM Studio / Bionic）
tail -20 logs/twin.log             # Twin 日志
```

- 对话/翻译报错：确认本地模型服务地址能返回模型列表（`curl -s 127.0.0.1:11434/v1/models`，
  LM Studio / Bionic 是 `127.0.0.1:1235/v1/models`）；模型名对不上就改 `.env` 里的 `TWIN_LOCAL_*_UPSTREAM_MODEL`。
- 飞书没反应：`logs/` 或 `~/Library/Logs/` 里的 twin-feishu 日志，`launchctl list | grep twin`；
  没有凭据时连接器会空转，打开 `/setup` 扫码。
- 任务卡住：`GET /api/tasks`，或转写任务页 `http://127.0.0.1:2345/feishu/tasks` 看阶段与错误。
- 内容没出现：先看 `http://127.0.0.1:2345/content` 与 `GET /api/content`；分析一直「等待」时检查 `skills/content.traffic/skill.json` 的 `enabled`，以及模型网关是否可用。
- 管理后台导航消失：所有管理页统一为「管理首页 / AI 对话 / 内容管理 / Skills / MCP / API」；API 页在 `/api`，Swagger 在 `/docs`。
- MCP 页显示「缺少 mcp 依赖」：在 Twin 的 venv 执行 `.venv/bin/python -m pip install 'mcp>=2.3,<3'`，刷新 `/mcp`。
- MCP 工具调用失败：确认 Twin 在 `TWIN_MCP_BASE_URL`（默认 `http://127.0.0.1:2345`）上；MCP 进程由 DSH/客户端按需拉起，不常驻。
- 外部 MCP 服务测试失败：检查 `/mcp` 里的 command/args/cwd/env。infomcp 的 command 指向
  `mcp-servers/info-mcp/.venv/bin/python`，cwd 指向 `mcp-servers/info-mcp`；用 `install.sh` 装过的话首次启动已自动登记。
