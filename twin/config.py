import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent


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
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_verification_token: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("TWIN_DATA_DIR", str(ROOT / "data"))).expanduser()
        return cls(
            data_dir=data_dir,
            db_url=os.getenv("TWIN_DB_URL", "sqlite:///%s" % (data_dir / "twin.db")),
            qdrant_path=Path(
                os.getenv("TWIN_QDRANT_PATH", str(data_dir / "qdrant"))
            ).expanduser(),
            qdrant_enabled=os.getenv("TWIN_QDRANT_ENABLED", "1").lower()
            not in ("0", "false", "no"),
            gateway_base_url=os.getenv(
                "TWIN_GATEWAY_BASE_URL", "http://127.0.0.1:2333"
            ).rstrip("/"),
            gateway_api_key=os.getenv("TWIN_GATEWAY_API_KEY", ""),
            local_chat_model=os.getenv(
                "TWIN_LOCAL_CHAT_MODEL", "gemma-4-e4b-it-mlx"
            ),
            local_embed_model=os.getenv(
                "TWIN_LOCAL_EMBED_MODEL", "text-embedding-bge-m3"
            ),
            cloud_chat_model=os.getenv("TWIN_CLOUD_CHAT_MODEL", "deepseek-v3"),
            feishu_app_id=os.getenv("FEISHU_APP_ID", ""),
            feishu_app_secret=os.getenv("FEISHU_APP_SECRET", ""),
            feishu_verification_token=os.getenv("FEISHU_VERIFICATION_TOKEN", ""),
        )

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.qdrant_path, ROOT / "logs", ROOT / "skills"):
            path.mkdir(parents=True, exist_ok=True)
