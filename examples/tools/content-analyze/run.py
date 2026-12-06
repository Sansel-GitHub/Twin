"""content.analyze：用本地千问判断一段文字在自媒体流量上的价值。"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = "http://127.0.0.1:1235/v1"
DEFAULT_MODEL = "qwen3-4b-instruct-2507"
DEFAULT_MAX_CHARS = 6000
TIMESTAMP = re.compile(r"^\s*\[[0-9:.]+\s*-\s*[0-9:.]+\]\s*", re.MULTILINE)

SYSTEM_PROMPT = """你是中文自媒体（抖音、视频号、小红书、B站）的流量操盘手。你的任务不是夸奖作者，而是判断这段内容为什么可能获得流量，以及哪里在拖后腿。

按下面六点看内容：
1. 前 3 秒或前两行钩子：有没有信息差、冲突、身份代入、结果承诺。
2. 情绪与共鸣：目标观众会不会觉得“这就是我”或“我也想过”。
3. 信息密度：有没有可转述的观点、反常识、具体数字或真实案例。
4. 人设与信任：作者的身份、经历、结果，是否支撑他说的话。
5. 传播结构：有没有金句、可截图段落、适合二创的片段。
6. 转化潜力：是否自然指向咨询、课程或产品，而不像硬广。

只输出一个 JSON 对象，不要 Markdown 代码块，不要解释。字段定义：
{
  "score": 0 到 100 的整数，代表以自媒体流量标准看的整体可传播性,
  "verdict": "20 字以内的一句话结论，直接说这条内容靠什么赢",
  "summary": "120 字以内总评，指出最强的一点和最该补的一点",
  "hook": {
    "text": "原文中的钩子；没有就填空字符串",
    "type": "钩子类型，如身份反差、结果承诺、信息差、冲突、提问",
    "why": "为什么有效或无效，40 字以内"
  },
  "strengths": [
    {
      "point": "好在哪，12 字以内",
      "evidence": "原文证据，尽量引用原话",
      "traffic": "对流量或转化的作用，30 字以内"
    }
  ],
  "audience": "最可能被这条内容打中的人群，30 字以内",
  "angles": ["沿着这条内容可以再拍的选题，20 字以内"],
  "risks": ["可能限制传播的问题，25 字以内"]
}

约束：
- strengths 给 2 到 4 条，必须引用原文，不要泛泛而谈。
- angles 给 3 条，必须是能直接开拍的选题，不要“多做内容”这种空话。
- risks 给 1 到 3 条；内容弱就直说，不要硬夸。
- 所有文字用简体中文。"""

USER_PROMPT = """请分析下面这段内容，回答它“好在哪”，判断标准是自媒体流量。

{title_block}重点关注：{focus}

