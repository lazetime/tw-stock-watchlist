from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from app.config import Settings
from app.constants import (
    MISSING_HIST_MOPS_LABEL,
    MISSING_LABEL,
    format_date_hyphen,
    now_taipei_str,
    to_roc_compact,
    today_taipei_compact,
)
from app.db import Database
from app.fetchers.fundamentals import fetch_company_capitals, fetch_market_pe_ratios
from app.fetchers.http_client import AsyncHttpClient, FetchError
from app.fetchers.market import (
    calc_estimated_margin_ratio,
    fetch_tpex_market_institutional,
    fetch_twse_index,
    fetch_twse_margin,
    fetch_twse_market_institutional,
)
from app.fetchers.mops import fetch_daily_mops
from app.fetchers.screener import (
    evaluate_screener_candidates,
    fetch_tpex_daily_chips,
    fetch_tpex_volume,
    fetch_twse_daily_chips,
    fetch_twse_volume,
)
from app.fetchers.yahoo import fetch_yahoo_stocks
from app.services.chip_metrics import (
    compute_recent_5d_market_trend,
    compute_stock_chip_metrics,
    ensure_institutional_cache,
)
from app.services.gemini import GeminiError, generate_report_with_fallback
from app.services.notifier import send_gmail_failure_alert, send_gmail_report, send_line_push
from app.services.report_renderer import (
    extract_champion_stock,
    render_email_html,
    render_line_digest,
)
from app.services.valuation import compute_industry_avg_pe, evaluate_stock_pe_reasonableness

logger = logging.getLogger(__name__)


class PipelineAlreadyRunningError(Exception):
    """Raised when another pipeline execution already holds the lock."""


@contextmanager
def _pipeline_file_lock(db_path: Path) -> Iterator[None]:
    lock_path = db_path.parent / ".pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = lock_path.open("w")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        fd.close()
        raise PipelineAlreadyRunningError("已有另一筆盤後管線正在執行中，請稍後再試。") from exc
    try:
        yield
    finally:
        try:
            fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        finally:
            fd.close()


def is_pipeline_locked(db_path: Path) -> bool:
    lock_path = db_path.parent / ".pipeline.lock"
    if not lock_path.exists():
        return False
    fd = lock_path.open("r+")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        fd.close()


def _normalize_compact_date(raw: str | None) -> tuple[str, bool]:
    if raw and raw.strip():
        clean = raw.strip().replace("-", "").replace("/", "")
        if len(clean) != 8 or not clean.isdigit():
            raise ValueError(f"日期格式錯誤，請使用 YYYYMMDD 或 YYYY-MM-DD：{raw}")
        return clean, True
    return today_taipei_compact(), False


def _is_weekend(yyyymmdd: str) -> bool:
    d = date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8]))
    return d.weekday() >= 5


async def _deliver_notifications(
    db: Database,
    settings: Settings,
    client: AsyncHttpClient,
    run_id: int,
    analysis_date: str,
    champion_stock: str,
    watchlist_count: int,
    markdown_report: str,
    html_report: str,
) -> tuple[str, str, bool]:
    notif_cfg = db.get_setting("notifications", {"enable_gmail": True, "enable_line": True})
    enable_gmail = bool(notif_cfg.get("enable_gmail", True))
    enable_line = bool(notif_cfg.get("enable_line", True))
    report_url = f"{settings.app_base_url.rstrip('/')}/reports/{run_id}"

    all_ok = True
    if enable_gmail:
        ok_g, gmail_status = await asyncio.to_thread(
            send_gmail_report,
            settings,
            analysis_date,
            champion_stock,
            watchlist_count,
            markdown_report,
            html_report,
        )
        if not ok_g and gmail_status.startswith("failed:"):
            all_ok = False
    else:
        gmail_status = "skipped:disabled"

    if enable_line:
        digest = render_line_digest(
            analysis_date, champion_stock, watchlist_count, markdown_report, report_url
        )
        ok_l, line_status = await send_line_push(
            client,
            settings.line_channel_access_token,
            settings.line_user_id,
            digest,
        )
        if not ok_l and line_status.startswith("failed:"):
            all_ok = False
    else:
        line_status = "skipped:disabled"

    return gmail_status, line_status, all_ok


