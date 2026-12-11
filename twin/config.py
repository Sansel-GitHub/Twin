import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    # dotenv 是可选依赖；没装时环境变量由 shell 提供。
    pass

ROOT = Path(__file__).resolve().parent.parent
LEGACY_GATEWAY_URL = "http://127.0.0.1:2333"

# 默认值必须与 .env.example 和 install.sh 一致：新用户复制模板后不改任何模型名就能跑通。
DEFAULT_LOCAL_MODEL_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_LOCAL_CHAT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DEFAULT_LOCAL_EMBED_MODEL = "bge-m3"


@dataclass
class Settings:
    data_dir: Path
    db_url: str
    qdrant_path: Path
    qdrant_enabled: bool
    gateway_base_url: str
    gateway_api_key: str
    local_chat_model: str
    local_embed_model: str
    cloud_chat_model: str
    # 由 /setup 扫码后写入；不从环境变量读取，避免两套接入方式。
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    tools_token: str = ""
    feishu_owner_open_id: str = ""
    feishu_doc_folder_token: str = ""
    publish_target: str = ""
    draft_autopublish: bool = True
    gateway_mode: str = ""
    local_model_base_url: str = DEFAULT_LOCAL_MODEL_BASE_URL
    local_model_api_key: str = ""
    local_chat_upstream_model: str = DEFAULT_LOCAL_CHAT_MODEL
    local_embed_upstream_model: str = DEFAULT_LOCAL_EMBED_MODEL
    deepseek_api_key: str = ""
    cloud_chat_upstream_model: str = "deepseek-flash"
    skills_dir: Path = ROOT / "skills"
    feishu_supervisor: bool = True
    # local：聊天走本地模型；cloud：聊天/分析走云端，向量仍走本地（语料与简报需要）。
    model_profile: str = "local"

    @property
    def use_embedded_gateway(self) -> bool:
        if self.gateway_mode:
            if self.gateway_mode not in {"embedded", "external"}:
                raise ValueError("TWIN_GATEWAY_MODE must be embedded or external")
            return self.gateway_mode == "embedded"
        return self.gateway_base_url.rstrip("/") in {"", LEGACY_GATEWAY_URL}

    @property
    def cloud_only(self) -> bool:
        return self.model_profile == "cloud"

    @property
    def artifacts_dir(self) -> Path:
        """录音、图片、逐字稿的落盘位置；沿用旧目录名会误导维护者，所以放 data/artifacts。"""
        return self.data_dir / "artifacts"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("TWIN_DATA_DIR", str(ROOT / "data"))).expanduser()
        profile = (os.getenv("TWIN_MODEL_PROFILE", "local").strip().lower() or "local")
        if profile not in {"local", "cloud"}:
            raise ValueError("TWIN_MODEL_PROFILE 只能是 local 或 cloud")
        cloud_chat_model = os.getenv("TWIN_CLOUD_CHAT_MODEL", "deepseek-flash")
        local_chat_model = os.getenv("TWIN_LOCAL_CHAT_MODEL", DEFAULT_LOCAL_CHAT_MODEL)
        if profile == "cloud":
            # 云模式下所有聊天入口默认都用云端模型；本地模型 ID 不再参与路由。
            local_chat_model = cloud_chat_model
        return cls(
            data_dir=data_dir,
            db_url=os.getenv("TWIN_DB_URL", "sqlite:///%s" % (data_dir / "twin.db")),
            qdrant_path=Path(
                os.getenv("TWIN_QDRANT_PATH", str(data_dir / "qdrant"))
            ).expanduser(),
            qdrant_enabled=os.getenv("TWIN_QDRANT_ENABLED", "1").lower()
            not in ("0", "false", "no"),
            gateway_base_url=os.getenv(
                "TWIN_GATEWAY_BASE_URL", LEGACY_GATEWAY_URL
            ).rstrip("/"),
            gateway_api_key=os.getenv("TWIN_GATEWAY_API_KEY", ""),
            local_chat_model=local_chat_model,
            local_embed_model=os.getenv(
                "TWIN_LOCAL_EMBED_MODEL", DEFAULT_LOCAL_EMBED_MODEL
            ),
            cloud_chat_model=cloud_chat_model,
            feishu_app_id="",
            feishu_app_secret="",
            tools_token=os.getenv("TWIN_TOOLS_TOKEN", ""),
            feishu_owner_open_id="",
            feishu_doc_folder_token=os.getenv("FEISHU_DOC_FOLDER_TOKEN", ""),
            publish_target=os.getenv("TWIN_PUBLISH_TARGET", ""),
            draft_autopublish=os.getenv("TWIN_DRAFT_AUTOPUBLISH", "1").lower()
            not in ("0", "false", "no"),
            gateway_mode=os.getenv("TWIN_GATEWAY_MODE", ""),
            local_model_base_url=os.getenv("TWIN_LOCAL_MODEL_BASE_URL", DEFAULT_LOCAL_MODEL_BASE_URL),
            local_model_api_key=os.getenv("TWIN_LOCAL_MODEL_API_KEY", ""),
            local_chat_upstream_model=os.getenv("TWIN_LOCAL_CHAT_UPSTREAM_MODEL", DEFAULT_LOCAL_CHAT_MODEL),
            local_embed_upstream_model=os.getenv("TWIN_LOCAL_EMBED_UPSTREAM_MODEL", DEFAULT_LOCAL_EMBED_MODEL),
            deepseek_api_key=os.getenv("TWIN_DEEPSEEK_API_KEY", ""),
            cloud_chat_upstream_model=os.getenv("TWIN_CLOUD_CHAT_UPSTREAM_MODEL", "deepseek-flash"),
            skills_dir=Path(os.getenv("TWIN_SKILLS_DIR", str(ROOT / "skills"))).expanduser(),
            feishu_supervisor=os.getenv("TWIN_FEISHU_SUPERVISOR", "1").lower()
            not in ("0", "false", "no"),
            model_profile=profile,
        )

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.qdrant_path, ROOT / "logs", self.skills_dir):
            path.mkdir(parents=True, exist_ok=True)
