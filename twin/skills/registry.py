"""Skill 注册表：发现、校验并版本化磁盘上的 Skill 包。

一个 Skill 包就是一个目录：

    skills/content.traffic/
      skill.json      # 元数据、输入/输出契约、模型参数
      prompt.md       # 判断方法（system prompt）
      request.md      # 用户消息模板，{{...}} 由执行器填充

Skill 只描述“怎么判断”，不包含模型调用；执行由 SkillService 统一完成。
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Tuple

from jsonschema import Draft202012Validator, exceptions
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SKILL_ID = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?")
CALLERS = ("owner_api", "workflow")


class SkillError(Exception):
    pass


class SkillNotFound(SkillError):
    pass


class SkillUnavailable(SkillError):
    pass


class SkillForbidden(SkillError):
    pass


def check_schema_references(value: Any) -> None:
    """Skill 清单里的 $ref 只能指向清单内部，避免读取主机上的其它文件。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"$ref", "$dynamicRef", "$recursiveRef"}:
                if not isinstance(item, str) or not item.startswith("#"):
                    raise ValueError("schema references must stay within the manifest")
            check_schema_references(item)
    elif isinstance(value, list):
        for item in value:
            check_schema_references(item)


class SkillManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    id: str = Field(max_length=90)
    version: str = Field(max_length=40)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)
    system_prompt: str = "prompt.md"
    user_prompt: str = "request.md"
    model: str = Field(default="", max_length=120)
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_tokens: int = Field(default=2600, ge=1, le=32000)
    max_chars: int = Field(default=6000, ge=100, le=100000)
    timeout_seconds: int = Field(default=600, ge=1, le=3600)
    enabled: bool = True
    allowed_callers: List[str] = Field(
        default_factory=lambda: ["owner_api", "workflow"], max_length=8
    )
    input_schema: Dict[str, Any] = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
    )
    output_schema: Dict[str, Any]

    @field_validator("id", "version")
    @classmethod
    def validate_id_and_version(cls, value: str, info) -> str:
        pattern = SKILL_ID if info.field_name == "id" else VERSION
        if not pattern.fullmatch(value):
            raise ValueError(f"invalid {info.field_name}")
        return value

    @field_validator("system_prompt", "user_prompt")
    @classmethod
    def validate_prompt_path(cls, value: str) -> str:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or path.suffix not in {".md", ".txt"}:
            raise ValueError("prompt must be a relative .md or .txt path")
        return value

    @field_validator("allowed_callers")
    @classmethod
    def validate_callers(cls, callers: List[str]) -> List[str]:
        if not callers or len(set(callers)) != len(callers):
            raise ValueError("allowed_callers must be a non-empty, unique list")
        if any(caller not in CALLERS for caller in callers):
            raise ValueError("invalid caller")
        return callers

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

    def input_defaults(self) -> Dict[str, Any]:
        """取出顶层 input 字段的 JSON Schema default，供执行器补默认值。"""
        properties = self.input_schema.get("properties", {})
        if not isinstance(properties, dict):
            return {}
        return {
            key: item["default"]
            for key, item in properties.items()
            if isinstance(item, dict) and "default" in item
        }


def validate_input(schema: Dict[str, Any], value: Any) -> None:
    try:
        Draft202012Validator(schema).validate(value)
    except exceptions.ValidationError as exc:
        path = exc.json_path or "$"
        raise SkillError(f"skill input does not match schema at {path}") from exc


def load_manifest(directory: Path) -> SkillManifest:
    try:
        path = directory / "skill.json"
        if path.is_symlink():
            raise SkillError("skill.json must be a regular file")
        if path.stat().st_size > 64 * 1024:
            raise SkillError("skill.json exceeds 64 KiB")
        manifest = SkillManifest.model_validate_json(path.read_bytes())
        if directory.name != manifest.id:
            raise SkillError("skill directory name must match its id")
        for name in (manifest.system_prompt, manifest.user_prompt):
            prompt = (directory / name).resolve()
            if not prompt.is_relative_to(directory.resolve()) or not prompt.is_file():
                raise SkillError(f"prompt file is missing or outside the package: {name}")
        return manifest
    except (OSError, ValidationError) as exc:
        raise SkillError(f"invalid skill package: {exc}") from exc


