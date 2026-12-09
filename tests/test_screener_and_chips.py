from pathlib import Path

import httpx
import pytest
import respx

from app.db import Database
from app.fetchers.http_client import AsyncHttpClient
from app.fetchers.screener import (
    evaluate_screener_candidates,
    fetch_tpex_daily_chips,
    fetch_tpex_volume,
    fetch_twse_daily_chips,
    fetch_twse_volume,
)
from app.services.chip_metrics import (
    compute_recent_5d_market_trend,
    compute_stock_chip_metrics,
    ensure_institutional_cache,
)


def test_evaluate_screener_candidates_filters_and_sorts():
    volume_map = {
        "3711": {"name": "日月光投控", "volume_lots": 10000, "market": "上市"},
        "2890": {"name": "永豐金", "volume_lots": 20000, "market": "上市"},
        "6271": {"name": "同欣電", "volume_lots": 5000, "market": "上市"},
        "0050": {"name": "台灣50", "volume_lots": 50000, "market": "上市"},
        "9999": {"name": "小量股", "volume_lots": 300, "market": "上櫃"},
        "3105": {"name": "穩懋", "volume_lots": 4000, "market": "上櫃"},
    }
    twse_chips = {
        "3711": {"itc_lots": 1024, "foreign_lots": -2507, "dealer_lots": 0},
        "2890": {"itc_lots": 11378, "foreign_lots": -19001, "dealer_lots": 0},
        "6271": {"itc_lots": 1000, "foreign_lots": 0, "dealer_lots": 0},
        "0050": {"itc_lots": 10000, "foreign_lots": 0, "dealer_lots": 0},
    }
    tpex_chips = {
        "9999": {"itc_lots": 200, "foreign_lots": 0, "dealer_lots": 0},
        "3105": {"itc_lots": 414, "foreign_lots": -968, "dealer_lots": 0},
    }
    res = evaluate_screener_candidates(twse_chips, tpex_chips, volume_map, core_codes={"6271"})
    assert [r["code"] for r in res] == ["2890", "3711", "3105"]
    assert res[0]["ratio_pct"] == 56.89
    assert res[0]["rank"] == 1