async def run_postmarket_pipeline(
    db: Database,
    settings: Settings,
    target_date_str: str | None = None,
    force: bool = False,
    notify: bool | None = None,
    is_scheduled: bool = False,
    send_failure_alert: bool = False,
) -> dict[str, Any]:
    date_compact, is_manual_date = _normalize_compact_date(target_date_str)
    formatted_date = format_date_hyphen(date_compact)
    today_compact = today_taipei_compact()
    is_historical = date_compact < today_compact
    should_notify = (not is_historical) if notify is None else bool(notify)

    if is_scheduled and not force and db.has_completed_postmarket_run(formatted_date):
        logger.info("%s 當日盤後管線已完成，排程自動略過。", formatted_date)
        return {"skipped": True, "reason": "already_completed", "trade_date": formatted_date}

    with _pipeline_file_lock(db.db_path):
        start_ts = time.monotonic()
        run_id = db.create_run(formatted_date, "postmarket")
        warnings: list[str] = []
        stage = "init"

        try:
            if not is_manual_date and _is_weekend(date_compact):
                msg = f"MARKET_CLOSED: {formatted_date} 為週末休市日，自動中止。"
                db.update_run(
                    run_id,
                    status="market_closed",
                    error_message=msg,
                    duration_ms=int((time.monotonic() - start_ts) * 1000),
                    finished_at=now_taipei_str(),
                )
                return db.get_run(run_id) or {"id": run_id, "status": "market_closed"}

            async with AsyncHttpClient(max_concurrency=6, base_backoff=1.0) as client:
                # 1. Verify market open via BFI82U
                stage = "market_check"
                market_inst = await fetch_twse_market_institutional(client, date_compact)
                if not market_inst:
                    msg = f"MARKET_CLOSED: {formatted_date} 證交所 BFI82U 查無開盤數據（休市或盤後尚未公布）。"
                    db.update_run(
                        run_id,
                        status="market_closed",
                        error_message=msg,
                        duration_ms=int((time.monotonic() - start_ts) * 1000),
                        finished_at=now_taipei_str(),
                    )
                    return db.get_run(run_id) or {"id": run_id, "status": "market_closed"}

                # 2. Fetch market macro + full-market screener sources concurrently
                stage = "fetch_market_and_screener"
                idx_task = fetch_twse_index(client, date_compact)
                tpex_inst_task = fetch_tpex_market_institutional(client, date_compact)
                margin_task = fetch_twse_margin(client, date_compact)
                twse_vol_task = fetch_twse_volume(client, date_compact)
                tpex_vol_task = fetch_tpex_volume(client, date_compact)
                twse_chips_task = fetch_twse_daily_chips(client, date_compact)
                tpex_chips_task = fetch_tpex_daily_chips(client, date_compact)

                results = await asyncio.gather(
                    idx_task,
                    tpex_inst_task,
                    margin_task,
                    twse_vol_task,
                    tpex_vol_task,
                    twse_chips_task,
                    tpex_chips_task,
                    return_exceptions=True,
                )

                # Unpack non-fatal macro endpoints
                twse_idx = results[0] if not isinstance(results[0], Exception) else None
                if isinstance(results[0], Exception):
                    warnings.append(f"加權指數 FMTQIK 抓取失敗：{results[0]}")

                tpex_inst = (
                    results[1]
                    if not isinstance(results[1], Exception)
                    else {"tpex_foreign_yi": 0.0, "tpex_itc_yi": 0.0, "tpex_dealer_yi": 0.0, "tpex_total_yi": 0.0}
                )
                if isinstance(results[1], Exception):
                    warnings.append(f"上櫃三大法人抓取失敗：{results[1]}")

                margin_data = results[2] if not isinstance(results[2], Exception) else None
                if isinstance(results[2], Exception):
                    warnings.append(f"大盤融資 MI_MARGN 抓取失敗：{results[2]}")

                # Unpack FATAL market-wide screener/chip endpoints (Spec Section 5.5 A-1)
                fatal_labels = [
                    (3, "TWSE MI_INDEX 成交量"),
                    (4, "TPEx otc 成交量"),
                    (5, "TWSE T86 法人籌碼"),
                    (6, "TPEx dailyTrade 法人籌碼"),
                ]
                for idx_pos, label in fatal_labels:
                    val = results[idx_pos]
                    if isinstance(val, Exception):
                        raise FetchError(f"致命錯誤：{label} 抓取失敗：{val}") from val
                    if not val:
                        raise FetchError(f"致命錯誤：{label} 回傳空資料，中止管線以避免半套失真報告。")

                twse_vol: dict[str, dict[str, Any]] = results[3]  # type: ignore[assignment]
                tpex_vol: dict[str, dict[str, Any]] = results[4]  # type: ignore[assignment]
                twse_chips: dict[str, dict[str, int]] = results[5]  # type: ignore[assignment]
                tpex_chips: dict[str, dict[str, int]] = results[6]  # type: ignore[assignment]

                # 3. Record market daily chips + estimated margin ratio
                prev_rows = [
                    r for r in db.get_market_daily_chips(limit=2, up_to_date=formatted_date)
                    if r["trade_date"] < formatted_date
                ]
                prev_row = prev_rows[0] if prev_rows else None
                existing_today = db.get_market_chip_by_date(formatted_date)
                taiex_close = twse_idx["taiex_close"] if twse_idx else None

                est_margin_ratio: float | None = None
                if existing_today and existing_today.get("est_margin_ratio_pct"):
                    est_margin_ratio = float(existing_today["est_margin_ratio_pct"])
                elif prev_row:
                    est_margin_ratio = calc_estimated_margin_ratio(
                        prev_row.get("taiex_close"),
                        prev_row.get("est_margin_ratio_pct"),
                        taiex_close,
                    )

                db.upsert_market_daily_chips(
                    {
                        "trade_date": formatted_date,
                        "taiex_close": taiex_close,
                        "taiex_change": twse_idx["taiex_change"] if twse_idx else None,
                        "twse_turnover_yi": twse_idx["twse_turnover_yi"] if twse_idx else None,
                        "twse_foreign_yi": market_inst["foreign_yi"],
                        "twse_itc_yi": market_inst["itc_yi"],
                        "twse_dealer_prop_yi": market_inst["dealer_prop_yi"],
                        "twse_dealer_hedge_yi": market_inst["dealer_hedge_yi"],
                        "twse_total_yi": market_inst["total_inst_yi"],
                        "tpex_foreign_yi": tpex_inst["tpex_foreign_yi"],
                        "tpex_itc_yi": tpex_inst["tpex_itc_yi"],
                        "tpex_dealer_yi": tpex_inst["tpex_dealer_yi"],
                        "tpex_total_yi": tpex_inst["tpex_total_yi"],
                        "margin_balance_yi": margin_data["balance_yi"] if margin_data else None,
                        "margin_change_yi": margin_data["change_yi"] if margin_data else None,
                        "est_margin_ratio_pct": est_margin_ratio,
                        "margin_ratio_is_manual": 0,
                    }
                )
                market_inst["recent_5d_market_trend"] = compute_recent_5d_market_trend(
                    db, formatted_date
                )

                # 4. Dual-track watchlist (Core + Full-Market Screener)
                core_rows = db.get_core_watchlist(enabled_only=True)
                core_codes = {r["code"] for r in core_rows}
                screener_cfg = db.get_setting(
                    "screener",
                    {"min_volume_lots": 500, "min_itc_volume_ratio_pct": 8.0, "screener_limit": 8},
                )
                volume_map = {**twse_vol, **tpex_vol}
                top_screener = evaluate_screener_candidates(
                    twse_chips,
                    tpex_chips,
                    volume_map,
                    core_codes=core_codes,
                    min_volume_lots=int(screener_cfg.get("min_volume_lots", 500)),
                    min_ratio_pct=float(screener_cfg.get("min_itc_volume_ratio_pct", 8.0)),
                    limit=int(screener_cfg.get("screener_limit", 8)),
                )
                db.replace_screener_results(formatted_date, top_screener)

                targets: list[dict[str, Any]] = []
                seen_codes: set[str] = set()
                for row in core_rows:
                    code = row["code"]
                    if code not in seen_codes:
                        seen_codes.add(code)
                        targets.append(
                            {
                                "code": code,
                                "manual_issued_lots": int(row.get("manual_issued_lots") or 0),
                                "source_type": "核心觀察",
                            }
                        )
                for row in top_screener:
                    code = row["code"]
                    if code not in seen_codes:
                        seen_codes.add(code)
                        targets.append(
                            {
                                "code": code,
                                "manual_issued_lots": 0,
                                "source_type": "全市場海選",
                            }
                        )

                # 5. Institutional cache, company capitals, PE ratios, MOPS
                stage = "fetch_stock_details"
                cache_cfg = db.get_setting("cache", {"chip_lookback_trading_days": 25})
                lookback = int(cache_cfg.get("chip_lookback_trading_days", 25))

                cache_task = ensure_institutional_cache(
                    db,
                    client,
                    date_compact,
                    lookback_trading_days=lookback,
                    today_twse_chips=twse_chips,
                    today_tpex_chips=tpex_chips,
                )
                cap_task = fetch_company_capitals(client)
                pe_task = fetch_market_pe_ratios(client, date_compact, is_historical=is_historical)

                cache_warnings, (capitals_map, cap_warnings), (pe_map, pe_warnings) = await asyncio.gather(
                    cache_task, cap_task, pe_task
                )
                warnings.extend(cache_warnings)
                warnings.extend(cap_warnings)
                warnings.extend(pe_warnings)

                # MOPS handling: today live fetch vs historical cache lookup (Spec Section 5.5 A-2)
                mops_by_code: dict[str, list[dict[str, Any]]] = {}
                mops_is_uncached_historical = False
                mops_failed_markets: set[str] = set()
                target_roc_compact = to_roc_compact(date_compact)
                if is_historical:
                    if db.has_mops_for_date(formatted_date):
                        cached_mops = db.get_mops_for_date(formatted_date)
                        for m in cached_mops:
                            clean_speak = str(m.get("speak_date") or "").replace("/", "").replace("-", "").strip()
                            if clean_speak and clean_speak not in (target_roc_compact, date_compact):
                                continue
                            if m["code"] in seen_codes:
                                tags = [t for t in str(m.get("event_tags") or "").split(",") if t]
                                desc = str(m.get("description") or "")
                                mops_by_code.setdefault(m["code"], []).append(
                                    {
                                        "time": m.get("speak_time", ""),
                                        "tags": tags if tags else ["一般公告"],
                                        "subject": m.get("subject", ""),
                                        "clause": m.get("clause", ""),
                                        "summary_snippet": (desc[:180] + "...") if len(desc) > 180 else desc,
                                    }
                                )
                        market_inst["today_material_info_summary"] = {
                            "total_market_announcements": len(cached_mops),
                            "watchlist_stocks_with_news_count": len(mops_by_code),
                            "watchlist_stocks_with_news_codes": list(mops_by_code.keys()),
                        }
                    else:
                        mops_is_uncached_historical = True
                        warnings.append(f"歷史補跑 {formatted_date} 無當日重訊快取，已標註 {MISSING_HIST_MOPS_LABEL}")
                        market_inst["today_material_info_summary"] = MISSING_HIST_MOPS_LABEL
                else:
                    all_mops, mops_by_code, mops_warnings, mops_failed_markets = await fetch_daily_mops(
                        client, date_compact, watch_codes=seen_codes
                    )
                    warnings.extend(mops_warnings)
                    if all_mops:
                        db.replace_mops_for_date(formatted_date, all_mops)
                    if len(mops_failed_markets) >= 2:
                        market_inst["today_material_info_summary"] = MISSING_LABEL
                    else:
                        market_inst["today_material_info_summary"] = {
                            "total_market_announcements": len(all_mops),
                            "watchlist_stocks_with_news_count": len(mops_by_code),
                            "watchlist_stocks_with_news_codes": list(mops_by_code.keys()),
                        }

                # 6. Yahoo Finance quotes (market-aware 16-request optimization)
                yahoo_inputs = []
                for t in targets:
                    code = t["code"]
                    pref_market = None
                    if code in capitals_map:
                        pref_market = capitals_map[code].get("market")
                    elif code in volume_map:
                        pref_market = "TPEx" if volume_map[code].get("market") == "上櫃" else "TWSE"
                    yahoo_inputs.append({"code": code, "preferred_market": pref_market})

                price_map, yahoo_warnings = await fetch_yahoo_stocks(client, yahoo_inputs, date_compact)
                warnings.extend(yahoo_warnings)
                if targets and not price_map:
                    raise FetchError("致命錯誤：全部觀察股 Yahoo 報價均抓取失敗，中止管線。")

                # 7. Assemble quantitative payload
                industry_avg_pe_map = compute_industry_avg_pe(capitals_map, pe_map)
                watchlist_results: list[dict[str, Any]] = []

                for t in targets:
                    code = t["code"]
                    price_metrics = price_map.get(code)
                    company_info = capitals_map.get(code)
                    pe_data = pe_map.get(code)

                    industry_name = company_info["industry"] if company_info else MISSING_LABEL
                    industry_avg_obj = (
                        industry_avg_pe_map.get(company_info["industry"])
                        if company_info and company_info.get("industry")
                        else None
                    )
                    valuation_metrics = evaluate_stock_pe_reasonableness(
                        pe_data, industry_name, industry_avg_obj
                    )

                    final_issued_lots = (
                        t["manual_issued_lots"]
                        if t["manual_issued_lots"] > 0
                        else (int(company_info["issued_lots"]) if company_info else 0)
                    )
                    chinese_name = (
                        company_info["name"]
                        if company_info
                        else (price_metrics["name"] if price_metrics else code)
                    )
                    if price_metrics and company_info:
                        price_metrics["name"] = chinese_name

                    market_type = (
                        price_metrics["market_type"]
                        if price_metrics
                        else (company_info.get("market") if company_info else None)
                    )
                    chip_metrics = None
                    if market_type:
                        hist = db.get_stock_institutional_history(
                            market_type, code, formatted_date, limit=40
                        )
                        today_vol_lots = (
                            int(price_metrics["volume_lots"])
                            if price_metrics
                            else int((volume_map.get(code) or {}).get("volume_lots", 0))
                        )
                        chip_metrics = compute_stock_chip_metrics(
                            hist, today_vol_lots, final_issued_lots
                        )

                    market_label = (
                        price_metrics["market_label"]
                        if price_metrics
                        else ("上櫃" if market_type == "TPEx" else ("上市" if market_type == "TWSE" else "未知"))
                    )
                    if mops_is_uncached_historical:
                        mops_field: Any = MISSING_HIST_MOPS_LABEL
                    else:
                        stock_mops = mops_by_code.get(code, [])
                        if stock_mops:
                            mops_field = stock_mops
                        elif market_label in mops_failed_markets or (market_label == "未知" and mops_failed_markets):
                            mops_field = MISSING_LABEL
                        else:
                            mops_field = "無當日重大訊息"

                    watchlist_results.append(
                        {
                            "code": code,
                            "source": t["source_type"],
                            "market": market_label,
                            "industry": industry_name,
                            "name": chinese_name,
                            "capital_yi": f"{company_info['capital_yi']}億" if company_info else MISSING_LABEL,
                            "total_issued_lots": final_issued_lots if final_issued_lots > 0 else MISSING_LABEL,
                            "valuation_and_pe": valuation_metrics,
                            "today_material_info": mops_field,
                            "price_and_trend": price_metrics or "量價數據不足或代號錯誤",
                            "institutional_chips": chip_metrics or "法人數據不足",
                        }
                    )

                final_payload = {
                    "analysis_date": formatted_date,
                    "market_overview": market_inst,
                    "watchlist_count": len(watchlist_results),
                    "watchlist_stocks": watchlist_results,
                }
                payload_json = json.dumps(final_payload, ensure_ascii=False, indent=2)

                # Checkpoint 1: fetched
                db.update_run(
                    run_id,
                    status="fetched",
                    watchlist_count=len(watchlist_results),
                    payload_json=payload_json,
                    warnings_json=json.dumps(warnings, ensure_ascii=False),
                )

                # Stage 2: Gemini AI generation
                stage = "gemini"
                markdown_report, model_used = await generate_report_with_fallback(
                    client,
                    settings.gemini_api_key,
                    settings.primary_model_list,
                    payload_json,
                    timeout_s=120.0,
                )
                champion = extract_champion_stock(markdown_report, watchlist_results)
                report_url = f"{settings.app_base_url.rstrip('/')}/reports/{run_id}"
                html_report = render_email_html(markdown_report, report_url, model_used=model_used)

                # Checkpoint 2: ai_done
                db.update_run(
                    run_id,
                    status="ai_done",
                    champion_stock=champion,
                    report_markdown=markdown_report,
                    report_html=html_report,
                    model_used=model_used,
                    gmail_status="skipped",
                    line_status="skipped",
                )

                # Stage 3: Dual-channel notifications
                stage = "notify"
                if should_notify:
                    gmail_status, line_status, all_ok = await _deliver_notifications(
                        db,
                        settings,
                        client,
                        run_id,
                        formatted_date,
                        champion,
                        len(watchlist_results),
                        markdown_report,
                        html_report,
                    )
                    final_status = "completed" if all_ok else "ai_done"
                    db.update_run(
                        run_id,
                        status=final_status,
                        gmail_status=gmail_status,
                        line_status=line_status,
                        duration_ms=int((time.monotonic() - start_ts) * 1000),
                        finished_at=now_taipei_str(),
                    )
                else:
                    db.update_run(
                        run_id,
                        status="ai_done",
                        gmail_status="skipped",
                        line_status="skipped",
                        duration_ms=int((time.monotonic() - start_ts) * 1000),
                        finished_at=now_taipei_str(),
                    )

                return db.get_run(run_id) or {"id": run_id, "status": "completed"}

        except (FetchError, GeminiError, Exception) as exc:
            logger.exception("盤後管線於階段 [%s] 發生錯誤：%s", stage, exc)
            db.update_run(
                run_id,
                status="failed",
                warnings_json=json.dumps(warnings, ensure_ascii=False),
                error_message=f"[{stage}] {exc}",
                duration_ms=int((time.monotonic() - start_ts) * 1000),
                finished_at=now_taipei_str(),
            )
            if is_scheduled and send_failure_alert:
                await asyncio.to_thread(
                    send_gmail_failure_alert, settings, formatted_date, stage, str(exc)
                )
            return db.get_run(run_id) or {"id": run_id, "status": "failed"}


