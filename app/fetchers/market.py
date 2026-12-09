from __future__ import annotations

from typing import Any
from urllib.parse import quote

from app.constants import parse_number, to_roc_date
from app.fetchers.http_client import AsyncHttpClient


async def fetch_twse_market_institutional(
    client: AsyncHttpClient, date_str: str
) -> dict[str, float] | None:
    url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate={date_str}"
    res = await client.get_json(url)
    if not isinstance(res, dict) or res.get("stat") != "OK" or not res.get("data"):
        return None

    summary: dict[str, float] = {
        "dealer_prop_yi": 0.0,
        "dealer_hedge_yi": 0.0,
        "itc_yi": 0.0,
        "foreign_yi": 0.0,
        "total_inst_yi": 0.0,
    }
    for row in res["data"]:
        if not row or len(row) < 4:
            continue
        name = str(row[0]).strip()
        diff_yi = round(parse_number(row[3]) / 100_000_000, 2)
        if "自營商(自行買賣)" in name:
            summary["dealer_prop_yi"] = diff_yi
        elif "自營商(避險)" in name:
            summary["dealer_hedge_yi"] = diff_yi
        elif "投信" in name:
            summary["itc_yi"] = diff_yi
        elif "外資及陸資" in name:
            summary["foreign_yi"] = diff_yi
        elif "合計" in name:
            summary["total_inst_yi"] = diff_yi
    return summary


async def fetch_twse_index(
    client: AsyncHttpClient, date_str: str
) -> dict[str, float] | None:
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date={date_str}"
    res = await client.get_json(url)
    if not isinstance(res, dict) or res.get("stat") != "OK" or not res.get("data"):
        return None

    roc_date = to_roc_date(date_str)
    rows = res["data"]
    target_row = next((r for r in rows if r and str(r[0]).strip() == roc_date), rows[-1])
    if not target_row or len(target_row) < 6:
        return None
    return {
        "twse_turnover_yi": round(parse_number(target_row[2]) / 100_000_000, 2),
        "taiex_close": parse_number(target_row[4]),
        "taiex_change": parse_number(target_row[5]),
    }


async def fetch_tpex_market_institutional(
    client: AsyncHttpClient, date_str: str
) -> dict[str, float]:
    roc_date = to_roc_date(date_str)
    url = (
        "https://www.tpex.org.tw/web/stock/3insti/3insti_summary/3itrdsum_result.php"
        f"?l=zh-tw&o=json&se=EW&t=D&d={quote(roc_date, safe='')}"
    )
    res = await client.get_json(url)
    tpex_rows: list[Any] = []
    if isinstance(res, dict):
        tables = res.get("tables")
        if isinstance(tables, list) and tables and isinstance(tables[0], dict) and tables[0].get("data"):
            tpex_rows = tables[0]["data"]
        elif isinstance(res.get("aaData"), list):
            tpex_rows = res["aaData"]

    tpex_foreign = 0.0
    tpex_itc = 0.0
    tpex_dealer = 0.0
    tpex_total = 0.0
    for row in tpex_rows:
        if not row or len(row) < 4:
            continue
        label = str(row[0]).strip()
        diff_yi = round(parse_number(row[3]) / 100_000_000, 2)
        if "外資及陸資" in label or "外資自營商" in label:
            tpex_foreign += diff_yi
        elif "投信" in label:
            tpex_itc = diff_yi
        elif "自營商(合計)" in label or label == "自營商":
            tpex_dealer = diff_yi
        elif "合計" in label:
            tpex_total = diff_yi

    return {
        "tpex_foreign_yi": round(tpex_foreign, 2),
        "tpex_itc_yi": round(tpex_itc, 2),
        "tpex_dealer_yi": round(tpex_dealer, 2),
        "tpex_total_yi": round(tpex_total, 2),
    }


def parse_twse_margin_summary(margin_json: Any) -> dict[str, Any] | None:
    if not isinstance(margin_json, dict) or margin_json.get("stat") != "OK":
        return None
    tables = margin_json.get("tables")
    if not isinstance(tables, list):
        return None

    target_table = None
    amount_row = None
    for tbl in tables:
        if not isinstance(tbl, dict) or not isinstance(tbl.get("data"), list):
            continue
        for row in tbl["data"]:
            if isinstance(row, list) and row and "融資金額" in str(row[0]):
                target_table = tbl
                amount_row = row
                break
        if amount_row is not None:
            break

    if target_table is None or amount_row is None:
        return None

    fields = [str(f).strip() for f in target_table.get("fields", [])]
    prev_idx = next((i for i, f in enumerate(fields) if "前日餘額" in f), -1)
    today_idx = next((i for i, f in enumerate(fields) if "今日餘額" in f), -1)
    if prev_idx == -1:
        prev_idx = next((i for i, f in enumerate(fields) if "前日" in f), -1)
    if today_idx == -1:
        today_idx = next((i for i, f in enumerate(fields) if "今日" in f or "本日" in f), -1)
    if prev_idx == -1:
        prev_idx = 4
    if today_idx == -1:
        today_idx = 5

    if max(prev_idx, today_idx) >= len(amount_row):
        return None

    prev_k = parse_number(amount_row[prev_idx])
    today_k = parse_number(amount_row[today_idx])
    if today_k <= 0:
        return None

    balance_yi = round(today_k / 100_000, 2)
    change_yi = round((today_k - prev_k) / 100_000, 2)
    return {
        "balance_yi": balance_yi,
        "change_yi": change_yi,
        "prev_balance_k": prev_k,
        "today_balance_k": today_k,
        "table_title": target_table.get("title") or "信用交易統計",
    }


async def fetch_twse_margin(
    client: AsyncHttpClient, date_str: str
) -> dict[str, Any] | None:
    url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={date_str}&selectType=MS"
    res = await client.get_json(url)
    return parse_twse_margin_summary(res)


def calc_estimated_margin_ratio(
    prev_close: float | None,
    prev_ratio: float | None,
    today_close: float | None,
) -> float | None:
    if not prev_close or not prev_ratio or not today_close:
        return None
    if prev_close <= 0 or prev_ratio <= 0 or today_close <= 0:
        return None
    return round(prev_ratio * (today_close / prev_close), 2)
