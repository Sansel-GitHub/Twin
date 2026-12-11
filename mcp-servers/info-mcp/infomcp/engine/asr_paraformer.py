"""Paraformer 语音识别（FunASR + ModelScope）。

比 SenseVoice 慢，但中文可读性更好：FSMN-VAD 按静音切句、Paraformer-large 识别、
CT-Transformer 补标点，并给出句级时间戳。模型首次运行从 ModelScope 下载（约 1 GB），
缓存在 ~/.cache/modelscope。

内存策略：模型**全进程单例**（多线程共用，避免每个 worker 各加载一份 ~1.8 GB），
推理串行执行；闲置 INFOMCP_PARA_IDLE 秒（默认 300）后由后台线程释放模型并 gc。
"""

import gc
import logging
import os
import threading
import time
import wave
from pathlib import Path

log = logging.getLogger("infomcp.asr_paraformer")

ASR_MODEL = "iic/speech_paraformer-large-vad-punc_asr_nat-zh-cn-16k-common-vocab8404-pytorch"
VAD_MODEL = "iic/speech_fsmn_vad_zh-cn-16k-common-pytorch"
PUNC_MODEL = "iic/punc_ct-transformer_zh-cn-common-vocab272727-pytorch"

_model = None
_last_used = 0.0
_guard = threading.Lock()       # 保护 _model / _last_used
_infer_lock = threading.Lock()  # 串行推理，避免并发抢同一份模型
_reaper_started = False


def _device() -> str:
    """默认 CPU：实测 Paraformer-large 在小 batch 下 CPU 比 MPS 快一倍。

    想试 MPS 设 INFOMCP_PARA_DEVICE=mps。
    """
    return (os.environ.get("INFOMCP_PARA_DEVICE") or "cpu").lower()


def _idle_seconds() -> int:
    try:
        return max(0, int(os.environ.get("INFOMCP_PARA_IDLE", "300")))
    except ValueError:
        return 300


def _reaper() -> None:
    """闲置超时后卸载模型，把内存还给系统。"""
    global _model
    while True:
        time.sleep(30)
        idle = _idle_seconds()
        if idle <= 0:
            continue
        with _guard:
            if _model is not None and time.time() - _last_used > idle:
                log.info("Paraformer 闲置 %ds，释放模型", idle)
                _model = None
                gc.collect()


def _ensure_model():
    global _model, _last_used, _reaper_started
    with _guard:
        if _model is None:
            from funasr import AutoModel

            log.info("加载 Paraformer（%s）…", _device())
            _model = AutoModel(
                model=ASR_MODEL,
                vad_model=VAD_MODEL,
                punc_model=PUNC_MODEL,
                device=_device(),
                disable_update=True,
                trust_remote_code=True,
            )
        _last_used = time.time()
        if not _reaper_started:
            _reaper_started = True
            threading.Thread(target=_reaper, name="paraformer-reaper", daemon=True).start()
        return _model


def _duration(wav_path) -> float:
    try:
        with wave.open(str(wav_path), "rb") as handle:
            rate = handle.getframerate() or 16000
            return handle.getnframes() / rate
    except Exception:
        return 0.0


def transcribe(wav_path, language="auto", progress=None, chunk_seconds=None) -> dict:
    """转写 16kHz 单声道 wav，返回与 asr.transcribe 相同结构的 dict。"""
    global _last_used
    wav = Path(wav_path)
    if progress:
        progress(0.05, "加载 Paraformer")
    with _infer_lock:
        model = _ensure_model()
        if progress:
            progress(0.15, "识别中")
        result = model.generate(input=str(wav), batch_size_s=300, sentence_timestamp=True)
        _last_used = time.time()
    if progress:
        progress(0.95, "整理结果")

    item = result[0] if result else {}
    sentences = item.get("sentence_info") or []
    segments = []
    for sentence in sentences:
        text = (sentence.get("text") or "").strip()
        if not text:
            continue
        start = sentence.get("start", 0) or 0
        end = sentence.get("end", start) or start
        segments.append({
            "start": round(float(start) / 1000.0, 2),
            "end": round(float(end) / 1000.0, 2),
            "text": text,
        })

    text = (item.get("text") or "").strip()
    if not text and segments:
        text = "".join(segment["text"] for segment in segments)
    if progress:
        progress(1.0, "完成")

    return {
        "text": text,
        "language": "zh",
        "emotion": "",
        "event": "",
        "duration_sec": round(_duration(wav), 2),
        "segment_count": len(segments),
        "segments": segments,
    }
