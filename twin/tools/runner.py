import asyncio
import json
import os
import signal
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, Dict

from twin.tools.artifacts import ArtifactStore
from twin.tools.registry import RegisteredTool, ToolError, validate_value

MAX_JSON_BYTES = 64 * 1024
# 本地模型配置只给工具读，飞书密钥等其它环境变量仍然不进入子进程。
TOOL_ENV = {
    "TWIN_LOCAL_MODEL_BASE_URL", "TWIN_LOCAL_MODEL_API_KEY",
    "TWIN_LOCAL_CHAT_MODEL", "TWIN_MODEL_TTL",
}


async def read_stdout(process: asyncio.subprocess.Process) -> bytes:
    if process.stdout is None:
        raise ToolError("tool stdout 没有接通管道")
    try:
        await process.stdout.readexactly(MAX_JSON_BYTES + 1)
    except asyncio.IncompleteReadError as exc:
        await process.wait()
        return exc.partial
    raise ToolError("tool stdout exceeds 64 KiB; write large output to an artifact")


async def stop_process(process: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.communicate(), timeout=2)


def json_bytes(value: Dict[str, Any]) -> bytes:
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ToolError("tool request contains invalid JSON") from exc
    if len(data) > MAX_JSON_BYTES:
        raise ToolError("tool request exceeds 64 KiB; upload large input as a file")
    return data


class ToolRunner:
    def __init__(self, root: Path, artifacts: ArtifactStore):
        self.work = root.resolve() / "work"
        self.artifacts = artifacts

    async def execute(self, tool: RegisteredTool, task_id: str, attempt: int,
                      inputs: Dict[str, Any], files: Dict[str, str]) -> Dict[str, Any]:
        self.work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"{task_id}-{attempt}-", dir=self.work) as directory:
            workspace = Path(directory)
            output_dir = workspace / "output"
            output_dir.mkdir()
            request = {
                "schema_version": 1,
                "task_id": task_id,
                "input": inputs,
                "files": {slot: str(self.artifacts.path(artifact_id)) for slot, artifact_id in files.items()},
                "output_dir": str(output_dir),
            }
            request_path = workspace / "request.json"
            request_path.write_bytes(json_bytes(request))
            result = await self._run_process(tool, workspace, request_path)
            validate_value(tool.manifest.output_schema, result["output"], "tool output")
            artifacts = self.artifacts.publish(task_id, attempt, output_dir, result.get("artifacts", {}))
            return {"output": result["output"], "artifacts": artifacts}

    async def _run_process(self, tool: RegisteredTool, workspace: Path, request_path: Path) -> Dict[str, Any]:
        env = {key: value for key, value in os.environ.items()
               if key in TOOL_ENV or key in {"PATH", "LANG"} or key.startswith("LC_")}
        env["TMPDIR"] = str(workspace)
        env["PYTHONIOENCODING"] = "utf-8"
        with request_path.open("rb") as stdin:
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(tool.directory / tool.manifest.entrypoint),
                cwd=workspace, env=env, stdin=stdin,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        try:
            data = await asyncio.wait_for(read_stdout(process), timeout=tool.manifest.timeout_seconds)
        except asyncio.TimeoutError as exc:
            await stop_process(process)
            raise ToolError("tool execution timed out") from exc
        except (ToolError, asyncio.CancelledError):
            await stop_process(process)
            raise
        try:
            result = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise ToolError(f"tool returned invalid JSON (exit {process.returncode})") from exc
        if not isinstance(result, dict):
            raise ToolError("tool response must be an object")
        if set(result) == {"error"} and isinstance(result["error"], str):
            raise ToolError(result["error"][:500] or "tool reported an error")
        if process.returncode:
            raise ToolError(f"tool exited with status {process.returncode}")
        if (set(result) - {"output", "artifacts"} or not isinstance(result.get("output"), dict)
                or not isinstance(result.get("artifacts", {}), dict)):
            raise ToolError("tool must return an output object and optional artifacts object")
        json_bytes(result)
        return result
