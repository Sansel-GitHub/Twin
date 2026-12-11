import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from twin.config import Settings

# LM Studio 默认 1234，Bionic 用 1235。只有这两家认请求里的 ttl，别的 OpenAI 兼容服务会忽略它。
NATIVE_TTL_PORTS = {1234, 1235}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    base_url: str
    api_key: str = field(default="", repr=False)
    key_required: bool = False
    enabled: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.base_url and (self.api_key or not self.key_required))

    @property
    def native_ttl(self) -> bool:
        """只有 LM Studio / Bionic 支持按请求卸载模型；对 Ollama 发 ttl 只会让人误以为它生效。"""
        try:
            parsed = urlsplit(self.base_url)
            return parsed.hostname in LOCAL_HOSTS and parsed.port in NATIVE_TTL_PORTS
        except ValueError:
            return False

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    upstream_id: str
    capability: str


class GatewayCatalog:
    """Local overrides for the starter model catalog. Never served as a raw file."""

    def __init__(self, settings: Settings):
        self.path = settings.data_dir / "gateway-registry.json"
        local_models = [Model(settings.local_embed_model, "local", settings.local_embed_upstream_model, "embedding")]
        if not settings.cloud_only:
            # 云模式不登记本地聊天模型：同一个 ID 既属于本地又属于云端会让人分不清请求发去了哪里。
            local_models.insert(0, Model(settings.local_chat_model, "local",
                                        settings.local_chat_upstream_model, "chat"))
        self.defaults = (
            {item.id: item for item in (
                Provider("local", "本地模型", settings.local_model_base_url.rstrip("/"), settings.local_model_api_key),
                Provider("deepseek", "DeepSeek", "https://api.deepseek.com/v1", settings.deepseek_api_key, True),
            )},
            {item.id: item for item in (
                *local_models,
                Model(settings.cloud_chat_model, "deepseek", settings.cloud_chat_upstream_model, "chat"),
            )},
        )

    def _read(self) -> dict:
        try:
            with self.path.open(encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return {"providers": {}, "models": {}}

    def snapshot(self) -> tuple[dict[str, Provider], dict[str, Model]]:
        saved = self._read()
        providers: dict[str, Provider] = dict(self.defaults[0])
        models: dict[str, Model] = dict(self.defaults[1])
        for key, fields in saved["providers"].items():
            original = providers.get(key, Provider(key, key, ""))
            if fields["base_url"] != original.base_url:
                original = replace(original, api_key="", key_required=False)
            providers[key] = replace(original, **fields)
        models.update({key: Model(id=key, **value) for key, value in saved["models"].items()})
        return providers, models

    @contextmanager
    def _change(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            records = self._read()
            yield records
            with tempfile.TemporaryDirectory(dir=self.path.parent) as directory:
                staged = Path(directory) / "catalog.json"
                with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
                    json.dump(records, handle, ensure_ascii=False, indent=2)
                staged.replace(self.path)

    def put_provider(self, identifier: str, label: str, base_url: str, enabled: bool, api_key: str | None) -> None:
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
                any(char.isspace() for char in base_url) or parsed.username is not None or
                parsed.password is not None or parsed.query or parsed.fragment):
            raise ValueError("请填写不含密钥、查询参数和片段的 HTTP(S) 服务地址。")
        with self._change() as records:
            previous = records["providers"].get(identifier, {})
            fields = {"label": label, "base_url": base_url, "enabled": enabled}
            if api_key is not None:
                fields["api_key"] = api_key
            elif previous.get("base_url") == base_url and "api_key" in previous:
                fields["api_key"] = previous["api_key"]
            elif (identifier in self.defaults[0] and base_url == self.defaults[0][identifier].base_url
                  and previous.get("base_url", base_url) != base_url):
                fields["api_key"] = ""
            records["providers"][identifier] = fields

    def put_model(self, model: Model) -> None:
        values = asdict(model)
        values.pop("id")
        with self._change() as records:
            records["models"][model.id] = values
