from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.config import Settings
from app.db import Database
from app.fetchers.http_client import AsyncHttpClient
from app.services.notifier import test_notification_channels
from app.services.pipeline import (
    PipelineAlreadyRunningError,
    _normalize_compact_date,
    is_pipeline_locked,
    retry_ai_stage,
    retry_notify_stage,
    run_margin_backfill,
    run_postmarket_pipeline,
)

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _safe_schedule_status() -> list[dict[str, Any]]:
    try:
        from app.scheduler.launchd import get_schedule_status
        return get_schedule_status()
    except Exception:
        return []


def _parse_ranking_table(markdown_report: str | None) -> list[dict[str, str]]:
    if not markdown_report:
        return []
    rows: list[dict[str, str]] = []
    keys = [
        "rank", "stock", "source", "capital", "pe", "price",
        "bias", "itc_streak", "ratios", "foreign", "grade", "note",
    ]
    in_section_3 = False
    for line in markdown_report.splitlines():
        s = line.strip()
        if s.startswith("### "):
            title = s[4:].replace("**", "").strip()
            in_section_3 = title.startswith("3.")
            continue
        if not in_section_3:
            continue
        if not (s.startswith("|") and s.endswith("|")):
            continue
        if re.sub(r"[\|\-\:\s]", "", s) == "":
            continue
        cells = [c.replace("**", "").strip() for c in s.split("|")[1:-1]]
        if not cells or cells[0] == "排名":
            continue
        row = {keys[i]: (cells[i] if i < len(cells) else "") for i in range(len(keys))}
        rows.append(row)
    return rows


# --- Request Models ---


class WatchlistItemIn(BaseModel):
    code: str = Field(..., min_length=4, max_length=6)
    name: str = ""
    manual_issued_lots: int = 0
    enabled: bool = True


class ReorderIn(BaseModel):
    codes: list[str]


class SettingsUpdateIn(BaseModel):
    screener: dict[str, Any] | None = None
    notifications: dict[str, Any] | None = None
    cache: dict[str, Any] | None = None


class PipelineRunIn(BaseModel):
    target_date: str | None = None
    force: bool = True
    notify: bool | None = None


class RetryAiIn(BaseModel):
    notify: bool = False


class MarginBackfillIn(BaseModel):
    target_date: str | None = None


class CalibrateMarginIn(BaseModel):
    trade_date: str
    est_margin_ratio_pct: float = Field(..., gt=50, lt=400)


# --- HTML Pages ---


@router.get("/", response_class=HTMLResponse)
def page_dashboard(request: Request):
    db = _db(request)
    latest_report_run = db.get_latest_run(run_type="postmarket")
    all_runs = db.list_runs(limit=15)
    # Prefer the most recent run that has a report (including ai_retry)
    display_run = next((r for r in all_runs if r.get("report_markdown")), latest_report_run)
    latest_chip = None
    if display_run:
        latest_chip = db.get_market_chip_by_date(display_run["trade_date"])
    if not latest_chip:
        chips = db.get_market_daily_chips(limit=1)
        latest_chip = chips[0] if chips else None

    ranking_rows = _parse_ranking_table(display_run.get("report_markdown") if display_run else None)
    warnings: list[str] = []
    if display_run and display_run.get("warnings_json"):
        try:
            warnings = json.loads(display_run["warnings_json"])
        except Exception:
            warnings = []

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "active_nav": "dashboard",
            "run": display_run,
            "chip": latest_chip,
            "ranking_rows": ranking_rows,
            "warnings": warnings,
            "recent_runs": all_runs[:8],
        },
    )


@router.get("/reports", response_class=HTMLResponse)
def page_reports(request: Request):
    db = _db(request)
    runs = db.list_runs(limit=100)
    return templates.TemplateResponse(
        request,
        "reports.html",
        {"active_nav": "reports", "runs": runs},
    )


@router.get("/reports/{run_id}", response_class=HTMLResponse)
def page_report_detail(request: Request, run_id: int):
    db = _db(request)
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="找不到該筆報告紀錄")
    ranking_rows = _parse_ranking_table(run.get("report_markdown"))
    warnings = []
    if run.get("warnings_json"):
        try:
            warnings = json.loads(run["warnings_json"])
        except Exception:
            warnings = []
    return templates.TemplateResponse(
        request,
        "report_detail.html",
        {
            "active_nav": "reports",
            "run": run,
            "ranking_rows": ranking_rows,
            "warnings": warnings,
        },
    )


