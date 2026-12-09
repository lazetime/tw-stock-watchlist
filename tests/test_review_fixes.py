from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import app.main as app_main
from app.config import Settings
from app.db import Database
from app.fetchers.fundamentals import fetch_market_pe_ratios
from app.fetchers.http_client import AsyncHttpClient
from app.fetchers.mops import fetch_daily_mops
from app.services.pipeline import _pipeline_file_lock, run_postmarket_pipeline
from app.web.routes import _parse_ranking_table


def test_main_module_has_no_import_time_app_side_effect():
    assert not hasattr(app_main, "app")


@pytest.mark.asyncio
async def test_tpex_pe_openapi_schema_drift_falls_back_to_peqry():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date=20261209&selectType=ALL").mock(
            return_value=httpx.Response(200, json={"stat": "OK", "fields": ["證券代號", "本益比", "殖利率(%)", "股價淨值比"], "data": []})
        )
        # Schema drift: P/E key renamed to UnexpectedField -> all pe=None -> must fail over to peQry!
        respx.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis").mock(
            return_value=httpx.Response(200, json=[
                {"SecuritiesCompanyCode": "8299", "UnexpectedField": "19.20"},
                {"SecuritiesCompanyCode": "3105", "UnexpectedField": "25.10"},
            ])
        )
        respx.get(url__startswith="https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate").mock(
            return_value=httpx.Response(200, json={
                "tables": [{
                    "fields": ["股票代號", "名稱", "本益比", "每股股利", "股利年度", "殖利率(%)", "股價淨值比"],
                    "data": [["8299", "群聯", "19.20", "10", "114", "2.1", "3.1"]],
                }]
            })
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            pe_map, warnings = await fetch_market_pe_ratios(client, "20261209", is_historical=False)

    assert pe_map["8299"]["pe"] == 19.20
    assert any("peQry" in w or "欄位" in w for w in warnings)


@pytest.mark.asyncio
async def test_live_mops_outage_marks_missing_not_no_news(tmp_path: Path):
    # Verify fetch_daily_mops reports failed markets
    with respx.mock:
        respx.get("https://openapi.twse.com.tw/v1/opendata/t187ap04_L").mock(return_value=httpx.Response(503))
        respx.get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O").mock(return_value=httpx.Response(200, json=[]))
        async with AsyncHttpClient(base_backoff=0.01) as client:
            all_rows, by_code, warnings, failed_markets = await fetch_daily_mops(
                client, "20261209", watch_codes={"6271"}
            )
    assert "上市" in failed_markets
    assert "上櫃" not in failed_markets

    # End-to-end pipeline check: TWSE stock gets "[數據未提供]", NOT "無當日重大訊息"
    db = Database(tmp_path / "mops_outage.db")
    db.init_schema()
    db.upsert_core_stock("6271", name="同欣電", sort_order=1)
    db.set_setting("screener", {"min_volume_lots": 500, "min_itc_volume_ratio_pct": 8.0, "screener_limit": 8})
    db.set_setting("notifications", {"enable_gmail": False, "enable_line": False})
    db.set_setting("cache", {"chip_lookback_trading_days": 1})
    settings = Settings(gemini_api_key="test-key", db_path=str(tmp_path / "mops_outage.db"))

    with patch("app.services.pipeline.today_taipei_compact", return_value="20261209"), \
         patch("app.services.pipeline.fetch_twse_market_institutional", new=AsyncMock(return_value={"foreign_yi": 0, "itc_yi": 0, "dealer_prop_yi": 0, "dealer_hedge_yi": 0, "total_inst_yi": 0})), \
         patch("app.services.pipeline.fetch_twse_index", new=AsyncMock(return_value={"taiex_close": 40000, "taiex_change": 0, "twse_turnover_yi": 5000})), \
         patch("app.services.pipeline.fetch_tpex_market_institutional", new=AsyncMock(return_value={"tpex_foreign_yi": 0, "tpex_itc_yi": 0, "tpex_dealer_yi": 0, "tpex_total_yi": 0})), \
         patch("app.services.pipeline.fetch_twse_margin", new=AsyncMock(return_value=None)), \
         patch("app.services.pipeline.fetch_twse_volume", new=AsyncMock(return_value={"6271": {"name": "同欣電", "volume_lots": 5000, "market": "上市"}})), \
         patch("app.services.pipeline.fetch_tpex_volume", new=AsyncMock(return_value={"3105": {"name": "穩懋", "volume_lots": 4000, "market": "上櫃"}})), \
         patch("app.services.pipeline.fetch_twse_daily_chips", new=AsyncMock(return_value={"6271": {"foreign_lots": 0, "itc_lots": 100, "dealer_lots": 0}})), \
         patch("app.services.pipeline.fetch_tpex_daily_chips", new=AsyncMock(return_value={"3105": {"foreign_lots": 0, "itc_lots": 10, "dealer_lots": 0}})), \
         patch("app.services.pipeline.ensure_institutional_cache", new=AsyncMock(return_value=[])), \
         patch("app.services.pipeline.fetch_company_capitals", new=AsyncMock(return_value=({"6271": {"name": "同欣電", "industry": "半導體業", "issued_lots": 209100, "capital_yi": 20.91, "market": "TWSE"}}, []))), \
         patch("app.services.pipeline.fetch_market_pe_ratios", new=AsyncMock(return_value=({"6271": {"has_record": True, "is_loss": False, "pe": 21.0, "yield_pct": 3.0, "pb": 1.6}}, []))), \
         patch("app.services.pipeline.fetch_daily_mops", new=AsyncMock(return_value=([], {}, ["上市 重大訊息抓取失敗"], {"上市"}))), \
         patch("app.services.pipeline.fetch_yahoo_stocks", new=AsyncMock(return_value=({"6271": {"market_type": "TWSE", "market_label": "上市", "name": "同欣電", "trade_date": "2026-12-09", "close_price": 218.0, "change_pct": "0%", "volume_lots": 5000, "ma20_price": 200.0, "bias_20ma_pct": 9.0}}, []))), \
         patch("app.services.pipeline.generate_report_with_fallback", new=AsyncMock(return_value=("report", "gemini-4-hydrogen"))):
        res = await run_postmarket_pipeline(db, settings, target_date_str="20261209", notify=False)
    assert '"today_material_info": "[數據未提供]"' in res["payload_json"]


def test_parse_ranking_table_scoped_to_section_3_only():
    md = """### 1. 一分鐘盤勢定調
| 指標 | 數值 |
| :--- | :--- |
| 外資 | -412億 |

### 3. 📋 觀察股橫向量化評比總表
| 排名 | 股票代號/名稱 | 來源 | 股本 | 本益比 | 收盤價 | 20MA | 連買 | 佔比 | 外資 | 評級 | 診斷 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | 6271 同欣電 | 核心觀察 | 20億 | 21 | 218 | +10% | 5日 | 2.7% | -283 | S級 | 強 |

### 4. ⚠️ 風險提醒
| 類別 | 說明 |
| :--- | :--- |
| 避雷 | 注意 |
"""
    rows = _parse_ranking_table(md)
    assert len(rows) == 1
    assert rows[0]["stock"] == "6271 同欣電"


def test_web_api_sync_validation_lock_409_and_xss_safe_settings_html(tmp_path: Path):
    db_file = tmp_path / "api_checks.db"
    settings = Settings(db_path=str(db_file))
    app = app_main.create_app(db_path=db_file, settings=settings)
    db = app.state.db
    # Stock name containing apostrophe must not break HTML/JS
    db.upsert_core_stock("9998", name="O'Reilly \"Test\"", manual_issued_lots=0)
    failed_id = db.create_run("2026-12-04", "postmarket")
    db.update_run(failed_id, status="failed", error_message="boom")

    with TestClient(app) as client:
        # Invalid date returns 400 synchronously
        bad_date = client.post("/api/pipeline/run", json={"target_date": "not-a-date"})
        assert bad_date.status_code == 400

        # Retry AI on run without payload_json returns 400 synchronously
        bad_retry = client.post(f"/api/pipeline/retry-ai/{failed_id}", json={"notify": False})
        assert bad_retry.status_code == 400

        # Active pipeline lock returns 409 Conflict synchronously
        with _pipeline_file_lock(db_file):
            locked = client.post("/api/pipeline/run", json={"target_date": "20261204"})
            assert locked.status_code == 409

        # Settings HTML uses data-* attributes instead of raw onclick string interpolation
        html = client.get("/settings").text
        assert "onclick=\"toggleStock(" not in html
        assert "data-toggle-stock" in html


def test_csv_import_handles_timestamps_roc_dates_and_garbage_rows(tmp_path: Path):
    db = Database(tmp_path / "csv.db")
    db.init_schema()
    csv_text = (
        "交易日期,加權指數,漲跌點數,上市成交金額(億),上市外資(億),上市投信(億),"
        "上市自營-自行(億),上市自營-避險(億),上市法人合計(億),上櫃外資(億),上櫃投信(億),"
        "上櫃自營商(億),上櫃法人合計(億),上市融資餘額(億),上市融資增減(億),大盤融資維持率(%),系統寫入時間\n"
        "2026-12-04 00:00:00,40963.46,-1079.63,8833.72,-412.18,74.05,0,0,-338.13,-242.70,22.24,0,-220.46,4369.81,-12.5,141.03,2026-12-04 21:00:00\n"
        "115/12/03,42043.09,100.0,5000.0,10,20,0,0,30,5,5,0,10,4382.31,5.0,144.75,2026-12-03 21:00:00\n"
        "備註/說明/非日期列,foo,bar\n"
    )
    imported = db.import_market_chips_csv(csv_text)
    assert imported == 2
    assert db.get_market_chip_by_date("2026-12-04")["taiex_close"] == 40963.46
    assert db.get_market_chip_by_date("2026-12-03")["taiex_close"] == 42043.09
