# `audio.transcribe`

先让 `ffmpeg` 和 `whisper-cli` 可从 Twin 的 `PATH` 调用，再安装一个多语言 `whisper.cpp` GGML 模型。默认读取 `~/.cache/whisper.cpp/ggml-base.bin`。也可在工具包内放 `model-path.txt`，其中写模型的绝对路径，再注册工具包。参考 [whisper.cpp 安装与模型](https://github.com/ggml-org/whisper.cpp#quick-start)。

```bash
python -m twin.tools register examples/tools/audio-transcribe --enable --allow owner_api workflow
```

用 `media` 文件槽提交音频或视频。可选参数 `language` 默认自动识别，`timestamps` 默认开启。工具返回 `transcript` 文本文件，开时间戳时另附 `timestamps` JSON。运行时读取本机模型，模型文件单独存放。
