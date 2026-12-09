from datetime import datetime, timedelta

import httpx
import pytest
import respx

from app.constants import TAIPEI_TZ
from app.fetchers.fundamentals import fetch_company_capitals, fetch_market_pe_ratios
from app.fetchers.http_client import AsyncHttpClient
from app.fetchers.mops import fetch_daily_mops
from app.fetchers.yahoo import fetch_yahoo_stocks
from app.services.valuation import compute_industry_avg_pe, evaluate_stock_pe_reasonableness


@pytest.mark.asyncio
async def test_company_capitals_and_tpex_pe_fallback_and_valuation():
    with respx.mock:
        respx.get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L").mock(
            return_value=httpx.Response(200, json=[
                {"公司代號": "6271", "公司簡稱": "同欣電", "產業別": "24", "實收資本額": "2091000000"},
                {"公司代號": "9901", "公司簡稱": "極端股", "產業別": "24", "實收資本額": "1000000000"},
            ])
        )
        respx.get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O").mock(
            return_value=httpx.Response(200, json=[
                {"SecuritiesCompanyCode": "8299", "CompanyAbbreviation": "群聯", "SecuritiesIndustryCode": "24", "PaidInCapital": "2214000000"},
                {"SecuritiesCompanyCode": "3105", "CompanyAbbreviation": "穩懋", "SecuritiesIndustryCode": "24", "PaidInCapital": "4239000000"},
            ])
        )
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date=20261204&selectType=ALL").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "fields": ["證券代號", "證券名稱", "殖利率(%)", "股利年度", "本益比", "股價淨值比"],
                "data": [
                    ["6271", "同欣電", "3.5", "114", "21.31", "1.64"],
                    ["9901", "極端股", "0", "114", "220.0", "5.0"],
                ],
            })
        )
        respx.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis").mock(
            return_value=httpx.Response(500)
        )
        respx.get(url__startswith="https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate").mock(
            return_value=httpx.Response(200, json={
                "tables": [{
                    "fields": ["股票代號", "名稱", "本益比", "每股股利", "股利年度", "殖利率(%)", "股價淨值比"],
                    "data": [
                        ["8299", "群聯", "18.50", "10", "114", "1.5", "3.2"],
                        ["3105", "穩懋", "N/A", "0", "114", "0", "2.1"],
                    ],
                }]
            })
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            capitals, cap_warnings = await fetch_company_capitals(client)
            pe_map, pe_warnings = await fetch_market_pe_ratios(client, "20261204", is_historical=False)

    assert not cap_warnings
    assert capitals["6271"]["industry"] == "半導體業"
    assert capitals["6271"]["capital_yi"] == 20.91
    assert capitals["8299"]["market"] == "TPEx"
    assert pe_map["6271"]["pe"] == 21.31
    assert pe_map["8299"]["pe"] == 18.50
    assert pe_map["3105"]["is_loss"] is True and pe_map["3105"]["pe"] is None

    avg_map = compute_industry_avg_pe(capitals, pe_map)
    assert avg_map["半導體業"]["avg_pe"] == round((21.31 + 18.50) / 2, 2)
    assert avg_map["半導體業"]["sample_count"] == 2

    val = evaluate_stock_pe_reasonableness(pe_map["6271"], "半導體業", {"avg_pe": 26.01, "sample_count": 50})
    assert "低估" in val["valuation_status"]
    loss_val = evaluate_stock_pe_reasonableness(pe_map["3105"], "半導體業", {"avg_pe": 26.01, "sample_count": 50})
    assert "虧損" in loss_val["stock_pe"]


@pytest.mark.asyncio
async def test_tpex_pe_openapi_primary_succeeds():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date=20261209&selectType=ALL").mock(
            return_value=httpx.Response(200, json={"stat": "OK", "fields": ["證券代號", "本益比", "殖利率(%)", "股價淨值比"], "data": []})
        )
        respx.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis").mock(
            return_value=httpx.Response(200, json=[
                {"SecuritiesCompanyCode": "8299", "PriceEarningRatio": "19.20", "YieldRatio": "2.1", "PriceBookRatio": "3.1"},
            ])
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            pe_map, warnings = await fetch_market_pe_ratios(client, "20261209", is_historical=False)
    assert pe_map["8299"]["pe"] == 19.2
    assert pe_map["8299"]["pb"] == 3.1
    assert not warnings


