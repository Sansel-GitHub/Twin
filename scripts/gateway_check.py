"""网关体检：验证模型列表、chat、embedding 三条链路。"""

import argparse
import asyncio
import sys

from twin.config import Settings
from twin.gateway import GatewayClient, GatewayError


async def run(args) -> int:
    failures = 0
    client = GatewayClient(args.base_url, args.api_key)
    try:
        print("网关:", args.base_url)

        try:
            models = await client.list_models()
            ids = [entry.get("id", "") for entry in models]
            print("可用模型: %d 个" % len(ids))
            print("  本地 chat (%s): %s" % (args.chat_model, args.chat_model in ids))
            print("  本地 embed (%s): %s" % (args.embed_model, args.embed_model in ids))
        except GatewayError as exc:
            print("模型列表失败:", exc)
            failures += 1

        if not args.inference:
            return int(failures > 0)

        try:
            text = await client.chat_text(
                args.chat_model, "用一句话确认你在工作。", max_tokens=32
            )
            print("chat ok:", text.strip()[:80])
        except GatewayError as exc:
            print("chat 失败:", exc)
            failures += 1

        try:
            vector = (await client.embed(args.embed_model, ["测试文本"]))[0]
            print("embed ok: %d 维" % len(vector))
        except (GatewayError, IndexError) as exc:
            print("embed 失败:", exc)
            failures += 1
    finally:
        await client.close()

    print("结论:", "全部通过" if failures == 0 else "%d 项失败" % failures)
    return 0 if failures == 0 else 1


def main() -> None:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:2345" if settings.use_embedded_gateway else settings.gateway_base_url,
    )
    parser.add_argument("--api-key", default=settings.tools_token if settings.use_embedded_gateway else settings.gateway_api_key)
    parser.add_argument(
        "--chat-model",
        default=settings.local_chat_model,
    )
    parser.add_argument(
        "--embed-model",
        default=settings.local_embed_model,
    )
    parser.add_argument("--inference", action="store_true", help="同时执行固定聊天与向量化样例")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
