"""任务产物：上传原件、写入文字、按 ID 取回。

产物是内容、录音、草稿的共同底座，不属于任何一个业务模块；
原来的 Tools 广场已经删除，这里保留它唯一仍在服务的部分。
"""

import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import AsyncIterable, Dict, Optional

MAX_FILE_BYTES = 512 * 1024 * 1024
SLOT = re.compile(r"[a-z][a-z0-9_-]{0,39}")


class ArtifactError(Exception):
    """产物读写失败；消息可以直接给用户看。"""


class ArtifactNotFound(ArtifactError):
    """产物不存在或已被清理。"""

UPLOAD_ID = re.compile(r"[a-f0-9]{32}")
RESULT_ID = re.compile(r"([a-f0-9]{32})\.([1-9][0-9]{0,9})\.([a-z][a-z0-9_-]{0,39})")


class ArtifactStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.uploads = self.root / "uploads"
        self.results = self.root / "results"

    async def upload(self, filename: str, chunks: AsyncIterable[bytes], *,
                     artifact_id: Optional[str] = None, max_bytes: int = MAX_FILE_BYTES) -> str:
        if (not filename or filename in {".", ".."} or "/" in filename or "\\" in filename
                or len(filename.encode()) > 240 or any(ord(char) < 32 for char in filename)):
            raise ArtifactError("invalid filename")
        self.uploads.mkdir(parents=True, exist_ok=True)
        artifact_id = artifact_id or uuid.uuid4().hex
        if not UPLOAD_ID.fullmatch(artifact_id):
            raise ArtifactError("invalid upload artifact id")
        with tempfile.TemporaryDirectory(dir=self.uploads) as directory:
            staged = Path(directory) / "upload"
            staged.mkdir()
            size = 0
            with (staged / filename).open("wb") as handle:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > max_bytes:
                        raise ArtifactError(f"file exceeds {max_bytes} bytes")
                    handle.write(chunk)
            if not size:
                raise ArtifactError("empty file")
            staged.replace(self.uploads / artifact_id)
        return artifact_id

    def path(self, artifact_id: str) -> Path:
        result = RESULT_ID.fullmatch(artifact_id)
        if result:
            task_id, attempt, slot = result.groups()
            directory = self.results / task_id / attempt / slot
        elif UPLOAD_ID.fullmatch(artifact_id):
            directory = self.uploads / artifact_id
        else:
            raise ArtifactNotFound("artifact not found")
        try:
            files = list(directory.iterdir())
            if len(files) == 1 and files[0].is_file() and files[0].resolve().is_relative_to(self.root):
                return files[0]
        except FileNotFoundError:
            pass
        raise ArtifactNotFound("artifact not found")

    def publish(self, task_id: str, attempt: int, output_dir: Path, files: Dict[str, str]) -> Dict[str, str]:
        if not files:
            return {}
        if len(files) > 16:
            raise ArtifactError("too many output artifacts")
        paths: Dict[str, Path] = {}
        size = 0
        for slot, relative in files.items():
            if not SLOT.fullmatch(slot) or not isinstance(relative, str):
                raise ArtifactError("invalid artifact name or path")
            path = Path(relative)
            source = (output_dir / path).resolve()
            if path.is_absolute() or not source.is_relative_to(output_dir) or not source.is_file():
                raise ArtifactError("artifact must be a file inside output_dir")
            if source in paths.values():
                raise ArtifactError("each output artifact must reference a different file")
            paths[slot] = source
            size += source.stat().st_size
            if size > MAX_FILE_BYTES:
                raise ArtifactError("output artifacts exceed 512 MiB in total")

        parent = self.results / task_id
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            staged = Path(directory) / "result"
            for slot, source in paths.items():
                target = staged / slot
                target.mkdir(parents=True)
                source.replace(target / source.name)
            staged.replace(parent / str(attempt))
        return {slot: f"{task_id}.{attempt}.{slot}" for slot in paths}

    def discard_attempt(self, task_id: str, attempt: int) -> None:
        if UPLOAD_ID.fullmatch(task_id) and attempt > 0:
            path = self.results / task_id / str(attempt)
            if path.is_dir():
                shutil.rmtree(path)

    def write_text(self, task_id: str, attempt: int, slot: str, text: str,
                   filename: str = "transcript.txt") -> str:
        """把 MCP 返回的文字写成 Twin 的普通产物，供内容管理读取。"""
        if not UPLOAD_ID.fullmatch(task_id) or attempt < 1 or not SLOT.fullmatch(slot):
            raise ArtifactError("invalid text artifact target")
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            output = Path(directory) / "output"
            output.mkdir()
            (output / filename).write_text(text, encoding="utf-8")
            return self.publish(task_id, attempt, output, {slot: filename})[slot]

    def remove_task(self, task_id: str) -> bool:
        """删除一个任务的全部产物目录（所有尝试）。"""
        if not UPLOAD_ID.fullmatch(task_id):
            raise ArtifactError("invalid task id")
        path = self.results / task_id
        if not path.exists():
            return False
        if path.is_symlink() or not path.resolve().is_relative_to(self.results):
            raise ArtifactError("refusing to remove an unsafe artifact path")
        shutil.rmtree(path)
        return True

    def remove_upload(self, upload_id: str) -> bool:
        """删除一次上传的原始文件目录。"""
        if not UPLOAD_ID.fullmatch(upload_id):
            raise ArtifactError("invalid upload id")
        path = self.uploads / upload_id
        if not path.exists():
            return False
        if path.is_symlink() or not path.resolve().is_relative_to(self.uploads):
            raise ArtifactError("refusing to remove an unsafe upload path")
        shutil.rmtree(path)
        return True
