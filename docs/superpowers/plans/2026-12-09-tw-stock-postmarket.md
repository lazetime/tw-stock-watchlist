# 台股盤後雙軌量化分析系統 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rewrite the legacy Google Apps Script Taiwan stock post-market system (`script.gas`) into a zero-timeout local Python FastAPI + SQLite + interactive Web UI application with Gmail HTML and LINE single-message digest notifications and macOS `launchd` scheduling.

**Architecture:** A modular async Python backend (`httpx` + `sqlite3` WAL + `FastAPI` + `Jinja2`) separates external market fetchers, quantitative calculation services, Gemini AI reporting with multi-model fallback, dual-channel notification (`smtplib` Gmail + LINE Push API), and an interactive 5-tab Web UI. Historical TWSE/TPEx per-stock institutional data is cached per trading day in SQLite so daily runs fetch only today's files, eliminating GAS timeout failures and removing the legacy 8-day streak cap.

**Tech Stack:** Python 3.11+ (tested on local Python 3.15.2 `.venv`), FastAPI, Uvicorn, httpx, Jinja2, Pydantic v2 (`pydantic-settings`), PyYAML, SQLite (stdlib `sqlite3`, WAL mode), Chart.js (Web UI), pytest + pytest-asyncio + respx, macOS `launchd`.

