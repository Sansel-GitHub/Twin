"""语料命令行入口。

    python -m twin.corpus import ~/Desktop/语料实验 --dry-run
    python -m twin.corpus import ~/Desktop/语料实验
    python -m twin.corpus stats
    python -m twin.corpus search "护城河"

只依赖 TWIN_LOCAL_MODEL_BASE_URL 指向的本地模型服务，不产生任何云端调用。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from sqlalchemy import func, select

from twin import db as db_module
from twin.config import Settings
from twin.corpus.importer import CorpusImporter, Report, openai_root
from twin.gateway import GatewayClient
from twin.knowledge import NAMESPACES, KnowledgeStore
from twin.models import Chunk, Item

SOURCE_LABELS = {
    "me": "我（成品/口述）",
    "method": "方法论",
    "books": "读书划线",
    "benchmark": "对标（不参与生成）",
}

KIND_LABELS = {
    "story": "故事",
    "stance": "判断",
    "fact": "事实",
}


def _settings(args: argparse.Namespace) -> Settings:
    if getattr(args, "data_dir", None):
        os.environ["TWIN_DATA_DIR"] = str(Path(args.data_dir).expanduser())
    settings = Settings.from_env()
    settings.ensure_dirs()
    db_module.init_engine(settings.db_url)
    db_module.create_all()
    return settings


def _print_report(report: Report, dry_run: bool) -> None:
    verb = "将导入" if dry_run else "已导入"
    print()
    print("扫描文件 %d 个，%s文档 %d 篇，%s分块 %d 个，共 %d 字"
          % (report.files, verb, report.docs_new, verb, report.chunks_new, report.chars))
    if report.docs_duplicate:
        print("跳过重复文档 %d 篇" % report.docs_duplicate)
    if report.failed:
        print("失败 %d 篇：" % len(report.failed))
        for path, error in report.failed[:10]:
            print("  - %s：%s" % (Path(path).name, error))
    if report.by_group:
        print()
        print("%-18s %6s %8s %10s" % ("来源/性质", "文档", "分块", "字数"))
        for key in sorted(report.by_group):
            row = report.by_group[key]
            print("%-18s %6d %8d %10d" % (key, row["docs"], row["chunks"], row["chars"]))


def cmd_import(args: argparse.Namespace) -> int:
    settings = _settings(args)
    importer = CorpusImporter(
        settings,
        embed_model=args.embed_model,
        dry_run=args.dry_run,
        batch_size=args.batch,
    )

    async def run() -> Report:
        try:
            return await importer.run(Path(args.source).expanduser(),
                                      limit=args.limit, reindex=args.reindex)
        finally:
            await importer.close()

    try:
        report = asyncio.run(run())
    except OSError as exc:
        if "already accessed by another instance" in str(exc) or "lock" in str(exc).lower():
            print("Qdrant 数据目录被占用：Twin 服务可能正在运行。"
                  "导入时请先停掉服务，或加 --data-dir 指向另一个目录。", file=sys.stderr)
            return 2
        raise
    _print_report(report, args.dry_run)
    if args.dry_run:
        print("\n（dry-run：未写入数据库，未调用向量化）")
    return 0 if not report.failed else 1


def cmd_stats(args: argparse.Namespace) -> int:
    _settings(args)  # 只为了初始化数据库与目录
    session_factory = db_module.new_session  # 已校验非 None；调用方按工厂使用
    with session_factory() as session:
        rows = session.execute(
            select(Item.namespace, Item.kind, func.count(func.distinct(Item.id)),
                   func.sum(Chunk.char_count))
            .join(Chunk, Chunk.item_id == Item.id, isouter=True)
            .group_by(Item.namespace, Item.kind)
        ).all()
        total_docs = session.scalar(select(func.count(Item.id))) or 0
        total_chunks = session.scalar(select(func.count(Chunk.id))) or 0

    print()
    print("%-12s %-8s %6s %8s" % ("来源", "性质", "文档", "字数"))
    seen = {"me/stance": False}
    for source, kind, docs, chars in sorted(rows, key=lambda r: -int(r[3] or 0)):
        chars = int(chars or 0)
        print("%-12s %-8s %6d %8d" % (source, kind, docs, chars))
        if source == "me" and kind == "stance":
            seen["me/stance"] = True

    print()
    print("合计：%d 篇文档，%d 个分块" % (total_docs, total_chunks))
    if not seen["me/stance"]:
        print()
        print("⚠ me/stance（我的判断）为空。")
        print("  这是整个语料库唯一不可替代的一层，也是当前最大的洞。")
        print("  做法：把笃定的判断写进 语料/me/判断/ 目录，一句话一条，不必成文。")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    settings = _settings(args)
    knowledge = KnowledgeStore(settings.qdrant_path)
    gateway = GatewayClient(openai_root(settings.local_model_base_url),
                            settings.local_model_api_key, timeout=120.0)

    async def run():
        try:
            vector = (await gateway.embed(args.embed_model, [args.query]))[0]
        finally:
            await gateway.close()
        results = []
        sources = [args.source] if args.source else list(SOURCE_ORDER)
        for source in sources:
            if not knowledge.client.collection_exists(NAMESPACES[source]):
                continue
            points = _query(knowledge.client, NAMESPACES[source], vector,
                            args.limit, args.kind)
            for point in points:
                results.append((source, point))
        knowledge.close()
        return results

    results = asyncio.run(run())
    results.sort(key=lambda item: item[1].score, reverse=True)
    results = results[:args.limit]

    if args.json:
        payload = [{
            "score": round(point.score, 4),
            "source": source,
            "kind": point.payload.get("kind"),
            "title": point.payload.get("title"),
            "path": point.payload.get("path"),
            "item_id": point.payload.get("item_id"),
            "text": point.payload.get("text"),
        } for source, point in results]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not results:
        print("没有命中。先确认已导入：python -m twin.corpus import <语料目录>")
        return 0

    for rank, (source, point) in enumerate(results, start=1):
        payload = point.payload
        text = (payload.get("text") or "").replace("\n", " ")
        print()
        print("%d. [%.3f] %s/%s  %s"
              % (rank, point.score, source, payload.get("kind"), payload.get("title")))
        print("   出处：%s" % payload.get("path"))
        print("   %s..." % text[:160])
    return 0


SOURCE_ORDER = ("me", "method", "books", "benchmark")


def _query(client, collection: str, vector, limit: int, kind):
    """兼容 qdrant-client 新旧两套参数名。"""
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    query_filter = None
    if kind:
        query_filter = Filter(
            must=[FieldCondition(key="kind", match=MatchValue(value=kind))]
        )
    for kwargs in (
        {"query": vector, "query_filter": query_filter},
        {"query_vector": vector, "query_filter": query_filter},
    ):
        try:
            return client.query_points(
                collection_name=collection, limit=limit, **kwargs
            ).points
        except TypeError:
            continue
    raise RuntimeError("qdrant-client 版本不支持 query_points")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="twin.corpus", description="Twin 语料工具")
    parser.add_argument("--data-dir", default=None, help="覆盖 TWIN_DATA_DIR")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    importer = sub.add_parser("import", help="导入语料目录")
    importer.add_argument("source", help="语料根目录")
    importer.add_argument("--dry-run", action="store_true", help="只扫描，不写库不向量化")
    importer.add_argument("--limit", type=int, default=None, help="只处理前 N 篇")
    importer.add_argument("--reindex", action="store_true",
                          help="先删除该目录下的旧文档与向量，再重建")
    importer.add_argument("--batch", type=int, default=16, help="向量化批大小")
    importer.add_argument("--embed-model", default=None, help="覆盖向量模型 ID")
    importer.set_defaults(func=cmd_import)

    stats = sub.add_parser("stats", help="按来源/性质统计")
    stats.set_defaults(func=cmd_stats)

    search = sub.add_parser("search", help="语义检索")
    search.add_argument("query")
    search.add_argument("--source", default=None, choices=["me", "method", "books", "benchmark"])
    search.add_argument("--kind", default=None, choices=["story", "stance", "fact"])
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--json", action="store_true")
    search.add_argument("--embed-model", default=None)
    search.set_defaults(func=cmd_search)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = Settings.from_env()
    if hasattr(args, "embed_model") and args.embed_model is None:
        args.embed_model = settings.local_embed_model
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
