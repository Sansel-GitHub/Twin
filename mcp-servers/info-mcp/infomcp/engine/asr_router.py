"""语音识别入口：按语种在 Paraformer 与 SenseVoice 之间选择。

- 中文（含 auto 未指定）→ Paraformer：带标点、按静音分句，可读性最好；
- 粤语/英/日/韩 → SenseVoice：多语种；
- Paraformer 不可用（没装 torch/funasr、模型下载失败）时自动回退 SenseVoice。
"""

import logging

from .. import config
from . import asr, asr_paraformer

log = logging.getLogger("infomcp.asr")


def transcribe(wav_path, language="auto", progress=None, chunk_seconds=None) -> dict:
    choice = (config.ASR_ENGINE or "auto").lower()
    if choice == "auto":
        choice = "paraformer" if language in ("auto", "zh") else "sensevoice"
    if choice == "paraformer":
        try:
            return asr_paraformer.transcribe(wav_path, language, progress, chunk_seconds)
        except Exception as exc:  # 缺依赖/模型下载失败都不该让任务失败
            log.warning("Paraformer 不可用，回退 SenseVoice：%s", exc)
    return asr.transcribe(wav_path, language, progress, chunk_seconds)