**Spec:** [docs/superpowers/specs/2026-12-09-tw-stock-postmarket-design.md](file:///Users/jamesxu/Projects/%E5%8F%B0%E8%82%A1%E8%87%AA%E9%81%B8%E7%9B%A4%E5%BE%8C/docs/superpowers/specs/2026-12-09-tw-stock-postmarket-design.md)

## Global Constraints

- **Python & Runtime:** Python 3.11+ inside project-local `.venv`, running on macOS (`127.0.0.1:8000` default). Zero Node.js build chain for the Web UI.
- **Timezone:** All trading-date checks, ROC calendar conversions (`year - 1911`), and timestamps use `Asia/Taipei` (`ZoneInfo("Asia/Taipei")`).
- **Scope Exclusions:** No Google Sheets / GAS integration, no Telegram integration, no intraday (09:00–13:30) LINE MOPS alerts.
- **Data Integrity (Anti-Hallucination):** Never fabricate or zero-fill missing data; missing metrics must serialize as `"[數據未提供]"` (or `"[數據未提供（歷史補跑無當日重訊快取）]"` for uncached historical MOPS) and record a warning in `warnings_json`.
- **Secrets:** All credentials (`GEMINI_API_KEY`, `GMAIL_SENDER`, `GMAIL_APP_PASSWORD`, `GMAIL_RECIPIENT`, `LINE_CHANNEL_ACCESS_TOKEN`, `LINE_USER_ID`) load strictly from `.env` (gitignored).
- **LINE Quota Guard:** Post-market LINE notification must remain a single Push API message `<= 4500` characters; unattended failure alerts use Gmail only.
- **External API Politeness:** Bounded concurrency via `asyncio.Semaphore`, explicit timeouts, `User-Agent: Mozilla/5.0`, exponential backoff on 429/5xx/timeout, and SQLite caching of past trading days.

## Review Focus

1. **Exchange HTML maintenance page or HTTP 429/503 under congestion:** TWSE/TPEx occasionally return HTML with HTTP 200 or 503; fetchers must handle `JSONDecodeError` cleanly, retry transient errors, and never mark failed fetches as `closed` in `market_fetch_calendar`. *(Pinned in Tasks 2 & 3)*
2. **TPEx P/E OpenAPI empty/schema drift & extreme/loss P/E values:** Fallback from `tpex_mainboard_peratio_analysis` to `peQry` must seamlessly populate OTC P/E, treat `"-"`/`"N/A"`/`<= 0` as loss (`N/A`), and exclude loss & `PE > 150` from industry averages. *(Pinned in Task 4)*
3. **17:00 pending `MI_MARGN` vs. 21:00 backfill & manual margin ratio anchor:** At 17:00 missing margin data must roll forward the latest valid prior trading day with a pending note; 21:00 backfill must fill balance/change while preserving any user-calibrated `margin_ratio_is_manual = 1` value. *(Pinned in Tasks 3 & 7)*
4. **Historical date backfill MOPS distinction & 17:30 idempotent retry:** Backfilling an uncached past date must emit `"[數據未提供（歷史補跑無當日重訊快取）]"` (never `"無當日重大訊息"`) and default notifications to off; a 17:30 `launchd` run after a completed 17:00 run must skip immediately without calling Gemini or LINE. *(Pinned in Task 7)*
5. **Malformed Gemini output & overlong LINE digest:** If Gemini omits the `首選冠軍` line, 3-tier `extract_champion_stock` must recover rank 1 from the markdown table; if 16 stocks + long MOPS text exceed 4,500 chars, `render_line_digest` must fold ranks 6+ and truncate safely under 4,500 chars. *(Pinned in Tasks 5 & 6)*

---

## File Map

- `pyproject.toml`, `.gitignore`, `.env.example`, `config/default_config.yaml` — Project metadata, dependencies, env template, initial editable config.
- `app/constants.py` — `TAIWAN_INDUSTRY_CODE_MAP` (01–38), date/number helpers, MOPS tag classifier, Gemini system prompt.
- `app/config.py` — `Settings` (`pydantic-settings`) + YAML default loader.
- `app/db.py` — SQLite WAL connection, schema creation for 8 tables, seeding, repository methods, CSV import.
- `app/fetchers/http_client.py` — Shared `AsyncHttpClient` with semaphore, timeouts, retry/backoff.
- `app/fetchers/market.py` — TWSE `BFI82U`, `FMTQIK`, `MI_MARGN`, TPEx `3itrdsum_result.php`, margin ratio estimation.
- `app/fetchers/screener.py` — TWSE `MI_INDEX` / `T86`, TPEx `otc` / `dailyTrade`, candidate screening.
- `app/fetchers/fundamentals.py` — Company capital/industry OpenAPI, TWSE `BWIBBU_d`, TPEx dual-source P/E.
- `app/fetchers/mops.py` — TWSE/TPEx daily MOPS OpenAPI fetching and watch-set filtering.
- `app/fetchers/yahoo.py` — Yahoo Finance 45d daily OHLCV, 20MA & bias% calculation (market-aware 16-call optimization).
- `app/services/chip_metrics.py` — SQLite institutional cache warm-up/fill, per-stock chip metrics, 5-day market trend.
- `app/services/valuation.py` — Industry average P/E calculation and stock P/E reasonableness classification.
- `app/services/gemini.py` — Dynamic model discovery, multi-model fallback, 120s timeout, 429/503 backoff.
- `app/services/report_renderer.py` — 3-tier champion extraction, Gmail HTML renderer, LINE 4,500-char digest renderer.
- `app/services/notifier.py` — Gmail SMTP (`SSL 465`) report & failure alert sender, LINE Push sender, channel tester.
- `app/services/pipeline.py` — Unified post-market pipeline (checkpoints, lock, fatal/degradable contract, historical backfill), AI/notify retry, 21:00 margin backfill.
- `app/main.py`, `app/web/routes.py`, `app/web/templates/*.html`, `app/web/static/*` — FastAPI app, REST APIs, and 5-tab Web UI.
- `app/scheduler/launchd.py` — macOS LaunchAgent `.plist` generator, installer, status checker, uninstaller.
- `app/cli.py`, `README.md` — CLI entrypoint shared by `launchd` and manual runs, setup documentation.

---

### Task 1: Project Scaffolding, Constants, Config & SQLite Data Layer

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `config/default_config.yaml`
- Create: `app/__init__.py`, `app/constants.py`, `app/config.py`, `app/db.py`
- Test: `tests/test_db_and_config.py`

**Interfaces:**
- Consumes: none (foundation task)
- Produces:
  - `app/constants.py`: `TAIWAN_INDUSTRY_CODE_MAP: dict[str, str]`, `normalize_industry_name(raw: str | None) -> str`, `parse_number(val: object) -> float`, `format_date_hyphen(yyyymmdd: str) -> str`, `to_roc_date(yyyymmdd: str) -> str`, `to_roc_compact(yyyymmdd: str) -> str`, `classify_material_info_tags(subject: str) -> list[str]`, `GEMINI_SYSTEM_INSTRUCTION: str`, `TAIPEI_TZ: ZoneInfo`
  - `app/config.py`: `Settings(BaseSettings)` (`gemini_api_key`, `gemini_primary_models`, `gmail_sender`, `gmail_app_password`, `gmail_recipient`, `line_channel_access_token`, `line_user_id`, `app_host`, `app_port`, `app_base_url`, `db_path`, `default_config_path`), `get_settings() -> Settings`, `load_default_yaml(path: Path) -> dict`
  - `app/db.py`: `Database(db_path: str | Path)` with `init_schema()`, `seed_from_yaml(config_dict: dict)`, `get_core_watchlist(enabled_only: bool = True) -> list[dict]`, `upsert_core_stock(code: str, name: str = "", manual_issued_lots: int = 0, sort_order: int | None = None, enabled: bool = True)`, `delete_core_stock(code: str)`, `reorder_core_watchlist(codes: list[str])`, `get_setting(key: str, default: object = None) -> object`, `set_setting(key: str, value: object)`, `upsert_market_daily_chips(row: dict)`, `get_market_daily_chips(limit: int = 60, up_to_date: str | None = None) -> list[dict]`, `get_market_chip_by_date(trade_date: str) -> dict | None`, `update_margin_fields(trade_date: str, balance_yi: float, change_yi: float, est_ratio: float | None, is_manual: bool = False)`, `import_market_chips_csv(csv_text: str) -> int`, `save_institutional_day(trade_date: str, market: str, rows: list[dict])`, `mark_fetch_calendar(trade_date: str, market: str, status: str)`, `get_fetch_calendar_status(trade_date: str, market: str) -> str | None`, `get_stock_institutional_history(market: str, code: str, up_to_date: str, limit: int = 40) -> list[dict]`, `replace_mops_for_date(trade_date: str, rows: list[dict])`, `get_mops_for_date(trade_date: str, watched_only: bool = False, tag: str | None = None, keyword: str | None = None) -> list[dict]`, `has_mops_for_date(trade_date: str) -> bool`, `replace_screener_results(trade_date: str, rows: list[dict])`, `get_screener_results(trade_date: str) -> list[dict]`, `create_run(trade_date: str, run_type: str) -> int`, `update_run(run_id: int, **fields)`, `get_run(run_id: int) -> dict | None`, `get_latest_run(run_type: str | None = None, status: str | None = None) -> dict | None`, `list_runs(limit: int = 50) -> list[dict]`, `has_completed_postmarket_run(trade_date: str) -> bool`

- [ ] **Step 1: Initialize git repo (if needed), `.venv`, and project config files**

Create `pyproject.toml` (dependencies: `fastapi`, `uvicorn[standard]`, `httpx`, `jinja2`, `python-multipart`, `pydantic-settings`, `pyyaml`; dev: `pytest`, `pytest-asyncio`, `respx`), `.gitignore` (ignoring `.venv/`, `.env`, `data/*.db*`, `logs/`, `__pycache__/`, `.pytest_cache/`), `.env.example`, and `config/default_config.yaml` (initial core watchlist: `6271, 2308, 2383, 3583, 8299, 2317, 3081, 6683`; screener: `min_volume_lots: 500`, `min_itc_volume_ratio_pct: 8.0`, `screener_limit: 8`; notifications: `enable_gmail: true`, `enable_line: true`; `chip_lookback_trading_days: 25`).

Run:
```bash
git status || git init
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```
Expected: `.venv` created and all packages installed cleanly (exit 0).

- [ ] **Step 2: Write the failing tests in `tests/test_db_and_config.py`**

```python
from pathlib import Path
from app.constants import (
    normalize_industry_name, parse_number, format_date_hyphen,
    to_roc_date, to_roc_compact, classify_material_info_tags,
    GEMINI_SYSTEM_INSTRUCTION,
)
from app.config import load_default_yaml
from app.db import Database


def test_constants_parity():
    assert normalize_industry_name("24") == "半導體業"
    assert normalize_industry_name("5") == "電機機械"
    assert normalize_industry_name("") == "其他業"
    assert normalize_industry_name("自訂產業") == "自訂產業"
    assert parse_number("+1,234.56") == 1234.56
    assert parse_number("-") == 0.0
    assert format_date_hyphen("20261204") == "2026-12-04"
    assert to_roc_date("20261204") == "115/12/04"
    assert to_roc_compact("20261204") == "1151204"
    assert "法說會" in classify_material_info_tags("本公司受邀參加凱基證券法人說明會")
    assert "現增/籌資稀釋警戒" in classify_material_info_tags("公告發行國內第三次可轉債")
    assert "投信認養純度最高" in GEMINI_SYSTEM_INSTRUCTION


def test_db_schema_seed_and_crud(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.init_schema()
    cfg = load_default_yaml(Path("config/default_config.yaml"))
    db.seed_from_yaml(cfg)

    core = db.get_core_watchlist()
    assert len(core) == 8
    assert core[0]["code"] == "6271"
    assert db.get_setting("screener")["min_volume_lots"] == 500

    # Idempotent re-seed does not duplicate or overwrite edited entries
    db.upsert_core_stock("6271", name="同欣電", manual_issued_lots=209100)
    db.seed_from_yaml(cfg)
    core_after = {r["code"]: r for r in db.get_core_watchlist()}
    assert core_after["6271"]["manual_issued_lots"] == 209100

    # Institutional cache & calendar
    db.save_institutional_day("2026-12-04", "TWSE", [
        {"code": "6271", "foreign_lots": -283, "itc_lots": 500, "dealer_lots": 10},
    ])
    db.mark_fetch_calendar("2026-12-04", "TWSE", "open")
    assert db.get_fetch_calendar_status("2026-12-04", "TWSE") == "open"
    hist = db.get_stock_institutional_history("TWSE", "6271", "2026-12-04")
    assert hist == [{"trade_date": "2026-12-04", "foreign_lots": -283, "itc_lots": 500, "dealer_lots": 10}]


def test_market_chips_csv_import_and_manual_margin_flag(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.init_schema()
    csv_text = (
        "交易日期,加權指數,漲跌點數,上市成交金額(億),上市外資(億),上市投信(億),"
        "上市自營-自行(億),上市自營-避險(億),上市法人合計(億),上櫃外資(億),上櫃投信(億),"
        "上櫃自營商(億),上櫃法人合計(億),上市融資餘額(億),上市融資增減(億),大盤融資維持率(%),系統寫入時間\n"
        "2026-12-04,40963.46,-1079.63,8833.72,-412.18,74.05,-10.0,-20.0,-368.13,-242.70,22.24,-5.0,-225.46,4369.81,-12.50,141.03,2026-12-04 21:05:00\n"
    )
    imported = db.import_market_chips_csv(csv_text)
    assert imported == 1
    row = db.get_market_chip_by_date("2026-12-04")
    assert row["taiex_close"] == 40963.46
    assert row["est_margin_ratio_pct"] == 141.03
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_db_and_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app'`

- [ ] **Step 4: Implement `app/constants.py`, `app/config.py`, and `app/db.py`**

- Copy `TAIWAN_INDUSTRY_CODE_MAP` (01–38), 7-regex `classify_material_info_tags`, and the exact `GEMINI_SYSTEM_INSTRUCTION` verbatim from `script.gas` into `app/constants.py`.
- Implement `Settings` in `app/config.py` using `pydantic_settings.BaseSettings` (`env_file=".env"`, `extra="ignore"`).
- Implement `Database` in `app/db.py` with WAL mode (`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`), all 8 tables from Spec Section 5.3, idempotent `seed_from_yaml` (only seeds `watchlist_core` if empty and missing keys in `app_settings`), and full CRUD/import methods.

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_db_and_config.py -v`
Expected: 3 passed.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore .env.example config/default_config.yaml app/__init__.py app/constants.py app/config.py app/db.py tests/test_db_and_config.py
git commit -m "feat: scaffold project config, constants, and SQLite data layer"
```

---

### Task 2: Async HTTP Client & Market Macro Fetchers

**Files:**
- Create: `app/fetchers/__init__.py`, `app/fetchers/http_client.py`, `app/fetchers/market.py`
- Test: `tests/test_market_fetchers.py`

**Interfaces:**
- Consumes: `app/constants.py` (`parse_number`, `to_roc_date`)
- Produces:
  - `app/fetchers/http_client.py`: `class FetchError(Exception)`, `class AsyncHttpClient` (async context manager; `get_json(url: str, timeout: float = 20.0, retries: int = 3) -> dict | list`, `post_json(url: str, json_body: dict, headers: dict | None = None, timeout: float = 30.0, retries: int = 3) -> tuple[int, dict | str]`)
  - `app/fetchers/market.py`: `fetch_twse_market_institutional(client: AsyncHttpClient, date_str: str) -> dict | None`, `fetch_twse_index(client: AsyncHttpClient, date_str: str) -> dict | None`, `fetch_tpex_market_institutional(client: AsyncHttpClient, date_str: str) -> dict | None`, `parse_twse_margin_summary(margin_json: dict) -> dict | None`, `fetch_twse_margin(client: AsyncHttpClient, date_str: str) -> dict | None`, `calc_estimated_margin_ratio(prev_close: float | None, prev_ratio: float | None, today_close: float | None) -> float | None`

- [ ] **Step 1: Write the failing tests in `tests/test_market_fetchers.py`**

```python
import httpx
import pytest
import respx
from app.fetchers.http_client import AsyncHttpClient, FetchError
from app.fetchers.market import (
    fetch_twse_market_institutional,
    fetch_twse_index,
    fetch_tpex_market_institutional,
    parse_twse_margin_summary,
    calc_estimated_margin_ratio,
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
        async with AsyncHttpClient(base_backoff=0.01) as client:
            idx = await fetch_twse_index(client, "20261204")
            assert idx == {"taiex_close": 40963.46, "taiex_change": -1079.63, "twse_turnover_yi": 8833.72}
            tpex = await fetch_tpex_market_institutional(client, "20261204")
            assert tpex["tpex_foreign_yi"] == -242.7
            assert tpex["tpex_itc_yi"] == 22.24

    parsed = parse_twse_margin_summary({
        "stat": "OK",
        "tables": [{
            "title": "信用交易統計",
            "fields": ["項目", "買進", "賣出", "現金償還", "前日餘額", "今日餘額"],
            "data": [["融資金額(仟元)", "1", "2", "3", "438,231,000", "436,981,000"]],
        }],
    })
    assert parsed["balance_yi"] == 4369.81
    assert parsed["change_yi"] == -12.5
    assert calc_estimated_margin_ratio(42043.09, 144.75, 40963.46) == 141.03
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_market_fetchers.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/fetchers/http_client.py` and `app/fetchers/market.py`**

- In `http_client.py`: wrap `httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True)` with `asyncio.Semaphore(max_concurrency)`. Retry on `httpx.TimeoutException`, `httpx.TransportError`, HTTP `429`, and `5xx` with exponential backoff (`base_backoff * 2**(attempt-1)`). Raise `FetchError` on exhausted retries or non-JSON responses (`JSONDecodeError`) so HTML maintenance pages are never silently confused with closed trading days (Review Focus #1).
- In `market.py`: implement exact field/unit math from `script.gas` (`BFI82U`, `FMTQIK`, `3itrdsum_result.php` supporting both `tables[0].data` and `aaData`, `parse_twse_margin_summary` with dynamic header matching, `calc_estimated_margin_ratio`). For `BFI82U`, return `None` only when JSON is valid and `stat != "OK"` or `data` is empty; let `FetchError` propagate on transport/HTML error.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_market_fetchers.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add app/fetchers/__init__.py app/fetchers/http_client.py app/fetchers/market.py tests/test_market_fetchers.py
git commit -m "feat: add async HTTP client with retry and market macro fetchers"
```

---

### Task 3: Full-Market Screener & Institutional Chip Cache Service

**Files:**
- Create: `app/fetchers/screener.py`, `app/services/__init__.py`, `app/services/chip_metrics.py`
- Test: `tests/test_screener_and_chips.py`

**Interfaces:**
- Consumes: `app/fetchers/http_client.py` (`AsyncHttpClient`, `FetchError`), `app/db.py` (`Database`), `app/constants.py` (`parse_number`, `format_date_hyphen`, `TAIPEI_TZ`)
- Produces:
  - `app/fetchers/screener.py`: `fetch_twse_volume(client: AsyncHttpClient, date_str: str) -> dict[str, dict]`, `fetch_tpex_volume(client: AsyncHttpClient, date_str: str) -> dict[str, dict]`, `fetch_twse_daily_chips(client: AsyncHttpClient, date_str: str) -> dict[str, dict] | None`, `fetch_tpex_daily_chips(client: AsyncHttpClient, date_str: str) -> dict[str, dict] | None`, `evaluate_screener_candidates(twse_chips: dict[str, dict], tpex_chips: dict[str, dict], volume_map: dict[str, dict], core_codes: set[str], min_volume_lots: int = 500, min_ratio_pct: float = 8.0, limit: int = 8) -> list[dict]`
  - `app/services/chip_metrics.py`: `ensure_institutional_cache(db: Database, client: AsyncHttpClient, target_date_str: str, lookback_trading_days: int = 25, today_twse_chips: dict | None = None, today_tpex_chips: dict | None = None) -> list[str]` (returns warnings list), `compute_stock_chip_metrics(history_desc: list[dict], today_volume_lots: int, total_issued_lots: int) -> dict | None`, `compute_recent_5d_market_trend(db: Database, up_to_date_hyphen: str) -> dict | str`

- [ ] **Step 1: Write the failing tests in `tests/test_screener_and_chips.py`**

```python
from pathlib import Path
import httpx
import pytest
import respx
from app.db import Database
from app.fetchers.http_client import AsyncHttpClient
from app.fetchers.screener import evaluate_screener_candidates
from app.services.chip_metrics import (
    ensure_institutional_cache,
    compute_stock_chip_metrics,
    compute_recent_5d_market_trend,
)


def test_evaluate_screener_candidates_filters_and_sorts():
    volume_map = {
        "3711": {"name": "日月光投控", "volume_lots": 10000, "market": "上市"},
        "2890": {"name": "永豐金", "volume_lots": 20000, "market": "上市"},
        "6271": {"name": "同欣電", "volume_lots": 5000, "market": "上市"},  # core -> exclude
        "0050": {"name": "台灣50", "volume_lots": 50000, "market": "上市"},  # ETF -> exclude
        "9999": {"name": "小量股", "volume_lots": 300, "market": "上櫃"},   # < 500 lots -> exclude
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


def test_compute_stock_chip_metrics_long_streak_beyond_8_days():
    # 12 consecutive days of ITC buying proves cache breaks legacy 8-day ceiling
    history = [
        {"trade_date": f"2026-12-{15-i:02d}", "foreign_lots": -10, "itc_lots": 100, "dealer_lots": 5}
        for i in range(12)
    ]
    metrics = compute_stock_chip_metrics(history, today_volume_lots=1000, total_issued_lots=50000)
    assert metrics["itc_consecutive_days"] == 12
    assert metrics["itc_5d_cumulative_lots"] == 500
    assert metrics["itc_volume_ratio_pct"] == 10.0
    assert metrics["itc_5d_capital_ratio_pct"] == 1.0
    assert len(metrics["recent_5d_log"]) == 5

    # Missing capital -> "[數據未提供]"
    metrics_no_cap = compute_stock_chip_metrics(history, today_volume_lots=1000, total_issued_lots=0)
    assert metrics_no_cap["itc_5d_capital_ratio_pct"] == "[數據未提供]"


@pytest.mark.asyncio
async def test_cache_does_not_mark_503_as_closed_and_reuses_cached_days(tmp_path: Path):
    db = Database(tmp_path / "cache.db")
    db.init_schema()
    db.mark_fetch_calendar("2026-12-03", "TWSE", "open")
    db.mark_fetch_calendar("2026-12-03", "TPEx", "open")

    with respx.mock:
        # 2026-12-02 returns 503 -> must NOT be recorded as closed!
        respx.get(url__regex=r".*T86.*20261202.*").mock(return_value=httpx.Response(503))
        respx.get(url__regex=r".*dailyTrade.*2026%2F12%2F02.*").mock(return_value=httpx.Response(200, json={"tables": [{"data": []}]}))
        async with AsyncHttpClient(base_backoff=0.01) as client:
            warnings = await ensure_institutional_cache(
                db, client, "20261204", lookback_trading_days=2,
                today_twse_chips={"6271": {"foreign_lots": 1, "itc_lots": 2, "dealer_lots": 0}},
                today_tpex_chips={"3105": {"foreign_lots": 1, "itc_lots": 2, "dealer_lots": 0}},
            )
    assert db.get_fetch_calendar_status("2026-12-04", "TWSE") == "open"
    assert db.get_fetch_calendar_status("2026-12-02", "TWSE") is None  # 503 not falsely marked closed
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_screener_and_chips.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/fetchers/screener.py` and `app/services/chip_metrics.py`**

- `screener.py`: exact TWSE (`MI_INDEX` `ALLBUT0999`, `T86` columns `r[4]/1000`, `r[10]/1000`, `r[11]/1000`) and TPEx (`afterTrading/otc` `r[7]/1000`, `insti/dailyTrade` `r[10]` or `r[4]+r[7]`, `r[13]`, `r[22]`) parsers and `evaluate_screener_candidates`. Return `None` only when JSON is valid and empty/closed; raise `FetchError` on HTTP/JSON failure.
- `chip_metrics.py`: `ensure_institutional_cache` stores `today_twse_chips`/`today_tpex_chips` if passed, then scans prior weekdays until `lookback_trading_days` open days exist in DB for each market, skipping any date already marked `open` or `closed` in `market_fetch_calendar`. On `FetchError` for a historical date, append a warning and do NOT mark `closed` (Review Focus #1). Implement `compute_stock_chip_metrics` and `compute_recent_5d_market_trend` matching `script.gas` field names verbatim (Review Focus #3).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_screener_and_chips.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add app/fetchers/screener.py app/services/__init__.py app/services/chip_metrics.py tests/test_screener_and_chips.py
git commit -m "feat: add full-market screener and SQLite institutional chip cache"
```

---

### Task 4: Fundamentals, Valuation (TPEx P/E Fix), MOPS & Yahoo 20MA Fetchers

**Files:**
- Create: `app/fetchers/fundamentals.py`, `app/fetchers/mops.py`, `app/fetchers/yahoo.py`, `app/services/valuation.py`
- Test: `tests/test_fundamentals_mops_yahoo.py`

**Interfaces:**
- Consumes: `app/fetchers/http_client.py` (`AsyncHttpClient`), `app/constants.py` (`normalize_industry_name`, `parse_number`, `classify_material_info_tags`, `format_date_hyphen`, `to_roc_compact`, `TAIPEI_TZ`)
- Produces:
  - `app/fetchers/fundamentals.py`: `get_flexible_field(obj: dict, keywords: list[str]) -> str`, `fetch_company_capitals(client: AsyncHttpClient) -> tuple[dict[str, dict], list[str]]`, `fetch_market_pe_ratios(client: AsyncHttpClient, date_str: str) -> tuple[dict[str, dict], list[str]]`
  - `app/services/valuation.py`: `compute_industry_avg_pe(capitals_map: dict[str, dict], pe_map: dict[str, dict]) -> dict[str, dict]`, `evaluate_stock_pe_reasonableness(pe_data: dict | None, industry_name: str, industry_avg_obj: dict | None) -> dict`
  - `app/fetchers/mops.py`: `fetch_daily_mops(client: AsyncHttpClient, target_date_str: str, watch_codes: set[str]) -> tuple[list[dict], dict[str, list[dict]], list[str]]`
  - `app/fetchers/yahoo.py`: `fetch_yahoo_stocks(client: AsyncHttpClient, stock_items: list[dict], target_date_str: str) -> tuple[dict[str, dict], list[str]]` (`stock_items`: `[{"code": "6271", "preferred_market": "TWSE" | "TPEx" | None}]`)

- [ ] **Step 1: Write the failing tests in `tests/test_fundamentals_mops_yahoo.py`**

```python
import httpx
import pytest
import respx
from app.fetchers.http_client import AsyncHttpClient
from app.fetchers.fundamentals import fetch_company_capitals, fetch_market_pe_ratios
from app.services.valuation import compute_industry_avg_pe, evaluate_stock_pe_reasonableness
from app.fetchers.mops import fetch_daily_mops
from app.fetchers.yahoo import fetch_yahoo_stocks


@pytest.mark.asyncio
async def test_tpex_pe_openapi_and_peqry_fallback_and_valuation():
    with respx.mock:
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
        # Primary TPEx OpenAPI returns 500 -> must seamlessly fall back to peQry!
        respx.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis").mock(
            return_value=httpx.Response(500)
        )
        respx.get(url__startswith="https://www.tpex.org.tw/www/zh-tw/afterTrading/peQry").mock(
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
            pe_map, warnings = await fetch_market_pe_ratios(client, "20261204")

    assert pe_map["6271"]["pe"] == 21.31
    assert pe_map["8299"]["pe"] == 18.50
    assert pe_map["3105"]["is_loss"] is True and pe_map["3105"]["pe"] is None

    capitals = {
        "6271": {"industry": "半導體業"},
        "8299": {"industry": "半導體業"},
        "3105": {"industry": "半導體業"},
        "9901": {"industry": "半導體業"},  # PE 220 > 150 -> excluded from avg
    }
    avg_map = compute_industry_avg_pe(capitals, pe_map)
    assert avg_map["半導體業"]["avg_pe"] == round((21.31 + 18.50) / 2, 2)
    assert avg_map["半導體業"]["sample_count"] == 2

    val = evaluate_stock_pe_reasonableness(pe_map["6271"], "半導體業", {"avg_pe": 26.01, "sample_count": 50})
    assert "低估" in val["valuation_status"]
    loss_val = evaluate_stock_pe_reasonableness(pe_map["3105"], "半導體業", {"avg_pe": 26.01, "sample_count": 50})
    assert "虧損" in loss_val["stock_pe"]


@pytest.mark.asyncio
async def test_yahoo_uses_known_market_and_degrades_single_failure():
    timestamps = [1795000000 + i * 86400 for i in range(21)]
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
            all_rows, by_code, _ = await fetch_daily_mops(client, "20261204", watch_codes={"2317"})
    assert list(by_code.keys()) == ["2317"]
    assert all_rows[0]["is_watched"] is True
    assert all_rows[1]["is_watched"] is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_fundamentals_mops_yahoo.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `fundamentals.py`, `valuation.py`, `mops.py`, and `yahoo.py`**

- `fundamentals.py`:
  - `fetch_company_capitals`: fetch `t187ap03_L` and `mopsfin_t187ap03_O` in parallel; include `"market": "TWSE"` or `"TPEx"` on each entry so Yahoo fetcher knows `.TW` vs `.TWO` upfront.
  - `fetch_market_pe_ratios`: fetch TWSE `BWIBBU_d` + TPEx primary `https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis` (matching keys `SecuritiesCompanyCode`/`代號`, `PriceEarningRatio`/`本益比`, `YieldRatio`/`殖利率`, `PriceBookRatio`/`股價淨值比`). If primary returns empty/error or date is historical (not today), fall back to `https://www.tpex.org.tw/www/zh-tw/afterTrading/peQry?date=<YYYY/MM/DD>&cate=EW&response=json` with dynamic header matching (Review Focus #2).
- `valuation.py`: exact `compute_industry_avg_pe` (`0 < pe <= 150`) and `evaluate_stock_pe_reasonableness` thresholds (`< 0.85`, `<= 1.25`, `<= 1.60`, `> 1.60`).
- `mops.py`: fetch `t187ap04_L` & `mopsfin_t187ap04_O`, strictly tag `is_watched = code in watch_codes` (no legacy hardcoded codes), snippet truncated to 180 chars.
- `yahoo.py`: try preferred suffix (`.TW` for TWSE, `.TWO` for TPEx) first, fall back to alternate suffix only if preferred returns 404/empty; filter valid close timestamps `<= target_date_str` in `Asia/Taipei`, compute 20MA & `bias_20ma_pct`, degrade individual failures into warnings.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_fundamentals_mops_yahoo.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add app/fetchers/fundamentals.py app/fetchers/mops.py app/fetchers/yahoo.py app/services/valuation.py tests/test_fundamentals_mops_yahoo.py
git commit -m "feat: add fundamentals, TPEx dual-source PE valuation, MOPS, and Yahoo 20MA fetchers"
```

---

### Task 5: Gemini Analysis Service & Report Renderers (Gmail HTML + LINE Digest)

**Files:**
- Create: `app/services/gemini.py`, `app/services/report_renderer.py`
- Test: `tests/test_gemini_and_renderer.py`

**Interfaces:**
- Consumes: `app/fetchers/http_client.py` (`AsyncHttpClient`), `app/constants.py` (`GEMINI_SYSTEM_INSTRUCTION`)
- Produces:
  - `app/services/gemini.py`: `class GeminiError(Exception)`, `fetch_available_models(client: AsyncHttpClient, api_key: str) -> list[str]`, `generate_report_with_fallback(client: AsyncHttpClient, api_key: str, primary_models: list[str], payload_json: str, timeout_s: float = 120.0) -> tuple[str, str]` (returns `(markdown_report, model_used)`)
  - `app/services/report_renderer.py`: `extract_champion_stock(markdown_report: str, watchlist_stocks: list[dict] | None = None) -> str`, `render_email_html(markdown_report: str, report_url: str, model_used: str = "gemini-4-hydrogen") -> str`, `render_line_digest(analysis_date: str, champion_stock: str, total_count: int, markdown_report: str, report_url: str) -> str`

- [ ] **Step 1: Write the failing tests in `tests/test_gemini_and_renderer.py`**

```python
import httpx
import pytest
import respx
from app.fetchers.http_client import AsyncHttpClient
from app.services.gemini import generate_report_with_fallback
from app.services.report_renderer import (
    extract_champion_stock,
    render_email_html,
    render_line_digest,
)

SAMPLE_MD = """📊 **【台股盤後雙軌觀察股量化籌碼報告】** | 日期：2026-12-04

### 1. 一分鐘盤勢定調與核心籌碼
* **大盤多空結論**：偏空

### 2. 🏆 今日「投信認養純度最高」首選標的
* **首選冠軍**：**6271 同欣電**（來源：核心觀察｜綜合評級：S 級）

### 3. 📋 觀察股橫向量化評比總表（依量化得分由高到低排序）
| 排名 | 股票代號/名稱 | 來源 | 股本 | 本益比 (同業合理性) | 收盤價 (漲跌) | 20MA 乖離率 | 投信連買 | 佔成交量比 / 5日投本比 | 外資動向 | 綜合評級 | 一句話籌碼與估值診斷 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
""" + "\n".join(
    f"| {i} | {6000+i} 測試股{i} | 核心觀察 | 20億 | 20 (合理) | 100 (+1%) | +5% | 5日 | 10% / 1% | +100張 | A級 | 診斷文字{i} |"
    for i in range(1, 17)
) + """

### 4. ⚠️ 風險提醒、重大訊息動態與資金避雷區
* **📢 觀察股當日重大訊息掃描**：
  - 2317 鴻海：公告取得廠房。
* **🚨 技術、估值與籌碼避雷警示**：
  - 3105 穩懋：正乖離過大。
"""


@pytest.mark.asyncio
async def test_gemini_fallback_on_503():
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
                client, "fake-key", ["gemini-4-hydrogen", "gemini-3.8-flash"], '{"a":1}', timeout_s=5.0
            )
    assert model == "gemini-3.8-flash"
    assert "6271 同欣電" in md


def test_champion_extraction_3_tiers_and_renderers():
    assert extract_champion_stock(SAMPLE_MD) == "6271 同欣電"

    # Tier 2 fallback when 首選冠軍 line is missing (Review Focus #5)
    no_champ_line = SAMPLE_MD.replace("首選冠軍", "摘要")
    assert extract_champion_stock(no_champ_line) == "6001 測試股1"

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

    # Overlong MOPS text still respects <= 4500 hard cap (Review Focus #5)
    huge_md = SAMPLE_MD + "\n  - 2317 鴻海：" + ("超長重訊說明" * 1000)
    huge_digest = render_line_digest("2026-12-04", "6271 同欣電", 16, huge_md, "http://127.0.0.1:8000/reports/1")
    assert len(huge_digest) <= 4500
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_gemini_and_renderer.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/services/gemini.py` and `app/services/report_renderer.py`**

- `gemini.py`: match `script.gas` request body (`systemInstruction`, `contents` wrapping `<market_data>...</market_data>`, `generationConfig: {temperature: 0.1, maxOutputTokens: 6500}`), dynamic model ranking (`hydrogen` 12, non-lite `flash` 10, `neon`/`pro`/`argon` 7, else 4; excluding `image`/`audio`/`tts`/`live`), 120s per-request timeout, 3 retries for primary models / 2 for fallback on 429/503 with backoff.
- `report_renderer.py`: port `extractChampionStockFromReport` (3 tiers), `convertMarkdownToEmailHtml` (escaping HTML entities before applying `**bold**`, preserving exact `#1e3a8a` / `#2563eb` / `#eff6ff` visual theme, footer citing local system + `model_used` + Web UI link), and `convertMarkdownToLineDigest` (top 5 rows, fold 6+, keep Section 4 MOPS scan only, hard cap `<= 4500` chars).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_gemini_and_renderer.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add app/services/gemini.py app/services/report_renderer.py tests/test_gemini_and_renderer.py
git commit -m "feat: add Gemini multi-model fallback service and Gmail/LINE report renderers"
```

---

### Task 6: Notification Channels (Gmail SMTP + LINE Push + Failure Alert)

**Files:**
- Create: `app/services/notifier.py`
- Test: `tests/test_notifier.py`

**Interfaces:**
- Consumes: `app/config.py` (`Settings`), `app/fetchers/http_client.py` (`AsyncHttpClient`)
- Produces:
  - `app/services/notifier.py`: `send_gmail_report(settings: Settings, analysis_date: str, champion_stock: str, total_count: int, markdown_report: str, html_body: str) -> tuple[bool, str]`, `send_gmail_failure_alert(settings: Settings, trade_date: str, stage: str, error_message: str) -> tuple[bool, str]`, `send_line_push(client: AsyncHttpClient, token: str, user_id: str, message_text: str) -> tuple[bool, str]`, `test_notification_channels(settings: Settings, client: AsyncHttpClient) -> dict[str, str]`

- [ ] **Step 1: Write the failing tests in `tests/test_notifier.py`**

```python
from unittest.mock import MagicMock, patch
import httpx
import pytest
import respx
from app.config import Settings
from app.fetchers.http_client import AsyncHttpClient
from app.services.notifier import send_gmail_report, send_gmail_failure_alert, send_line_push


def test_gmail_smtp_report_and_failure_alert():
    settings = Settings(
        gmail_sender="sender@gmail.com",
        gmail_app_password="abcd efgh ijkl mnop",
        gmail_recipient="a@gmail.com, b@gmail.com",
    )
    mock_smtp = MagicMock()
    with patch("smtplib.SMTP_SSL") as smtp_cls:
        smtp_cls.return_value.__enter__.return_value = mock_smtp
        ok, status = send_gmail_report(settings, "2026-12-04", "6271 同欣電", 16, "# md", "<html>ok</html>")
        assert ok is True and status == "sent"
        mock_smtp.login.assert_called_once_with("sender@gmail.com", "abcd efgh ijkl mnop")
        assert mock_smtp.sendmail.call_args[0][1] == ["a@gmail.com", "b@gmail.com"]

        ok2, _ = send_gmail_failure_alert(settings, "2026-12-04", "fetch", "TWSE T86 503")
        assert ok2 is True


@pytest.mark.asyncio
async def test_line_push_truncates_and_handles_missing_creds():
    async with AsyncHttpClient(base_backoff=0.01) as client:
        ok_skip, status_skip = await send_line_push(client, "", "", "hello")
        assert ok_skip is False and "skipped" in status_skip

        with respx.mock:
            route = respx.post("https://api.line.me/v2/bot/message/push").mock(
                return_value=httpx.Response(200, json={})
            )
            ok, status = await send_line_push(client, "tok", "U123", "A" * 6000)
            assert ok is True and status == "sent"
            sent_payload = route.calls[0].request.content.decode("utf-8")
            assert len(sent_payload) < 5200
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_notifier.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/services/notifier.py`**

- `send_gmail_report`: builds `MIMEMultipart("alternative")` with UTF-8 plain text + HTML parts, subject `📊 [台股盤後] {analysis_date} 🏆首選：{champion_stock} (共{total_count}檔評比)`, sends via `smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30)`. Returns `(False, "skipped:missing_credentials")` when sender/password/recipient is blank; catches SMTP exceptions cleanly and returns `(False, f"failed:{e}")`.
- `send_gmail_failure_alert`: sends plain text alert email with subject `⚠️ [台股盤後異常] {trade_date} 階段 {stage} 執行失敗` via Gmail only.
- `send_line_push`: enforces `<= 4800` char safety cap, posts to `https://api.line.me/v2/bot/message/push` with `Bearer {token}`.
- `test_notification_channels`: tests Gmail + LINE independently and returns `{"gmail": ..., "line": ...}`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_notifier.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add app/services/notifier.py tests/test_notifier.py
git commit -m "feat: add Gmail SMTP and LINE Push notification channels"
```

---

### Task 7: Unified Post-Market & 21:00 Margin Backfill Pipeline

**Files:**
- Create: `app/services/pipeline.py`
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: `app/db.py` (`Database`), `app/config.py` (`Settings`), `app/fetchers/*`, `app/services/chip_metrics.py`, `app/services/valuation.py`, `app/services/gemini.py`, `app/services/report_renderer.py`, `app/services/notifier.py`
- Produces:
  - `app/services/pipeline.py`: `class PipelineAlreadyRunningError(Exception)`, `run_postmarket_pipeline(db: Database, settings: Settings, target_date_str: str | None = None, force: bool = False, notify: bool | None = None, is_scheduled: bool = False, send_failure_alert: bool = False) -> dict`, `retry_ai_stage(db: Database, settings: Settings, run_id: int, notify: bool = False) -> dict`, `retry_notify_stage(db: Database, settings: Settings, run_id: int) -> dict`, `run_margin_backfill(db: Database, settings: Settings, target_date_str: str | None = None) -> dict`

- [ ] **Step 1: Write the failing tests in `tests/test_pipeline.py`**

```python
from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest
from app.config import Settings
from app.db import Database
from app.fetchers.http_client import FetchError
from app.services.pipeline import (
    run_postmarket_pipeline,
    retry_ai_stage,
    run_margin_backfill,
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
         patch("app.services.pipeline.fetch_twse_daily_chips", new=AsyncMock(side_effect=FetchError("T86 down"))), \
         patch("app.services.pipeline.generate_report_with_fallback", new=AsyncMock()) as mock_gemini, \
         patch("app.services.pipeline.send_gmail_failure_alert", return_value=(True, "sent")) as mock_alert:
        res = await run_postmarket_pipeline(db, settings, target_date_str="20261204", is_scheduled=True, send_failure_alert=True)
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
         patch("app.services.pipeline.fetch_tpex_volume", new=AsyncMock(return_value={})), \
         patch("app.services.pipeline.fetch_twse_daily_chips", new=AsyncMock(return_value={"6271": {"foreign_lots": -10, "itc_lots": 500, "dealer_lots": 0}})), \
         patch("app.services.pipeline.fetch_tpex_daily_chips", new=AsyncMock(return_value={})), \
         patch("app.services.pipeline.ensure_institutional_cache", new=AsyncMock(return_value=[])), \
         patch("app.services.pipeline.fetch_company_capitals", new=AsyncMock(return_value=({"6271": {"name": "同欣電", "industry": "半導體業", "issued_lots": 209100, "capital_yi": 20.91, "market": "TWSE"}}, []))), \
         patch("app.services.pipeline.fetch_market_pe_ratios", new=AsyncMock(return_value=({"6271": {"has_record": True, "is_loss": False, "pe": 21.31, "yield_pct": 3.0, "pb": 1.64}}, []))), \
         patch("app.services.pipeline.fetch_yahoo_stocks", new=AsyncMock(return_value=({"6271": {"market_type": "TWSE", "market_label": "上市", "name": "同欣電", "trade_date": "2026-12-04", "close_price": 218.0, "change_pct": "-3.54%", "volume_lots": 5000, "ma20_price": 197.78, "bias_20ma_pct": 10.22}}, []))), \
         patch("app.services.pipeline.generate_report_with_fallback", new=AsyncMock(return_value=(sample_md, "gemini-4-hydrogen"))) as mock_gemini, \
         patch("app.services.pipeline.send_gmail_report", return_value=(True, "sent")) as mock_gmail, \
         patch("app.services.pipeline.send_line_push", new=AsyncMock(return_value=(True, "sent"))) as mock_line:
        # Past date (20261204 vs current 20261209): notify defaults to False, MOPS uncached marked clearly (Review Focus #4)
        res = await run_postmarket_pipeline(db, settings, target_date_str="20261204")
        assert res["status"] == "ai_done"
        assert res["gmail_status"] == "skipped"
        assert res["line_status"] == "skipped"
        mock_gmail.assert_not_called()
        mock_line.assert_not_called()
        assert "歷史補跑無當日重訊快取" in res["payload_json"]

        # Retry AI stage reuses payload_json without re-fetching
        retry_res = await retry_ai_stage(db, settings, res["id"], notify=True)
        assert retry_res["status"] == "completed"
        assert mock_gmail.call_count == 1
        assert mock_line.call_count == 1

        # Idempotent 17:30 scheduled run skips immediately because completed run exists (Review Focus #4)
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
        "twse_dealer_prop_yi": 0, "twse_dealer_hedge_yi": 0, "twse_total_yi": -368.13,
        "tpex_foreign_yi": -242.70, "tpex_itc_yi": 22.24, "tpex_dealer_yi": 0, "tpex_total_yi": -225.46,
        "margin_balance_yi": None, "margin_change_yi": None, "est_margin_ratio_pct": 142.50,
        "margin_ratio_is_manual": 1,
    })
    with patch("app.services.pipeline.fetch_twse_margin", new=AsyncMock(return_value={"balance_yi": 4369.81, "change_yi": -12.50})):
        res = await run_margin_backfill(db, settings, target_date_str="20261204")
    assert res["status"] == "completed"
    row = db.get_market_chip_by_date("2026-12-04")
    assert row["margin_balance_yi"] == 4369.81
    assert row["est_margin_ratio_pct"] == 142.50  # manual calibration preserved (Review Focus #3)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_pipeline.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/services/pipeline.py`**

Implement the exact Spec Section 5.5 contract:
- Per-date in-process `asyncio.Lock` + file lock (`data/.pipeline.lock` via `fcntl.flock`) so CLI `launchd` and Web UI clicks never collide on the same run.
- `run_postmarket_pipeline`:
  - Resolve `target_date_str` in `Asia/Taipei`; determine `is_historical = (target_date_str < today_str)`.
  - Default `should_notify = (not is_historical)` when `notify is None`.
  - If `is_scheduled and not force and db.has_completed_postmarket_run(formatted_date)`: return `{"skipped": True, "reason": "already_completed", "trade_date": formatted_date}`.
  - Weekend check (only when `target_date_str` was omitted) + `BFI82U` open check -> record `market_closed` run and return.
  - Stage 1 (fatal check on `T86`, `MI_INDEX`, `dailyTrade`, `otc`, or all-Yahoo-failed; degradable on single-stock Yahoo, `MI_MARGN`, partial PE, MOPS). For historical date, check `db.has_mops_for_date(formatted_date)` first; if absent, mark each stock's `today_material_info = "[數據未提供（歷史補跑無當日重訊快取）]"` and append warning; if today and 0 announcements, mark `"無當日重大訊息"`. Persist `payload_json` and update `status = "fetched"`.
  - Stage 2: call `generate_report_with_fallback`, extract champion, render HTML, update `status = "ai_done"`.
  - Stage 3: if `should_notify`, deliver enabled Gmail/LINE channels, set `status = "completed"` when all enabled channels succeed (keep `"ai_done"` if skipped or partial failure so user can click retry).
  - On fatal exception during scheduled run with `send_failure_alert=True`, invoke `send_gmail_failure_alert`.
- Implement `retry_ai_stage`, `retry_notify_stage`, and `run_margin_backfill` (preserving `margin_ratio_is_manual = 1`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_pipeline.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add app/services/pipeline.py tests/test_pipeline.py
git commit -m "feat: add unified post-market pipeline with checkpoints, idempotency, and margin backfill"
```

---

### Task 8: Interactive FastAPI Web UI & REST API (All 5 Views)

**Files:**
- Create: `app/main.py`, `app/web/__init__.py`, `app/web/routes.py`
- Create: `app/web/templates/base.html`, `app/web/templates/dashboard.html`, `app/web/templates/reports.html`, `app/web/templates/market_chips.html`, `app/web/templates/mops.html`, `app/web/templates/settings.html`
- Create: `app/web/static/styles.css`, `app/web/static/app.js`
- Test: `tests/test_web_api.py`

**Interfaces:**
- Consumes: `app/db.py` (`Database`), `app/config.py` (`Settings`, `get_settings`, `load_default_yaml`), `app/services/pipeline.py`, `app/services/notifier.py`, `app/scheduler/launchd.py` (optional status lookup, graceful fallback if Task 9 not yet wired or stubbed -> wire cleanly in Task 9)
- Produces:
  - `app/main.py`: `create_app(db_path: str | Path | None = None, settings: Settings | None = None) -> FastAPI`, `app: FastAPI`
  - HTML Pages: `GET /` (Dashboard), `GET /reports`, `GET /reports/{run_id}`, `GET /market-chips`, `GET /mops`, `GET /settings`
  - JSON APIs:
    - `GET /api/runs`, `GET /api/runs/{run_id}`, `POST /api/pipeline/run`, `POST /api/pipeline/retry-ai/{run_id}`, `POST /api/pipeline/retry-notify/{run_id}`, `POST /api/pipeline/margin-backfill`
    - `GET /api/market-chips`, `POST /api/market-chips/calibrate-margin`, `POST /api/market-chips/import-csv`
    - `GET /api/mops`
    - `GET /api/watchlist`, `POST /api/watchlist`, `DELETE /api/watchlist/{code}`, `PUT /api/watchlist/reorder`
    - `GET /api/settings`, `PUT /api/settings`, `POST /api/notify/test`

- [ ] **Step 1: Write the failing tests in `tests/test_web_api.py`**

```python
from pathlib import Path
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app


def test_web_pages_and_watchlist_and_calibration_apis(tmp_path: Path):
    settings = Settings(db_path=str(tmp_path / "web.db"))
    app = create_app(db_path=tmp_path / "web.db", settings=settings)
    with TestClient(app) as client:
        for path in ["/", "/reports", "/market-chips", "/mops", "/settings"]:
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} failed"

        # Watchlist CRUD
        wl = client.get("/api/watchlist").json()
        assert len(wl) == 8
        add_resp = client.post("/api/watchlist", json={"code": "2330", "name": "台積電", "manual_issued_lots": 0})
        assert add_resp.status_code == 200
        assert any(s["code"] == "2330" for s in client.get("/api/watchlist").json())
        del_resp = client.delete("/api/watchlist/2330")
        assert del_resp.status_code == 200

        # Settings update
        upd = client.put("/api/settings", json={
            "screener": {"min_volume_lots": 800, "min_itc_volume_ratio_pct": 10.0, "screener_limit": 8},
            "notifications": {"enable_gmail": True, "enable_line": False},
        })
        assert upd.status_code == 200
        assert client.get("/api/settings").json()["screener"]["min_volume_lots"] == 800

        # CSV import + Margin ratio calibration
        csv_body = (
            "交易日期,加權指數,漲跌點數,上市成交金額(億),上市外資(億),上市投信(億),"
            "上市自營-自行(億),上市自營-避險(億),上市法人合計(億),上櫃外資(億),上櫃投信(億),"
            "上櫃自營商(億),上櫃法人合計(億),上市融資餘額(億),上市融資增減(億),大盤融資維持率(%),系統寫入時間\n"
            "2026-12-04,40963.46,-1079.63,8833.72,-412.18,74.05,0,0,-338.13,-242.70,22.24,0,-220.46,4369.81,-12.5,141.03,2026-12-04 21:00:00\n"
        )
        imp = client.post("/api/market-chips/import-csv", files={"file": ("chips.csv", csv_body.encode("utf-8"), "text/csv")})
        assert imp.status_code == 200 and imp.json()["imported"] == 1
        cal = client.post("/api/market-chips/calibrate-margin", json={"trade_date": "2026-12-04", "est_margin_ratio_pct": 143.20})
        assert cal.status_code == 200
        chips = client.get("/api/market-chips").json()
        assert chips[0]["est_margin_ratio_pct"] == 143.20


def test_trigger_pipeline_endpoint(tmp_path: Path):
    settings = Settings(db_path=str(tmp_path / "web2.db"))
    app = create_app(db_path=tmp_path / "web2.db", settings=settings)
    with patch("app.web.routes.run_postmarket_pipeline", new=AsyncMock(return_value={"id": 1, "status": "ai_done"})) as mock_run:
        with TestClient(app) as client:
            resp = client.post("/api/pipeline/run", json={"target_date": "20261204", "notify": False, "force": True})
            assert resp.status_code == 202
        mock_run.assert_called_once()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_web_api.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/main.py`, `app/web/routes.py`, templates, and static assets**

- Visual design: clean financial dashboard matching the PDF's navy `#1e3a8a` / accent `#2563eb` palette, crisp card shadows, Taiwan stock convention (red positive `#dc2626`, green negative `#16a34a`), grade badges (`S`/`A`/`B`/`C`), responsive layout.
- Dashboard (`/`): KPI cards (TAIEX,三大法人, 融資餘額/維持率狀態燈號, 今日首選), tab switch between Rendered HTML Report / Sortable & Filterable 16-Stock Table / Raw JSON, action bar (`立即執行今日盤後`, `指定日期補跑` modal with notify checkbox defaulting to OFF for past dates, `僅重跑 AI`, `僅重送通知`, `補齊融資`) with live status polling via `/api/runs`.
- Reports (`/reports`, `/reports/{run_id}`): chronological table with champion, model, duration, Gmail/LINE badges, and detail view.
- Market Chips (`/market-chips`): Chart.js dual charts (加權指數 vs. 融資維持率; 上市櫃外資與投信買賣超) + 17-column history table + `校正融資維持率基準值` form + `匯入舊試算表 CSV` upload form.
- MOPS (`/mops`): date selector + watched-only toggle + tag filter + keyword search.
- Watchlist & Settings (`/settings`): Core Watchlist table (add/edit manual issued lots/move up-down/toggle/delete), Screener & Notification config form, `測試 Gmail / LINE 通道` button, and `launchd` schedule status panel.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_web_api.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add app/main.py app/web tests/test_web_api.py
git commit -m "feat: add FastAPI web UI and REST API for all 5 views"
```

---

### Task 9: CLI Entrypoint, macOS `launchd` Scheduler & README

**Files:**
- Create: `app/scheduler/__init__.py`, `app/scheduler/launchd.py`, `app/cli.py`, `README.md`
- Modify: `app/web/routes.py` (wire `get_schedule_status()` into `/settings` view)
- Test: `tests/test_cli_and_launchd.py`

**Interfaces:**
- Consumes: `app/db.py`, `app/config.py`, `app/services/pipeline.py`, `app/services/notifier.py`, `app/main.py`
- Produces:
  - `app/scheduler/launchd.py`: `DAILY_LABEL = "com.twstock.postmarket.daily"`, `MARGIN_LABEL = "com.twstock.postmarket.margin"`, `WEB_LABEL = "com.twstock.postmarket.web"`, `build_daily_plist(python_bin: Path, project_dir: Path) -> dict`, `build_margin_plist(python_bin: Path, project_dir: Path) -> dict`, `build_web_plist(python_bin: Path, project_dir: Path) -> dict`, `install_schedules(project_dir: Path, python_bin: Path, with_web: bool = False, launch_agents_dir: Path | None = None, runner: Callable | None = None) -> list[Path]`, `uninstall_schedules(launch_agents_dir: Path | None = None, runner: Callable | None = None) -> list[str]`, `get_schedule_status(launch_agents_dir: Path | None = None) -> list[dict]`
  - `app/cli.py`: `main(argv: list[str] | None = None) -> int` supporting `run-postmarket`, `run-margin`, `retry-ai`, `retry-notify`, `test-notify`, `serve`, `schedule install|status|uninstall`

- [ ] **Step 1: Write the failing tests in `tests/test_cli_and_launchd.py`**

```python
import plistlib
from pathlib import Path
from app.scheduler.launchd import (
    build_daily_plist,
    build_margin_plist,
    install_schedules,
    uninstall_schedules,
    get_schedule_status,
)
from app.cli import build_parser


def test_launchd_plist_intervals_and_install_uninstall(tmp_path: Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    py = proj / ".venv/bin/python"
    daily = build_daily_plist(py, proj)
    intervals = daily["StartCalendarInterval"]
    # Mon-Fri (Weekday 1..5) at 17:00 and 17:30 => 10 entries
    assert len(intervals) == 10
    assert {"Weekday": 1, "Hour": 17, "Minute": 0} in intervals
    assert {"Weekday": 5, "Hour": 17, "Minute": 30} in intervals
    assert "--scheduled" in daily["ProgramArguments"]

    margin = build_margin_plist(py, proj)
    assert len(margin["StartCalendarInterval"]) == 5
    assert {"Weekday": 3, "Hour": 21, "Minute": 0} in margin["StartCalendarInterval"]

    agents_dir = tmp_path / "LaunchAgents"
    called_cmds = []
    written = install_schedules(
        proj, py, with_web=True, launch_agents_dir=agents_dir,
        runner=lambda cmd: called_cmds.append(cmd),
    )
    assert len(written) == 3
    parsed = plistlib.loads(written[0].read_bytes())
    assert parsed["Label"] == "com.twstock.postmarket.daily"

    status = get_schedule_status(launch_agents_dir=agents_dir)
    assert all(item["installed"] for item in status)

    removed = uninstall_schedules(launch_agents_dir=agents_dir, runner=lambda cmd: called_cmds.append(cmd))
    assert len(removed) == 3


def test_cli_parser_arguments():
    parser = build_parser()
    args = parser.parse_args(["run-postmarket", "--date", "20261204", "--force", "--notify"])
    assert args.command == "run-postmarket"
    assert args.date == "20261204"
    assert args.force is True
    assert args.notify is True

    args_sched = parser.parse_args(["schedule", "install", "--with-web"])
    assert args_sched.command == "schedule" and args_sched.action == "install" and args_sched.with_web is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_cli_and_launchd.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `app/scheduler/launchd.py`, `app/cli.py`, wire status in `app/web/routes.py`, and write `README.md`**

- `launchd.py`: generate valid Apple plist dictionaries using `plistlib`, write to `~/Library/LaunchAgents/`, invoke `launchctl unload` / `launchctl load` (via injectable `runner`), log stdout/stderr to `<project_dir>/logs/launchd-*.log`. Set `WorkingDirectory` to `<project_dir>`. Note: pass `--alert-on-fail` on the 17:30 safety-net or handle scheduled alert policy cleanly (for `daily.plist`, `run-postmarket --scheduled` automatically triggers Gmail failure alert if current Taipei time >= 17:25 and run fails, so a transient 17:00 blip retried at 17:30 doesn't send premature noise!).
- `cli.py`: configure rotating file logging (`logs/postmarket.log`, 5 MB × 5 backups) + stdout logging, initialize DB & seed default YAML if fresh, dispatch all subcommands cleanly with exit code 0 on success/skip and 1 on fatal failure.
- `README.md`: concise Traditional Chinese quickstart covering `.env` setup (Gemini API key, Gmail App Password, LINE token/user ID), launching Web UI (`serve`), importing historical CSV from old Google Sheet, testing channels (`test-notify`), manual backfill, and installing macOS `launchd` schedules.

- [ ] **Step 4: Run full test suite to verify everything passes**

Run: `.venv/bin/pytest -v`
Expected: All tests across all 8 test files PASS with 0 errors.

- [ ] **Step 5: Commit**

```bash
git add app/scheduler app/cli.py app/web/routes.py README.md tests/test_cli_and_launchd.py
git commit -m "feat: add CLI entrypoint, macOS launchd scheduler, and setup README"
```

---

## Self-Review Checklist (Completed)

- **Spec coverage:** Every section of the spec (5.1 layout, 5.2 config/secrets, 5.3 all 8 SQLite tables, 5.4 all API endpoints + TPEx P/E dual-source fix + Yahoo 16-request optimization, 5.5 checkpoints + fatal/degradable contract + 17:30 retry + Gmail-only failure alert + historical MOPS & notify-off default + 21:00 margin backfill, 5.6 all 5 Web UI tabs + CSV import + margin calibration, 5.7 `launchd` installer) maps to a concrete task above.
- **Type & interface consistency:** Verified method signatures across `Database`, `AsyncHttpClient`, fetchers, services, `pipeline.py`, `routes.py`, and `cli.py`.
- **Review Focus coverage:** All 5 high-risk edge cases are explicitly pinned by automated tests in Tasks 2, 3, 4, 5, 6, and 7.
