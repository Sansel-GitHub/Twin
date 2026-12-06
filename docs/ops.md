# 运行与运维（本机）

## 由 launchd 托管的服务

| Label | 作用 | 日志 |
|---|---|---|
| `ai.elementlabs.llmster-login` | 登录时拉起 LM Studio 后台（`lms daemon up` + 检查 1235 端口） | `~/Library/Logs/llmster-login.log` |
| `ai.twin.server` | Twin 主服务（`127.0.0.1:2345`），崩溃自动重启 | `~/Library/Logs/twin-server.log` |
| `ai.twin.feishu` | 飞书长连接接收事件 | `~/Library/Logs/twin-feishu.log` |
| `ai.llmstudio.idle-unload` | 每 5 分钟清理闲置模型 | `~/Library/Logs/lmstudio-idle-unload.log` |

```bash
launchctl list | grep -E "twin|llmster|idle"
launchctl kickstart -k gui/$(id -u)/ai.twin.server
launchctl bootout gui/$(id -u)/ai.twin.server
```

注意：Twin 的 `ProgramArguments` 用 `.venv/bin/python -m uvicorn`，不要用 `.venv/bin/uvicorn`——
用 console script 启动时 launchd 会因 macOS 的 venv 权限检查报 `PermissionError: pyvenv.cfg`。

## 内存策略

| 场景 | 峰值 | 释放时机 |
|---|---|---|
| 飞书对话（本地模型） | ≈3.5 GB | 请求带 `ttl=120`，闲置 2 分钟卸载 |
| 内容流量分析（本地千问） | ≈3.5 GB | Skill 请求同样带 `ttl`，分析完闲置 2 分钟卸载 |
| 外文翻译 | ≈3.6 GB | 请求带 `ttl=60`，闲置 1 分钟卸载 |
| 中文转写（Paraformer） | ≈2.3 GB | 模型闲置 300 秒释放；torch 运行时约 1.2 GB 常留 |
| 图片 OCR / 链接下载 | 极小 | 立即 |

- `TWIN_MODEL_TTL`（`.env`）：Twin 请求本地模型时带的 TTL，默认 120 秒。
- `INFOMCP_LLM_TTL`：infomcp 翻译请求的 TTL，默认 60 秒。
- `INFOMCP_PARA_IDLE`：Paraformer 闲置释放秒数，默认 300。
- `ai.llmstudio.idle-unload`：兜底，按「总 TTL − 剩余 TTL = 闲置时长 ≥ 5 分钟」卸载 IDLE 模型，
  因为 LM Studio 1.2.5 里 `settings.json` 的 `jitModelTTL` 实测不生效，只能由客户端带 ttl 或外部卸载。
- 想彻底不加载 torch：`INFOMCP_ASR_ENGINE=sensevoice`。

## 常见排查

```bash
curl -s localhost:2345/healthz            # Twin 是否活着
~/.lmstudio/bin/lms ps                    # 当前加载的模型与 TTL
~/.lmstudio/bin/lms ls                    # 磁盘上的模型
tail -20 ~/Library/Logs/twin-feishu.log   # 飞书长连接
```

- 飞书没反应：先看 `twin-feishu.log` 与 `launchctl list | grep twin`；长连接断了会由 KeepAlive 自动重启。
- 对话/翻译报错：确认 LM Studio 的本地服务器在 1235 上（`curl -s localhost:1235/v1/models`）。
- 任务卡住：`GET /api/tasks`，或转写任务页 `http://127.0.0.1:2345/feishu/tasks` 看阶段与错误。
- 内容没出现：先看 `http://127.0.0.1:2345/content` 与 `GET /api/content`；分析一直「等待」时检查 `skills/content.traffic/skill.json` 的 `enabled`，以及模型网关是否可用。
- 管理后台导航消失：所有管理页统一为「管理首页 / AI 对话 / 内容管理 / Skills / Tools 广场 / MCP / API」；API 页在 `/api`，Swagger 在 `/docs`。
- MCP 页显示「缺少 mcp 依赖」：在 Twin 的 venv 执行 `.venv/bin/python -m pip install 'mcp>=2.3,<3'`，刷新 `/mcp`。
- MCP 工具调用失败：确认 Twin 在 `TWIN_MCP_BASE_URL`（默认 `http://127.0.0.1:2345`）上；MCP 进程由 DSH/客户端按需拉起，不由 launchd 常驻。
- 外部 MCP 服务测试失败：检查 `/mcp` 里的 command/args/cwd/env。infomcp 的 command 要指向 `mcp-collection/info-mcp/.venv/bin/python`，cwd 指向 `info-mcp`。
