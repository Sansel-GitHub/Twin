# content.analyze

把一段由本机 MCP 转写或 OCR 出来的文字交给本地千问（默认 `qwen3-4b-instruct-2507`），
从自媒体流量角度回答「这条内容好在哪」。

## 安装

```bash
python -m twin.tools validate examples/tools/content-analyze
python -m twin.tools register examples/tools/content-analyze --enable --allow owner_api workflow
```

Twin 的「内容管理」会自动调用这个工具，给每条录音转写、视频链接转写和图片 OCR
补一份分析。也可以在 Tools 广场手动提交：文件槽 `text` 传一个文本产物 ID。

## 配置

工具进程只读取下面几个环境变量（Twin 从 `.env` 传入，飞书密钥不会进入子进程）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `TWIN_LOCAL_MODEL_BASE_URL` | `http://127.0.0.1:1235/v1` | 本地 OpenAI 兼容服务地址 |
| `TWIN_LOCAL_CHAT_MODEL` | `qwen3-4b-instruct-2507` | 千问模型 ID |
| `TWIN_LOCAL_MODEL_API_KEY` | 空 | 本地服务要求鉴权时才填 |
| `TWIN_MODEL_TTL` | `120` | 请求结束后模型闲置多少秒卸载 |

## 输入与输出

输入：

```json
{"focus": "自媒体流量（抖音、视频号、小红书、B站）", "max_chars": 16000}
```

`text` 是必填文件槽。超过 `max_chars` 时保留开头 70% 与结尾 30%，并在提示词中说明。
本地模型上下文是 8192 tokens，默认 6000 字；遇到上下文超限会自动缩小截取范围重试。

输出字段：`score`、`verdict`、`summary`、`hook`、`strengths`、`audience`、`angles`、`risks`、
`model`、`char_count`，同时写出 `analysis.json` 与 `analysis.md` 两个产物。

## 单独调试

用一个本地假服务或直接对着 Bionic 跑：

```bash
printf '%s' '{"input":{},"files":{"text":"/path/to/transcript.txt"},"output_dir":"/tmp"}' \
  | TWIN_LOCAL_MODEL_BASE_URL=http://127.0.0.1:1235/v1 python run.py
```