@router.get("/market-chips", response_class=HTMLResponse)
def page_market_chips(request: Request):
    db = _db(request)
    chips = db.get_market_daily_chips(limit=60)
    return templates.TemplateResponse(
        request,
        "market_chips.html",
        {"active_nav": "market_chips", "chips": chips},
    )


@router.get("/mops", response_class=HTMLResponse)
def page_mops(
    request: Request,
    trade_date: str | None = Query(default=None),
    watched_only: bool = Query(default=False),
    tag: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
):
    db = _db(request)
    dates = db.list_mops_dates(limit=30)
    selected_date = trade_date or (dates[0] if dates else "")
    items = (
        db.get_mops_for_date(selected_date, watched_only=watched_only, tag=tag or None, keyword=keyword or None)
        if selected_date
        else []
    )
    return templates.TemplateResponse(
        request,
        "mops.html",
        {
            "active_nav": "mops",
            "dates": dates,
            "selected_date": selected_date,
            "watched_only": watched_only,
            "tag": tag or "",
            "keyword": keyword or "",
            "items": items,
        },
    )


@router.get("/settings", response_class=HTMLResponse)
def page_settings(request: Request):
    db = _db(request)
    cfg = _settings(request)
    watchlist = db.get_core_watchlist(enabled_only=False)
    screener_cfg = db.get_setting(
        "screener", {"min_volume_lots": 500, "min_itc_volume_ratio_pct": 8.0, "screener_limit": 8}
    )
    notif_cfg = db.get_setting("notifications", {"enable_gmail": True, "enable_line": True})
    cache_cfg = db.get_setting("cache", {"chip_lookback_trading_days": 25})
    env_status = {
        "gemini": bool(cfg.gemini_api_key),
        "gmail": bool(cfg.gmail_sender and cfg.gmail_app_password),
        "line": bool(cfg.line_channel_access_token and cfg.line_user_id),
        "primary_models": cfg.gemini_primary_models,
    }
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "active_nav": "settings",
            "watchlist": watchlist,
            "screener": screener_cfg,
            "notifications": notif_cfg,
            "cache": cache_cfg,
            "env_status": env_status,
            "schedules": _safe_schedule_status(),
            "recent_runs": db.list_runs(limit=10),
        },
    )


# --- JSON APIs ---


@router.get("/api/runs")
def api_list_runs(request: Request, limit: int = 30):
    return _db(request).list_runs(limit=limit)


@router.get("/api/runs/{run_id}")
def api_get_run(request: Request, run_id: int):
    run = _db(request).get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    return run


async def _bg_run_postmarket(
    db: Database, settings: Settings, target_date: str | None, force: bool, notify: bool | None
) -> None:
    try:
        await run_postmarket_pipeline(
            db, settings, target_date_str=target_date, force=force, notify=notify, is_scheduled=False
        )
    except PipelineAlreadyRunningError:
        pass


@router.post("/api/pipeline/run", status_code=202)
async def api_trigger_pipeline(
    request: Request, body: PipelineRunIn, background_tasks: BackgroundTasks
):
    db = _db(request)
    settings = _settings(request)
    try:
        _normalize_compact_date(body.target_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if is_pipeline_locked(db.db_path):
        raise HTTPException(status_code=409, detail="已有另一筆盤後管線正在執行中，請稍候再試。")
    latest = db.get_latest_run()
    prev_latest_id = int(latest["id"]) if latest else 0
    background_tasks.add_task(
        _bg_run_postmarket, db, settings, body.target_date, body.force, body.notify
    )
    return {
        "accepted": True,
        "prev_latest_id": prev_latest_id,
        "message": "已排入背景執行，請稍候自動更新。",
    }


@router.post("/api/pipeline/retry-ai/{run_id}", status_code=202)
async def api_retry_ai(
    request: Request, run_id: int, body: RetryAiIn, background_tasks: BackgroundTasks
):
    db = _db(request)
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="找不到該筆執行紀錄")
    if not run.get("payload_json"):
        raise HTTPException(status_code=400, detail="該筆紀錄尚無 payload_json，無法僅重跑 AI 階段")
    latest = db.get_latest_run()
    prev_latest_id = int(latest["id"]) if latest else 0
    background_tasks.add_task(retry_ai_stage, db, _settings(request), run_id, body.notify)
    return {"accepted": True, "run_id": run_id, "prev_latest_id": prev_latest_id}


