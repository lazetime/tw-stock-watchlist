import httpx
import pytest
import respx

from app.fetchers.http_client import AsyncHttpClient
from app.services.gemini import GeminiError, generate_report_with_fallback
from app.services.report_renderer import (
    extract_champion_stock,
    render_email_html,
    render_line_digest,
)

SAMPLE_MD = (
    """📊 **【台股盤後雙軌觀察股量化籌碼報告】** | 日期：2026-12-04

### 1. 一分鐘盤勢定調與核心籌碼
* **大盤多空結論**：偏空

### 2. 🏆 今日「投信認養純度最高」首選標的
* **首選冠軍**：**6271 同欣電**（來源：核心觀察｜綜合評級：S 級）

### 3. 📋 觀察股橫向量化評比總表（依量化得分由高到低排序）
| 排名 | 股票代號/名稱 | 來源 | 股本 | 本益比 (同業合理性) | 收盤價 (漲跌) | 20MA 乖離率 | 投信連買 | 佔成交量比 / 5日投本比 | 外資動向 | 綜合評級 | 一句話籌碼與估值診斷 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
"""
    + "\n".join(
        f"| {i} | {6000+i} 測試股{i} | 核心觀察 | 20億 | 20 (合理) | 100 (+1%) | +5% | 5日 | 10% / 1% | +100張 | A級 | 診斷文字{i} |"
        for i in range(1, 17)
    )
    + """

### 4. ⚠️ 風險提醒、重大訊息動態與資金避雷區
* **📢 觀察股當日重大訊息掃描**：
  - 2317 鴻海：公告取得廠房。
* **🚨 技術、估值與籌碼避雷警示**：
  - 3105 穩懋：正乖離過大。
"""
)


@pytest.mark.asyncio
async def test_gemini_fallback_on_503_and_error_when_all_fail():
    with respx.mock:
        respx.get(url__startswith="https://generativelanguage.googleapis.com/v1beta/models?key=").mock(
            return_value=httpx.Response(200, json={"models": [
                {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
            ]})
        )
        respx.post(url__regex=r".*models/gemini-4-hydrogen:generateContent.*").mock(
            return_value=httpx.Response(503, text="overloaded")
        )
        respx.post(url__regex=r".*models/gemini-3.8-flash:generateContent.*").mock(
            return_value=httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": SAMPLE_MD}]}}]
            })
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            md, model = await generate_report_with_fallback(
                client, "fake-key", ["gemini-4-hydrogen", "gemini-3.8-flash"], '{"a":1}', timeout_s=5.0, retry_delay_s=0.01
            )
    assert model == "gemini-3.8-flash"
    assert "6271 同欣電" in md

    with respx.mock:
        respx.get(url__startswith="https://generativelanguage.googleapis.com/v1beta/models?key=").mock(
            return_value=httpx.Response(200, json={"models": []})
        )
        respx.post(url__regex=r".*generateContent.*").mock(
            return_value=httpx.Response(503, text="down")
        )
        async with AsyncHttpClient(base_backoff=0.01) as client:
            with pytest.raises(GeminiError):
                await generate_report_with_fallback(
                    client, "fake-key", ["gemini-4-hydrogen"], '{"a":1}', timeout_s=5.0, retry_delay_s=0.01
                )


def test_champion_extraction_3_tiers_and_renderers():
    assert extract_champion_stock(SAMPLE_MD) == "6271 同欣電"

    no_champ_line = SAMPLE_MD.replace("首選冠軍", "摘要")
    assert extract_champion_stock(no_champ_line) == "6001 測試股1"

    tier3 = extract_champion_stock("今日關注 2308 走勢", [{"code": "2308", "name": "台達電"}])
    assert tier3 == "2308 台達電"

    html = render_email_html(SAMPLE_MD, "http://127.0.0.1:8000/reports/1", model_used="gemini-4-hydrogen")
    assert "<table" in html and "#1e3a8a" in html
    assert "http://127.0.0.1:8000/reports/1" in html
    assert "gemini-4-hydrogen" in html

    digest = render_line_digest("2026-12-04", "6271 同欣電", 16, SAMPLE_MD, "http://127.0.0.1:8000/reports/1")
    assert len(digest) <= 4500
    assert "#5 6005 測試股5" in digest
    assert "#6 6006" not in digest
    assert "第 6～16 名共 11 檔評比已折疊" in digest
    assert "避雷警示" not in digest
    assert "2317 鴻海" in digest

    huge_md = SAMPLE_MD + "\n  - 2317 鴻海：" + ("超長重訊說明" * 1000)
    huge_digest = render_line_digest("2026-12-04", "6271 同欣電", 16, huge_md, "http://127.0.0.1:8000/reports/1")
    assert len(huge_digest) <= 4500
