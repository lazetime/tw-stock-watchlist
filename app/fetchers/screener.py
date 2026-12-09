from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from app.constants import format_date_slash, parse_number
from app.fetchers.http_client import AsyncHttpClient

_COMMON_STOCK_RE = re.compile(r"^[1-9][0-9]{3}$")


async def fetch_twse_volume(
    client: AsyncHttpClient, date_str: str
) -> dict[str, dict[str, Any]]:
    url = (
        f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
        f"?response=json&date={date_str}&type=ALLBUT0999"
    )
    res = await client.get_json(url)
    volume_map: dict[str, dict[str, Any]] = {}
    if not isinstance(res, dict) or res.get("stat") != "OK" or not isinstance(res.get("tables"), list):
        return volume_map

    stock_table = next(
        (
            t
            for t in res["tables"]
            if isinstance(t, dict)
            and isinstance(t.get("fields"), list)
            and "證券代號" in t["fields"]
            and "成交股數" in t["fields"]
        ),
        None,
    )
    if not stock_table or not isinstance(stock_table.get("data"), list):
        return volume_map

    for row in stock_table["data"]:
        if not row or len(row) < 3:
            continue
        code = str(row[0]).strip()
        name = str(row[1]).strip()
        vol_lots = round(parse_number(row[2]) / 1000)
        if code:
            volume_map[code] = {"name": name, "volume_lots": vol_lots, "market": "上市"}
    return volume_map


async def fetch_tpex_volume(
    client: AsyncHttpClient, date_str: str
) -> dict[str, dict[str, Any]]:
    slash_date = format_date_slash(date_str)
    url = (
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc"
        f"?date={quote(slash_date, safe='')}&type=EW&response=json"
    )
    res = await client.get_json(url)
    volume_map: dict[str, dict[str, Any]] = {}
    if not isinstance(res, dict):
        return volume_map

    tables = res.get("tables")
    rows = (
        tables[0].get("data", [])
        if isinstance(tables, list) and tables and isinstance(tables[0], dict)
        else res.get("aaData", [])
    )
    if not isinstance(rows, list):
        return volume_map

    for row in rows:
        if not row or len(row) < 8:
            continue
        code = str(row[0]).strip()
        name = str(row[1]).strip()
        vol_lots = round(parse_number(row[7]) / 1000)
        if code:
            volume_map[code] = {"name": name, "volume_lots": vol_lots, "market": "上櫃"}
    return volume_map


async def fetch_twse_daily_chips(
    client: AsyncHttpClient, date_str: str
) -> dict[str, dict[str, int]] | None:
    url = (
        f"https://www.twse.com.tw/rwd/zh/fund/T86"
        f"?response=json&date={date_str}&selectType=ALLBUT0999"
    )
    res = await client.get_json(url)
    if not isinstance(res, dict) or res.get("stat") != "OK" or not res.get("data"):
        return None

    day_map: dict[str, dict[str, int]] = {}
    for row in res["data"]:
        if not row or len(row) < 12:
            continue
        code = str(row[0]).strip()
        if not code:
            continue
        day_map[code] = {
            "foreign_lots": round(parse_number(row[4]) / 1000),
            "itc_lots": round(parse_number(row[10]) / 1000),
            "dealer_lots": round(parse_number(row[11]) / 1000),
        }
    return day_map if day_map else None


async def fetch_tpex_daily_chips(
    client: AsyncHttpClient, date_str: str
) -> dict[str, dict[str, int]] | None:
    slash_date = format_date_slash(date_str)
    url = (
        "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
        f"?type=Daily&sect=EW&date={quote(slash_date, safe='')}&id=&response=json"
    )
    res = await client.get_json(url)
    if not isinstance(res, dict):
        return None

    tables = res.get("tables")
    rows = (
        tables[0].get("data", [])
        if isinstance(tables, list) and tables and isinstance(tables[0], dict)
        else res.get("aaData", [])
    )
    if not isinstance(rows, list) or not rows:
        return None

    day_map: dict[str, dict[str, int]] = {}
    for row in rows:
        if not row or len(row) < 14:
            continue
        code = str(row[0]).strip()
        if not code:
            continue
        foreign_shares = parse_number(row[10]) if len(row) > 10 else 0.0
        if foreign_shares == 0.0 and len(row) > 7:
            foreign_shares = parse_number(row[4]) + parse_number(row[7])
        itc_shares = parse_number(row[13])
        dealer_shares = parse_number(row[22]) if len(row) > 22 else 0.0
        day_map[code] = {
            "foreign_lots": round(foreign_shares / 1000),
            "itc_lots": round(itc_shares / 1000),
            "dealer_lots": round(dealer_shares / 1000),
        }
    return day_map if day_map else None


def evaluate_screener_candidates(
    twse_chips: dict[str, dict[str, int]],
    tpex_chips: dict[str, dict[str, int]],
    volume_map: dict[str, dict[str, Any]],
    core_codes: set[str],
    min_volume_lots: int = 500,
    min_ratio_pct: float = 8.0,
    limit: int = 8,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    combined_chips = list(twse_chips.items()) + list(tpex_chips.items())

    for code, chip in combined_chips:
        if code in core_codes:
            continue
        if not _COMMON_STOCK_RE.match(code):
            continue
        itc_lots = int(chip.get("itc_lots", 0))
        if itc_lots <= 0:
            continue
        vol_info = volume_map.get(code)
        if not vol_info or int(vol_info.get("volume_lots", 0)) < min_volume_lots:
            continue
        vol_lots = int(vol_info["volume_lots"])
        ratio_pct = round((itc_lots / vol_lots) * 100, 2)
        if ratio_pct > min_ratio_pct:
            candidates.append(
                {
                    "code": code,
                    "name": vol_info.get("name", code),
                    "market": vol_info.get("market", "未知"),
                    "itc_lots": itc_lots,
                    "volume_lots": vol_lots,
                    "ratio_pct": ratio_pct,
                }
            )

    candidates.sort(key=lambda c: c["itc_lots"], reverse=True)
    top = candidates[:limit]
    for rank, item in enumerate(top, start=1):
        item["rank"] = rank
    return top
