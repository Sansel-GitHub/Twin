"""音频处理：ffmpeg 抽取 + 分块读取（不一次性把整段音频读进内存）。"""

import subprocess
import wave
from pathlib import Path

import numpy as np

from .. import config

TARGET_SR = 16000


def extract_wav(src: Path, dst: Path) -> None:
    """把任意音视频解码为 16kHz 单声道 16-bit wav。"""
    src, dst = Path(src), Path(dst)
    ffmpeg = config.find_ffmpeg()
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-i", str(src), "-map", "0:a:0", "-ac", "1", "-ar", str(TARGET_SR),
        "-c:a", "pcm_s16le", str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"音频抽取失败（文件可能没有音轨）: {proc.stderr.strip()[:500]}")


class WavReader:
    """按帧区间读取 16-bit 单声道 wav，返回 numpy float32 片段。"""

    def __init__(self, path: Path):
        self._wf = wave.open(str(path), "rb")
        if self._wf.getsampwidth() != 2:
            raise RuntimeError("内部错误：wav 不是 16-bit")
        if self._wf.getnchannels() != 1:
            raise RuntimeError("内部错误：wav 不是单声道")
        self.sample_rate = self._wf.getframerate()
        self.num_frames = self._wf.getnframes()
        self.duration = self.num_frames / self.sample_rate if self.sample_rate else 0.0

    def read(self, start_frame: int, num_frames: int) -> np.ndarray:
        self._wf.setpos(start_frame)
        raw = self._wf.readframes(num_frames)
        arr = np.frombuffer(raw, dtype="<i2")
        return arr.astype(np.float32) / 32768.0

    def close(self) -> None:
        try:
            self._wf.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
