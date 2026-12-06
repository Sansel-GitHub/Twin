# 我的创作数据

「我的创作」是[内容集合](collections.md)之一，没有独立页面。内容统一在 `/content` 打标、筛选；
这里只说明它额外提供的平台数据和给未来 Agent / Skill 的接口。

## 进入「我的创作」

1. 在 `/content` 找到一条内容；
2. 点「☆ 我的创作」；
3. 它会从内容管理的默认收件箱消失，切到顶部「我的创作」筛选可以看到；
4. 再点一次「★ 我的创作」移出，回到收件箱。

一条内容可以同时属于「我的创作」和「草稿灵感」。标记保存在 `content_creations` 表，
不复制内容；移出不会删除内容，也不会丢已经填过的指标。

## 可以补什么

| 字段 | 说明 |
|---|---|
| `published_at` | 发布时间 |
| `views` | 播放量 |
| `likes` | 点赞 |
| `favorites` | 收藏 |
| `comments` | 评论 |
| `engagement_rate` | 自动计算：（点赞 + 收藏 + 评论）/ 播放 |

另外保留 `tags` 数组；集合 key 会同时出现在 `collections` 里。以后可以加「待复盘」「爆款」等普通标签，不需要改表结构。

## API

### 读集合

```bash
curl -s 'http://127.0.0.1:2345/api/collections/creation?sort=published'
```

`sort` 可取 `published` / `views` / `engagement`。返回：

```json
{
  "schema_version": 1,
  "collection": {
    "key": "creation",
    "tag": "我的创作",
    "label": "我的创作",
    "description": "已经发布或准备发布的作品，补齐平台数据后用于复盘。",
    "metrics": true
  },
  "summary": {
    "count": 3,
    "views": 120000,
    "likes": 4200,
    "favorites": 900,
    "comments": 310,
    "engagement_rate": 0.0451
  },
  "items": [
    {
      "id": "内容ID",
      "title": "标题",
      "source_type": "link",
      "preview": "预览文字",
      "collections": ["creation"],
      "analysis": {"status": "succeeded", "result": {"score": 92}},
      "creation": {
        "tags": ["我的创作"],
        "collections": ["creation"],
        "is_creation": true,
        "published_at": "2026-12-01T00:00:00Z",
        "views": 10000,
        "likes": 500,
        "favorites": 120,
        "comments": 30,
        "engagement_rate": 0.065
      }
    }
  ]
}
```

### 打标

```bash
# 加入我的创作
curl -s -X POST http://127.0.0.1:2345/api/content/<id>/collections/creation

# 移出我的创作
curl -s -X DELETE http://127.0.0.1:2345/api/content/<id>/collections/creation

# 普通标签仍走旧接口
curl -s -X POST http://127.0.0.1:2345/api/content/<id>/tags \
  -H 'Content-Type: application/json' \
  -d '{"tag":"待复盘"}'
```

### 写平台数据

```bash
curl -s -X PUT http://127.0.0.1:2345/api/content/<id>/metrics \
  -H 'Content-Type: application/json' \
  -d '{"views":10000,"likes":500,"favorites":120,"comments":30,"published_at":"2026-12-01T00:00:00"}'
```

字段都是可选的；负数会被拒绝。

## MCP 工具

Twin 的 MCP Server 暴露：

| 工具 | 用途 |
|---|---|
| `collections_list` | 列出我的创作 / 草稿灵感及数量 |
| `collection_items` | 读任意集合的内容与汇总 |
| `collection_tag` | 把内容加入或移出任意集合 |
| `creation_list` | 读「我的创作」集合（兼容旧调用） |
| `creation_tag` | 给内容打「我的创作」「草稿灵感」或其它标签 |
| `creation_metrics` | 回写播放/点赞/收藏/评论/发布时间 |

未来 Agent 或 Skill 可以这样组合：

1. `collection_items("creation")` 找到高播放、高互动的内容；
2. `content_get` 读逐字稿和分析；
3. 用外部平台数据或人工数据回调 `creation_metrics`；
4. 生成「为什么这条好」「下一条怎么做」的增长建议；
5. 需要继续创作时，把结论交给新的 Skill / Agent，而不是塞回内容管理本身。

## 开源参考

调研时主要看了这些方向：

- [Postiz](https://github.com/gitroomhq/postiz-app)：自托管社媒排期 + 分析，渠道、内容、指标模型完整，但整体偏重。
- [Mixpost](https://github.com/inovector/mixpost)：MIT，内容日历、账号、平台分析，适合看指标字段怎么设计。
- [Socioboard](https://github.com/socioboard/socioboard-core)：多平台社媒管理和报表，可作为传统 analytics 模型参考。
- [TzFilm-CreatorTool](https://github.com/TradingAi666/TzFilm-CreatorTool)：本机抖音创作者工作台，数据只存本机，和 Twin 的 local-first 方向最接近。
- [BrightBean Studio](https://github.com/brightbeanxyz/brightbean-studio)：按作品/账号的 KPI、趋势和排行，参考了它的「作品表现表 + 汇总卡」交互。

没有直接引入这些项目：Twin 不需要社媒排期和多账号发布，真正需要的是**内容资产 + 标签 + 平台指标 + 给 Agent 的稳定接口**。所以这里只实现这一层，保持轻量和可替换。
