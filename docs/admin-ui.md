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
