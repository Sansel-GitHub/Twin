import json
import subprocess
import sys
import wave
from pathlib import Path

FORMATS = "mov,mp3,wav,ogg,flac,aac,amr,matroska,webm"


class TranscriptionError(Exception):
    pass


def model_path() -> Path:
    config = Path(__file__).with_name("model-path.txt")
    if config.is_file():
        path = Path(config.read_text().strip()).expanduser()
        if not path.is_absolute():
            raise TranscriptionError("model-path.txt 需要填写模型的绝对路径。")
    else:
        path = Path.home() / ".cache" / "whisper.cpp" / "ggml-base.bin"
    if not path.is_file():
        raise TranscriptionError("本机未找到 Whisper 模型，请安装多语言模型或配置 model-path.txt。")
    return path


def run_command(arguments: list[str], failure: str) -> None:
    try:
        completed = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, check=False)
    except OSError as exc:
        raise TranscriptionError(f"无法启动 {arguments[0]}，请检查工具依赖。") from exc
    if completed.returncode:
        raise TranscriptionError(failure)


def transcribe(request: dict) -> dict:
    model = model_path()
    media = request["files"]["media"]
    output = Path(request["output_dir"])
    options = request["input"]
    language = options.get("language", "auto")
    with_timestamps = options.get("timestamps", True)

    wav = output.parent / "media.wav"
    run_command(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                 "-format_whitelist", FORMATS, "-i", media, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", str(wav)], "无法解码录音，请确认文件包含可用的音轨。")
    with wave.open(str(wav), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()

    raw = output.parent / "whisper"
    run_command(["whisper-cli", "-m", str(model), "-f", str(wav), "-l", language,
                 "-oj", "-of", str(raw)], "本机 Whisper 转写失败，请检查模型格式与可用内存。")
    try:
        result = json.loads(raw.with_suffix(".json").read_text())
        segments = result["transcription"]
        detected = result.get("result", {}).get("language") or language
        lines = []
        for segment in segments:
            text = segment["text"].strip()
            timestamps = segment["timestamps"]
            if text:
                lines.append(f"[{timestamps['from']} - {timestamps['to']}] {text}" if with_timestamps else text)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise TranscriptionError("Whisper 未交付可读取的转写结果。") from exc

    (output / "transcript.txt").write_text("\n".join(lines or ["未识别到人声。"]) + "\n", encoding="utf-8")
    artifacts = {"transcript": "transcript.txt"}
    if with_timestamps:
        (output / "segments.json").write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
        artifacts["timestamps"] = "segments.json"
    return {"output": {"language": detected, "duration_seconds": round(duration, 3), "segment_count": len(lines)},
            "artifacts": artifacts}


if __name__ == "__main__":
    try:
        response = transcribe(json.load(sys.stdin))
    except TranscriptionError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(response, ensure_ascii=False))
