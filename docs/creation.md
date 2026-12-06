# 我的创作与增长数据

「内容管理」负责把内容收进来、做分析；「我的创作」负责把值得继续做的内容挑出来，补上平台表现，为复盘和未来的 Agent 做准备。

## 内容怎么进入「我的创作」

1. 在 `/content` 找到一条内容；
2. 点「☆ 加入我的创作」；
3. 它会从内容管理消失，进入 `/creation`；移出后会回到内容管理。

标记保存在 `content_creations` 表，不复制内容，内容和指标仍然一一对应。移出「我的创作」不会删除内容，也不会丢已经填过的指标。

`GET /api/content` 默认只返回未打标的内容；需要同时拿到我的创作时传 `include_creation=true`。

## 可以补什么

| 字段 | 说明 |
|---|---|
| `published_at` | 发布时间 |
| `views` | 播放量 |
| `likes` | 点赞 |
| `favorites` | 收藏 |
| `comments` | 评论 |
| `engagement_rate` | 自动计算：（点赞 + 收藏 + 评论）/ 播放 |

另外保留 `tags` 数组，目前默认是 `["我的创作"]`，以后可以加「待复盘」「爆款」等标签，不需要改表结构。

## API（给未来 Agent / Skill 的稳定接口）

### 读取

```bash
curl -s 'http://127.0.0.1:2345/api/creation?sort=published'
```

`sort` 可取 `published` / `views` / `engagement`。返回：

```json
{
  "schema_version": 1,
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
      "analysis": {"status": "succeeded", "result": {"score": 92}},
      "creation": {
        "tags": ["我的创作"],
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
curl -s -X POST http://127.0.0.1:2345/api/content/<id>/tags \
  -H 'Content-Type: application/json' \
  -d '{"tag":"我的创作"}'

# 替换全部标签
curl -s -X PUT http://127.0.0.1:2345/api/content/<id>/tags \
  -H 'Content-Type: application/json' \
  -d '{"tags":["我的创作","待复盘"]}'

# 移出我的创作
curl -s -X DELETE http://127.0.0.1:2345/api/content/<id>/tags/我的创作
```

### 写平台数据

```bash
curl -s -X PUT http://127.0.0.1:2345/api/content/<id>/metrics \
  -H 'Content-Type: application/json' \
  -d '{"views":10000,"likes":500,"favorites":120,"comments":30,"published_at":"2026-12-01T00:00:00"}'
```

字段都是可选的；负数会被拒绝。

## MCP 工具

Twin 的 MCP Server 已经暴露：

| 工具 | 用途 |
|---|---|
| `creation_list` | 读「我的创作」列表与汇总 |
| `creation_tag` | 给内容打「我的创作」或其它标签 |
| `creation_metrics` | 回写播放/点赞/收藏/评论/发布时间 |

未来 Agent 或 Skill 可以这样组合：

1. `creation_list` 找到高播放、高互动的内容；
2. `content_get` 读逐字稿和分析；
3. 用外部平台数据或人工数据回调 `creation_metrics`；
4. 生成「为什么这条好」「下一条怎么做」的增长建议；
5. 需要继续创作时，把结论交给新的 Skill / Agent，而不是塞进内容管理本身。

## 开源参考

调研时主要看了这些方向：

- [Postiz](https://github.com/gitroomhq/postiz-app)：自托管社媒排期 + 分析，渠道、内容、指标模型完整，但整体偏重。
- [Mixpost](https://github.com/inovector/mixpost)：MIT，内容日历、账号、平台分析，适合看指标字段怎么设计。
- [Socioboard](https://github.com/socioboard/socioboard-core)：多平台社媒管理和报表，可作为传统 analytics 模型参考。
- [TzFilm-CreatorTool](https://github.com/TradingAi666/TzFilm-CreatorTool)：本机抖音创作者工作台，数据只存本机，和 Twin 的 local-first 方向最接近。
- [BrightBean Studio](https://github.com/brightbeanxyz/brightbean-studio)：按作品/账号的 KPI、趋势和排行，参考了它的「作品表现表 + 汇总卡」交互。

没有直接引入这些项目：Twin 不需要社媒排期和多账号发布，真正需要的是**内容资产 + 标签 + 平台指标 + 给 Agent 的稳定接口**。所以这里只实现这一层，保持轻量和可替换。
