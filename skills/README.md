# Twin Skills

Skill 是 Twin 的「判断方法」，不是可执行工具。它只描述：

- 用什么标准判断（`prompt.md`）
- 用户消息怎么组织（`request.md`）
- 输入和输出的稳定契约（`skill.json`）
- 用哪些模型参数（`skill.json`）

模型调用、重试、JSON 解析、任务队列、产物写入都由 `twin/skills/` 统一执行。
所以换判断方法不需要改 Python；换模型也不需要改 Skill。

## 目录

```text
skills/
  content.traffic/
    skill.json     # id / version / 输入输出 schema / 模型参数
    prompt.md      # system prompt：怎么判断
    request.md     # user prompt 模板：{{text}} 等占位符
    README.md
```

## 新增一个 Skill

1. 建目录，目录名必须等于 `skill.json` 里的 `id`。
2. 写 `skill.json`，`output_schema` 必须是 object。
3. 写 `prompt.md` 和 `request.md`；运行时可用占位符：

   `{{text}}`、`{{title}}`、`{{source_url}}`、`{{source_block}}`、
   `{{focus}}`、`{{truncated_note}}`、`{{max_chars}}`

4. 访问 `/skills` 或 `GET /api/skills` 检查是否被识别。
5. 改完提示词后，按语义变化提升 `version`，再点内容页的「重试分析」。

不需要重启：注册表每次读取磁盘。

## 执行

```bash
curl -s -X POST localhost:2345/api/skills/content.traffic/run \
  -H 'Content-Type: application/json' \
  -d '{"text":"要分析的正文","input":{"title":"可选标题"}}'
```

返回 `task.id` 后：

```bash
curl -s localhost:2345/api/skills/tasks/<task_id>
```

也可以通过 MCP 的 `skills_list`、`skill_run`、`skill_result` 调用。

## content.traffic

第一个 Skill，内容流量拆解。它保留了内容管理页面依赖的全部字段：

`score`、`verdict`、`summary`、`hook`、`strengths`、`audience`、`angles`、`risks`、
`model`、`char_count`。

改判断标准只需要改 `prompt.md` 和 `request.md`，再把 `skill.json` 的 `version`
从 `1.0.0` 提到 `1.0.1`。内容页会显示 Skill 版本，旧分析不会被静默覆盖。
