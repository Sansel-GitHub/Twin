# Twin 与 MCP

Twin 现在同时是 MCP 的**服务端**和**客户端**：

| 方向 | 用途 | 管理入口 |
|---|---|---|
| Twin 作为 MCP **Server** | DSH / Claude / Trae 读取 Twin 的内容、任务、工具和 Skill | `/mcp` 上半部分 |
| Twin 作为 MCP **Client / Host** | 把 infomcp 等外部 MCP 接进 Twin，测试并调用其工具 | `/mcp` 的「外部 MCP 服务」 |

两者互不影响；内容管理自动分析链路不变。

## 内容处理链路

Twin 自己不再维护本地工具包。录音、视频链接、图片的转写/OCR 走 MCP Client 调 infomcp，
X 长文走 xinfo，抖音链接走 douyin；内容流量分析在 Skill 层（见 [内容管理与流量分析](content-analysis.md)）。
外部 MCP 的调用约定是「输入一次、产出文字或文件」，Twin 把结果归档成 artifact 再入库。

## Twin 作为 MCP Server

独立 stdio 进程，只调用 Twin 的本机 HTTP API；不直接读数据库，也不常驻。

```bash
.venv/bin/python -m twin.mcp_server
```

暴露的工具：

| 工具 | 作用 |
|---|---|
| `twin_health` | 检查 Twin 是否在线 |
| `content_list` | 列出内容管理里的文字及分析状态；默认不含已归类内容 |
| `content_get` | 按 ID 读取内容，可选返回全文 |
| `content_analyze` | 重新排队内容分析（底层走 `content.traffic` Skill） |
| `skills_list` | 列出已注册 Skill、版本、输入/输出字段和提示词摘要 |
| `skill_run` | 用指定 Skill 分析一段文字，返回异步任务 |
| `skill_result` | 读取一次 Skill 运行的状态、输出与产物 |
| `collections_list` | 列出我的创作 / 草稿灵感及数量 |
| `collection_items` | 读取一个集合的内容与汇总 |
| `collection_tag` | 把内容加入或移出一个集合 |
| `task_list` | 列出最近任务 |
| `creation_list` | 读「我的创作」集合、平台指标与互动率 |
| `creation_tag` | 给内容打「我的创作」「草稿灵感」或其它标签 |
| `creation_metrics` | 回写播放、点赞、收藏、评论、发布时间 |

只读工具为主；`content_analyze`、`skill_run`、`collection_tag`、`creation_tag` 和 `creation_metrics` 会写任务/内容数据，但不会删除内容、执行任意工具。
`skill_run` 只运行 `skills/` 下已登记的 Skill，不接受任意提示词或代码。

### 接入 DSH

新增一个配置型 bundle（和 `infomcp-mcp` 同样的方式）：

```yaml
- insert:
    - id: twin-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: twin
        transport: stdio
        command: /Users/sanselbot/Desktop/content-twin/.venv/bin/python
        args: ['-m', 'twin.mcp_server']
        cwd: /Users/sanselbot/Desktop/content-twin
        env:
          TWIN_MCP_BASE_URL: http://127.0.0.1:2345
        toolCallTimeoutMs: 120000
        failOnStartupError: true
```

之后 DSH 会看到 `mcp__twin__*`。`/mcp` 页面有同样的配置和一键复制。

### 通用 mcpServers 配置

```json
{
  "mcpServers": {
    "twin": {
      "command": "/Users/sanselbot/Desktop/content-twin/.venv/bin/python",
      "args": ["-m", "twin.mcp_server"],
      "cwd": "/Users/sanselbot/Desktop/content-twin",
      "env": {"TWIN_MCP_BASE_URL": "http://127.0.0.1:2345"}
    }
  }
}
```

## Twin 作为 MCP Client / Host

`/mcp` 页面的「外部 MCP 服务」区域可以：

- 新增/编辑/删除外部 MCP Server（stdio 或 Streamable HTTP）
- 测试连接，自动发现工具及 `input_schema`
- 查看工具说明
- 直接填参数调用，查看结构化结果

当前已接入的 **infomcp** 示例：

| 项 | 值 |
|---|---|
| 传输 | stdio |
| 命令 | `/Users/sanselbot/Desktop/mcp-collection/info-mcp/.venv/bin/python` |
| 参数 | `["-m", "infomcp.mcp_server"]` |
| 工作目录 | `/Users/sanselbot/Desktop/mcp-collection/info-mcp` |
| 环境 | `INFOMCP_LLM_BASE_URL` / `INFOMCP_LLM_MODEL` |

它会发现 `process`、`submit`、`wait`、`result`、`list_jobs`、`cancel` 六个工具。
Twin 通过 stdio 拉起 infomcp 的 MCP 进程，验证/调用完再关闭；infomcp 的任务库在自己的 `data/` 里，跨调用可继续查。