async def retry_ai_stage(
    db: Database,
    settings: Settings,
    run_id: int,
    notify: bool = False,
) -> dict[str, Any]:
    source_run = db.get_run(run_id)
    if not source_run or not source_run.get("payload_json"):
        raise ValueError(f"找不到 run_id={run_id} 或該筆紀錄無 payload_json 可重跑。")

    payload_json = str(source_run["payload_json"])
    parsed = json.loads(payload_json)
    trade_date = str(source_run["trade_date"])
    watchlist_stocks = parsed.get("watchlist_stocks") or []

    start_ts = time.monotonic()
    new_run_id = db.create_run(trade_date, "ai_retry")
    db.update_run(
        new_run_id,
        status="fetched",
        watchlist_count=len(watchlist_stocks),
        payload_json=payload_json,
        warnings_json=source_run.get("warnings_json"),
    )

    try:
        async with AsyncHttpClient(max_concurrency=4, base_backoff=1.0) as client:
            markdown_report, model_used = await generate_report_with_fallback(
                client,
                settings.gemini_api_key,
                settings.primary_model_list,
                payload_json,
                timeout_s=120.0,
            )
            champion = extract_champion_stock(markdown_report, watchlist_stocks)
            report_url = f"{settings.app_base_url.rstrip('/')}/reports/{new_run_id}"
            html_report = render_email_html(markdown_report, report_url, model_used=model_used)

            db.update_run(
                new_run_id,
                status="ai_done",
                champion_stock=champion,
                report_markdown=markdown_report,
                report_html=html_report,
                model_used=model_used,
                gmail_status="skipped",
                line_status="skipped",
            )

            if notify:
                gmail_status, line_status, all_ok = await _deliver_notifications(
                    db,
                    settings,
                    client,
                    new_run_id,
                    trade_date,
                    champion,
                    len(watchlist_stocks),
                    markdown_report,
                    html_report,
                )
                db.update_run(
                    new_run_id,
                    status="completed" if all_ok else "ai_done",
                    gmail_status=gmail_status,
                    line_status=line_status,
                    duration_ms=int((time.monotonic() - start_ts) * 1000),
                    finished_at=now_taipei_str(),
                )
            else:
                db.update_run(
                    new_run_id,
                    duration_ms=int((time.monotonic() - start_ts) * 1000),
                    finished_at=now_taipei_str(),
                )
    except Exception as exc:
        db.update_run(
            new_run_id,
            status="failed",
            error_message=f"[ai_retry] {exc}",
            duration_ms=int((time.monotonic() - start_ts) * 1000),
            finished_at=now_taipei_str(),
        )
    return db.get_run(new_run_id) or {"id": new_run_id, "status": "failed"}