def read_prompt(directory: Path, name: str) -> str:
    path = (directory / name).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file():
        raise SkillUnavailable(f"prompt file is missing: {name}")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SkillUnavailable(f"prompt file is not readable: {name}") from exc


def prompt_hash(directory: Path, manifest: SkillManifest) -> str:
    digest = hashlib.sha256()
    for name in (manifest.system_prompt, manifest.user_prompt):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(read_prompt(directory, name).encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


@dataclass(frozen=True)
class RegisteredSkill:
    manifest: SkillManifest
    directory: Path

    @property
    def enabled(self) -> bool:
        return self.manifest.enabled

    @property
    def prompt_sha256(self) -> str:
        return prompt_hash(self.directory, self.manifest)

    def status(self) -> Tuple[str, str]:
        if not self.enabled:
            return "disabled", "disabled in skill.json"
        try:
            prompt_hash(self.directory, self.manifest)
        except SkillError as exc:
            return "unavailable", str(exc)
        return "ready", ""

    def public(self, *, include_prompts: bool = False) -> Dict[str, Any]:
        status, reason = self.status()
        data = {
            "id": self.manifest.id,
            "version": self.manifest.version,
            "name": self.manifest.name,
            "description": self.manifest.description,
            "enabled": self.manifest.enabled,
            "status": status,
            "reason": reason,
            "allowed_callers": list(self.manifest.allowed_callers),
            "execution": "model",
            "model": self.manifest.model,
            "temperature": self.manifest.temperature,
            "max_tokens": self.manifest.max_tokens,
            "max_chars": self.manifest.max_chars,
            "timeout_seconds": self.manifest.timeout_seconds,
            "input_fields": list(self.manifest.input_schema.get("properties", {})),
            "output_fields": list(self.manifest.output_schema.get("properties", {})),
            "input_schema": self.manifest.input_schema,
            "output_schema": self.manifest.output_schema,
            "prompt_sha256": prompt_hash(self.directory, self.manifest),
        }
        if include_prompts:
            data["prompts"] = {
                "system": read_prompt(self.directory, self.manifest.system_prompt),
                "user": read_prompt(self.directory, self.manifest.user_prompt),
            }
        return data


class SkillRegistry:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def get(self, skill_id: str) -> RegisteredSkill:
        if not SKILL_ID.fullmatch(skill_id):
            raise SkillNotFound("unknown skill")
        directory = self.root / skill_id
        if not directory.is_dir():
            raise SkillNotFound("unknown skill")
        try:
            manifest = load_manifest(directory)
        except SkillError as exc:
            raise SkillUnavailable(str(exc)) from exc
        if manifest.id != skill_id:
            raise SkillUnavailable("skill manifest does not match its directory")
        return RegisteredSkill(manifest, directory)

    def list(self) -> List[Dict[str, Any]]:
        skills: List[Dict[str, Any]] = []
        if not self.root.exists():
            return skills
        for directory in sorted(self.root.iterdir(), key=lambda item: item.name):
            if not directory.is_dir() or not (directory / "skill.json").is_file():
                continue
            try:
                skills.append(self.get(directory.name).public())
            except SkillError as exc:
                skills.append({
                    "id": directory.name,
                    "version": "",
                    "name": directory.name,
                    "description": "",
                    "enabled": False,
                    "status": "unavailable",
                    "reason": str(exc),
                    "allowed_callers": [],
                    "execution": "model",
                    "input_fields": [],
                    "output_fields": [],
                })
        return skills

    def require(self, skill_id: str, caller: str, version: str = "") -> RegisteredSkill:
        skill = self.get(skill_id)
        if caller not in skill.manifest.allowed_callers:
            raise SkillForbidden("caller is not allowed for this skill")
        if version and skill.manifest.version != version:
            raise SkillUnavailable("skill version changed, submit a new task")
        status, reason = skill.status()
        if status != "ready":
            raise SkillUnavailable(reason)
        return skill
