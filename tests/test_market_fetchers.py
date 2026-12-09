import httpx
import pytest
import respx

from app.fetchers.http_client import AsyncHttpClient, FetchError
from app.fetchers.market import (
    calc_estimated_margin_ratio,
    fetch_tpex_market_institutional,
    fetch_twse_index,
    fetch_twse_margin,
    fetch_twse_market_institutional,
    parse_twse_margin_summary,
)


@pytest.mark.asyncio
async def test_bfi82u_open_and_closed_and_html_error():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate=20261204").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "data": [
                    ["自營商(自行買賣)", "0", "0", "-1,000,000,000"],
                    ["自營商(避險)", "0", "0", "-2,000,000,000"],
                    ["投信", "0", "0", "7,405,000,000"],
                    ["外資及陸資(不含外資自營商)", "0", "0", "-41,218,000,000"],
                    ["合計", "0", "0", "-36,813,000,000"],
                ],
            })
        )
        respx.get("https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate=20261205").mock(
            return_value=httpx.Response(200, json={"stat": "很抱歉，沒有符合條件的資料!"})
        )
        respx.get("https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate=20261206").mock(
            return_value=httpx.Response(200, text="<html><body>維護中</body></html>")
        )
        async with AsyncHttpClient(max_concurrency=4, base_backoff=0.01) as client:
            res = await fetch_twse_market_institutional(client, "20261204")
            assert res["foreign_yi"] == -412.18
            assert res["itc_yi"] == 74.05
            assert res["dealer_prop_yi"] == -10.0
            assert res["dealer_hedge_yi"] == -20.0
            assert res["total_inst_yi"] == -368.13
            assert await fetch_twse_market_institutional(client, "20261205") is None
            with pytest.raises(FetchError):
                await fetch_twse_market_institutional(client, "20261206")


@pytest.mark.asyncio
async def test_fmtqik_and_tpex_summary_and_margin():
    with respx.mock:
        respx.get("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date=20261204").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "data": [["115/12/04", "0", "883,372,000,000", "0", "40,963.46", "-1,079.63"]],
            })
        )
        respx.get(url__startswith="https://www.tpex.org.tw/web/stock/3insti/3insti_summary/3itrdsum_result.php").mock(
            return_value=httpx.Response(200, json={
                "tables": [{"data": [
                    ["外資及陸資(不含外資自營商)", "0", "0", "-24,200,000,000"],
                    ["外資自營商", "0", "0", "-70,000,000"],
                    ["投信", "0", "0", "2,224,000,000"],
                    ["自營商(合計)", "0", "0", "-500,000,000"],
                    ["三大法人合計", "0", "0", "-22,546,000,000"],
                ]}]
            })
        )
        respx.get("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date=20261204&selectType=MS").mock(
            return_value=httpx.Response(200, json={
                "stat": "OK",
                "tables": [{
                    "title": "信用交易統計",
                    "fields": ["項目", "買進", "賣出", "現金償還", "前日餘額", "今日餘額"],
                    "data": [["融資金額(仟元)", "1", "2", "3", "438,231,000", "436,981,000"]],
                }],
            })
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            idx = await fetch_twse_index(client, "20261204")
            assert idx == {"taiex_close": 40963.46, "taiex_change": -1079.63, "twse_turnover_yi": 8833.72}
            tpex = await fetch_tpex_market_institutional(client, "20261204")
            assert tpex["tpex_foreign_yi"] == -242.7
            assert tpex["tpex_itc_yi"] == 22.24
            assert tpex["tpex_dealer_yi"] == -5.0
            assert tpex["tpex_total_yi"] == -225.46
            margin = await fetch_twse_margin(client, "20261204")
            assert margin["balance_yi"] == 4369.81
            assert margin["change_yi"] == -12.5

    assert parse_twse_margin_summary({"stat": "NO DATA"}) is None
    assert calc_estimated_margin_ratio(42043.09, 144.75, 40963.46) == 141.03
    assert calc_estimated_margin_ratio(None, 144.75, 40963.46) is None


@pytest.mark.asyncio
async def test_http_client_retries_on_503_then_succeeds():
    with respx.mock:
        route = respx.get("https://example.test/api").mock(
            side_effect=[
                httpx.Response(503, text="busy"),
                httpx.Response(200, json={"ok": True}),
            ]
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            data = await client.get_json("https://example.test/api", retries=3)
    assert data == {"ok": True}
    assert route.call_count == 2
