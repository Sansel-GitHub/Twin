"""连接器凭据的本地加密存储。

凭据优先从数据库读（扫码接入写入），环境变量只做兜底：
开源用户不必编辑 .env，也不会把 App Secret 提交进仓库。
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from twin.clock import utc_now
from twin.models import ConnectorCredential


class CredentialError(Exception):
    pass


@dataclass(frozen=True)
class ConnectorCredentials:
    app_id: str = ""
    app_secret: str = ""
    owner_open_id: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)


class CredentialStore:
    def __init__(self, sessions, data_dir: Path):
        self.sessions = sessions
        self.key_path = Path(data_dir) / ".connector.key"

    def _key(self) -> bytes:
        if not self.key_path.is_file():
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            key = Fernet.generate_key()
            self.key_path.write_bytes(key)
            os.chmod(self.key_path, 0o600)
        key = self.key_path.read_bytes().strip()
        try:
            Fernet(key)
        except (ValueError, TypeError) as exc:
            raise CredentialError(f"本地凭据密钥无效：{self.key_path}") from exc
        return key

    def load(self) -> Optional[ConnectorCredentials]:
        with self.sessions() as session:
            row = session.scalar(
                select(ConnectorCredential).where(ConnectorCredential.platform == "feishu"))
            if row is None:
                return None
            if not row.app_id and not row.secret_enc:
                # 显式断开：返回空凭据，阻止环境变量兜底把旧应用又接回来。
                return ConnectorCredentials("", "", row.owner_open_id)
            try:
                secret = Fernet(self._key()).decrypt(row.secret_enc.encode()).decode()
            except InvalidToken as exc:
                raise CredentialError("本地凭据无法解密；请重新扫码接入，或从备份恢复 .connector.key") from exc
            return ConnectorCredentials(row.app_id, secret, row.owner_open_id)

    def save(self, app_id: str, app_secret: str, owner_open_id: str = "") -> ConnectorCredentials:
        if not app_id or not app_secret:
            raise CredentialError("缺少 App ID 或 App Secret")
        encrypted = Fernet(self._key()).encrypt(app_secret.encode()).decode()
        with self.sessions() as session:
            row = session.scalar(
                select(ConnectorCredential).where(ConnectorCredential.platform == "feishu"))
            if row is None:
                row = ConnectorCredential(platform="feishu")
                session.add(row)
            row.app_id = app_id
            row.secret_enc = encrypted
            row.owner_open_id = owner_open_id
            row.updated_at = utc_now()
            session.commit()
        return ConnectorCredentials(app_id, app_secret, owner_open_id)

    def clear(self) -> None:
        with self.sessions() as session:
            row = session.scalar(
                select(ConnectorCredential).where(ConnectorCredential.platform == "feishu"))
            if row is None:
                row = ConnectorCredential(platform="feishu")
                session.add(row)
            row.app_id = ""
            row.secret_enc = ""
            row.owner_open_id = ""
            row.updated_at = utc_now()
            session.commit()

