# Xinfo

把公开的 X/Twitter 帖子或长文导出成带图片的 Markdown，并作为 stdio MCP 服务提供给外部客户端（例如 Twin）。

## 功能

- 长文：按 `article.content.blocks` 的顺序渲染段落、标题、列表、引用、代码块（`MARKDOWN` 实体）和图片（`MEDIA` 实体）。
- 普通帖子：正文加 `status.media` 里的图片，保持接口给出的顺序。
- 图片按 `media_id` 去重，同一张图只输出一次。
- 网络、链接、帖子不存在等失败都返回中文 `error`，不向 MCP 协议层抛异常。

## 安装

需要 Python 3.10+（推荐 3.12）。在 Twin 仓库根目录执行：

```bash
uv venv --python 3.12 mcp-servers/xinfo/.venv
uv pip install --python mcp-servers/xinfo/.venv/bin/python -e mcp-servers/xinfo
```

也可以进目录用 pip：

```bash
cd mcp-servers/xinfo && python3.12 -m venv .venv && .venv/bin/python -m pip install -e .
```

## 启动 MCP 服务

```bash
cd mcp-servers/xinfo
.venv/bin/python -m xinfo.server
```

`python -m xinfo` 等价。服务走 stdio，日志只写 stderr，不会污染 JSON-RPC。

Twin 或其他 MCP 客户端的配置示例：

```json
{
  "mcpServers": {
    "xinfo": {
      "command": "<Twin 仓库>/mcp-servers/xinfo/.venv/bin/python",
      "args": ["-m", "xinfo.server"],
      "cwd": "<Twin 仓库>/mcp-servers/xinfo"
    }
  }
}
```

## 工具契约

工具名：`x_article`

入参：

```json
{
  "type": "object",
  "properties": {"share": {"type": "string", "title": "Share"}},
  "required": ["share"],
  "title": "x_articleArguments"
}
```

`share` 可以是帖子链接，也可以是一整段分享文案。服务会还原 `https\://` 这类转义，并从文案里提取第一个 `x.com` / `twitter.com` 的 `/status/<id>` 链接（包括 `i/web/status/<id>`）。

输出的 `outputSchema` 是 `{"type": "object", "additionalProperties": true}`，成功和失败都通过 `structuredContent` 返回同一个 dict。

成功返回：

```json
{
  "state": "done",
  "title": "文章或帖子标题",
  "author": "screen_name（不含 @）",
  "created_at": "Sun Dec 06 13:39:18 +0000 2026",
  "source_url": "https://x.com/<user>/status/<id>",
  "text": "# ...完整 Markdown...",
  "images": ["https://pbs.twimg.com/media/....jpg"],
  "char_count": 19166
}
```

`char_count` 是 `text` 的字符数（含 Markdown 标记和图片链接），等于 `len(text)`。

失败返回（`isError` 保持 `false`，由调用方看 `state`）：

```json
{"state": "error", "error": "帖子不存在或不可访问（可能已删除、受保护或链接有误）"}
```

单次请求超时 20 秒。

## 图片如何关联

长文图片不在正文文本里，需要经过三层关联：

1. `article.content.blocks[]` 中 `type == "atomic"` 的块，读 `entityRanges[].key`。
2. 用这个 key 在 `article.content.entityMap` 找实体。FxTwitter 的 `entityMap` 可能是列表（每项自带 `key`）或字典（字典键就是 key），两种都支持。
3. 实体 `type == "MEDIA"` 时，读 `entity.data.mediaItems[].mediaId`，再到 `article.media_entities` 里按 `media_id` / `media_key` 匹配，取 `media_info.original_img_url`。

匹配到的地址在 atomic 块所在位置输出为 `![](url)`；同一个 atomic 块里的 `MARKDOWN` 实体仍按原来的 Markdown 文本输出。普通帖则直接读 `status.media.all` 里 `type == "photo"` 的 `url`，按数组顺序输出。

## 命令行

保留原来的导出方式：

```bash
.venv/bin/python tools/x_article.py "https://x.com/yangleiocx3/status/2129571386637136371"
# 默认写到 exports/<post_id>.md，并打印绝对路径
```

`-o/--output` 指定路径；`--input-json` 读取已保存的 FxTwitter 响应，离线可用。同名文件会被覆盖，方便重复导出。

## 测试

```bash
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

`tests/fixtures/` 里是离线响应夹具，覆盖分享文案/转义链接解析、atomic `MEDIA` 渲染与去重、普通帖 `status.media` 顺序，以及 `--input-json` 的 CLI 路径，不依赖外网。

## 许可

MIT，见 [LICENSE](LICENSE)。依赖公开接口 `api.fxtwitter.com`，与 X 官方 API 无关。

Twin 用 `./install.sh` 装好三个 MCP 后，首次启动会自动登记本服务；单独使用时按上面的
MCP 配置手填即可。

## 已知限制

- 依赖公开接口 `https://api.fxtwitter.com/2/status/<id>`，接口结构或限额变化会直接影响导出。
- 长文只处理 atomic 块里的 `MEDIA`；`article.cover_media`、视频和其他实体类型不会转成图片。
- 图片使用 `original_img_url`，可能是很大的原图，客户端自行决定是否压缩。
- 只输出图片，不下载到本地；`exports/` 里的 Markdown 仍然引用远程地址。
