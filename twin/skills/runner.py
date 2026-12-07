"""通用 Skill 执行器：渲染提示词、调用模型、归一化并按输出契约校验。

这里不包含任何具体判断标准。换「怎么判断」只改 Skill 包里的 prompt.md /
request.md；换模型只改平台配置或 Skill 清单里的 model 字段。
"""

import json
import re
from typing import Any, Dict, Optional

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from twin.gateway import GatewayError
from twin.skills.registry import RegisteredSkill

TIMESTAMP = re.compile(r"^\s*\[[0-9:.]+\s*-\s*[0-9:.]+\]\s*", re.MULTILINE)
PLACEHOLDER = re.compile(r"\{\{([a-z_][a-z0-9_]*)\}\}")


class SkillExecutionError(Exception):
    pass


class SkillOutputError(SkillExecutionError):
    pass


def strip_timestamps(text: str) -> str:
    cleaned = TIMESTAMP.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.7)
    tail = limit - head
    return text[:head] + "\n……（中间省略）……\n" + text[-tail:], True


def render(template: str, values: Dict[str, Any]) -> str:
    """只替换 {{name}}，不碰提示词里其它花括号。"""
    return PLACEHOLDER.sub(lambda match: str(values.get(match.group(1), match.group(0))), template)


def source_block(title: str, source_url: str) -> str:
    lines = []
    if title:
        lines.append(f"标题：{title}")
    if source_url:
        lines.append(f"来源：{source_url}")
    return "\n".join(lines) + ("\n\n" if lines else "")


def parse_json(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise SkillOutputError("模型没有返回可解析的 JSON，请重试。") from None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError as exc:
            raise SkillOutputError("模型返回的 JSON 不完整，请重试。") from exc
    if not isinstance(value, dict):
        raise SkillOutputError("模型返回的不是 JSON 对象，请重试。")
    return value


def _first_string_property(schema: Dict[str, Any]) -> Optional[str]:
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    for key in required:
        item = properties.get(key) or {}
        if item.get("type") == "string":
            return key
    for key, item in properties.items():
        if isinstance(item, dict) and item.get("type") == "string":
            return key
    return None


def _default(schema: Dict[str, Any]):
    return _coerce(None, schema)


def _coerce(value: Any, schema: Dict[str, Any]):
    """把模型常见的松散输出收进 schema 允许的形状。

    不是语义改写：只做类型收拢、去多余字段、截断数组/字符串和补必填空值。
    """
    kind = schema.get("type")

    if kind == "object":
        properties = schema.get("properties") or {}
        if isinstance(value, str):
            target = _first_string_property(schema)
            value = {target: value} if target else {}
        if not isinstance(value, dict):
            value = {}
        result = {}
        for key, item in properties.items():
            if key in value:
                result[key] = _coerce(value[key], item)
            elif key in (schema.get("required") or []):
                result[key] = _default(item)
        return result

    if kind == "array":
        item_schema = schema.get("items") or {}
        items: Any = value
        if items is None:
            items = []
        elif isinstance(items, str):
            items = [items]
        elif not isinstance(items, list):
            items = [items]
        coerced = [_coerce(item, item_schema) for item in items]
        maximum = schema.get("maxItems")
        if isinstance(maximum, int):
            coerced = coerced[:maximum]
        return coerced

    if kind == "integer":
        if isinstance(value, bool):
            number: int | float = 0
        elif isinstance(value, int):
            number = value
        elif isinstance(value, float):
            number = round(value)
        else:
            match = re.search(r"-?\d+", str(value or ""))
            number = int(match.group(0)) if match else 0
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if isinstance(minimum, (int, float)):
            number = max(minimum, number)
        if isinstance(maximum, (int, float)):
            number = min(maximum, number)
        return number

    if kind == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 0.0
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if isinstance(minimum, (int, float)):
            number = max(minimum, number)
        if isinstance(maximum, (int, float)):
            number = min(maximum, number)
        return number

    if kind == "boolean":
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "是"}
        return bool(value)

    if kind == "string":
        text = "" if value is None else str(value)
        text = text.strip()
        maximum = schema.get("maxLength")
        if isinstance(maximum, int):
            text = text[:maximum]
        return text

    return value


def normalize(raw: dict, schema: Dict[str, Any]) -> dict:
    return _coerce(raw, schema)


def model_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """去掉运行时补的字段，得到给模型做 JSON Schema 约束的版本。"""
    copy = json.loads(json.dumps(schema))
    properties = copy.get("properties") or {}
    for key in ("model", "char_count"):
        properties.pop(key, None)
    if isinstance(copy.get("required"), list):
        copy["required"] = [key for key in copy["required"] if key not in {"model", "char_count"}]
    return copy