抖音链接单独接 **douyin** 服务，因为它需要 Chrome 回退：

| 项 | 值 |
|---|---|
| 传输 | stdio |
| 命令 | `/Users/sanselbot/Desktop/mcp-collection/douyin-mcp/.venv/bin/python` |
| 参数 | `["-m", "douyin_mcp.server"]` |
| 工作目录 | `/Users/sanselbot/Desktop/mcp-collection/douyin-mcp` |
| 环境 | `DOUYIN_MCP_MODEL_DIR`（SenseVoice 模型目录）、`DOUYIN_MCP_FFMPEG` |

它只有一个工具 `douyin_asr`：`{"share": "<短链或分享文案>"}`，返回 `text`、`language`、`duration_sec`。
yt-dlp 直接下抖音音轨会被判 403，douyin MCP 改为用 Chrome 打开公开作品页，监听播放器实际请求的 CDN 音轨，
再用 FFmpeg 转 16 kHz WAV 交给本机 SenseVoice。

`ContentIngestService` 按链接域名分流：`douyin.com` / `iesdouyin.com` 调 `douyin` 服务的 `douyin_asr`，
其它链接、录音、图片仍走 `TWIN_TRANSCRIBE_SERVER` 的 `process`。分流只看链接主机名，不看服务名称，
所以服务在 `/mcp` 页必须登记为 `douyin`。

X / Twitter 长文由 **xinfo** 解析成图文 Markdown：

| 项 | 值 |
|---|---|
| 传输 | stdio |
| 命令 | `/Users/sanselbot/Desktop/Xinfo/.venv/bin/python` |
| 参数 | `["-m", "xinfo.server"]` |
| 工作目录 | `/Users/sanselbot/Desktop/Xinfo` |

工具 `x_article`：`{"share": "<帖子链接或含链接的分享文案>"}`，返回 `title`、`author`、`created_at`、
`text`（带 `![](...)` 图片的 Markdown）、`images`、`char_count`。它走 FxEmbed 的
`api.fxtwitter.com/2/status/<id>`，不需要渲染网页，所以比视频链路快一个数量级（实测 1.5 秒，抖音要 20 秒级）。

`ContentIngestService` 把 `x.com` / `twitter.com` 路由到 `xinfo`，服务名必须登记为 `xinfo`；
标题取接口返回的文章标题，`_link_title` 对 x.com 不再发匿名 HTML 请求（实测必超时 8 秒）。
内容页把带图片的 Markdown 渲染成图文（标题、列表、引用、代码块、配图），逐字稿仍按等宽原文显示；
列表预览会去掉 Markdown 记号。

### 连接配置

| 传输 | 字段 |
|---|---|
| stdio | `command`、`args`（JSON 数组）、`cwd`、`env`（JSON 对象） |
| HTTP | `url`，例如 `http://127.0.0.1:8766/mcp` |

stdio 子进程只继承基础环境变量（PATH/HOME/LANG/TMPDIR 等）加上服务自己的 `env`，不会拿到 Twin 的飞书密钥或其它 `TWIN_*` 环境。

### 数据与安全

- 外部服务配置保存在 SQLite 表 `mcp_servers`。
- 每次测试/调用都会重新拉起 stdio 进程并 `initialize`，不在 Twin 进程里长期持有连接。
- 工具调用有超时；超时或断连会把状态标为「连接失败」并保留错误。
- 只应接入本机信任的 MCP Server；MCP 能读取本机路径。

## 和内容流水线的关系

飞书录音、视频链接、图片的流水线现在直接走 MCP Client：

1. `RecordingWorkflow` 下载源文件或拿到链接；
2. 通过 MCP Client 调 infomcp 的 `process`；
3. 把返回的逐字稿/OCR 文字写成 Twin artifact；
4. 创建一个 `mcp.transcribe` 任务；
5. `ContentService` 发现这个任务，进入内容管理，再排队 `content.traffic` Skill。

这样：

- Skills 负责判断方法，外部能力统一由 MCP Client 接入；
- infomcp 只维护一份，DSH 和 Twin 都通过 MCP 使用它；
- 内容管理仍然按任务先出现、分析后补上，保持解耦；
- 想换别的转写 MCP，只需要在 `/mcp` 页接入，并设置 `TWIN_TRANSCRIBE_SERVER`。

## 依赖

```bash
uv pip install -r requirements.txt
# 或
.venv/bin/python -m pip install 'mcp>=2.3,<3'
```

没装 `mcp` 时 Twin 仍能启动，`/mcp` 页面会提示缺少依赖；MCP Server/Client 功能不可用。