@router.post("/api/pipeline/retry-notify/{run_id}")
async def api_retry_notify(request: Request, run_id: int):
    db = _db(request)
    try:
        result = await retry_notify_stage(db, _settings(request), run_id)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/pipeline/margin-backfill")
async def api_margin_backfill(request: Request, body: MarginBackfillIn):
    return await run_margin_backfill(_db(request), _settings(request), target_date_str=body.target_date)


@router.get("/api/market-chips")
def api_market_chips(request: Request, limit: int = 60):
    return _db(request).get_market_daily_chips(limit=limit)


@router.post("/api/market-chips/calibrate-margin")
def api_calibrate_margin(request: Request, body: CalibrateMarginIn):
    ok = _db(request).update_margin_fields(
        body.trade_date, None, None, body.est_margin_ratio_pct, is_manual=True
    )
    if not ok:
        raise HTTPException(status_code=404, detail=f"查無 {body.trade_date} 大盤籌碼紀錄，無法校正。")
    return {"ok": True, "trade_date": body.trade_date, "est_margin_ratio_pct": body.est_margin_ratio_pct}


@router.post("/api/market-chips/import-csv")
async def api_import_market_chips_csv(request: Request, file: UploadFile = File(...)):
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("big5", errors="replace")
    count = _db(request).import_market_chips_csv(text)
    return {"ok": True, "imported": count}


@router.get("/api/mops")
def api_mops(
    request: Request,
    trade_date: str,
    watched_only: bool = False,
    tag: str | None = None,
    keyword: str | None = None,
):
    return _db(request).get_mops_for_date(
        trade_date, watched_only=watched_only, tag=tag, keyword=keyword
    )


@router.get("/api/watchlist")
def api_get_watchlist(request: Request):
    return _db(request).get_core_watchlist(enabled_only=False)


@router.post("/api/watchlist")
def api_upsert_watchlist(request: Request, item: WatchlistItemIn):
    code = item.code.strip()
    if not re.match(r"^[0-9]{4,6}$", code):
        raise HTTPException(status_code=400, detail="股票代號須為 4~6 位數字")
    _db(request).upsert_core_stock(
        code=code,
        name=item.name,
        manual_issued_lots=item.manual_issued_lots,
        enabled=item.enabled,
    )
    return {"ok": True, "watchlist": _db(request).get_core_watchlist(enabled_only=False)}


@router.put("/api/watchlist/reorder")
def api_reorder_watchlist(request: Request, body: ReorderIn):
    _db(request).reorder_core_watchlist(body.codes)
    return {"ok": True, "watchlist": _db(request).get_core_watchlist(enabled_only=False)}


@router.delete("/api/watchlist/{code}")
def api_delete_watchlist(request: Request, code: str):
    _db(request).delete_core_stock(code)
    return {"ok": True, "watchlist": _db(request).get_core_watchlist(enabled_only=False)}


@router.get("/api/settings")
def api_get_settings(request: Request):
    db = _db(request)
    return {
        "screener": db.get_setting(
            "screener", {"min_volume_lots": 500, "min_itc_volume_ratio_pct": 8.0, "screener_limit": 8}
        ),
        "notifications": db.get_setting("notifications", {"enable_gmail": True, "enable_line": True}),
        "cache": db.get_setting("cache", {"chip_lookback_trading_days": 25}),
    }


@router.put("/api/settings")
def api_update_settings(request: Request, body: SettingsUpdateIn):
    db = _db(request)
    if body.screener is not None:
        db.set_setting("screener", body.screener)
    if body.notifications is not None:
        db.set_setting("notifications", body.notifications)
    if body.cache is not None:
        db.set_setting("cache", body.cache)
    return api_get_settings(request)


@router.post("/api/notify/test")
async def api_test_notify(request: Request):
    async with AsyncHttpClient(max_concurrency=4, base_backoff=0.5) as client:
        return await test_notification_channels(_settings(request), client)
