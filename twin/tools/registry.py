import fcntl
import json
import re
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Tuple

from jsonschema import Draft202012Validator, exceptions
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from referencing import Registry
from referencing.exceptions import Unresolvable

TOOL_ID = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+")
SLOT = re.compile(r"[a-z][a-z0-9_-]{0,39}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?")
CALLERS = ("owner_api", "workflow")


class ToolError(Exception):
    pass


class ToolNotFound(ToolError):
    pass


class ToolUnavailable(ToolError):
    pass


class ToolForbidden(ToolError):
    pass


class ToolManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    id: str = Field(max_length=90)
    version: str = Field(max_length=40)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)
    entrypoint: str
    timeout_seconds: int = Field(default=300, ge=1, le=7200)
    executables: List[str] = Field(default_factory=list, max_length=16)
    network: bool = False
    file_inputs: List[str] = Field(default_factory=list, max_length=16)
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]

    @field_validator("id", "version")
    @classmethod
    def validate_id_and_version(cls, value: str, info) -> str:
        pattern = TOOL_ID if info.field_name == "id" else VERSION
        if not pattern.fullmatch(value):
            raise ValueError(f"invalid {info.field_name}")
        return value

    @field_validator("entrypoint")
    @classmethod
    def validate_entrypoint(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or path.suffix != ".py":
            raise ValueError("entrypoint must be a relative .py path")
        return value

    @field_validator("executables", "file_inputs")
    @classmethod
    def validate_names(cls, names: List[str], info) -> List[str]:
        pattern = SLOT if info.field_name == "file_inputs" else re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,99}")
        if len(set(names)) != len(names) or any(not pattern.fullmatch(name) for name in names):
            raise ValueError(f"invalid or duplicate {info.field_name}")
        return names

    @field_validator("input_schema", "output_schema")
    @classmethod
    def validate_schema(cls, schema: Dict[str, Any]) -> Dict[str, Any]:
        if schema.get("type") != "object":
            raise ValueError("schema must declare an object")
        check_schema_references(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except exceptions.SchemaError as exc:
            raise ValueError(f"invalid JSON Schema: {exc.message}") from exc
        return schema


def check_schema_references(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"$ref", "$dynamicRef", "$recursiveRef"}:
                if not isinstance(item, str) or not item.startswith("#"):
                    raise ValueError("schema references must stay within the manifest")
            check_schema_references(item)
    elif isinstance(value, list):
        for item in value:
            check_schema_references(item)


def validate_value(schema: Dict[str, Any], value: Any, label: str) -> None:
    try:
        Draft202012Validator(schema, registry=Registry()).validate(value)
    except exceptions.ValidationError as exc:
        raise ToolError(f"{label} does not match schema at {exc.json_path} ({exc.validator})") from exc
    except Unresolvable as exc:
        raise ToolError(f"{label} schema contains an unresolved reference") from exc


def load_manifest(directory: Path) -> ToolManifest:
    try:
        path = directory / "tool.json"
        if path.is_symlink():
            raise ToolError("tool.json must be a regular file")
        if path.stat().st_size > 64 * 1024:
            raise ToolError("tool.json exceeds 64 KiB")
        manifest = ToolManifest.model_validate_json(path.read_bytes())
        entry = (directory / manifest.entrypoint).resolve()
        if not entry.is_relative_to(directory.resolve()) or not entry.is_file():
            raise ToolError("tool entrypoint is missing or outside the package")
        return manifest
    except (OSError, ValidationError) as exc:
        raise ToolError(f"invalid tool package: {exc}") from exc


@dataclass(frozen=True)
class RegisteredTool:
    manifest: ToolManifest
    directory: Path
    enabled: bool
    callers: Tuple[str, ...]

    def status(self) -> Tuple[str, str]:
        if not self.enabled:
            return "disabled", "disabled in the registry"
        missing = [name for name in self.manifest.executables if shutil.which(name) is None]
        if missing:
            return "unavailable", "executables missing: " + ", ".join(missing)
        return "ready", ""

    def public(self) -> Dict[str, Any]:
        status, reason = self.status()
        return {
            **self.manifest.model_dump(exclude={"entrypoint"}),
            "enabled": self.enabled,
            "status": status,
            "reason": reason,
            "allowed_callers": list(self.callers),
            "execution": "local_process",
        }


class ToolRegistry:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.catalog = self.root / "catalog"
        self.bundles = self.root / "bundles"

    def get(self, tool_id: str) -> RegisteredTool:
        if not TOOL_ID.fullmatch(tool_id):
            raise ToolNotFound("unknown tool")
        try:
            record = json.loads((self.catalog / f"{tool_id}.json").read_text())
        except FileNotFoundError as exc:
            raise ToolNotFound("unknown tool") from exc
        except (OSError, ValueError) as exc:
            raise ToolUnavailable("invalid registry record") from exc
        if not isinstance(record, dict):
            raise ToolUnavailable("invalid registry record")
        version = record.get("version")
        enabled = record.get("enabled")
        callers = record.get("allowed_callers")
        if (not isinstance(version, str) or not VERSION.fullmatch(version)
                or not isinstance(enabled, bool) or not isinstance(callers, list)
                or any(caller not in CALLERS for caller in callers)):
            raise ToolUnavailable("invalid registry record")
        directory = self.bundles / tool_id / version
        try:
            manifest = load_manifest(directory)
        except ToolError as exc:
            raise ToolUnavailable("installed manifest or entrypoint is unavailable") from exc
        if (manifest.id, manifest.version) != (tool_id, version):
            raise ToolUnavailable("installed manifest does not match its registration")
        return RegisteredTool(manifest, directory, enabled, tuple(callers))

    def list(self) -> List[Dict[str, Any]]:
        tools = []
        for record in sorted(self.catalog.glob("*.json")):
            try:
                tools.append(self.get(record.stem).public())
            except ToolError as exc:
                tools.append({"id": record.stem, "status": "unavailable", "reason": str(exc)})
        return tools

    def require(self, tool_id: str, caller: str, version: str = "") -> RegisteredTool:
        tool = self.get(tool_id)
        if caller not in tool.callers:
            raise ToolForbidden("caller is not allowed for this tool")
        if version and tool.manifest.version != version:
            raise ToolUnavailable("tool version changed, submit a new task")
        status, reason = tool.status()
        if status != "ready":
            raise ToolUnavailable(reason)
        return tool

    @contextmanager
    def _mutation(self):
        self.catalog.mkdir(parents=True, exist_ok=True)
        with (self.root / ".registry.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _write_record(self, tool_id: str, version: str, enabled: bool, callers: Tuple[str, ...]) -> None:
        with tempfile.TemporaryDirectory(dir=self.catalog) as directory:
            record = Path(directory) / "record.json"
            record.write_text(json.dumps({"version": version, "enabled": enabled, "allowed_callers": callers}))
            record.replace(self.catalog / f"{tool_id}.json")

    def install(self, source: Path, enabled: bool, callers: Tuple[str, ...]) -> RegisteredTool:
        source = source.resolve()
        if self.root.is_relative_to(source) or source.is_relative_to(self.root):
            raise ToolError("choose a package outside Twin's tools directory")
        if not callers or any(caller not in CALLERS for caller in callers):
            raise ToolError("invalid callers")
        manifest = load_manifest(source)
        destination = self.bundles / manifest.id / manifest.version
        with self._mutation():
            if destination.exists():
                raise ToolError("this tool version is already installed, use a new version to update")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
                staged = Path(directory) / "bundle"
                shutil.copytree(
                    source, staged, symlinks=True,
                    ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".env", ".env.*"),
                )
                if any(path.is_symlink() for path in staged.rglob("*")):
                    raise ToolError("tool packages must not contain symbolic links")
                copied = load_manifest(staged)
                if copied != manifest:
                    raise ToolError("manifest changed while installing")
                staged.replace(destination)
                try:
                    self._write_record(manifest.id, manifest.version, enabled, callers)
                except OSError:
                    shutil.rmtree(destination, ignore_errors=True)
                    raise
        return self.get(manifest.id)

    def configure(self, tool_id: str, enabled: bool, callers: Tuple[str, ...] = ()) -> RegisteredTool:
        if any(caller not in CALLERS for caller in callers):
            raise ToolError("invalid callers")
        with self._mutation():
            tool = self.get(tool_id)
            self._write_record(tool_id, tool.manifest.version, enabled, callers or tool.callers)
        return self.get(tool_id)
