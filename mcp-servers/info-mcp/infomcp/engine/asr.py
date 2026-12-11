"""SenseVoice 语音识别（sherpa-onnx）。分块处理长音频，内存可控，支持进度与取消。"""

import logging
import threading
from pathlib import Path

import sherpa_onnx

from .. import config
from .audio import WavReader

log = logging.getLogger("infomcp.asr")

# 每个线程各自的 recognizer（避免并发共享模型导致竞态/爆内存）
_tls = threading.local()


def _build(model, tokens, language, threads):
    kwargs = dict(
        model=str(model), tokens=str(tokens), num_threads=threads,
        use_itn=True, debug=False, provider="cpu",
    )
    try:
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(language=language, **kwargs)
    except TypeError:
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(**kwargs)


def _get_recognizer(language: str):
    store = getattr(_tls, "recs", None)
    if store is None:
        store = {}
        _tls.recs = store
    if language not in store:
        model, tokens = config.find_model()
        store[language] = _build(model, tokens, language, config.NUM_THREADS)
    return store[language]


def _clean(s: str) -> str:
    return (s or "").strip("<|>")


def smart_join(parts):
    """拼接各段文本：中文直接相连，英文/数字相邻时补空格。"""
    out = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if not out:
            out = p
            continue
        a, b = out[-1], p[0]
        if a.isascii() and a.isalnum() and b.isascii() and b.isalnum():
            out += " " + p
        else:
            out += p
    return out


def transcribe(wav_path, language="auto", progress=None, chunk_seconds=None) -> dict:
    """
    转写 16kHz 单声道 wav。

    progress(frac, msg) 在每块完成后调用；抛出异常可中断（用于取消）。
    返回 {text, language, emotion, event, duration_sec, segment_count, segments}
    """
    chunk_seconds = chunk_seconds or config.CHUNK_SECONDS
    recognizer = _get_recognizer(language)

    texts = []
    segments = []
    top_emotion = ""
    top_event = ""
    best_len = -1
    lang_votes = {}

    with WavReader(Path(wav_path)) as rd:
        sr = rd.sample_rate
        total_frames = rd.num_frames
        duration = rd.duration
        step = max(1, int(chunk_seconds * sr))
        pos = 0
        while pos < total_frames:
            n = min(step, total_frames - pos)
            samples = rd.read(pos, n)

            stream = recognizer.create_stream()
            stream.accept_waveform(sr, samples)
            recognizer.decode_stream(stream)
            r = stream.result
            txt = (r.text or "").strip()
            dl = _clean(getattr(r, "lang", ""))
            if dl:
                lang_votes[dl] = lang_votes.get(dl, 0) + 1

            if txt:
                texts.append(txt)
                segments.append({
                    "start": round(pos / sr, 2),
                    "end": round((pos + n) / sr, 2),
                    "text": txt,
                })
                if len(txt) > best_len:
                    best_len = len(txt)
                    e, ev = _clean(getattr(r, "emotion", "")), _clean(getattr(r, "event", ""))
                    if e:
                        top_emotion = e
                    if ev:
                        top_event = ev

            pos += n
            if progress:
                progress(min(1.0, pos / total_frames), f"{min(pos, total_frames)/sr:.0f}/{duration:.0f}s")

    detected = max(lang_votes, key=lang_votes.get) if lang_votes else (language if language != "auto" else "")
    return {
        "text": smart_join(texts),
        "language": detected or language,
        "emotion": top_emotion,
        "event": top_event,
        "duration_sec": round(duration, 2),
        "segment_count": len(segments),
        "segments": segments,
    }
