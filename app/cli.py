"""Command line entry point for AI4Mooney."""
from __future__ import annotations

import argparse
import logging
import re
import sys
from typing import Sequence

from app.config import APP_NAME, APP_VERSION, DEFAULT_RUN_TIME, EARLIEST_DAILY_RUN_TIME, load_settings
from app.db import connect, get_setting, init_db, set_setting

RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _open_db(settings):
    conn = connect(settings.db_path)
    init_db(conn, settings.initial_capital)
    return conn


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from app.main import create_app

    settings = load_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    print(f"{APP_NAME} v{APP_VERSION} 启动：http://{host}:{port}（Ctrl+C 停止）")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")
    return 0


def cmd_daily(args: argparse.Namespace) -> int:
    from app.jobs.daily import DailyJobError, run_daily_job

    settings = load_settings()
    conn = _open_db(settings)
    try:
        result = run_daily_job(
            conn,
            settings,
            trade_date=args.date,
            force=args.force,
            fetch_news=not args.no_news,
            sleep_seconds=0.3,
        )
    except DailyJobError as exc:
        print(f"每日任务失败：{exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(f"[{result['run_date']}] {result['status']}：{result['message']}")
    summary = result.get("summary")
    if summary:
        print(
            f"  开盘成交 {len(summary['executed_orders'])} 笔；"
            f"新订单 {summary['orders_created']} 笔；"
            f"风控清仓 {len(summary['forced_exits'])} 只；"
            f"AI 决策 {summary['ai_decisions']} 条"
        )
    return 0 if result["status"] in ("success", "skipped") else 1


def cmd_init(args: argparse.Namespace) -> int:
    settings = load_settings()
    conn = _open_db(settings)
    conn.close()
    print(f"数据库已初始化：{settings.db_path}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    settings = load_settings()
    conn = _open_db(settings)
    try:
        stocks = conn.execute("SELECT COUNT(*) AS n FROM stocks WHERE active = 1").fetchone()["n"]
        latest = conn.execute(
            "SELECT * FROM runs WHERE kind = 'daily' ORDER BY run_date DESC, id DESC LIMIT 1"
        ).fetchone()
        print(f"{APP_NAME} v{APP_VERSION}")
        print(f"数据库：{settings.db_path}")
        print(f"观察池：{stocks} 只")
        print(f"每日运行时间：{get_setting(conn, 'run_time', DEFAULT_RUN_TIME)}")
        print(f"Hithink：{'已配置' if settings.hithink_api_key else '未配置'}；"
              f"DeepSeek：{'已配置' if settings.deepseek_api_key else '未配置'}；"
              f"模型：{settings.deepseek_model}")
        if latest is not None:
            print(f"最近一次任务：{latest['run_date']} {latest['status']} {latest['message'] or ''}")
        else:
            print("最近一次任务：无")
    finally:
        conn.close()
    return 0


def cmd_time(args: argparse.Namespace) -> int:
    settings = load_settings()
    conn = _open_db(settings)
    try:
        if args.value is None:
            print(get_setting(conn, "run_time", DEFAULT_RUN_TIME))
            return 0
        value = args.value.strip()
        if not RUN_TIME_RE.match(value):
            print("时间格式应为 HH:MM（24 小时制）", file=sys.stderr)
            return 2
        if value < EARLIEST_DAILY_RUN_TIME:
            print(
                f"每日运行时间不得早于 {EARLIEST_DAILY_RUN_TIME}（北京时间收盘后）",
                file=sys.stderr,
            )
            return 2
        set_setting(conn, "run_time", value)
        print(value)
    finally:
        conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="AI4Mooney：1–5 只股票的长期做 T 虚拟盘",
    )
    parser.set_defaults(command="serve")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="启动本地 Web 服务（默认 127.0.0.1:8000）")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.set_defaults(func=cmd_serve)

    p_daily = sub.add_parser("daily", help="执行一次每日收盘后任务")
    p_daily.add_argument("--date", default=None, help="指定信号日 YYYY-MM-DD（默认今天，北京时间）")
    p_daily.add_argument(
        "--force", action="store_true",
        help="忽略当日已成功标记，强制重跑（当日仍须达到最早运行时间）",
    )
    p_daily.add_argument("--no-news", action="store_true", help="本次不抓取个股新闻")
    p_daily.set_defaults(func=cmd_daily)

    p_init = sub.add_parser("init", help="初始化 SQLite 数据库")
    p_init.set_defaults(func=cmd_init)

    p_status = sub.add_parser("status", help="查看配置与最近任务状态（不输出密钥）")
    p_status.set_defaults(func=cmd_status)

    p_time = sub.add_parser("time", help="查看或设置每日运行时间（HH:MM）")
    p_time.add_argument("value", nargs="?", default=None)
    p_time.set_defaults(func=cmd_time)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        args = parser.parse_args(["serve"])
        func = args.func
    return int(func(args))
