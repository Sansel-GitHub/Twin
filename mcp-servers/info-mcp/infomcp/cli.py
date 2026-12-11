"""命令行入口：infomcp run / serve / list / result / cancel。"""

import argparse
import json
import logging
import sys
from pathlib import Path


def _pretty(res: dict) -> None:
    if res.get("state") == "done":
        dur = res.get("duration_sec")
        dur_s = f"  duration={dur}s" if dur is not None else ""
        print(f"[完成] source={res.get('source')}  chars={res.get('char_count')}{dur_s}")
        print("-" * 60)
        print(res.get("text", ""))
        if res.get("translation"):
            print("-" * 60)
            print("【中文翻译】")
            print(res.get("translation"))
        print("-" * 60)
        print(f"文本文件: {res.get('text_path')}")
        if res.get("translation_path"):
            print(f"译文文件: {res.get('translation_path')}")
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)

    p = argparse.ArgumentParser(prog="infomcp", description="本地信息处理：录音/视频/链接/截图 → 文字")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="处理一个源（文件路径 / URL / 图片）")
    r.add_argument("input")
    r.add_argument("--kind", default="auto", choices=["auto", "audio", "video", "url", "image"])
    r.add_argument("--language", default="auto", choices=["auto", "zh", "en", "ja", "ko", "yue"])
    r.add_argument("--cookies", default=None, help="cookies.txt 路径（需登录的视频）")
    r.add_argument("--translate", action="store_true", help="非中文内容自动翻译成中文")
    r.add_argument("--no-wait", action="store_true", help="只提交，不等结果")
    r.add_argument("--json", action="store_true")
    r.add_argument("-o", "--out", default=None, help="把文本另存到指定文件")

    s = sub.add_parser("serve", help="启动服务")
    s.add_argument("--mcp", action="store_true", help="MCP stdio 服务")
    s.add_argument("--mcp-http", action="store_true",
                   help="MCP over Streamable HTTP（Trae / 远程客户端用，默认 /mcp 路径）")
    s.add_argument("--http", action="store_true", help="HTTP 服务")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--path", default="/mcp", help="MCP HTTP 路径（配合 --mcp-http）")

    m = sub.add_parser("models", help="检查或下载本地语音识别/翻译模型")
    m.add_argument("--check", action="store_true", help="只检查，不下载")
    m.add_argument("--asr-only", action="store_true", help="只处理 SenseVoice")
    m.add_argument("--translate-only", action="store_true", help="只处理英中翻译模型")
    m.add_argument("--mirror", choices=("github", "hf-mirror"), default="github",
                   help="SenseVoice 下载源；GitHub 不通时用 hf-mirror")

    sub.add_parser("list", help="列出最近任务")
    g = sub.add_parser("result", help="取任务结果"); g.add_argument("task_id")
    c = sub.add_parser("cancel", help="取消任务"); c.add_argument("task_id")

    args = p.parse_args(argv)
    if not args.cmd:
        p.print_help()
        return 2

    if args.cmd == "models":
        from .models import main as models_main
        forwarded = []
        for flag in ("check", "asr_only", "translate_only"):
            if getattr(args, flag):
                forwarded.append("--" + flag.replace("_", "-"))
        return models_main(forwarded + ["--mirror", args.mirror])

    from .service import get_service
    svc = get_service()

    if args.cmd == "run":
        if args.no_wait:
            jid = svc.submit(args.input, args.kind, args.language, args.cookies, translate_=args.translate)
            print(json.dumps({"task_id": jid, "state": "queued"}, ensure_ascii=False))
            return 0
        res = svc.process(args.input, args.kind, args.language, args.cookies,
                          translate_=args.translate, max_wait=10 ** 9)
        if args.out and res.get("text"):
            Path(args.out).expanduser().write_text(res["text"], encoding="utf-8")
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            _pretty(res)
        return 0 if res.get("state") == "done" else 1

    if args.cmd == "serve":
        if args.http:
            from .http_server import run_http
            run_http(args.host, args.port)
            return 0
        if args.mcp_http:
            from .mcp_server import run_streamable_http
            run_streamable_http(args.host, args.port, args.path)
            return 0
        from .mcp_server import run
        run()
        return 0

    if args.cmd == "list":
        print(json.dumps(svc.list(limit=30), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "result":
        print(json.dumps(svc.result(args.task_id), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "cancel":
        print(json.dumps(svc.cancel(args.task_id), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