@pytest.mark.asyncio
async def test_tpex_pe_historical_uses_peqrydate_endpoint():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date=20261208&selectType=ALL").mock(
            return_value=httpx.Response(200, json={"stat": "OK", "fields": ["證券代號", "本益比", "殖利率(%)", "股價淨值比"], "data": []})
        )
        route = respx.get(
            "https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate?date=2026%2F12%2F08&cate=&response=json"
        ).mock(
            return_value=httpx.Response(200, json={
                "tables": [{
                    "fields": ["股票代號", "公司名稱", "本益比", "每股股利", "股利年度", "殖利率(%)", "股價淨值比", "財報年/季"],
                    "data": [
                        ["8299", "群聯", "4.80", "23.19", 114, "1.40", "3.08", "115Q3"],
                        ["6683", "雍智科技", "32.86", "9.00", 114, "1.18", "6.26", "115Q3"],
                    ],
                }]
            })
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            pe_map, warnings = await fetch_market_pe_ratios(client, "20261208", is_historical=True)

    assert route.call_count == 1
    assert pe_map["8299"]["pe"] == 4.80
    assert pe_map["6683"]["pe"] == 32.86
    assert not warnings


@pytest.mark.asyncio
async def test_yahoo_uses_known_market_and_degrades_single_failure():
    end_dt = datetime(2026, 12, 4, 13, 30, tzinfo=TAIPEI_TZ)
    timestamps = [int((end_dt - timedelta(days=20 - i)).timestamp()) for i in range(21)]
    closes = [100.0] * 20 + [110.0]
    volumes = [1_500_000] * 21

    with respx.mock:
        route_tw = respx.get(url__startswith="https://query1.finance.yahoo.com/v8/finance/chart/6271.TW").mock(
            return_value=httpx.Response(200, json={
                "chart": {"result": [{
                    "meta": {"shortName": "TONG HSING"},
                    "timestamp": timestamps,
                    "indicators": {"quote": [{"close": closes, "volume": volumes}]},
                }]}
            })
        )
        respx.get(url__startswith="https://query1.finance.yahoo.com/v8/finance/chart/8299.TWO").mock(
            return_value=httpx.Response(503)
        )
        respx.get(url__startswith="https://query1.finance.yahoo.com/v8/finance/chart/8299.TW").mock(
            return_value=httpx.Response(503)
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            price_map, warnings = await fetch_yahoo_stocks(
                client,
                [{"code": "6271", "preferred_market": "TWSE"}, {"code": "8299", "preferred_market": "TPEx"}],
                "20261204",
            )
    assert route_tw.call_count == 1
    assert price_map["6271"]["close_price"] == 110.0
    assert price_map["6271"]["ma20_price"] == 100.5
    assert price_map["6271"]["bias_20ma_pct"] == 9.45
    assert "8299" not in price_map
    assert len(warnings) >= 1


@pytest.mark.asyncio
async def test_mops_filters_strictly_by_watch_codes():
    with respx.mock:
        respx.get("https://openapi.twse.com.tw/v1/opendata/t187ap04_L").mock(
            return_value=httpx.Response(200, json=[
                {"公司代號": "2317", "公司名稱": "鴻海", "發言日期": "1151204", "發言時間": "143000", "主旨": "取得廠房", "符合條款": "20", "事實發生日": "1151204", "說明": "詳情"},
                {"公司代號": "2451", "公司名稱": "創見", "發言日期": "1151204", "發言時間": "150000", "主旨": "舊版寫死股", "符合條款": "51", "事實發生日": "1151204", "說明": "不應被標記"},
            ])
        )
        respx.get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O").mock(
            return_value=httpx.Response(200, json=[])
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            all_rows, by_code, _, failed_markets = await fetch_daily_mops(client, "20261204", watch_codes={"2317"})
    assert not failed_markets
    assert list(by_code.keys()) == ["2317"]
    by_code_watched = {r["code"]: r["is_watched"] for r in all_rows}
    assert by_code_watched["2317"] is True
    assert by_code_watched["2451"] is False
