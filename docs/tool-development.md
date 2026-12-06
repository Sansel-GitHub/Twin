# Twin 工具开发与注册规范 v1

> 注意：本文是 Twin 本地工具包规范与示例。2026-12 起，infomcp 的三份本地适配器已从 Tools 广场移除，转写/OCR 改走 MCP Client；内容流量分析已迁到 Skill 层（`skills/content.traffic/`）。需要本机进程执行、文件进出的能力才做成本地工具。

工具包是一个独立目录，至少有 `tool.json` 和一个 Python 入口。入口可以包装 Whisper、FFmpeg 或自行实现处理逻辑。Twin 负责目录、授权、接收文件、执行任务和保管结果。工具只负责一次明确的输入与输出。

## 交给其他 AI 的开发要求

> 按本规范交付一个可独立注册的 Twin 工具包。提交 `tool.json`、Python 入口、依赖和测试说明，以及一组成功样例。用一行 JSON 从标准输入接请求，从标准输出返回结果。大文件从 `files` 读取，产物写到 `output_dir`，返回相对路径。把失败原因写成能指导重试的短消息。用样例独立跑通，再把工具包交给我安装。

可复制 [文本统计工具包](../examples/tools/text-stats/) 作为起点。一个任务对应一个进程。入口由 Twin 所用的 Python 解释器启动，包装系统命令时使用参数数组。把二进制程序和 Python 包的安装说明给部署者，部署者安装后再登记工具。

## `tool.json`

| 字段 | 含义 |
|---|---|
| `schema_version` | 规范版本，填 `1` |
| `id` | 稳定的点分 ID，例如 `audio.transcribe` 或 `video.download`。首版只使用小写字母、数字、下划线和短横线，每段以字母开头 |
| `version` | 工具版本，例如 `1.0.0`。更新包内容或接口时发布新版本 |
| `name`、`description` | Tools 广场显示的名称与用途 |
| `entrypoint` | 包内 Python 文件的相对路径，例如 `run.py` |
| `input_schema`、`output_schema` | JSON Schema Draft 2020-12。两者都声明 `type: object`，分别校验请求的 `input` 和响应的 `output`。建议标明 `required` 和 `additionalProperties` |
| `file_inputs` | 可选。全部必填的文件槽名，例如 `["media"]`。槽名采用小写字母开头，可含数字、下划线和短横线，最长 40 字符 |
| `executables` | 可选。Twin 启动环境的 `PATH` 中应存在的二进制名称，例如 `ffmpeg`。缺失时工具会显示不可用 |
| `timeout_seconds` | 可选。默认 300 秒，取值 1 到 7200 秒 |
| `network` | 可选。声明工具是否使用网络，默认 `false`。管理页展示该声明 |

包内可带源码、样例和必要的配置模板。依赖安装说明放在包的 README。包的工作目录由 Twin 为每次运行单独分配，随包资源用 `Path(__file__).resolve().parent` 定位。

## 进程协议

标准输入是一个 UTF-8 JSON 对象。下例中的绝对路径由 Twin 在启动工具前解析。

```json
{
  "schema_version": 1,
  "task_id": "6e7fbf9d39cb45b69465eef484ce8978",
  "input": {"language": "zh"},
  "files": {"media": "/path/to/confirmed/audio.m4a"},
  "output_dir": "/path/to/task-workspace/output"
}
```

成功退出码为 `0`。标准输出只写一个 JSON 对象，便于 Twin 读取。`output` 保存少量可展示的结果，`artifacts` 可省略，包含 `output_dir` 内的相对文件路径。

```json
{
  "output": {"language": "zh", "duration_seconds": 215.4},
  "artifacts": {"transcript": "transcript.md", "timestamps": "segments.json"}
}
```

失败时用 `{"error":"找不到已安装的转写模型，请先配置模型路径"}` 并以非零退出码结束。标准错误适合本地调试，Twin 运行时只保存结构化结果与错误消息。避免把密钥、原始输入或临时路径放进错误消息。请求和响应 JSON 各以 64 KiB 为上限，单次上传与单任务输出文件总量各以 512 MiB 为上限。

