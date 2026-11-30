"""Xiaohongshu park-content collector.

Examples:
    python main.py --test                       # one park, two notes
    python main.py --park-start 1 --park-limit 10 --note-limit 20
    python main.py --keyword 紫荆山公园 --note-limit 30
    python main.py --headless
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from config import Config
from models import Park
from pipeline import Pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="采集郑州公园相关的小红书笔记与评论")
    parser.add_argument("--config", default="", help="JSON 配置文件路径")
    parser.add_argument("--excel", default="", help="公园样本 Excel 路径")
    parser.add_argument("--output-dir", default="", help="CSV 输出目录")
    parser.add_argument("--output-name", default="", help="CSV 文件名")
    parser.add_argument("--park-start", type=int, default=0, help="从第几个公园开始（1 起）")
    parser.add_argument("--park-limit", type=int, default=0, help="采集公园数量，0 表示全部")
    parser.add_argument("--note-start", type=int, default=0, help="从第几篇笔记开始（1 起）")
    parser.add_argument("--note-limit", type=int, default=0, help="每个公园采集笔记数，0 表示全部")
    parser.add_argument("--keyword", default="", help="只采集单个关键词，覆盖 Excel 名单")
    parser.add_argument("--test", action="store_true", help="试跑模式：1 个公园、2 篇笔记")
    parser.add_argument("--plan", action="store_true", help="生成分批计划，不采集")
    parser.add_argument("--batch-size", type=int, default=6, help="每批公园数（配合 --plan）")
    parser.add_argument("--batch", type=int, default=0, help="运行指定批次（1 起）")
    parser.add_argument("--merge", action="store_true", help="合并各批 CSV 并去重")
    parser.add_argument("--headless", action="store_true", help="无界面浏览器")
    parser.add_argument("--no-api", action="store_true", help="禁用 everyinfra 接口，只用浏览器")
    parser.add_argument("--delay-min", type=float, default=0.0, help="最小随机延时（秒）")
    parser.add_argument("--delay-max", type=float, default=0.0, help="最大随机延时（秒）")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    return parser


def setup_logger(verbose: bool) -> logging.Logger:
    logger = logging.getLogger("xhs-park")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def main() -> int:
    args = build_parser().parse_args()
    logger = setup_logger(args.verbose)
    config = Config.load(args.config)

    plan_path = os.path.join(config.output_dir, "batch_plan.json")
    if args.plan:
        from batch import build_batches, write_plan
        batches = build_batches(config.excel_path, args.batch_size)
        write_plan(batches, plan_path)
        logger.info("已生成 %d 个批次：%s", len(batches), plan_path)
        for batch in batches:
            names = "、".join(item["name"] for item in batch["parks"])
            logger.info("  批次 %02d：%s", batch["index"], names)
        return 0

    if args.merge:
        from batch import merge_csv
        merged = os.path.join(config.output_dir, config.output_name)
        kept, skipped = merge_csv(config.output_dir, merged)
        logger.info("合并完成：保留 %d 行，去重 %d 行，输出 %s", kept, skipped, merged)
        return 0

    overrides = {
        "excel_path": args.excel,
        "output_dir": args.output_dir,
        "output_name": args.output_name,
        "park_start": args.park_start,
        "park_limit": args.park_limit,
        "note_start": args.note_start,
        "note_limit": args.note_limit,
        "delay_min": args.delay_min,
        "delay_max": args.delay_max,
    }
    for key, value in overrides.items():
        if value not in (None, "", 0):
            setattr(config, key, value)
    if args.headless:
        config.headless = True
    if args.no_api:
        config.everyinfra_base_url = ""

    if args.test:
        config.park_limit = 1
        config.note_limit = 2

    keyword_parks = None
    if args.keyword:
        keyword_parks = [Park(row=0, seq="KEYWORD", name=args.keyword)]
        logger.info("单关键词模式：%s", args.keyword)

    logger.info("配置：everyinfra=%s，浏览器=%s，headless=%s",
                "启用" if config.everyinfra_enabled else "未启用",
                "可用", config.headless)
    pipeline = Pipeline(config, logger)
    if args.batch > 0:
        output = pipeline.run(batch_index=args.batch, plan_path=plan_path)
    else:
        output = pipeline.run(keyword_parks)
    logger.info("CSV 已保存：%s，统计：%s", output, pipeline.stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
