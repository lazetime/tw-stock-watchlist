from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

from app.constants import MISSING_LABEL, format_date_hyphen
from app.db import Database
from app.fetchers.http_client import AsyncHttpClient, FetchError
from app.fetchers.screener import fetch_tpex_daily_chips, fetch_twse_daily_chips


def _to_cache_rows(chip_map: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    return [
        {
            "code": code,
            "foreign_lots": int(vals.get("foreign_lots", 0)),
            "itc_lots": int(vals.get("itc_lots", 0)),
            "dealer_lots": int(vals.get("dealer_lots", 0)),
        }
        for code, vals in chip_map.items()
    ]


async def ensure_institutional_cache(
    db: Database,
    client: AsyncHttpClient,
    target_date_str: str,
    lookback_trading_days: int = 25,
    today_twse_chips: dict[str, dict[str, int]] | None = None,
    today_tpex_chips: dict[str, dict[str, int]] | None = None,
    max_calendar_scan_days: int | None = None,
) -> list[str]:
    warnings: list[str] = []
    target_hyphen = format_date_hyphen(target_date_str)

    if today_twse_chips:
        db.save_institutional_day(target_hyphen, "TWSE", _to_cache_rows(today_twse_chips))
        db.mark_fetch_calendar(target_hyphen, "TWSE", "open")
    if today_tpex_chips:
        db.save_institutional_day(target_hyphen, "TPEx", _to_cache_rows(today_tpex_chips))
        db.mark_fetch_calendar(target_hyphen, "TPEx", "open")

    base_dt = date(int(target_date_str[:4]), int(target_date_str[4:6]), int(target_date_str[6:8]))
    scan_limit = max_calendar_scan_days or max(lookback_trading_days * 2, 15)

    for market, fetcher in (("TWSE", fetch_twse_daily_chips), ("TPEx", fetch_tpex_daily_chips)):
        open_days = 0
        pending_dates: list[tuple[str, str]] = []

        for offset in range(scan_limit):
            cur = base_dt - timedelta(days=offset)
            if cur.weekday() >= 5:
                continue
            d_compact = cur.strftime("%Y%m%d")
            d_hyphen = cur.strftime("%Y-%m-%d")
            status = db.get_fetch_calendar_status(d_hyphen, market)
            if status == "open":
                open_days += 1
            elif status == "closed":
                continue
            else:
                pending_dates.append((d_compact, d_hyphen))
                if open_days + len(pending_dates) >= lookback_trading_days:
                    break
            if open_days >= lookback_trading_days:
                break

        if not pending_dates:
            continue

        async def _fetch_one(d_compact: str, d_hyphen: str) -> None:
            try:
                day_map = await fetcher(client, d_compact)
                if day_map:
                    db.save_institutional_day(d_hyphen, market, _to_cache_rows(day_map))
                    db.mark_fetch_calendar(d_hyphen, market, "open")
                else:
                    db.mark_fetch_calendar(d_hyphen, market, "closed")
            except FetchError as exc:
                warnings.append(f"歷史法人快取 {market} {d_hyphen} 抓取失敗（保留未快取待下次重試）：{exc}")

        await asyncio.gather(*(_fetch_one(dc, dh) for dc, dh in pending_dates))

    return warnings


def compute_stock_chip_metrics(
    history_desc: list[dict[str, Any]],
    today_volume_lots: int,
    total_issued_lots: int,
) -> dict[str, Any] | None:
    if not history_desc:
        return None

    today_data = history_desc[0]
    today_itc = int(today_data["itc_lots"])
    itc_streak = 0
    if today_itc > 0:
        for day in history_desc:
            if int(day["itc_lots"]) > 0:
                itc_streak += 1
            else:
                break
    elif today_itc < 0:
        for day in history_desc:
            if int(day["itc_lots"]) < 0:
                itc_streak -= 1
            else:
                break

    last_5 = [
        {
            "date": d.get("trade_date") or d.get("date"),
            "foreign_lots": int(d["foreign_lots"]),
            "itc_lots": int(d["itc_lots"]),
            "dealer_lots": int(d["dealer_lots"]),
        }
        for d in history_desc[:5]
    ]
    itc_5d_sum = sum(d["itc_lots"] for d in last_5)
    itc_vol_ratio = (
        round((today_itc / today_volume_lots) * 100, 2)
        if today_volume_lots > 0 and today_itc > 0
        else 0.0
    )
    itc_5d_cap_ratio: float | str = (
        round((itc_5d_sum / total_issued_lots) * 100, 2)
        if total_issued_lots > 0
        else MISSING_LABEL
    )

    return {
        "today_foreign_net_lots": int(today_data["foreign_lots"]),
        "today_itc_net_lots": today_itc,
        "today_dealer_net_lots": int(today_data["dealer_lots"]),
        "itc_consecutive_days": itc_streak,
        "itc_5d_cumulative_lots": itc_5d_sum,
        "itc_volume_ratio_pct": itc_vol_ratio,
        "itc_5d_capital_ratio_pct": itc_5d_cap_ratio,
        "recent_5d_log": last_5,
    }


def compute_recent_5d_market_trend(db: Database, up_to_date_hyphen: str) -> dict[str, Any] | str:
    rows = db.get_market_daily_chips(limit=6, up_to_date=up_to_date_hyphen)
    if not rows:
        return MISSING_LABEL

    all_history: list[dict[str, Any]] = []
    for r in rows:
        has_mb = r["margin_balance_yi"] is not None and float(r["margin_balance_yi"]) > 0
        has_mc = r["margin_change_yi"] is not None
        has_mr = r["est_margin_ratio_pct"] is not None and float(r["est_margin_ratio_pct"]) > 0
        all_history.append(
            {
                "date": r["trade_date"],
                "taiex_close": float(r["taiex_close"] or 0),
                "taiex_change": float(r["taiex_change"] or 0),
                "twse_turnover_yi": float(r["twse_turnover_yi"] or 0),
                "twse_foreign_yi": float(r["twse_foreign_yi"] or 0),
                "twse_itc_yi": float(r["twse_itc_yi"] or 0),
                "twse_total_yi": float(r["twse_total_yi"] or 0),
                "tpex_foreign_yi": float(r["tpex_foreign_yi"] or 0),
                "tpex_itc_yi": float(r["tpex_itc_yi"] or 0),
                "tpex_total_yi": float(r["tpex_total_yi"] or 0),
                "twse_margin_balance_yi": float(r["margin_balance_yi"]) if has_mb else MISSING_LABEL,
                "twse_margin_change_yi": float(r["margin_change_yi"]) if has_mc else MISSING_LABEL,
                "twse_margin_maintenance_ratio_pct": float(r["est_margin_ratio_pct"]) if has_mr else MISSING_LABEL,
            }
        )

    history_5d = all_history[:5]

    def calc_streak(arr: list[dict[str, Any]], key: str) -> int:
        valid = [d for d in arr if isinstance(d[key], (int, float))]
        if not valid or valid[0][key] == 0:
            return 0
        is_pos = valid[0][key] > 0
        streak = 0
        for d in valid:
            val = d[key]
            if is_pos and val > 0:
                streak += 1
            elif not is_pos and val < 0:
                streak -= 1
            else:
                break
        return streak

    def sum_valid(arr: list[dict[str, Any]], key: str) -> float | str:
        valid = [d[key] for d in arr if isinstance(d[key], (int, float))]
        if not valid:
            return MISSING_LABEL
        return round(sum(valid), 2)

    valid_margin_days = [
        d for d in all_history if isinstance(d["twse_margin_balance_yi"], (int, float))
    ][:5]
    latest_valid_margin = valid_margin_days[0] if valid_margin_days else None
    latest_valid_ratio = next(
        (d for d in all_history if isinstance(d["twse_margin_maintenance_ratio_pct"], (int, float))),
        None,
    )

    is_today_pending = (
        len(history_5d) > 0 and not isinstance(history_5d[0]["twse_margin_balance_yi"], (int, float))
    )
    if latest_valid_margin:
        margin_note = (
            f"今日融資尚待21:00公布，以下沿用前一交易日({latest_valid_margin['date']})最新統計"
            if is_today_pending
            else f"已更新至當日({latest_valid_margin['date']})最新統計"
        )
    else:
        margin_note = "尚無歷史融資紀錄"

    return {
        "days_recorded": len(history_5d),
        "twse_foreign_streak_days": calc_streak(history_5d, "twse_foreign_yi"),
        "twse_foreign_5d_sum_yi": sum_valid(history_5d, "twse_foreign_yi"),
        "twse_itc_streak_days": calc_streak(history_5d, "twse_itc_yi"),
        "twse_itc_5d_sum_yi": sum_valid(history_5d, "twse_itc_yi"),
        "tpex_foreign_streak_days": calc_streak(history_5d, "tpex_foreign_yi"),
        "tpex_foreign_5d_sum_yi": sum_valid(history_5d, "tpex_foreign_yi"),
        "tpex_itc_streak_days": calc_streak(history_5d, "tpex_itc_yi"),
        "tpex_itc_5d_sum_yi": sum_valid(history_5d, "tpex_itc_yi"),
        "latest_twse_margin_data_date": latest_valid_margin["date"] if latest_valid_margin else MISSING_LABEL,
        "latest_twse_margin_status": margin_note,
        "latest_twse_margin_balance_yi": (
            latest_valid_margin["twse_margin_balance_yi"] if latest_valid_margin else MISSING_LABEL
        ),
        "latest_twse_margin_change_yi": (
            latest_valid_margin["twse_margin_change_yi"]
            if latest_valid_margin and isinstance(latest_valid_margin["twse_margin_change_yi"], (int, float))
            else MISSING_LABEL
        ),
        "twse_margin_streak_days": calc_streak(valid_margin_days, "twse_margin_change_yi"),
        "twse_margin_5d_sum_yi": sum_valid(valid_margin_days, "twse_margin_change_yi"),
        "latest_twse_margin_maintenance_ratio_pct": (
            latest_valid_ratio["twse_margin_maintenance_ratio_pct"] if latest_valid_ratio else MISSING_LABEL
        ),
        "recent_5d_daily_log": history_5d,
    }