{truncated_note}内容正文：
{text}"""


MODEL_SCHEMA = {
    "type": "object",
    "required": ["score", "verdict", "summary", "hook", "strengths", "audience", "angles", "risks"],
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "verdict": {"type": "string"},
        "summary": {"type": "string"},
        "hook": {
            "type": "object",
            "required": ["text", "type", "why"],
            "properties": {
                "text": {"type": "string"},
                "type": {"type": "string"},
                "why": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "strengths": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": {
                "type": "object",
                "required": ["point", "evidence", "traffic"],
                "properties": {
                    "point": {"type": "string"},
                    "evidence": {"type": "string"},
                    "traffic": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        "audience": {"type": "string"},
        "angles": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string"}},
        "risks": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


class AnalysisError(Exception):
    pass


class ContextOverflow(AnalysisError):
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


def field(value, limit: int) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def list_items(value) -> list:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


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
            raise AnalysisError("本地模型没有返回可解析的 JSON，请重试。") from None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError as exc:
            raise AnalysisError("本地模型返回的 JSON 不完整，请重试。") from exc
    if not isinstance(value, dict):
        raise AnalysisError("本地模型返回的不是 JSON 对象，请重试。")
    return value


def normalize(raw: dict) -> dict:
    match = re.search(r"\d+", str(raw.get("score", "")))
    score = max(0, min(100, int(match.group(0)))) if match else 0

    hook = raw.get("hook")
    if isinstance(hook, str):
        hook = {"text": hook, "type": "", "why": ""}
    if not isinstance(hook, dict):
        hook = {}
    hook = {"text": field(hook.get("text"), 300), "type": field(hook.get("type"), 60),
            "why": field(hook.get("why"), 200)}

    strengths = []
    for item in list_items(raw.get("strengths")):
        if isinstance(item, str):
            item = {"point": item, "evidence": "", "traffic": ""}
        if not isinstance(item, dict):
            continue
        point = field(item.get("point") or item.get("title"), 80)
        if not point:
            continue
        strengths.append({
            "point": point,
            "evidence": field(item.get("evidence") or item.get("quote"), 400),
            "traffic": field(item.get("traffic") or item.get("why"), 200),
        })
        if len(strengths) == 4:
            break

    angles = [field(item, 120) for item in list_items(raw.get("angles")) if field(item, 120)][:4]
    risks = [field(item, 120) for item in list_items(raw.get("risks")) if field(item, 120)][:4]
    return {
        "score": score,
        "verdict": field(raw.get("verdict"), 80),
        "summary": field(raw.get("summary"), 600),
        "hook": hook,
        "strengths": strengths,
        "audience": field(raw.get("audience"), 200),
        "angles": angles,
        "risks": risks,
    }


def call_model(content: str, focus: str, max_chars: int, title: str = "",
               source_url: str = "") -> dict:
    base_url = (os.environ.get("TWIN_LOCAL_MODEL_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("TWIN_LOCAL_CHAT_MODEL") or DEFAULT_MODEL
    try:
        ttl = int(os.environ.get("TWIN_MODEL_TTL", "120") or 0)
    except ValueError:
        ttl = 120
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get("TWIN_LOCAL_MODEL_API_KEY") or ""
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_error = None
    for attempt in range(4):
        text, truncated = clip(content, max_chars)
        note = "（内容较长，以下为开头和结尾节选。）\n\n" if truncated else ""
        title_block = ""
        if title:
            title_block = f"标题：{title}\n"
            if source_url:
                title_block += f"来源：{source_url}\n"
            title_block += "（标题是准确信息；正文可能是 ASR 逐字稿，遇到同音/英文误词时以标题为准。）\n\n"
        prompt = USER_PROMPT.format(focus=focus, truncated_note=note, text=text,
                                    title_block=title_block)
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
            "max_tokens": 2600,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "content_analysis", "strict": True, "schema": MODEL_SCHEMA},
            },
        }
        if ttl > 0:
            body["ttl"] = ttl
        try:
            content_text = request_model(base_url, headers, body)
            analysis = normalize(parse_json(content_text))
            analysis["model"] = model
            analysis["char_count"] = len(content)
            return analysis
        except ContextOverflow as exc:
            last_error = exc
            if attempt == 3:
                break
            max_chars = max(1200, int(max_chars * 0.55))
        except AnalysisError as exc:
            last_error = exc
            if attempt == 3:
                break
            body["temperature"] = 0.1
            body["max_tokens"] = 2600 + (attempt + 1) * 600
    raise AnalysisError(str(last_error) if last_error else "本地模型没有返回可解析的分析。")


def request_model(base_url: str, headers: dict, body: dict) -> str:
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=480) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace")
        if "context size" in detail or "exceed_context" in detail:
            raise ContextOverflow(detail) from exc
        if exc.code == 400 and "response_format" in body:
            body.pop("response_format", None)
            return request_model(base_url, headers, body)
        raise AnalysisError(f"本地模型返回 HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AnalysisError("无法连接本地模型服务，请确认 Bionic / LM Studio 正在运行。") from exc
    except ValueError as exc:
        raise AnalysisError("本地模型返回了无法解析的响应。") from exc
    try:
        choice = payload["choices"][0]
        content_text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise AnalysisError("本地模型响应缺少 choices 内容。") from exc
    if choice.get("finish_reason") == "length":
        raise AnalysisError("本地模型输出被截断，正在重试。")
    return content_text


def markdown(analysis: dict) -> str:
    lines = [
        "# 内容流量分析",
        "",
        f"- 评分：{analysis['score']}/100",
        f"- 结论：{analysis['verdict'] or '—'}",
        "",
        analysis["summary"] or "",
        "",
        "## 钩子",
        f"- 原文：{analysis['hook']['text'] or '—'}",
        f"- 类型：{analysis['hook']['type'] or '—'}",
        f"- 判断：{analysis['hook']['why'] or '—'}",
        "",
        "## 好在哪",
    ]
    for item in analysis["strengths"]:
        lines.append(f"- **{item['point']}**：{item['evidence']}")
        if item["traffic"]:
            lines.append(f"  - 流量作用：{item['traffic']}")
    if not analysis["strengths"]:
        lines.append("- 暂未识别出强项。")
    lines.extend(["", "## 目标人群", analysis["audience"] or "—", "", "## 可延展选题"])
    lines.extend(f"- {item}" for item in analysis["angles"] or ["—"])
    lines.extend(["", "## 风险"])
    lines.extend(f"- {item}" for item in analysis["risks"] or ["—"])
    return "\n".join(lines).rstrip() + "\n"


def analyze(request: dict) -> dict:
    options = request.get("input") or {}
    focus = field(options.get("focus"), 200) or "自媒体流量（抖音、视频号、小红书、B站）"
    try:
        max_chars = int(options.get("max_chars", DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        max_chars = DEFAULT_MAX_CHARS
    max_chars = max(1000, min(30000, max_chars))

    path = Path(request["files"]["text"])
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AnalysisError("读取文字文件失败。") from exc
    content = strip_timestamps(raw)
    if len(content) < 10:
        raise AnalysisError("内容太短，暂时无法做流量分析。")

    title = field(options.get("title"), 300) or ""
    source_url = field(options.get("source_url"), 1000) or ""
    analysis = call_model(content, focus, max_chars, title, source_url)
    output_dir = Path(request["output_dir"])
    (output_dir / "analysis.json").write_text(
        json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "analysis.md").write_text(markdown(analysis), encoding="utf-8")
    return {
        "output": analysis,
        "artifacts": {"analysis": "analysis.json", "analysis_md": "analysis.md"},
    }


if __name__ == "__main__":
    try:
        result = analyze(json.load(sys.stdin))
    except AnalysisError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    except Exception:
        print(json.dumps({"error": "内容分析遇到内部错误，请重试。"}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
