from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

from app.config import get_settings, load_default_yaml
from app.constants import now_taipei
from app.db import Database
from app.fetchers.http_client import AsyncHttpClient
from app.scheduler.launchd import get_schedule_status, install_schedules, uninstall_schedules
from app.services.notifier import test_notification_channels
from app.services.pipeline import (
    PipelineAlreadyRunningError,
    retry_ai_stage,
    retry_notify_stage,
    run_margin_backfill,
    run_postmarket_pipeline,
)


def _setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "postmarket.log"
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        fh = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(fh)
        root.addHandler(sh)


def _init_db() -> tuple[Database, object]:
    settings = get_settings()
    db = Database(settings.db_path)
    db.init_schema()
    db.seed_from_yaml(load_default_yaml(settings.default_config_path))
    return db, settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="台股盤後雙軌觀察股量化籌碼系統 CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run-postmarket", help="執行盤後雙軌海選、抓數、Gemini 評比與推播")
    p_run.add_argument("--date", default=None, help="指定交易日（YYYYMMDD 或 YYYY-MM-DD），省略則為今日")
    p_run.add_argument("--force", action="store_true", help="即使當日已有完成紀錄仍強制重跑")
    p_run.add_argument("--scheduled", action="store_true", help="標記為排程觸發（啟用冪等略過與 17:30 失敗告警）")
    notify_group = p_run.add_mutually_exclusive_group()
    notify_group.add_argument("--notify", dest="notify", action="store_true", default=None, help="強制寄送 Gmail/LINE")
    notify_group.add_argument("--no-notify", dest="notify", action="store_false", help="僅存資料庫不寄送通知")

    p_margin = sub.add_parser("run-margin", help="執行晚間 21:00 大盤融資餘額與維持率補齊")
    p_margin.add_argument("--date", default=None, help="指定交易日（YYYYMMDD 或 YYYY-MM-DD）")
    p_margin.add_argument("--scheduled", action="store_true", help="標記為排程觸發")

    p_ai = sub.add_parser("retry-ai", help="沿用已存 payload_json 僅重跑 Gemini AI 報告")
    p_ai.add_argument("run_id", type=int, help="原始執行紀錄 ID")
    p_ai.add_argument("--notify", action="store_true", help="重跑完成後立即推播 Gmail/LINE")

    p_nt = sub.add_parser("retry-notify", help="重送既有報告的 Gmail 與 LINE 推播")
    p_nt.add_argument("run_id", type=int, help="既有執行紀錄 ID")

    sub.add_parser("test-notify", help="測試 Gmail SMTP 與 LINE Messaging API 連線")

    p_srv = sub.add_parser("serve", help="啟動本機 FastAPI 網頁介面")
    p_srv.add_argument("--host", default=None, help="監聽位址（預設依 .env，127.0.0.1）")
    p_srv.add_argument("--port", type=int, default=None, help="監聽埠號（預設依 .env，8000）")

    p_sched = sub.add_parser("schedule", help="管理 macOS launchd 排程")
    p_sched.add_argument("action", choices=["install", "status", "uninstall"])
    p_sched.add_argument("--with-web", action="store_true", help="install 時一併常駐啟動本機網頁後台")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    project_dir = Path.cwd()
    _setup_logging(project_dir / "logs")

    if args.command == "serve":
        settings = get_settings()
        host = args.host or settings.app_host
        port = args.port or settings.app_port
        uvicorn.run("app.main:create_app", host=host, port=port, factory=True, reload=False)
        return 0

    if args.command == "schedule":
        py_bin = Path(sys.executable)
        if args.action == "install":
            written = install_schedules(project_dir, py_bin, with_web=args.with_web)
            for p in written:
                print(f"✅ 已安裝並載入：{p}")
        elif args.action == "uninstall":
            removed = uninstall_schedules()
            print(f"🗑️ 已移除 {len(removed)} 個排程：{', '.join(removed) if removed else '無'}")
        elif args.action == "status":
            for item in get_schedule_status():
                mark = "✅ 已安裝" if item["installed"] else "⚪ 未安裝"
                print(f"{mark} | {item['label']} — {item['description']}")
        return 0

    db, settings = _init_db()

    if args.command == "run-postmarket":
        # Send Gmail failure alert on scheduled runs at/after 17:25 (safety-net attempt)
        now = now_taipei()
        send_alert = bool(args.scheduled and (now.hour > 17 or (now.hour == 17 and now.minute >= 25)))
        try:
            res = asyncio.run(
                run_postmarket_pipeline(
                    db,
                    settings,  # type: ignore[arg-type]
                    target_date_str=args.date,
                    force=args.force,
                    notify=args.notify,
                    is_scheduled=args.scheduled,
                    send_failure_alert=send_alert,
                )
            )
        except PipelineAlreadyRunningError as exc:
            print(f"⚠️ {exc}")
            return 0
        if res.get("skipped"):
            print(f"ℹ️ 已略過：{res['trade_date']} ({res['reason']})")
            return 0
        print(f"結果：run_id={res.get('id')} status={res.get('status')} champion={res.get('champion_stock')}")
        return 1 if res.get("status") == "failed" else 0

    if args.command == "run-margin":
        res = asyncio.run(run_margin_backfill(db, settings, target_date_str=args.date))  # type: ignore[arg-type]
        print(f"融資補齊：run_id={res.get('id')} status={res.get('status')} msg={res.get('error_message') or 'OK'}")
        return 1 if res.get("status") == "failed" else 0

    if args.command == "retry-ai":
        res = asyncio.run(retry_ai_stage(db, settings, args.run_id, notify=args.notify))  # type: ignore[arg-type]
        print(f"AI 重跑：new_run_id={res.get('id')} status={res.get('status')} model={res.get('model_used')}")
        return 1 if res.get("status") == "failed" else 0

    if args.command == "retry-notify":
        res = asyncio.run(retry_notify_stage(db, settings, args.run_id))  # type: ignore[arg-type]
        print(f"通知重送：run_id={res.get('id')} gmail={res.get('gmail_status')} line={res.get('line_status')}")
        return 0

    if args.command == "test-notify":
        async def _run_test():
            async with AsyncHttpClient(max_concurrency=4, base_backoff=0.5) as client:
                return await test_notification_channels(settings, client)  # type: ignore[arg-type]

        res = asyncio.run(_run_test())
        print(f"Gmail: {res['gmail']}\nLINE : {res['line']}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
