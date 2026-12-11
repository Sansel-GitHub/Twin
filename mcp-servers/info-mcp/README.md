# infomcp —— 本地音视频/截图转文字（MCP / CLI / HTTP）

[![PyPI](https://img.shields.io/pypi/v/infomcp.svg)](https://pypi.org/project/infomcp/)
[![CI](https://github.com/Sansel-GitHub/Twin/actions/workflows/infomcp-ci.yml/badge.svg)](https://github.com/Sansel-GitHub/Twin/actions/workflows/infomcp-ci.yml)

把各种来源的**信息变成文字**，全程离线，媒体不出本机。长音视频按 30s 分块处理，带进度、内存可控。

| 能力 | 输入 | 引擎 |
|---|---|---|
| 录音/音频/视频转文字 | mp3/wav/m4a/mp4/mov/mkv… | 中文默认 Paraformer（带标点、按静音分句）；其它语种 SenseVoice（中/粤/英/日/韩） |
| B站 / YouTube / 抖音 | 视频链接 | 优先抓现有字幕，否则下音频走 ASR |
| 截图 / 图片转文字 | png/jpg/… | macOS Vision（离线、中文准） |
| 外文翻中文 | 英文音频/字幕 | 本地 LM Studio 大模型，或内置离线 MT |

---

## 一、安装（一次性）

它就在 Twin 仓库的 `mcp-servers/info-mcp`。只要这个能力、不要 Twin 时，用稀疏检出拿目录：

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/Sansel-GitHub/Twin.git
cd Twin && git sparse-checkout set mcp-servers/info-mcp
cd mcp-servers/info-mcp
./setup.sh          # uv + venv + 依赖 + 模型（SenseVoice 163 MB + 英中翻译 67 MB）
```

仓库里已经装好 Twin 的话，根目录 `./install.sh` 会顺带装好本目录，不需要再跑一遍。

只装包、再单独取模型也可以（PyPI 上是 `infomcp`）：

```bash
pip install infomcp          # 或 uv tool install infomcp
infomcp models               # 下载模型
infomcp models --check       # 只看状态
infomcp models --mirror hf-mirror   # GitHub 不通时走镜像
```

pip 安装后模型与运行数据落在用户目录（macOS 是 `~/Library/Application Support/infomcp`，
Linux 是 `~/.local/share/infomcp`），不会写进 site-packages；仓库里直接跑仍然用 `./models`。
两边都想用同一份模型时，设 `INFOMCP_MODEL_DIR` 指过去即可。

需要 `ffmpeg`（转写用）：`brew install ffmpeg`。OCR 不需要。
默认已带中文高质量识别（Paraformer）。新机器想装它：

```bash
uv pip install --python .venv/bin/python -e ".[paraformer]"
```
`setup.sh` 幂等，可重复跑；模型和 venv 都在 `.gitignore` 里，不进仓库。
模型默认放在 `./models`，用 `INFOMCP_MODEL_DIR` 可以指到别处（多个工具共用一份）。

## 二、三种用法

### 1. 命令行

```bash
V=.venv/bin/infomcp

$V run "录音.m4a"                                # 本地音频
$V run "视频.mp4" -o out.txt                     # 视频 → 文本另存
$V run "截图.png"                                 # 截图 OCR
$V run "https://www.bilibili.com/video/BVxxxx"    # B站（优先字幕）
$V run "https://youtu.be/xxxx"                    # YouTube
$V run "https://v.douyin.com/xxxx"                # 抖音
$V run "英文视频.mp4" --translate                 # 外文自动翻中文
$V run "长视频.mp4" --json                        # JSON 输出
$V list / result <task_id> / cancel <task_id>     # 任务管理
```

需登录的视频先导出 `cookies.txt`，再加 `--cookies cookies.txt`。

### 2. 作为 MCP 服务

```bash
# stdio（客户端拉起，最常用）
.venv/bin/python -m infomcp.mcp_server

# Streamable HTTP（给 Trae 等"填 URL"的客户端）
.venv/bin/infomcp serve --mcp-http --port 8766      # http://127.0.0.1:8766/mcp
```

Claude Desktop / Codex / Trae / DeepSeek Harness 都是 command+args 形式：

```
command: /绝对路径/info-mcp/.venv/bin/python
args:    ["-m", "infomcp.mcp_server"]
```

**工具**：`process`（一站式，≤max_wait 秒直接返回全文）、`submit`（立即返回 task_id）、`wait`（长轮询）、`result`、`list_jobs`、`cancel`。
长音频/长视频用 `submit` + `wait`，别把几分钟的活儿塞进一次同步调用。

### 3. HTTP 服务

```bash
.venv/bin/infomcp serve --http --port 8765
# GET /health                        健康检查
# POST /submit  {input,kind,language,cookies,translate} -> {task_id}
# POST /process {…,max_wait}         结果或进行中
# GET  /tasks[?limit=]               任务列表
# GET  /tasks/<id>?timeout=120       等待/查询
# GET  /result/<id>                  完整结果（含全文）
# POST /cancel/<id>
```

## 三、翻译（外文 → 中文）

```bash
.venv/bin/infomcp run "<英文视频>" --translate
```

产出 `transcript.txt`（原文）+ `translation.zh.txt`（译文），JSON 里带 `translation` 字段。

- **默认**：离线 MT（CTranslate2 + Argos en→zh，仅英→中，"能看懂"级）。
- **推荐**：接本地 LM Studio（质量明显更好）：

  ```bash
  export INFOMCP_LLM_BASE_URL=http://localhost:1235/v1
  export INFOMCP_LLM_MODEL=qwen3-4b-instruct-2507   # 取 /v1/models 里的 id
  ```

  懒得 export 就用包装器：`./infomcp-lm run "英文视频.mp4" --translate`

- 大模型翻译**按句分块**（默认 1500 字/块，`INFOMCP_LLM_CHUNK_CHARS` 可调），长视频有进度、不会被端点超时截断。
- 请求带 **`ttl`（默认 60 秒，`INFOMCP_LLM_TTL` 可调，0=不发）**：LM Studio 闲置这么久后自动卸载模型，把内存还回系统。
- LM Studio 没开时只记 `translate_error`，转写结果照常返回。

## 四、识别引擎

| 引擎 | 适用 | 特点 |
|---|---|---|
| **Paraformer**（默认，中文） | 中文/中英混说 | FunASR + ModelScope，FSMN-VAD 按静音分句、CT-Transformer 补标点，字/句级时间戳。首次运行下载约 1 GB 到 `~/.cache/modelscope`。比 SenseVoice 慢，但中文错别字和断句明显更好 |
| **SenseVoice** | 粤语/英/日/韩 | sherpa-onnx int8，239 MB，CPU 极快；中文准确率略逊、标点较弱 |

```bash
export INFOMCP_ASR_ENGINE=auto      # auto（默认）| sensevoice | paraformer
export INFOMCP_PARA_DEVICE=cpu      # cpu（默认，实测比 MPS 快一倍）| mps
export INFOMCP_PARA_IDLE=300        # 闲置多少秒释放模型（0=常驻）；torch 运行时仍占约 1.2GB
```

`auto` 的规则：`--language zh` 或 `auto` 走 Paraformer，其它语种走 SenseVoice；Paraformer 缺依赖或模型下载失败会自动回退 SenseVoice，任务不会失败。

## 五、常用环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `INFOMCP_MODEL_DIR` | `./models` | SenseVoice 模型目录 |
| `INFOMCP_OUT_DIR` | `./out` | 结果目录（每任务一个子目录） |
| `INFOMCP_DATA_DIR` | `./data` | SQLite 任务库 / 工作目录 |
| `INFOMCP_CHUNK_SECONDS` | `30` | 分块时长 |
| `INFOMCP_THREADS` | `min(4,CPU)` | ASR 线程数 |
| `INFOMCP_MAX_WORKERS` | `2` | 并发任务数 |
| `INFOMCP_OCR_LANGS` | `zh-Hans,zh-Hant,en-US` | OCR 语言 |
| `INFOMCP_TRANSLATE_BACKEND` | `auto` | `auto\|offline\|llm\|none` |
| `INFOMCP_LLM_BASE_URL` / `_MODEL` / `_API_KEY` | 空 | OpenAI 兼容端点 |

## 六、限制

- **OCR 仅 macOS**（用系统 Vision）；转写/下载跨平台可用。
- 抖音、部分 B站需登录 cookie；YouTube 可能需要代理。
- 离线 MT 只支持英→中；大模型翻译目前也是"外文→中文"。
- SenseVoice 中文/中英混说最准；小语种建议换更大模型。
- `input` 可以是任意本地路径，**只应接入本机信任的客户端**；要暴露到局域网/公网必须先加鉴权。

## 七、目录

```
info-mcp/
├── infomcp/
│   ├── config.py          # 路径/参数动态解析
│   ├── engine/{audio,asr,ocr,download,translate}.py
│   ├── jobs.py            # SQLite 队列 + worker
│   ├── service.py         # submit/wait/result/process（MCP/HTTP/CLI 共用）
│   ├── cli.py / mcp_server.py / http_server.py
├── infomcp-lm             # LM Studio 版包装器
├── setup.sh
└── models/ out/ data/     # 运行时生成，已 ignore
```

隐私：全本地推理，音频/图片不上传任何服务器。
