from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.config import Settings
from app.db import Database
from app.fetchers.http_client import FetchError
from app.services.pipeline import (
    retry_ai_stage,
    retry_notify_stage,
    run_margin_backfill,
    run_postmarket_pipeline,
)


def _setup_db(tmp_path: Path) -> tuple[Database, Settings]:
    db = Database(tmp_path / "pipe.db")
    db.init_schema()
    db.upsert_core_stock("6271", name="同欣電", sort_order=1)
    db.set_setting("screener", {"min_volume_lots": 500, "min_itc_volume_ratio_pct": 8.0, "screener_limit": 8})
    db.set_setting("notifications", {"enable_gmail": True, "enable_line": True})
    db.set_setting("cache", {"chip_lookback_trading_days": 5})
    settings = Settings(gemini_api_key="test-key", db_path=str(tmp_path / "pipe.db"))
    return db, settings


@pytest.mark.asyncio
async def test_fatal_market_endpoint_aborts_before_gemini(tmp_path: Path):
    db, settings = _setup_db(tmp_path)
    with patch("app.services.pipeline.fetch_twse_market_institutional", new=AsyncMock(return_value={"foreign_yi": -10, "itc_yi": 5, "dealer_prop_yi": 0, "dealer_hedge_yi": 0, "total_inst_yi": -5})), \
         patch("app.services.pipeline.fetch_twse_index", new=AsyncMock(return_value={"taiex_close": 40000, "taiex_change": -100, "twse_turnover_yi": 5000})), \
         patch("app.services.pipeline.fetch_tpex_market_institutional", new=AsyncMock(return_value={"tpex_foreign_yi": 0, "tpex_itc_yi": 0, "tpex_dealer_yi": 0, "tpex_total_yi": 0})), \
         patch("app.services.pipeline.fetch_twse_margin", new=AsyncMock(return_value=None)), \
         patch("app.services.pipeline.fetch_twse_volume", new=AsyncMock(return_value={"6271": {"name": "同欣電", "volume_lots": 5000, "market": "上市"}})), \
         patch("app.services.pipeline.fetch_tpex_volume", new=AsyncMock(return_value={"3105": {"name": "穩懋", "volume_lots": 4000, "market": "上櫃"}})), \
         patch("app.services.pipeline.fetch_twse_daily_chips", new=AsyncMock(side_effect=FetchError("T86 down"))), \
         patch("app.services.pipeline.fetch_tpex_daily_chips", new=AsyncMock(return_value={})), \
         patch("app.services.pipeline.generate_report_with_fallback", new=AsyncMock()) as mock_gemini, \
         patch("app.services.pipeline.send_gmail_failure_alert", return_value=(True, "sent")) as mock_alert:
        res = await run_postmarket_pipeline(
            db, settings, target_date_str="20261204", is_scheduled=True, send_failure_alert=True
        )
    assert res["status"] == "failed"
    mock_gemini.assert_not_called()
    mock_alert.assert_called_once()
    assert db.get_fetch_calendar_status("2026-12-04", "TWSE") is None


