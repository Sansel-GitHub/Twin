import argparse
import json

import lark_oapi as lark

from twin import db
from twin.config import Settings
from twin.feishu.inbox import direct_sender, receive_message


def main() -> None:
    parser = argparse.ArgumentParser(description="接收飞书开放平台的长连接事件")
    parser.add_argument("--identify", action="store_true", help="仅显示单聊发送者的 open_id")
    args = parser.parse_args()
    settings = Settings.from_env()
    if not settings.feishu_app_id or not settings.feishu_app_secret:
        parser.error("set FEISHU_APP_ID and FEISHU_APP_SECRET")
    if not args.identify:
        if not settings.feishu_owner_open_id:
            parser.error("set FEISHU_OWNER_OPEN_ID or use --identify first")
        settings.ensure_dirs()
        db.init_engine(settings.db_url)
        db.create_all()

    def on_message(event):
        payload = json.loads(lark.JSON.marshal(event))
        if args.identify:
            owner = direct_sender(payload)
            if owner:
                print(f"FEISHU_OWNER_OPEN_ID={owner}", flush=True)
            return
        with db.new_session() as session:
            receive_message(session, payload, settings.feishu_owner_open_id, settings.feishu_app_id)

    def on_read(event):
        # 已读回执：机器人不消费，注册空处理器只是为了不让 SDK 每分钟刷 "processor not found"。
        return None

    dispatcher = (lark.EventDispatcherHandler.builder("", "")
                  .register_p2_im_message_receive_v1(on_message)
                  .register_p2_im_message_message_read_v1(on_read)
                  .build())
    lark.ws.Client(settings.feishu_app_id, settings.feishu_app_secret, event_handler=dispatcher,
                   log_level=lark.LogLevel.WARNING).start()


if __name__ == "__main__":
    main()
