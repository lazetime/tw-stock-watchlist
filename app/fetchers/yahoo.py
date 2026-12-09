from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any
from urllib.parse import quote

from app.constants import TAIPEI_TZ, format_date_hyphen
from app.fetchers.http_client import AsyncHttpClient, FetchError


async def _fetch_single_symbol(
    client: AsyncHttpClient,
    code: str,
    suffix: str,
    market_type: str,
    market_label: str,
    period1: int,
    period2: int,
    target_date_str: str,
) -> dict[str, Any] | None:
    symbol = f"{code}{suffix}"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}"
        f"?period1={period1}&period2={period2}&interval=1d"
    )
    data = await client.get_json(url, timeout=15.0, retries=2)
    chart_res = (data.get("chart") or {}).get("result") if isinstance(data, dict) else None
    if not chart_res or not isinstance(chart_res, list):
        return None
    result = chart_res[0]
    timestamps = result.get("timestamp")
    indicators = (result.get("indicators") or {}).get("quote")
    if not timestamps or not indicators:
        return None

    quote_obj = indicators[0]
    closes = quote_obj.get("close", [])
    volumes = quote_obj.get("volume", [])
    valid_days: list[dict[str, Any]] = []

    for i, ts in enumerate(timestamps):
        if i >= len(closes) or closes[i] is None:
            continue
        d_str = datetime.fromtimestamp(ts, tz=TAIPEI_TZ).strftime("%Y%m%d")
        if d_str <= target_date_str:
            vol_raw = volumes[i] if i < len(volumes) and volumes[i] is not None else 0
            valid_days.append(
                {
                    "date": d_str,
                    "close": round(float(closes[i]), 2),
                    "volume_lots": round(float(vol_raw) / 1000),
                }
            )

    if not valid_days:
        return None

    latest = valid_days[-1]
    prev_close = valid_days[-2]["close"] if len(valid_days) >= 2 else latest["close"]
    change_pct = (
        round(((latest["close"] - prev_close) / prev_close) * 100, 2) if prev_close > 0 else 0.0
    )

    slice_20 = valid_days[-20:]
    ma20: float | str = "[數據不足20日]"
    bias_20: float | str = "[數據不足20日]"
    if len(slice_20) >= 20:
        ma20_val = round(sum(d["close"] for d in slice_20) / 20, 2)
        ma20 = ma20_val
        bias_20 = round(((latest["close"] - ma20_val) / ma20_val) * 100, 2) if ma20_val > 0 else 0.0

    meta_name = (result.get("meta") or {}).get("shortName") or code
    return {
        "market_type": market_type,
        "market_label": market_label,
        "name": meta_name,
        "trade_date": format_date_hyphen(latest["date"]),
        "close_price": latest["close"],
        "change_pct": f"{'+' if change_pct >= 0 else ''}{change_pct}%",
        "volume_lots": latest["volume_lots"],
        "ma20_price": ma20,
        "bias_20ma_pct": bias_20,
    }


async def fetch_yahoo_stocks(
    client: AsyncHttpClient,
    stock_items: list[dict[str, Any]],
    target_date_str: str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if not stock_items:
        return {}, []

    end_dt = datetime(
        int(target_date_str[:4]),
        int(target_date_str[4:6]),
        int(target_date_str[6:8]),
        23,
        59,
        59,
        tzinfo=TAIPEI_TZ,
    )
    period2 = int(end_dt.timestamp())
    period1 = period2 - (45 * 24 * 60 * 60)

    result_map: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    async def _fetch_one(item: dict[str, Any]) -> None:
        code = str(item["code"]).strip()
        pref = item.get("preferred_market")
        if pref == "TPEx":
            candidates = [(".TWO", "TPEx", "上櫃"), (".TW", "TWSE", "上市")]
        else:
            candidates = [(".TW", "TWSE", "上市"), (".TWO", "TPEx", "上櫃")]

        last_err = ""
        for suffix, m_type, m_label in candidates:
            try:
                parsed = await _fetch_single_symbol(
                    client, code, suffix, m_type, m_label, period1, period2, target_date_str
                )
                if parsed is not None:
                    result_map[code] = parsed
                    return
            except FetchError as exc:
                last_err = str(exc)
        warnings.append(f"Yahoo 報價 {code} 抓取失敗：{last_err or '無有效日線數據'}")

    await asyncio.gather(*(_fetch_one(item) for item in stock_items))
    return result_map, warnings