@pytest.mark.asyncio
async def test_historical_backfill_mops_uncached_and_notify_default_off_and_idempotency(tmp_path: Path):
    db, settings = _setup_db(tmp_path)
    sample_md = "📊 **【台股盤後雙軌觀察股量化籌碼報告】** | 日期：2026-12-04\n### 2. 🏆 今日首選\n* **首選冠軍**：**6271 同欣電**"
    with patch("app.services.pipeline.fetch_twse_market_institutional", new=AsyncMock(return_value={"foreign_yi": -10, "itc_yi": 5, "dealer_prop_yi": 0, "dealer_hedge_yi": 0, "total_inst_yi": -5})), \
         patch("app.services.pipeline.fetch_twse_index", new=AsyncMock(return_value={"taiex_close": 40000, "taiex_change": -100, "twse_turnover_yi": 5000})), \
         patch("app.services.pipeline.fetch_tpex_market_institutional", new=AsyncMock(return_value={"tpex_foreign_yi": 0, "tpex_itc_yi": 0, "tpex_dealer_yi": 0, "tpex_total_yi": 0})), \
         patch("app.services.pipeline.fetch_twse_margin", new=AsyncMock(return_value=None)), \
         patch("app.services.pipeline.fetch_twse_volume", new=AsyncMock(return_value={"6271": {"name": "同欣電", "volume_lots": 5000, "market": "上市"}})), \
         patch("app.services.pipeline.fetch_tpex_volume", new=AsyncMock(return_value={"3105": {"name": "穩懋", "volume_lots": 4000, "market": "上櫃"}})), \
         patch("app.services.pipeline.fetch_twse_daily_chips", new=AsyncMock(return_value={"6271": {"foreign_lots": -10, "itc_lots": 500, "dealer_lots": 0}})), \
         patch("app.services.pipeline.fetch_tpex_daily_chips", new=AsyncMock(return_value={"3105": {"foreign_lots": -5, "itc_lots": 50, "dealer_lots": 0}})), \
         patch("app.services.pipeline.ensure_institutional_cache", new=AsyncMock(return_value=[])), \
         patch("app.services.pipeline.fetch_company_capitals", new=AsyncMock(return_value=({"6271": {"name": "同欣電", "industry": "半導體業", "issued_lots": 209100, "capital_yi": 20.91, "market": "TWSE"}}, []))), \
         patch("app.services.pipeline.fetch_market_pe_ratios", new=AsyncMock(return_value=({"6271": {"has_record": True, "is_loss": False, "pe": 21.31, "yield_pct": 3.0, "pb": 1.64}}, []))), \
         patch("app.services.pipeline.fetch_yahoo_stocks", new=AsyncMock(return_value=({"6271": {"market_type": "TWSE", "market_label": "上市", "name": "同欣電", "trade_date": "2026-12-04", "close_price": 218.0, "change_pct": "-3.54%", "volume_lots": 5000, "ma20_price": 197.78, "bias_20ma_pct": 10.22}}, []))), \
         patch("app.services.pipeline.generate_report_with_fallback", new=AsyncMock(return_value=(sample_md, "gemini-4-hydrogen"))) as mock_gemini, \
         patch("app.services.pipeline.send_gmail_report", return_value=(True, "sent")) as mock_gmail, \
         patch("app.services.pipeline.send_line_push", new=AsyncMock(return_value=(True, "sent"))) as mock_line:
        res = await run_postmarket_pipeline(db, settings, target_date_str="20261204")
        assert res["status"] == "ai_done"
        assert res["gmail_status"] == "skipped"
        assert res["line_status"] == "skipped"
        mock_gmail.assert_not_called()
        mock_line.assert_not_called()
        assert "歷史補跑無當日重訊快取" in res["payload_json"]

        # Retry notify stage directly
        notify_res = await retry_notify_stage(db, settings, res["id"])
        assert notify_res["status"] == "completed"
        assert mock_gmail.call_count == 1
        assert mock_line.call_count == 1

        # Retry AI stage reuses payload_json without re-fetching
        retry_res = await retry_ai_stage(db, settings, res["id"], notify=False)
        assert retry_res["status"] == "ai_done"
        assert mock_gemini.call_count == 2

        # Idempotent 17:30 scheduled run skips immediately because a completed run exists
        mock_gemini.reset_mock()
        skip_res = await run_postmarket_pipeline(db, settings, target_date_str="20261204", is_scheduled=True)
        assert skip_res["skipped"] is True
        mock_gemini.assert_not_called()


@pytest.mark.asyncio
async def test_margin_backfill_preserves_manual_ratio(tmp_path: Path):
    db, settings = _setup_db(tmp_path)
    db.upsert_market_daily_chips({
        "trade_date": "2026-12-04", "taiex_close": 40963.46, "taiex_change": -1079.63,
        "twse_turnover_yi": 8833.72, "twse_foreign_yi": -412.18, "twse_itc_yi": 74.05,
        "twse_dealer_prop_yi": 0, "twse_dealer_hedge_yi": 0, "twse_total_yi": -338.13,
        "tpex_foreign_yi": -242.70, "tpex_itc_yi": 22.24, "tpex_dealer_yi": 0, "tpex_total_yi": -220.46,
        "margin_balance_yi": None, "margin_change_yi": None, "est_margin_ratio_pct": 142.50,
        "margin_ratio_is_manual": 1,
    })
    with patch("app.services.pipeline.fetch_twse_margin", new=AsyncMock(return_value={"balance_yi": 4369.81, "change_yi": -12.50})):
        res = await run_margin_backfill(db, settings, target_date_str="20261204")
    assert res["status"] == "completed"
    row = db.get_market_chip_by_date("2026-12-04")
    assert row["margin_balance_yi"] == 4369.81
    assert row["margin_change_yi"] == -12.50
    assert row["est_margin_ratio_pct"] == 142.50