async def retry_notify_stage(
    db: Database,
    settings: Settings,
    run_id: int,
) -> dict[str, Any]:
    source_run = db.get_run(run_id)
    if not source_run or not source_run.get("report_markdown"):
        raise ValueError(f"找不到 run_id={run_id} 或該筆紀錄尚未產出報告。")

    trade_date = str(source_run["trade_date"])
    champion = str(source_run.get("champion_stock") or "無明確首選")
    watchlist_count = int(source_run.get("watchlist_count") or 0)
    markdown_report = str(source_run["report_markdown"])
    report_url = f"{settings.app_base_url.rstrip('/')}/reports/{run_id}"
    html_report = str(
        source_run.get("report_html")
        or render_email_html(markdown_report, report_url, model_used=str(source_run.get("model_used") or "gemini"))
    )

    async with AsyncHttpClient(max_concurrency=4, base_backoff=1.0) as client:
        gmail_status, line_status, all_ok = await _deliver_notifications(
            db,
            settings,
            client,
            run_id,
            trade_date,
            champion,
            watchlist_count,
            markdown_report,
            html_report,
        )

    db.update_run(
        run_id,
        status="completed" if all_ok else "ai_done",
        gmail_status=gmail_status,
        line_status=line_status,
        finished_at=now_taipei_str(),
    )
    return db.get_run(run_id) or {"id": run_id, "status": "ai_done"}