把 `files` 里的输入当作只读资料。处理结束后，Twin 归档声明的输出并返回可供下一工具读取的 `artifact_id`。任务重试会在新的工作目录再次执行，所以工具应让副作用只发生在该目录中。

## 安装、启用和验证

从仓库根目录运行以下命令。

```bash
source .venv/bin/activate
python -m twin.tools validate examples/tools/text-stats
python -m twin.tools register examples/tools/text-stats --enable
python -m twin.tools list
```

工具包会存到 `TWIN_DATA_DIR/tools/bundles`，注册信息存到同目录下的 `catalog`。启动 Twin 后，打开 `http://127.0.0.1:2345/tools` 查看。注册、启用、版本和调用范围的变化会自动反映到页面。已排队的任务记录提交时的工具版本，版本更换后用新版本重新提交。

```bash
python -m twin.tools disable text.stats
python -m twin.tools enable text.stats --allow owner_api workflow
```

`owner_api` 是本机管理 API 可调用范围，`workflow` 供 Twin 内部流程使用。`register` 默认登记为停用，可用 `--enable` 同时启用。可用状态检查当前入口和 `PATH` 依赖，模型文件与业务参数由工具运行时校验。HTTP 工具接口允许同源本机访问，非本机请求须配置并携带 `TWIN_TOOLS_TOKEN`。本地插件是受信任代码，独立进程、超时和环境变量过滤提供基础约束。操作系统文件与网络沙箱需按执行方式另行提供。

### 从 API 验证样例

```bash
curl -sS http://127.0.0.1:2345/api/tools
curl -sS -X POST http://127.0.0.1:2345/api/tools/run/text.stats \
  -H 'Content-Type: application/json' \
  --data '{"input":{"text":"你好，Twin"}}'
```

提交返回 `202` 和任务 ID。用 `GET /api/tools/tasks/{任务 ID}` 查看状态、错误、结构化输出与产物 ID。失败后可用 `POST /api/tools/tasks/{任务 ID}/retry` 重新排队。

按文件处理时，先用下面的方式把素材写入 Twin。把响应里的 ID 放到下一次调用的 `files` 中，例如 `{"input":{"language":"zh"},"files":{"media":"返回的 ID"}}`。任务输出的 `artifacts` 也按同样方式传给下一个工具，或从 `GET /api/tools/artifacts/{产物 ID}` 取回文件。

```bash
curl -sS -X POST 'http://127.0.0.1:2345/api/tools/artifacts?filename=sample.m4a' \
  -H 'Content-Type: application/octet-stream' \
  --data-binary @sample.m4a
```

## 第一批视频工具怎么分工

| 工具 | 输入 | 输出 | 验收样例 |
|---|---|---|---|
| `audio.transcribe` | 文件槽 `media`，可选 `language` 与 `timestamps` | `transcript` 逐字稿，按需返回 `timestamps` 时间戳 JSON。小结果包含语言与时长 | 用短视频、`.m4a` 和损坏文件测试。正常产物带时间戳，损坏样例返回错误。处理在本机完成 |
| `video.download` | 获准下载的 URL | `media` 文件，结构化结果记录来源 URL、格式和大小 | 用一个允许下载的链接和一个失效链接测试。`media` 的产物 ID 可直接交给 `audio.transcribe` |

## 浏览器放在哪一层

**浏览器运行环境归系统管理，浏览器动作登记成工具。** 系统统一管浏览器进程、隔离上下文、登录态、会话生命周期与权限。Agent 按授权用具体工具，例如 `web.fetch_page` 取网页正文、`web.capture_page` 截图。共享登录态时，由浏览器运行环境按来源提供所需会话。

`video.download` 可以先用 HTTP 或支持该来源的下载程序。来源需要获准的浏览器会话时，再由对应工具调用系统的浏览器能力。同一条视频工作流只需把下载产物 ID 交给转写工具。