def validate_output(value: dict, schema: Dict[str, Any]) -> None:
    try:
        Draft202012Validator(schema).validate(value)
    except ValidationError as exc:
        path = exc.json_path or "$"
        raise SkillOutputError(f"模型输出不符合 Skill 契约（{path}）") from exc


class SkillRunner:
    def __init__(self, gateway, model_gateway=None, default_model: str = "", timeout: float = 600):
        self.gateway = gateway
        self.model_gateway = model_gateway
        self.default_model = default_model
        self.timeout = timeout

    async def run(self, skill: RegisteredSkill, text: str, inputs: Dict[str, Any]) -> dict:
        manifest = skill.manifest
        values = {**manifest.input_defaults(), **(inputs or {})}
        title = str(values.get("title") or "")[:300]
        source_url = str(values.get("source_url") or "")[:1000]
        cleaned = strip_timestamps(text)
        if len(cleaned) < 10:
            raise SkillExecutionError("内容太短，暂时无法做流量分析。")

        try:
            max_chars = int(values.get("max_chars") or manifest.max_chars)
        except (TypeError, ValueError):
            max_chars = manifest.max_chars
        max_chars = max(1000, min(manifest.max_chars, max_chars))

        model = manifest.model or self.default_model
        if not model:
            raise SkillExecutionError("没有可用的 Skill 模型，请先配置本地聊天模型。")

        system_prompt = (skill.directory / manifest.system_prompt).read_text(encoding="utf-8")
        user_template = (skill.directory / manifest.user_prompt).read_text(encoding="utf-8")
        focus = str(values.get("focus") or "")
        schema = manifest.output_schema
        use_schema = True
        temperature = manifest.temperature
        max_tokens = manifest.max_tokens
        last_error: Optional[Exception] = None

        for attempt in range(4):
            body_text, truncated = clip(cleaned, max_chars)
            prompt = render(user_template, {
                "source_block": source_block(title, source_url),
                "title": title,
                "source_url": source_url,
                "focus": focus,
                "text": body_text,
                "truncated_note": (
                    "（内容较长，以下为开头和结尾节选。）\n\n" if truncated else ""
                ),
                "max_chars": max_chars,
            })
            body = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if use_schema:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "skill_output",
                        "strict": True,
                        "schema": model_schema(schema),
                    },
                }
            try:
                payload = await self._chat(body)
                content_text, finish_reason = self._message(payload)
                if finish_reason == "length":
                    raise SkillOutputError("模型输出被截断，正在重试。")
                result = normalize(parse_json(content_text), schema)
                if "model" in (schema.get("properties") or {}):
                    result["model"] = model
                if "char_count" in (schema.get("properties") or {}):
                    result["char_count"] = len(cleaned)
                validate_output(result, schema)
                return result
            except GatewayError as exc:
                last_error = exc
                if exc.status == 400 and use_schema:
                    # 有些本地服务不支持 response_format；先退回普通 JSON。
                    use_schema = False
                    continue
                if exc.status == 400:
                    # 上下文超限或输入过长：缩小节选再试。
                    max_chars = max(1200, int(max_chars * 0.55))
                    if attempt == 3:
                        break
                    continue
                if exc.status in {429, 503, 504} and attempt < 3:
                    continue
                break
            except SkillOutputError as exc:
                last_error = exc
                if attempt == 3:
                    break
                temperature = 0.1
                max_tokens = min(max_tokens + 600, 6000)
            except (KeyError, IndexError, TypeError) as exc:
                last_error = exc
                if attempt == 3:
                    break
                temperature = 0.1

        if isinstance(last_error, GatewayError):
            if last_error.status in {429, 503, 504}:
                raise SkillExecutionError(f"模型服务暂时不可用：{last_error}") from last_error
            raise SkillExecutionError(f"模型调用失败：{last_error}") from last_error
        raise SkillExecutionError(str(last_error) if last_error else "模型没有返回可解析的结果。")

    async def _chat(self, body: dict) -> dict:
        if self.model_gateway is not None:
            return await self.model_gateway.request("chat", body, timeout=self.timeout)
        extra = {key: value for key, value in body.items()
                 if key not in {"model", "messages", "temperature", "max_tokens"}}
        return await self.gateway.chat(
            body["model"], body["messages"],
            temperature=body.get("temperature"), max_tokens=body.get("max_tokens"),
            timeout=self.timeout, **extra,
        )

    @staticmethod
    def _message(payload: dict) -> tuple[str, Optional[str]]:
        try:
            choice = payload["choices"][0]
            content = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise SkillOutputError("模型响应缺少 choices 内容。") from exc
        return content, choice.get("finish_reason")
