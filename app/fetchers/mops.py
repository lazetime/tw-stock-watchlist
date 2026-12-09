from __future__ import annotations

import asyncio
from typing import Any

from app.constants import classify_material_info_tags, to_roc_compact
from app.fetchers.fundamentals import get_flexible_field
from app.fetchers.http_client import AsyncHttpClient, FetchError


async def fetch_daily_mops(
    client: AsyncHttpClient,
    target_date_str: str,
    watch_codes: set[str],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], list[str], set[str]]:
    endpoints = [
        ("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"),
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"),
    ]
    target_roc_compact = to_roc_compact(target_date_str)
    all_rows: list[dict[str, Any]] = []
    by_code: dict[str, list[dict[str, Any]]] = {}
    warnings: list[str] = []
    failed_markets: set[str] = set()

    async def _load(market_label: str, url: str) -> None:
        try:
            data = await client.get_json(url)
            if not isinstance(data, list):
                failed_markets.add(market_label)
                warnings.append(f"{market_label} 重大訊息回傳格式異常")
                return
            for item in data:
                code = get_flexible_field(item, ["公司代號", "SecuritiesCompanyCode", "Code"])
                subject = get_flexible_field(item, ["主旨", "Subject"]).replace("\r\n", " ").replace("\n", " ")
                if not code or not subject:
                    continue
                name = get_flexible_field(item, ["公司名稱", "CompanyName", "Name"])
                speak_date = get_flexible_field(item, ["發言日期", "Date"])
                speak_time = get_flexible_field(item, ["發言時間", "Time"])
                clause = get_flexible_field(item, ["符合條款", "Clause"])
                happen_date = get_flexible_field(item, ["事實發生日", "DateOfEvent"])
                desc = (
                    get_flexible_field(item, ["說明", "Description"])
                    .replace("\r\n", " | ")
                    .replace("\n", " | ")
                )
                tags = classify_material_info_tags(subject)
                is_watched = code in watch_codes

                all_rows.append(
                    {
                        "market": market_label,
                        "speak_date": speak_date,
                        "speak_time": speak_time,
                        "code": code,
                        "name": name,
                        "is_watched": is_watched,
                        "event_tags": ",".join(tags),
                        "subject": subject,
                        "clause": clause,
                        "happen_date": happen_date,
                        "description": desc,
                    }
                )

                clean_date = speak_date.replace("/", "").replace("-", "").strip()
                is_same_day = clean_date in (target_roc_compact, target_date_str)
                if is_same_day and is_watched:
                    by_code.setdefault(code, []).append(
                        {
                            "time": speak_time,
                            "tags": tags if tags else ["一般公告"],
                            "subject": subject,
                            "clause": clause,
                            "summary_snippet": (desc[:180] + "...") if len(desc) > 180 else desc,
                        }
                    )
        except FetchError as exc:
            failed_markets.add(market_label)
            warnings.append(f"{market_label} 重大訊息抓取失敗：{exc}")

    await asyncio.gather(*(_load(m, u) for m, u in endpoints))
    # Sort watched first, then speak_time descending
    all_rows.sort(
        key=lambda r: (
            0 if r["is_watched"] else 1,
            -int(r["speak_time"] or 0) if str(r["speak_time"]).isdigit() else 0,
        )
    )
    return all_rows, by_code, warnings, failed_markets
