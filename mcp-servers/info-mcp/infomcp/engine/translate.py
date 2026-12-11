"""本地翻译。默认离线（CTranslate2 + Argos/OPUS-MT），可选本地大模型（OpenAI 兼容端点）。"""

import json
import logging
import re
import threading
import urllib.request
from pathlib import Path

from .. import config

log = logging.getLogger("infomcp.translate")

_CJK = re.compile(r"[一-鿿]")
_tls = threading.local()


def cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    letters = [c for c in text if c.isalpha() or _CJK.match(c)]
    if not letters:
        return 0.0
    return sum(1 for c in letters if _CJK.match(c)) / len(letters)


def _split_sentences(text: str):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for s in re.split(r"(?<=[.!?。！？])\s*", line):
            s = s.strip()
            if s:
                out.append(s)
    return out


def _find_offline_model(src: str, dst: str):
    for c in sorted(config.TRANSLATE_DIR.glob(f"translate-{src}_{dst}-*")):
        if (c / "model").is_dir() and (c / "sentencepiece.model").is_file():
            return c
    return None


def _get_offline(src: str, dst: str):
    import ctranslate2
    import sentencepiece as spm

    store = getattr(_tls, "m", None)
    if store is None:
        store = {}
        _tls.m = store
    key = (src, dst)
    if key not in store:
        d = _find_offline_model(src, dst)
        if d is None:
            raise RuntimeError(
                f"未找到离线翻译模型 {src}->{dst}。请运行 ./setup.sh 或把模型放到 {config.TRANSLATE_DIR}"
            )
        sp = spm.SentencePieceProcessor(model_file=str(d / "sentencepiece.model"))
        tr = ctranslate2.Translator(str(d / "model"), device="cpu", compute_type="int8")
        store[key] = (sp, tr)
    return store[key]


def _translate_offline(sentences, src, dst, progress=None):
    sp, tr = _get_offline(src, dst)
    out = []
    batch = 24
    for i in range(0, len(sentences), batch):
        chunk = sentences[i:i + batch]
        toks = [sp.encode(s, out_type=str) for s in chunk]
        res = tr.translate_batch(toks, beam_size=4, max_decoding_length=512)
        for r in res:
            out.append(sp.decode(r.hypotheses[0]).replace("▁", " ").strip())
        if progress:
            progress(min(1.0, (i + len(chunk)) / len(sentences)), f"{i + len(chunk)}/{len(sentences)}")
    return out


def _llm_chat(text, src, dst):
    base = config.LLM_BASE_URL.rstrip("/")
    model = config.LLM_MODEL
    if not base or not model:
        raise RuntimeError("LLM 翻译未配置：设置 INFOMCP_LLM_BASE_URL 和 INFOMCP_LLM_MODEL")
    target = "简体中文" if dst == "zh" else dst
    sys_prompt = f"你是专业翻译。把用户内容忠实、通顺地翻译成{target}，保留原意与语气，只输出译文，不要任何解释。"
    body_obj = {
        "model": model,
        "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": text}],
        "temperature": 0,
    }
    if config.LLM_TTL > 0:
        body_obj["ttl"] = config.LLM_TTL  # LM Studio：闲置这么久后自动卸载，释放内存
    body = json.dumps(body_obj).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config.LLM_API_KEY:
        headers["Authorization"] = f"Bearer {config.LLM_API_KEY}"
    req = urllib.request.Request(base + "/chat/completions", data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = json.loads(resp.read())
    return data["choices"][0]["message"]["content"].strip()


def _chunk_for_llm(text: str, limit: int):
    """按句末标点把长文本切成 <=limit 字符的块（保留原标点与句间空格）。"""
    units = [u for u in re.split(r"(?<=[.!?。！？])\s*", text) if u.strip()]
    chunks, cur = [], ""
    for u in units:
        if cur and len(cur) + len(u) + 1 > limit:
            chunks.append(cur.strip())
            cur = u
        else:
            cur = f"{cur} {u}" if cur else u
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def _translate_llm(text, src, dst, progress=None):
    base = config.LLM_BASE_URL.rstrip("/")
    model = config.LLM_MODEL
    if not base or not model:
        raise RuntimeError("LLM 翻译未配置：设置 INFOMCP_LLM_BASE_URL 和 INFOMCP_LLM_MODEL")
    chunks = _chunk_for_llm(text, max(200, config.LLM_CHUNK_CHARS))
    if len(chunks) <= 1:
        return _llm_chat(text, src, dst)
    outs = []
    for i, c in enumerate(chunks):
        outs.append(_llm_chat(c, src, dst))
        if progress:
            progress((i + 1) / len(chunks), f"{i + 1}/{len(chunks)}")
    return "".join(outs)


def translate_text(text: str, src: str = "", dst: str = "zh", progress=None) -> str:
    """把 text 翻译成 dst。若已是中文或 src==dst 原样返回。"""
    if not text or not text.strip():
        return ""
    src = (src or "").lower()
    if src in ("zh", "yue") or cjk_ratio(text) > 0.5:
        return text
    if not src:
        src = "en"

    backend = config.TRANSLATE_BACKEND
    if backend == "auto":
        backend = "llm" if (config.LLM_BASE_URL and config.LLM_MODEL) else "offline"
    if backend == "none":
        return text
    if backend == "llm":
        return _translate_llm(text, src, dst, progress)

    sentences = _split_sentences(text)
    if not sentences:
        return text
    outs = _translate_offline(sentences, src, dst, progress)
    return "".join(outs)
