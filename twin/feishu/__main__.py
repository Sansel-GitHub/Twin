"""飞书长连接进程：监督凭据变化，自动重连；扫码接入后无需手工重启。

父进程只做监督：每 2 秒读一次本机凭据，变了就重启子进程；
子进程（--serve）才真正建立 WebSocket 长连接。
"""

import argparse
import fcntl
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

import lark_oapi as lark

from twin import db
from twin.config import Settings
from twin.connectors.credentials import CredentialStore
from twin.feishu.inbox import receive_message

log = logging.getLogger("twin.feishu")


def _dispatcher(owner_open_id: str, app_id: str):
    def on_message(event):
        payload = json.loads(lark.JSON.marshal(event))
        with db.new_session() as session:
            receive_message(session, payload, owner_open_id, app_id)

    def on_read(event):
        # 已读回执：机器人不消费，注册空处理器只是为了不让 SDK 每分钟刷 "processor not found"。
        return None

    return (lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(on_message)
            .register_p2_im_message_message_read_v1(on_read)
            .build())


def serve(settings: Settings) -> int:
    """建立长连接并阻塞；凭据由父进程在启动前保证存在。"""
    db.init_engine(settings.db_url)
    db.create_all()
    credentials = CredentialStore(db.SessionLocal, settings.data_dir).load()
    if credentials is None or not credentials.configured:
        log.error("还没有接入飞书：打开 Twin 的 /setup 扫码")
        return 2
    owner_open_id = credentials.owner_open_id
    if not owner_open_id:
        log.error("缺少 owner open_id：请重新扫码接入")
        return 2
    log.info("feishu connector connected for app %s", credentials.app_id)
    lark.ws.Client(credentials.app_id, credentials.app_secret,
                   event_handler=_dispatcher(owner_open_id, credentials.app_id),
                   log_level=lark.LogLevel.WARNING).start()
    return 0


def supervisor(settings: Settings) -> int:
    settings.ensure_dirs()
    db.init_engine(settings.db_url)
    db.create_all()
    store = CredentialStore(db.SessionLocal, settings.data_dir)
    lock_path = settings.data_dir / ".feishu-supervisor.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("another feishu supervisor is already running")
            return 0
        child: subprocess.Popen | None = None
        signature = None
        try:
            while True:
                if child is not None and child.poll() is not None:
                    log.warning("feishu connector exited with %s", child.returncode)
                    child = None
                    signature = None
                credentials = store.load()
                current = ((credentials.app_id, credentials.app_secret, credentials.owner_open_id)
                           if credentials is not None and credentials.configured else None)
                if current != signature:
                    if child is not None:
                        child.terminate()
                        try:
                            child.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            child.kill()
                        child = None
                    if current is not None:
                        child = subprocess.Popen(
                            [sys.executable, "-m", "twin.feishu", "--serve"],
                            cwd=str(Path(__file__).resolve().parents[2]),
                        )
                        log.info("feishu connector started for app %s", current[0])
                    else:
                        log.info("feishu connector idle: no credentials")
                    signature = current
                time.sleep(2)
        finally:
            if child is not None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="[twin.feishu] %(message)s")
    parser = argparse.ArgumentParser(description="接收飞书开放平台的长连接事件")
    parser.add_argument("--serve", action="store_true", help="内部使用：直接建立长连接")
    args = parser.parse_args()
    settings = Settings.from_env()
    raise SystemExit(serve(settings) if args.serve else supervisor(settings))


if __name__ == "__main__":
    main()
