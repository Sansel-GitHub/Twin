"""写作简报命令行。

    python -m twin.brief "咨询为什么贵"
    python -m twin.brief "品牌定位要不要一直改" --goal reach
    python -m twin.brief --cards
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from sqlalchemy import select

from twin import db as db_module
from twin.brief.assembler import BriefAssembler, QdrantReader
from twin.brief.cards import ensure_seed_cards
from twin.config import Settings
from twin.models import StructureCard


def _settings(args) -> Settings:
    if getattr(args, "data_dir", None):
        os.environ["TWIN_DATA_DIR"] = str(Path(args.data_dir).expanduser())
    settings = Settings.from_env()
    settings.ensure_dirs()
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    return settings


def cmd_brief(args) -> int:
    settings = _settings(args)
    reader = QdrantReader(settings)
    assembler = BriefAssembler(settings, reader, db_module.SessionLocal)

    async def run():
        try:
            return await assembler.assemble(
                topic=args.topic,
                goal_level=args.goal,
                platform=args.platform,
                stance_limit=args.stances,
                evidence_per_source=args.evidence,
                save=not args.no_save,
                content_type=args.type,
            )
        finally:
            await reader.close()

    try:
        result = asyncio.run(run())
    except ValueError as exc:
        print("参数错误：%s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        if "lock" in str(exc).lower():
            print("Qdrant 被占用：Twin 服务在跑。先停服务再生成简报。", file=sys.stderr)
            return 2
        raise

    if args.json:
        import json
        print(json.dumps({
            "topic": result.topic,
            "stances": result.stance_ids,
            "evidence": result.evidence_count,
            "card": result.card_slug,
            "warnings": result.warnings,
        }, ensure_ascii=False, indent=2))
        return 0

    print(result.markdown)
    print()
    print("— 判断 %d 条 %s · 证据 %d 条 · 结构卡 %s"
          % (len(result.stance_ids), result.stance_ids or "(空)",
             result.evidence_count, result.card_slug))
    if not args.no_save:
        print("— 已保存到 data/briefs/")
    return 0


def cmd_cards(args) -> int:
    _settings(args)  # 只为了初始化数据库与目录
    with db_module.new_session() as session:
        ensure_seed_cards(session)
        rows = session.scalars(select(StructureCard)).all()
        print()
        for card in rows:
            print("%-26s %-10s %s  %d 字 / %d 秒  [%s]"
                  % (card.slug, card.hook_type, card.name,
                     card.word_count, card.duration_sec, card.status))
        print()
        print("没有 metrics 的卡只能是 candidate，不能当结论用。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="twin.brief", description="装配写作简报")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--cards", action="store_true", help="列出结构卡")
    parser.add_argument("topic", nargs="?", help="选题")
    parser.add_argument("--goal", default="trust", choices=["reach", "trust", "convert"])
    parser.add_argument("--type", default="auto", choices=["auto", "story", "stance", "teach"],
                        help="内容形态：故事线 / 观点线 / 教学线")
    parser.add_argument("--platform", default="douyin")
    parser.add_argument("--stances", type=int, default=3, help="最多带几条判断")
    parser.add_argument("--evidence", type=int, default=2, help="每个来源最多几条证据")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-save", action="store_true")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    if args.cards:
        return cmd_cards(args)
    if not args.topic:
        print("用法：python -m twin.brief \"选题\"", file=sys.stderr)
        return 2
    return cmd_brief(args)


if __name__ == "__main__":
    raise SystemExit(main())
