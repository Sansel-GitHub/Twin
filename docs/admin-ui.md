# 管理后台前端规范

所有管理页共用一份布局样式：`twin/static/admin.css`。新页面不要再自己写头部宽度、左右边距或导航样式。

## 统一尺寸

| 项 | 值 | 说明 |
|---|---|---|
| 内容宽度 | `--admin-max: 1240px` | 所有页面的主内容和头部使用同一宽度 |
| 左右留白 | `--admin-gutter: 20px` | 窄屏自动变 12px |
| 头部高度 | `--admin-header-height: 62px` | 品牌与导航垂直居中 |
| 主内容间距 | `padding: 30px 0 46px` | `.admin-main` |

对应类：

```html
<link rel="stylesheet" href="/static/admin.css">

<div class="admin-header">
  <div class="admin-frame">
    <a class="admin-brand" href="/">Twin</a>
    <nav class="admin-nav" aria-label="管理入口">
      <a href="/">管理首页</a>
      <a href="/chat">AI 对话</a>
      <a href="/content">内容管理</a>
      <a href="/skills">Skills</a>
      <a href="/tools">Tools 广场</a>
      <a href="/mcp">MCP</a>
      <a href="/api">API</a>
    </nav>
  </div>
</div>

<main class="admin-main admin-frame">
  ...
</main>
```

## 导航顺序

固定为：

`管理首页 / AI 对话 / 内容管理 / Skills / Tools 广场 / MCP / API`

当前页用 `aria-current="page"`，样式由 `admin.css` 统一处理。

## 颜色变量

新页面使用以下变量，`admin.css` 的头部会自动兼容：

- `--bg` / `--surface` / `--ink` / `--muted` / `--line`
- `--green` / `--soft` / `--warn` / `--shadow`

旧页面里的 `--background` / `--panel` / `--good` 会作为 fallback 继续工作，但新页面不再使用。

## 禁止事项

- 不要在页面内重新定义 `.admin-frame`、`.admin-header`、`.admin-brand`、`.admin-nav` 的宽度或左右边距。
- 不要在 `main` 上写 `width` / `margin`；用 `.admin-main.admin-frame`。
- 新页面必须带同一套导航；页面自己的标题区放在 `.admin-main` 内部，不要替换站点头部。
- 需要更窄的内容区时，在 `.admin-main` 内部再套一个局部容器，不要改全局框架宽度。

## 共享脚本

页面级 JS 只有一份实现，放在 `twin/static/admin.js`，由 `/static/admin.js` 提供。新增页面必须引用：

```html
<link rel="stylesheet" href="/static/admin.css">
<script src="/static/admin.js"></script>
```

可用函数：

| 函数 | 用途 |
|---|---|
| `Admin.node(tag, className, text)` | 建元素，`textContent` 赋值而不是拼 HTML |
| `Admin.formatTime(value)` | `zh-CN` 时间显示，非法值返回 `—` |
| `Admin.request(path, options)` | 发请求并返回 `Response`；非 2xx 抛 `Error` |
| `Admin.requestJSON(path, options)` | 解 JSON |
| `Admin.requestText(path, options)` | 取文本 |
| `Admin.requestAny(path, options)` | 按 `content-type` 返回 JSON 或文本（聊天页用） |

错误约定：非 2xx 一律抛出，消息优先取响应体 `detail`，缺失时用 `HTTP <状态码>`。非 JSON 的错误页也只报状态码，不把解析异常当失败原因。

例外：`chat.html` 的 SSE 流与附件上传保留直接 `fetch`，它们不走 JSON 约定。

`tests/test_conventions.py` 会拒绝：页面缺少共享脚本、页面内重写 `node()`/`request*()`、非聊天页直接 `fetch`。想加新能力，先加到 `admin.js` 并补 `tests/js/admin.test.cjs`。