@pytest.mark.asyncio
async def test_twse_tpex_volume_and_chip_parsers():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&date=20261204&type=ALLBUT0999").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "tables": [{
                    "fields": ["證券代號", "證券名稱", "成交股數"],
                    "data": [["6271", "同欣電", "5,000,000"]],
                }],
            })
        )
        respx.get(url__startswith="https://www.tpex.org.tw/www/zh-tw/afterTrading/otc").mock(
            return_value=httpx.Response(200, json={
                "tables": [{"data": [["3105", "穩懋", "0", "0", "0", "0", "0", "4,000,000"]]}]
            })
        )
        respx.get("https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date=20261204&selectType=ALLBUT0999").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "data": [["6271", "同欣電", "0", "0", "-283,000", "0", "0", "0", "0", "0", "500,000", "10,000"]],
            })
        )
        tpex_row = ["3105", "穩懋"] + ["0"] * 22
        tpex_row[10] = "-968,000"
        tpex_row[13] = "414,000"
        tpex_row[22] = "20,000"
        respx.get(url__startswith="https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade").mock(
            return_value=httpx.Response(200, json={"tables": [{"data": [tpex_row]}]})
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            tw_vol = await fetch_twse_volume(client, "20261204")
            tp_vol = await fetch_tpex_volume(client, "20261204")
            tw_chips = await fetch_twse_daily_chips(client, "20261204")
            tp_chips = await fetch_tpex_daily_chips(client, "20261204")

    assert tw_vol["6271"]["volume_lots"] == 5000
    assert tp_vol["3105"]["volume_lots"] == 4000
    assert tw_chips["6271"] == {"foreign_lots": -283, "itc_lots": 500, "dealer_lots": 10}
    assert tp_chips["3105"] == {"foreign_lots": -968, "itc_lots": 414, "dealer_lots": 20}


def test_compute_stock_chip_metrics_long_streak_beyond_8_days():
    history = [
        {"trade_date": f"2026-12-{15 - i:02d}", "foreign_lots": -10, "itc_lots": 100, "dealer_lots": 5}
        for i in range(12)
    ]
    metrics = compute_stock_chip_metrics(history, today_volume_lots=1000, total_issued_lots=50000)
    assert metrics["itc_consecutive_days"] == 12
    assert metrics["itc_5d_cumulative_lots"] == 500
    assert metrics["itc_volume_ratio_pct"] == 10.0
    assert metrics["itc_5d_capital_ratio_pct"] == 1.0
    assert len(metrics["recent_5d_log"]) == 5

    metrics_no_cap = compute_stock_chip_metrics(history, today_volume_lots=1000, total_issued_lots=0)
    assert metrics_no_cap["itc_5d_capital_ratio_pct"] == "[數據未提供]"


@pytest.mark.asyncio
async def test_cache_does_not_mark_503_as_closed_and_reuses_cached_days(tmp_path: Path):
    db = Database(tmp_path / "cache.db")
    db.init_schema()
    db.mark_fetch_calendar("2026-12-03", "TWSE", "open")
    db.mark_fetch_calendar("2026-12-03", "TPEx", "open")

    with respx.mock:
        respx.get(url__regex=r".*T86.*20261202.*").mock(return_value=httpx.Response(503))
        respx.get(url__regex=r".*dailyTrade.*2026%2F12%2F02.*").mock(
            return_value=httpx.Response(200, json={"tables": [{"data": []}]})
        )
        respx.get(url__regex=r".*T86.*20261201.*").mock(return_value=httpx.Response(503))
        respx.get(url__regex=r".*dailyTrade.*2026%2F12%2F01.*").mock(
            return_value=httpx.Response(200, json={"tables": [{"data": []}]})
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            warnings = await ensure_institutional_cache(
                db,
                client,
                "20261204",
                lookback_trading_days=3,
                today_twse_chips={"6271": {"foreign_lots": 1, "itc_lots": 2, "dealer_lots": 0}},
                today_tpex_chips={"3105": {"foreign_lots": 1, "itc_lots": 2, "dealer_lots": 0}},
                max_calendar_scan_days=5,
            )
    assert db.get_fetch_calendar_status("2026-12-04", "TWSE") == "open"
    assert db.get_fetch_calendar_status("2026-12-02", "TWSE") is None
    assert db.get_fetch_calendar_status("2026-12-02", "TPEx") == "closed"
    assert len(warnings) >= 1


def test_recent_5d_market_trend_carries_forward_pending_today_margin(tmp_path: Path):
    db = Database(tmp_path / "trend.db")
    db.init_schema()
    db.upsert_market_daily_chips({
        "trade_date": "2026-12-03", "taiex_close": 42043.09, "taiex_change": 100.0,
        "twse_turnover_yi": 5000.0, "twse_foreign_yi": -34.66, "twse_itc_yi": 50.0,
        "twse_dealer_prop_yi": 0, "twse_dealer_hedge_yi": 0, "twse_total_yi": 15.34,
        "tpex_foreign_yi": -10.0, "tpex_itc_yi": 12.0, "tpex_dealer_yi": 0, "tpex_total_yi": 2.0,
        "margin_balance_yi": 4382.31, "margin_change_yi": -10.0, "est_margin_ratio_pct": 144.75,
    })
    db.upsert_market_daily_chips({
        "trade_date": "2026-12-04", "taiex_close": 40963.46, "taiex_change": -1079.63,
        "twse_turnover_yi": 8833.72, "twse_foreign_yi": -412.18, "twse_itc_yi": 74.05,
        "twse_dealer_prop_yi": 0, "twse_dealer_hedge_yi": 0, "twse_total_yi": -338.13,
        "tpex_foreign_yi": -242.70, "tpex_itc_yi": 22.24, "tpex_dealer_yi": 0, "tpex_total_yi": -220.46,
        "margin_balance_yi": None, "margin_change_yi": None, "est_margin_ratio_pct": 141.03,
    })
    trend = compute_recent_5d_market_trend(db, "2026-12-04")
    assert trend["twse_foreign_streak_days"] == -2
    assert trend["twse_itc_streak_days"] == 2
    assert trend["latest_twse_margin_data_date"] == "2026-12-03"
    assert "21:00" in trend["latest_twse_margin_status"]
    assert trend["latest_twse_margin_maintenance_ratio_pct"] == 141.03
