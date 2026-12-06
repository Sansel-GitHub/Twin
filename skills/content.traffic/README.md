# content.traffic

内容流量拆解。判断一条内容为什么值得学、值得讲，而不是只夸作者。

## 改什么

| 想换的东西 | 改哪里 |
|---|---|
| 判断标准、六点框架、语气 | `prompt.md` |
| 标题/来源/正文怎么拼给模型 | `request.md` |
| 输出字段、字段类型 | `skill.json` 的 `output_schema` |
| 输入参数和默认值 | `skill.json` 的 `input_schema` |
| 温度、最大输出、上下文截取 | `skill.json` 的 `temperature` / `max_tokens` / `max_chars` |

不要改 Python。执行器在 `twin/skills/runner.py`，它不包含这个 Skill 的判断标准。

## 版本

改完提示词或输出契约后提升 `skill.json` 的 `version`：

```json
"version": "1.0.1"
```

内容页会显示 `content.traffic v1.0.1`，方便区分哪条分析是用哪版判断方法做的。
旧分析不会自动重跑；需要时在内容页点「重试分析」。

## 输出

页面依赖的字段：

```text
score, verdict, summary,
hook { text, type, why },
strengths [{ point, evidence, traffic }],
audience, angles, risks, model, char_count
```

`model` 和 `char_count` 由执行器补，模型不需要生成。
