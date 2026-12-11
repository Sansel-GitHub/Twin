# 运行与运维（本机）

## 服务管理

`install.sh` 用 `twin.service` 起进程：它用独立会话启动（`start_new_session`），
所以关掉终端、或者从工具/agent 会话里安装完后，进程都不会跟着被回收。
以前用 `nohup ... &` 起的方式在那种环境里会被整组杀掉，这是那次"装完就挂"的根因。

```bash
.venv/bin/python -m twin.service start      # 启动（已在跑就直接返回）
.venv/bin/python -m twin.service status     # 健康检查 + PID
.venv/bin/python -m twin.service restart    # 改完代码必须重启才生效
.venv/bin/python -m twin.service stop       # 先 SIGTERM，5 秒不退再 SIGKILL
tail -f logs/twin.log                       # 日志
```

### 开机自启（launchd）

```bash
.venv/bin/python -m twin.service install    # 写 plist、bootstrap、等健康检查
.venv/bin/python -m twin.service uninstall  # bootout 并删除 plist
```

**别让两套东西同时管同一个端口。** launchd 有 KeepAlive，手动起的进程占着端口时它会
每 10 秒重启一次、静默失败，`launchctl list` 里只会看到一个不断变化的退出码。现在
`stop` 和 `restart` 会先 `bootout` 掉 launchd 再收拾端口上遗留的 Twin 进程，
`start` 发现 launchd 已托管时不会再起第二个；`status` 会点出端口上有几个 Twin 进程。

`install` 会按当前仓库和 Python 路径生成 `~/Library/LaunchAgents/ai.twin.server.plist`
（RunAtLoad + KeepAlive），不需要手改模板。注意 `ProgramArguments` 必须是
`.venv/bin/python -m uvicorn`，不要用 `.venv/bin/uvicorn`——后者在 launchd 下会因为
macOS 的 venv 权限检查报 `PermissionError: pyvenv.cfg`。

**如果 `install` 报 `5: Input/output error`**：说明当前不是你的登录会话（agent、CI、
远程脚本里很常见），launchd 不认。在**你自己的 Terminal** 里跑一次同样的命令即可：

```bash
cd <仓库路径> && .venv/bin/python -m twin.service install
launchctl print gui/$(id -u)/ai.twin.server | head -5
```

飞书长连接不用单独托管：Twin 启动时会拉一个监督子进程，凭据变化自动重连。
本地模型服务由 Ollama / LM Studio / Bionic 各自托管，Twin 不负责拉起。

## 发布（给人看的一键脚本）

仓库根目录的 `发布.command` 双击即可：提交本地改动 → 推 `github main`（pre-push 会先跑测试）
→ 同步到 Gitee（`origin`，`https://gitee.com/sansel/Twin`，跳过重复测试）→ 需要时把 infomcp 发到 PyPI。

- **推 `main` 不会发 PyPI**，只有 `infomcp-v*` 的 tag 才触发 `.github/workflows/publish-infomcp.yml`。
- 发新版 infomcp：改 `mcp-servers/info-mcp/infomcp/__init__.py` 的 `__version__`，双击脚本，
  它发现版本比 PyPI 高就问一句，回车 `y` 打 tag 并推上去，CI 用 Trusted Publisher 发布。
- 发布失败（`invalid-publisher`）多半是 PyPI 一侧没配好：Trusted Publisher 的 Environment 必须写成
  `pypi`，跟 workflow 里的 `environment: pypi` 对齐；也可以在仓库 Secrets 里加 `PYPI_API_TOKEN` 兜底。
  配好后在 Actions 里对 `Publish infomcp` 点 Run workflow 重跑，不必重新打 tag。
- 版本号只维护这一处：`pyproject.toml` 用 `dynamic = ["version"]` 从 `__version__` 读。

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
- B站/YouTube 转写失败、飞书连不上：多半是环境里挂着连不上的代理。`python -m twin.doctor`
  会报「代理 … 连不上」；`unset HTTP_PROXY HTTPS_PROXY ALL_PROXY` 后重启服务再试。
- 内容没出现：先看 `http://127.0.0.1:2345/content` 与 `GET /api/content`；分析一直「等待」时检查 `skills/content.traffic/skill.json` 的 `enabled`，以及模型网关是否可用。
- 管理后台导航消失：所有管理页统一为「管理首页 / AI 对话 / 内容管理 / Skills / MCP / API」；API 页在 `/api`，Swagger 在 `/docs`。
- MCP 页显示「缺少 mcp 依赖」：在 Twin 的 venv 执行 `.venv/bin/python -m pip install 'mcp>=2.3,<3'`，刷新 `/mcp`。
- MCP 工具调用失败：确认 Twin 在 `TWIN_MCP_BASE_URL`（默认 `http://127.0.0.1:2345`）上；MCP 进程由 DSH/客户端按需拉起，不常驻。
- 外部 MCP 服务测试失败：检查 `/mcp` 里的 command/args/cwd/env。infomcp 的 command 指向
  `mcp-servers/info-mcp/.venv/bin/python`，cwd 指向 `mcp-servers/info-mcp`；用 `install.sh` 装过的话首次启动已自动登记。
