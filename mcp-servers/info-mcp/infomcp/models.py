"""模型获取：SenseVoice 语音模型与离线英中翻译模型。

pip 安装拿不到模型权重，所以单独提供 `infomcp models`：能检查、能下载、可重复运行。
setup.sh 也走这里，避免两套下载逻辑各自漂移。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Iterable, Optional

from . import config

SENSEVOICE_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
SENSEVOICE_DIR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
GITHUB_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
              f"{SENSEVOICE_NAME}.tar.bz2")
HF_BASE = f"https://hf-mirror.com/csukuangfj/{SENSEVOICE_DIR}/resolve/main"
HF_FILES = ("tokens.txt", "model.int8.onnx")
TRANSLATE_URL = os.environ.get("INFOMCP_TRANSLATE_URL", "https://argos-net.com/v1/translate-en_zh-1_9.argosmodel")
CHUNK = 1 << 20


def asr_dir() -> Path:
    return config.MODEL_DIR / SENSEVOICE_DIR


def asr_ready() -> bool:
    directory = asr_dir()
    return (directory / "model.int8.onnx").is_file() and (directory / "tokens.txt").is_file()


def translate_dirs() -> list[Path]:
    return sorted(path for path in config.TRANSLATE_DIR.glob("translate-en_zh-*") if (path / "model").is_dir())


def translate_ready() -> bool:
    return any((path / "model" / "model.bin").is_file() for path in translate_dirs())


def _size(path: Path) -> str:
    total = sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
    return f"{total / 1024 / 1024:.0f} MB"


def _download(url: str, target: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "infomcp-models"})
    with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = response.read(CHUNK)
            if not chunk:
                break
            handle.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r    下载 {done * 100 // total:3d}%  {done // 1024 // 1024} MB", end="", file=sys.stderr)
        print("", file=sys.stderr)


def _retry_download(url: str, target: Path, attempts: int = 3) -> None:
    for attempt in range(1, attempts + 1):
        try:
            _download(url, target)
            return
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            target.unlink(missing_ok=True)
            if attempt == attempts:
                raise RuntimeError(f"下载失败：{url}（{exc}）") from exc
            print(f"    第 {attempt} 次下载失败，重试…", file=sys.stderr)


def _safe_members(names: Iterable[str]) -> None:
    for name in names:
        parts = Path(name).parts
        if name.startswith("/") or ".." in parts:
            raise RuntimeError(f"压缩包里有越界路径：{name}")


def _extract_tar(archive: Path, target: Path) -> None:
    with tarfile.open(archive) as handle:
        names = [member.name for member in handle.getmembers()]
        _safe_members(names)
        try:
            handle.extractall(target, filter="data")
        except TypeError:
            handle.extractall(target)


def _extract_zip(archive: Path, target: Path) -> None:
    with zipfile.ZipFile(archive) as handle:
        _safe_members(handle.namelist())
        handle.extractall(target)


def fetch_asr(mirror: str = "github") -> None:
    directory = asr_dir()
    if asr_ready():
        print(f"SenseVoice 已存在：{directory}（{_size(directory)}）")
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory.parent) as staging_name:
        staging = Path(staging_name)
        if mirror == "github":
            archive = staging / "sensevoice.tar.bz2"
            print(f"下载 SenseVoice（约 163 MB）：{GITHUB_URL}", file=sys.stderr)
            try:
                _retry_download(GITHUB_URL, archive)
                _extract_tar(archive, directory.parent)
                if not asr_ready():
                    raise RuntimeError("压缩包解开后找不到 model.int8.onnx")
                print(f"完成：{directory}（{_size(directory)}）")
                return
            except (RuntimeError, tarfile.TarError, OSError) as exc:
                print(f"    GitHub 源不可用（{exc}），改用 HF 镜像", file=sys.stderr)
                shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)
        for name in HF_FILES:
            print(f"下载 {name}：{HF_BASE}/{name}", file=sys.stderr)
            _retry_download(f"{HF_BASE}/{name}", directory / name)
    if not asr_ready():
        raise RuntimeError("SenseVoice 下载不完整，请重试")
    print(f"完成：{directory}（{_size(directory)}）")


def fetch_translate() -> None:
    # 已存在就跳过；旧版本的 translate-en_zh-* 目录也认。
    directory = translate_dirs()[0] if translate_ready() else None
    if directory is not None:
        print(f"翻译模型已存在：{directory}（{_size(directory)}）")
        return
    config.TRANSLATE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=config.TRANSLATE_DIR) as staging_name:
        archive = Path(staging_name) / "en_zh.argosmodel"
        print(f"下载英中翻译模型（约 67 MB）：{TRANSLATE_URL}", file=sys.stderr)
        _retry_download(TRANSLATE_URL, archive)
        _extract_zip(archive, config.TRANSLATE_DIR)
    if not translate_ready():
        raise RuntimeError("翻译模型解压后不完整，请重试")
    print(f"完成：{translate_dirs()[-1]}（{_size(translate_dirs()[-1])}）")


def report() -> int:
    asr_status = f"✅ {asr_dir()}（{_size(asr_dir())}）" if asr_ready() else f"❌ 未下载（应为 {asr_dir()}）"
    translate_status = ("✅ " + "、".join(str(path) for path in translate_dirs())) if translate_ready() else "❌ 未下载"
    print(f"SenseVoice   {asr_status}")
    print(f"英中翻译     {translate_status}")
    return 0 if asr_ready() and translate_ready() else 1


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="infomcp models", description="检查或下载本地语音识别/翻译模型")
    parser.add_argument("--check", action="store_true", help="只检查，不下载")
    parser.add_argument("--asr-only", action="store_true", help="只处理 SenseVoice")
    parser.add_argument("--translate-only", action="store_true", help="只处理英中翻译模型")
    parser.add_argument("--mirror", choices=("github", "hf-mirror"), default="github",
                        help="SenseVoice 下载源；GitHub 不通时用 hf-mirror")
    args = parser.parse_args(argv)

    if args.check:
        return report()
    if not args.translate_only:
        fetch_asr(args.mirror)
    if not args.asr_only:
        fetch_translate()
    return report()


if __name__ == "__main__":
    raise SystemExit(main())
