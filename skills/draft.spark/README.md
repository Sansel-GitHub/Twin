# draft.spark

草稿闪光点。内容被打上「草稿灵感」标签后自动运行：先判断草稿里哪几处真的值得做，再给出一份可以立刻开写的初稿骨架。

## 什么时候跑

`CollectionService` 在标签变化后回调 `DraftService`，只有标签里含「草稿灵感」才入队。移出标签不会删除已有结果，重新加入不会重复排队（版本没变时）。

手动重跑：内容页的「重新拆草稿」按钮，或

```bash
curl -s -X POST localhost:2345/api/content/<content_id>/draft/analyze
```

## 改什么

| 想换的东西 | 改哪里 |
|---|---|
| 什么算“值得做”、怎么挑 | `prompt.md` |
| 标题/来源/正文怎么拼给模型 | `request.md` |
| 输出字段与长度 | `skill.json` 的 `output_schema` |
| 温度、最大输出、上下文截取 | `skill.json` 的 `temperature` / `max_tokens` / `max_chars` |

不要改 Python。执行器在 `twin/skills/runner.py`，触发与状态机在 `twin/drafts.py`。

## 输出

```text
summary,
sparks [{ point, evidence, why_worth, angle }],
creation { title, hook, outline [{ section, purpose }], opening },
model, char_count
```

`model` 与 `char_count` 由执行器补，模型不需要生成。

## 版本

改完提示词或输出契约后提升 `skill.json` 的 `version`。`DraftService` 只在版本变化时才允许对同一条内容重新自动入队，旧结果不会被静默覆盖；内容页会显示 `draft.spark vX.Y.Z`。
