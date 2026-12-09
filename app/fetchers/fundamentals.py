from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

from app.constants import format_date_slash, normalize_industry_name, parse_number
from app.fetchers.http_client import AsyncHttpClient, FetchError


def get_flexible_field(obj: Any, keywords: list[str]) -> str:
    if not isinstance(obj, dict):
        return ""
    keys = list(obj.keys())
    for kw in keywords:
        kw_low = kw.lower()
        for k in keys:
            if k.strip().lower() == kw_low:
                val = obj.get(k)
                if val is not None and str(val).strip() != "":
                    return str(val).strip()
    for kw in keywords:
        kw_low = kw.lower()
        for k in keys:
            if kw_low in k.strip().lower():
                val = obj.get(k)
                if val is not None and str(val).strip() != "":
                    return str(val).strip()
    return ""


async def fetch_company_capitals(
    client: AsyncHttpClient,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    urls = [
        ("TWSE", "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"),
        ("TPEx", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"),
    ]
    capitals: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    async def _load(market: str, url: str) -> None:
        try:
            data = await client.get_json(url)
            if not isinstance(data, list):
                warnings.append(f"{market} 基本資料回傳格式非陣列")
                return
            for item in data:
                code = get_flexible_field(item, ["公司代號", "SecuritiesCompanyCode", "CompanyCode", "Code"])
                short_name = get_flexible_field(
                    item, ["公司簡稱", "CompanyAbbreviation", "Abbreviation", "公司名稱", "CompanyName", "Name"]
                )
                raw_ind = get_flexible_field(item, ["產業別", "Industry", "SecuritiesIndustryCode", "產業"])
                capital_str = get_flexible_field(item, ["實收資本額", "PaidInCapital", "Capital"])
                capital_ntd = parse_number(capital_str)
                if code and capital_ntd > 0:
                    capitals[code] = {
                        "name": short_name or code,
                        "industry": normalize_industry_name(raw_ind),
                        "issued_lots": round(capital_ntd / 10_000),
                        "capital_yi": round(capital_ntd / 100_000_000, 2),
                        "market": market,
                    }
        except FetchError as exc:
            warnings.append(f"{market} 公司基本資料抓取失敗：{exc}")

    await asyncio.gather(*(_load(m, u) for m, u in urls))
    return capitals, warnings


def _parse_pe_record(raw_pe: str, raw_yield: object, raw_pb: object) -> dict[str, Any]:
    clean_pe = str(raw_pe or "").strip()
    pe_val = parse_number(clean_pe)
    yield_val = parse_number(raw_yield)
    pb_val = parse_number(raw_pb)
    is_loss = clean_pe in ("-", "N/A", "n/a", "") or pe_val <= 0
    return {
        "has_record": True,
        "is_loss": is_loss,
        "pe": pe_val if (not is_loss and pe_val > 0) else None,
        "yield_pct": yield_val if yield_val > 0 else 0.0,
        "pb": pb_val if pb_val > 0 else None,
    }


async def _fetch_twse_pe(
    client: AsyncHttpClient, date_str: str
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date={date_str}&selectType=ALL"
    pe_map: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    try:
        res = await client.get_json(url)
        if not isinstance(res, dict) or res.get("stat") != "OK" or not isinstance(res.get("data"), list):
            warnings.append(f"上市本益比 BWIBBU_d ({date_str}) 無有效資料")
            return pe_map, warnings
        fields = [str(f).strip() for f in res.get("fields", [])]
        code_idx = next((i for i, f in enumerate(fields) if "代號" in f), 0)
        pe_idx = next((i for i, f in enumerate(fields) if "本益比" in f), 4)
        yield_idx = next((i for i, f in enumerate(fields) if "殖利率" in f), 2)
        pb_idx = next((i for i, f in enumerate(fields) if "股價淨值比" in f), 5)
        for row in res["data"]:
            if not row or code_idx >= len(row):
                continue
            code = str(row[code_idx] or "").strip()
            if not code:
                continue
            raw_pe = row[pe_idx] if pe_idx < len(row) else ""
            raw_y = row[yield_idx] if yield_idx < len(row) else 0
            raw_pb = row[pb_idx] if pb_idx < len(row) else 0
            pe_map[code] = _parse_pe_record(str(raw_pe), raw_y, raw_pb)
    except FetchError as exc:
        warnings.append(f"上市本益比 BWIBBU_d 抓取失敗：{exc}")
    return pe_map, warnings


async def _fetch_tpex_pe_openapi(client: AsyncHttpClient) -> dict[str, dict[str, Any]]:
    url = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
    data = await client.get_json(url)
    pe_map: dict[str, dict[str, Any]] = {}
    if not isinstance(data, list):
        return pe_map
    for item in data:
        code = get_flexible_field(item, ["SecuritiesCompanyCode", "公司代號", "股票代號", "Code", "代號"])
        if not code:
            continue
        raw_pe = get_flexible_field(item, ["PriceEarningRatio", "PERatio", "本益比"])
        raw_y = get_flexible_field(item, ["YieldRatio", "殖利率(%)", "殖利率", "Yield"])
        raw_pb = get_flexible_field(item, ["PriceBookRatio", "PBRatio", "股價淨值比", "淨值比"])
        pe_map[code] = _parse_pe_record(raw_pe, raw_y, raw_pb)
    return pe_map


async def _fetch_tpex_pe_qry(client: AsyncHttpClient, date_str: str) -> dict[str, dict[str, Any]]:
    slash_date = format_date_slash(date_str)
    url = (
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate"
        f"?date={quote(slash_date, safe='')}&cate=&response=json"
    )
    res = await client.get_json(url)
    pe_map: dict[str, dict[str, Any]] = {}
    if not isinstance(res, dict):
        return pe_map
    tables = res.get("tables")
    table = tables[0] if isinstance(tables, list) and tables and isinstance(tables[0], dict) else None
    rows = table.get("data", []) if table else res.get("aaData", [])
    if not isinstance(rows, list) or not rows:
        return pe_map
    fields = [str(f).strip() for f in (table.get("fields", []) if table else [])]
    code_idx = next((i for i, f in enumerate(fields) if "代號" in f), 0)
    pe_idx = next((i for i, f in enumerate(fields) if "本益比" in f), 2)
    yield_idx = next((i for i, f in enumerate(fields) if "殖利率" in f), 5)
    pb_idx = next((i for i, f in enumerate(fields) if "股價淨值比" in f or "淨值比" in f), 6)
    for row in rows:
        if not row or code_idx >= len(row):
            continue
        code = str(row[code_idx] or "").strip()
        if not code:
            continue
        raw_pe = row[pe_idx] if pe_idx < len(row) else ""
        raw_y = row[yield_idx] if yield_idx < len(row) else 0
        raw_pb = row[pb_idx] if pb_idx < len(row) else 0
        pe_map[code] = _parse_pe_record(str(raw_pe), raw_y, raw_pb)
    return pe_map


async def fetch_market_pe_ratios(
    client: AsyncHttpClient,
    date_str: str,
    is_historical: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    twse_map, warnings = await _fetch_twse_pe(client, date_str)
    tpex_map: dict[str, dict[str, Any]] = {}

    if not is_historical:
        try:
            tpex_map = await _fetch_tpex_pe_openapi(client)
            if tpex_map and not any(v.get("pe") is not None for v in tpex_map.values()):
                warnings.append("上櫃本益比 OpenAPI 欄位疑似異動（無有效 PE 數值），切換 peQryDate 備援")
                tpex_map = {}
        except FetchError as exc:
            warnings.append(f"上櫃本益比 OpenAPI 異常，切換 peQryDate 備援：{exc}")

    if not tpex_map:
        try:
            tpex_map = await _fetch_tpex_pe_qry(client, date_str)
        except FetchError as exc:
            warnings.append(f"上櫃本益比 peQryDate 抓取失敗：{exc}")
        if not tpex_map:
            warnings.append(f"上櫃本益比 ({date_str}) 無有效資料")

    merged = {**twse_map, **tpex_map}
    return merged, warnings
