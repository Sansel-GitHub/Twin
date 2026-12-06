# 内容集合：我的创作与草稿灵感

「我的创作」和「草稿灵感」共用一套集合配置、一套打标接口和一套读取契约。
内容本身只有一份；集合只是内容上的成员关系，不复制正文、不复制分析。

## 两个内置集合

| key | 标签 | 数据 |
|---|---|---|
| `creation` | 我的创作 | 平台指标（播放/点赞/收藏/评论/发布时间） |
| `draft` | 草稿灵感 | 目前只有成员关系，未来接 Agent / Skill |

两个集合都没有独立页面，统一在内容管理里打标和筛选。

配置在 [`twin/collections.py`](../twin/collections.py)：

```python
ContentCollection(
    key="draft",
    tag="草稿灵感",
    label="草稿灵感",
    description="还没成稿的想法、片段、选题和素材……",
    metrics=False,
)
```

新增一个集合只需要加一条配置，不需要再写一套打标、移出、列表接口。
成员关系仍存在 `content_creations.tags_json`，所以旧数据不需要迁移。

## 内容管理怎么用

打开 `/content`：

- 默认显示**未归类**内容；
- 顶部筛选可切换「未归类 / 全部 / 我的创作 / 草稿灵感」；
- 每条内容的「☆ 我的创作」「☆ 草稿灵感」直接加入，再点一次移出；
- 归入集合后从默认收件箱消失，但内容、逐字稿和分析结果都还在；
- 一条内容可以同时属于两个集合。

`GET /api/content` 默认不再返回任何已归类内容；需要全部时传 `include_creation=true`，
按集合取时传 `collection=creation` 或 `collection=draft`。

## API

```bash
# 集合配置与数量
curl -s localhost:2345/api/collections

# 某个集合的内容
curl -s 'localhost:2345/api/collections/draft'
curl -s 'localhost:2345/api/collections/creation?sort=engagement'

# 加入 / 移出
curl -s -X POST   localhost:2345/api/content/<内容ID>/collections/draft
curl -s -X DELETE localhost:2345/api/content/<内容ID>/collections/draft
```

集合列表返回稳定结构：

```json
{
  "schema_version": 1,
  "collection": {
    "key": "draft",
    "tag": "草稿灵感",
    "label": "草稿灵感",
    "description": "……",
    "metrics": false
  },
  "summary": {"count": 3},
  "items": [
    {
      "id": "内容ID",
      "title": "标题",
      "collections": ["draft"],
      "creation": {
        "tags": ["草稿灵感"],
        "collections": ["draft"],
        "is_creation": false
      },
      "analysis": {"status": "succeeded", "result": {"score": 88}}
    }
  ]
}
```

`metrics=true` 的集合（目前只有我的创作）会额外返回
`views`、`likes`、`favorites`、`comments`、`engagement_rate`。
草稿灵感目前只返回 `count`；未来它的数据由新的 Agent / Skill 写入同一条内容，
不需要改内容管理的主流程。

## 给未来 Agent / Skill 的边界

- 读内容：`GET /api/content?collection=draft` 或 `GET /api/collections/draft`
- 读全文：`GET /api/content/<id>/text`
- 打标：`POST /api/content/<id>/collections/<key>`
- 移出：`DELETE /api/content/<id>/collections/<key>`
- 我的创作指标：`PUT /api/content/<id>/metrics`

Twin MCP 也暴露了同名能力：`collections_list`、`collection_items`、`collection_tag`。
Agent 不需要知道「我的创作」和「草稿灵感」在数据库里长什么样；
它只消费集合 key、内容 ID、正文和集合数据。

## 和旧接口的关系

旧的内容列表接口 `/api/creation` 已移除；读「我的创作」统一走
`/api/collections/creation`。MCP 的 `creation_list` 内部也指向这个集合接口。

普通标签仍保留 `/api/content/<id>/tags`；集合成员关系只走
`/api/content/<id>/collections/<key>`，不再散落在两套入口里。