async def run_margin_backfill(
    db: Database,
    settings: Settings,
    target_date_str: str | None = None,
) -> dict[str, Any]:
    date_compact, is_manual_date = _normalize_compact_date(target_date_str)
    formatted_date = format_date_hyphen(date_compact)
    start_ts = time.monotonic()
    run_id = db.create_run(formatted_date, "margin_backfill")

    if not is_manual_date and _is_weekend(date_compact):
        db.update_run(
            run_id,
            status="market_closed",
            error_message=f"{formatted_date} 為週末休市日，靜默結束。",
            duration_ms=int((time.monotonic() - start_ts) * 1000),
            finished_at=now_taipei_str(),
        )
        return db.get_run(run_id) or {"id": run_id, "status": "market_closed"}

    existing = db.get_market_chip_by_date(formatted_date)
    if not existing:
        db.update_run(
            run_id,
            status="market_closed",
            error_message=f"大盤籌碼表尚無 {formatted_date} 紀錄，略過融資補齊。",
            duration_ms=int((time.monotonic() - start_ts) * 1000),
            finished_at=now_taipei_str(),
        )
        return db.get_run(run_id) or {"id": run_id, "status": "market_closed"}

    try:
        async with AsyncHttpClient(max_concurrency=4, base_backoff=1.0) as client:
            parsed_margin = await fetch_twse_margin(client, date_compact)
        if not parsed_margin:
            db.update_run(
                run_id,
                status="failed",
                error_message=f"{formatted_date} 證交所大盤融資統計尚未公布或無法解析。",
                duration_ms=int((time.monotonic() - start_ts) * 1000),
                finished_at=now_taipei_str(),
            )
            return db.get_run(run_id) or {"id": run_id, "status": "failed"}

        est_ratio = existing.get("est_margin_ratio_pct")
        if (not est_ratio or float(est_ratio) <= 0) and not existing.get("margin_ratio_is_manual"):
            prev_rows = [
                r for r in db.get_market_daily_chips(limit=2, up_to_date=formatted_date)
                if r["trade_date"] < formatted_date
            ]
            if prev_rows:
                est_ratio = calc_estimated_margin_ratio(
                    prev_rows[0].get("taiex_close"),
                    prev_rows[0].get("est_margin_ratio_pct"),
                    existing.get("taiex_close"),
                )

        db.update_margin_fields(
            formatted_date,
            parsed_margin["balance_yi"],
            parsed_margin["change_yi"],
            float(est_ratio) if est_ratio is not None else None,
            is_manual=False,
        )
        db.update_run(
            run_id,
            status="completed",
            duration_ms=int((time.monotonic() - start_ts) * 1000),
            finished_at=now_taipei_str(),
        )
    except Exception as exc:
        db.update_run(
            run_id,
            status="failed",
            error_message=f"[margin_backfill] {exc}",
            duration_ms=int((time.monotonic() - start_ts) * 1000),
            finished_at=now_taipei_str(),
        )
    return db.get_run(run_id) or {"id": run_id, "status": "failed"}
