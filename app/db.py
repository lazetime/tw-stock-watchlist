from __future__ import annotations

import csv
import io
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.constants import format_date_hyphen, now_taipei_str, parse_number


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS watchlist_core (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    manual_issued_lots INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_daily_chips (
    trade_date TEXT PRIMARY KEY,
    taiex_close REAL,
    taiex_change REAL,
    twse_turnover_yi REAL,
    twse_foreign_yi REAL DEFAULT 0,
    twse_itc_yi REAL DEFAULT 0,
    twse_dealer_prop_yi REAL DEFAULT 0,
    twse_dealer_hedge_yi REAL DEFAULT 0,
    twse_total_yi REAL DEFAULT 0,
    tpex_foreign_yi REAL DEFAULT 0,
    tpex_itc_yi REAL DEFAULT 0,
    tpex_dealer_yi REAL DEFAULT 0,
    tpex_total_yi REAL DEFAULT 0,
    margin_balance_yi REAL,
    margin_change_yi REAL,
    est_margin_ratio_pct REAL,
    margin_ratio_is_manual INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_institutional_cache (
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    code TEXT NOT NULL,
    foreign_lots INTEGER NOT NULL,
    itc_lots INTEGER NOT NULL,
    dealer_lots INTEGER NOT NULL,
    PRIMARY KEY (trade_date, market, code)
);

CREATE INDEX IF NOT EXISTS idx_inst_cache_lookup
    ON daily_institutional_cache (market, code, trade_date DESC);

CREATE TABLE IF NOT EXISTS market_fetch_calendar (
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    status TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (trade_date, market)
);

CREATE TABLE IF NOT EXISTS daily_mops_announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    speak_date TEXT,
    speak_time TEXT,
    code TEXT NOT NULL,
    name TEXT,
    is_watched INTEGER NOT NULL DEFAULT 0,
    event_tags TEXT,
    subject TEXT NOT NULL,
    clause TEXT,
    happen_date TEXT,
    description TEXT
);

CREATE INDEX IF NOT EXISTS idx_mops_date_watched
    ON daily_mops_announcements (trade_date, is_watched);
CREATE INDEX IF NOT EXISTS idx_mops_date_code
    ON daily_mops_announcements (trade_date, code);

CREATE TABLE IF NOT EXISTS daily_screener_results (
    trade_date TEXT NOT NULL,
    rank INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT,
    market TEXT,
    itc_lots INTEGER,
    volume_lots INTEGER,
    ratio_pct REAL,
    PRIMARY KEY (trade_date, rank)
);

CREATE TABLE IF NOT EXISTS daily_analysis_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    run_type TEXT NOT NULL,
    status TEXT NOT NULL,
    watchlist_count INTEGER NOT NULL DEFAULT 0,
    champion_stock TEXT,
    payload_json TEXT,
    report_markdown TEXT,
    report_html TEXT,
    model_used TEXT,
    gmail_status TEXT,
    line_status TEXT,
    warnings_json TEXT,
    error_message TEXT,
    duration_ms INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_date_type
    ON daily_analysis_runs (trade_date, run_type, id DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _parse_optional_float(val: object) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("-", "N/A", "[數據未提供]"):
        return None
    cleaned = s.replace(",", "").replace("+", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


class Database:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def seed_from_yaml(self, config_dict: dict[str, Any]) -> None:
        if not config_dict:
            return
        now = now_taipei_str()
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM watchlist_core").fetchone()[0]
            if count == 0:
                for idx, item in enumerate(config_dict.get("core_watchlist", []), start=1):
                    code = str(item.get("code", "")).strip()
                    if not code:
                        continue
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO watchlist_core
                        (code, name, manual_issued_lots, sort_order, enabled, updated_at)
                        VALUES (?, ?, ?, ?, 1, ?)
                        """,
                        (
                            code,
                            str(item.get("name", "")).strip(),
                            int(item.get("manual_issued_lots", 0) or 0),
                            idx,
                            now,
                        ),
                    )
            for key in ("screener", "notifications", "cache"):
                if key in config_dict:
                    exists = conn.execute(
                        "SELECT 1 FROM app_settings WHERE key = ?", (key,)
                    ).fetchone()
                    if not exists:
                        conn.execute(
                            "INSERT INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                            (key, json.dumps(config_dict[key], ensure_ascii=False), now),
                        )

    # --- Watchlist ---

    def get_core_watchlist(self, enabled_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM watchlist_core"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY sort_order ASC, code ASC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql).fetchall()]

    def upsert_core_stock(
        self,
        code: str,
        name: str = "",
        manual_issued_lots: int = 0,
        sort_order: int | None = None,
        enabled: bool = True,
    ) -> None:
        clean_code = code.strip()
        now = now_taipei_str()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT sort_order FROM watchlist_core WHERE code = ?", (clean_code,)
            ).fetchone()
            if sort_order is None:
                if existing is not None:
                    sort_order = int(existing["sort_order"])
                else:
                    max_order = conn.execute(
                        "SELECT COALESCE(MAX(sort_order), 0) FROM watchlist_core"
                    ).fetchone()[0]
                    sort_order = int(max_order) + 1
            conn.execute(
                """
                INSERT INTO watchlist_core (code, name, manual_issued_lots, sort_order, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name = excluded.name,
                    manual_issued_lots = excluded.manual_issued_lots,
                    sort_order = excluded.sort_order,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (clean_code, name.strip(), int(manual_issued_lots or 0), sort_order, 1 if enabled else 0, now),
            )

    def delete_core_stock(self, code: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM watchlist_core WHERE code = ?", (code.strip(),))

    def reorder_core_watchlist(self, codes: list[str]) -> None:
        now = now_taipei_str()
        with self.connect() as conn:
            for idx, code in enumerate(codes, start=1):
                conn.execute(
                    "UPDATE watchlist_core SET sort_order = ?, updated_at = ? WHERE code = ?",
                    (idx, now, code.strip()),
                )
            existing_codes = [
                r["code"]
                for r in conn.execute(
                    "SELECT code FROM watchlist_core ORDER BY sort_order ASC, code ASC"
                ).fetchall()
            ]
            ordered = [c.strip() for c in codes]
            next_idx = len(ordered) + 1
            for c in existing_codes:
                if c not in ordered:
                    conn.execute(
                        "UPDATE watchlist_core SET sort_order = ?, updated_at = ? WHERE code = ?",
                        (next_idx, now, c),
                    )
                    next_idx += 1

    # --- Settings ---

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
            if not row:
                return default
            return json.loads(row["value_json"])

    def set_setting(self, key: str, value: Any) -> None:
        now = now_taipei_str()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )

    # --- Market Daily Chips ---

    def upsert_market_daily_chips(self, row: dict[str, Any]) -> None:
        now = row.get("updated_at") or now_taipei_str()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO market_daily_chips (
                    trade_date, taiex_close, taiex_change, twse_turnover_yi,
                    twse_foreign_yi, twse_itc_yi, twse_dealer_prop_yi, twse_dealer_hedge_yi, twse_total_yi,
                    tpex_foreign_yi, tpex_itc_yi, tpex_dealer_yi, tpex_total_yi,
                    margin_balance_yi, margin_change_yi, est_margin_ratio_pct, margin_ratio_is_manual, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    taiex_close = excluded.taiex_close,
                    taiex_change = excluded.taiex_change,
                    twse_turnover_yi = excluded.twse_turnover_yi,
                    twse_foreign_yi = excluded.twse_foreign_yi,
                    twse_itc_yi = excluded.twse_itc_yi,
                    twse_dealer_prop_yi = excluded.twse_dealer_prop_yi,
                    twse_dealer_hedge_yi = excluded.twse_dealer_hedge_yi,
                    twse_total_yi = excluded.twse_total_yi,
                    tpex_foreign_yi = excluded.tpex_foreign_yi,
                    tpex_itc_yi = excluded.tpex_itc_yi,
                    tpex_dealer_yi = excluded.tpex_dealer_yi,
                    tpex_total_yi = excluded.tpex_total_yi,
                    margin_balance_yi = COALESCE(excluded.margin_balance_yi, market_daily_chips.margin_balance_yi),
                    margin_change_yi = COALESCE(excluded.margin_change_yi, market_daily_chips.margin_change_yi),
                    est_margin_ratio_pct = CASE
                        WHEN market_daily_chips.margin_ratio_is_manual = 1 AND excluded.margin_ratio_is_manual = 0
                        THEN market_daily_chips.est_margin_ratio_pct
                        ELSE COALESCE(excluded.est_margin_ratio_pct, market_daily_chips.est_margin_ratio_pct)
                    END,
                    margin_ratio_is_manual = CASE
                        WHEN excluded.margin_ratio_is_manual = 1 THEN 1
                        ELSE market_daily_chips.margin_ratio_is_manual
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    row["trade_date"],
                    row.get("taiex_close"),
                    row.get("taiex_change"),
                    row.get("twse_turnover_yi"),
                    row.get("twse_foreign_yi", 0.0),
                    row.get("twse_itc_yi", 0.0),
                    row.get("twse_dealer_prop_yi", 0.0),
                    row.get("twse_dealer_hedge_yi", 0.0),
                    row.get("twse_total_yi", 0.0),
                    row.get("tpex_foreign_yi", 0.0),
                    row.get("tpex_itc_yi", 0.0),
                    row.get("tpex_dealer_yi", 0.0),
                    row.get("tpex_total_yi", 0.0),
                    row.get("margin_balance_yi"),
                    row.get("margin_change_yi"),
                    row.get("est_margin_ratio_pct"),
                    int(row.get("margin_ratio_is_manual", 0) or 0),
                    now,
                ),
            )

    def get_market_daily_chips(
        self, limit: int = 60, up_to_date: str | None = None
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if up_to_date:
                rows = conn.execute(
                    "SELECT * FROM market_daily_chips WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                    (up_to_date, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM market_daily_chips ORDER BY trade_date DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_market_chip_by_date(self, trade_date: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM market_daily_chips WHERE trade_date = ?", (trade_date,)
            ).fetchone()
            return dict(row) if row else None

    def update_margin_fields(
        self,
        trade_date: str,
        balance_yi: float | None,
        change_yi: float | None,
        est_ratio: float | None,
        is_manual: bool = False,
    ) -> bool:
        now = now_taipei_str()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT margin_ratio_is_manual, est_margin_ratio_pct FROM market_daily_chips WHERE trade_date = ?",
                (trade_date,),
            ).fetchone()
            if not existing:
                return False
            keep_manual = bool(existing["margin_ratio_is_manual"]) and not is_manual
            final_ratio = existing["est_margin_ratio_pct"] if keep_manual else est_ratio
            final_manual = 1 if (is_manual or existing["margin_ratio_is_manual"]) else 0
            conn.execute(
                """
                UPDATE market_daily_chips
                SET margin_balance_yi = COALESCE(?, margin_balance_yi),
                    margin_change_yi = COALESCE(?, margin_change_yi),
                    est_margin_ratio_pct = COALESCE(?, est_margin_ratio_pct),
                    margin_ratio_is_manual = ?,
                    updated_at = ?
                WHERE trade_date = ?
                """,
                (balance_yi, change_yi, final_ratio, final_manual, now, trade_date),
            )
            return True

    def import_market_chips_csv(self, csv_text: str) -> int:
        reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
        rows = list(reader)
        if not rows:
            return 0
        imported = 0
        for row in rows:
            if not row or not row[0].strip() or row[0].strip() in ("交易日期", "trade_date"):
                continue
            date_token = row[0].strip().split()[0].replace("/", "-")
            if len(date_token) == 8 and date_token.isdigit():
                trade_date = format_date_hyphen(date_token)
            else:
                parts = date_token.split("-")
                if len(parts) != 3:
                    continue
                try:
                    year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                if 1 <= year < 1911:
                    year += 1911
                if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
                    continue
                trade_date = f"{year:04d}-{month:02d}-{day:02d}"

            def col(idx: int) -> str:
                return row[idx].strip() if idx < len(row) else ""

            self.upsert_market_daily_chips(
                {
                    "trade_date": trade_date,
                    "taiex_close": _parse_optional_float(col(1)),
                    "taiex_change": _parse_optional_float(col(2)),
                    "twse_turnover_yi": _parse_optional_float(col(3)),
                    "twse_foreign_yi": parse_number(col(4)),
                    "twse_itc_yi": parse_number(col(5)),
                    "twse_dealer_prop_yi": parse_number(col(6)),
                    "twse_dealer_hedge_yi": parse_number(col(7)),
                    "twse_total_yi": parse_number(col(8)),
                    "tpex_foreign_yi": parse_number(col(9)),
                    "tpex_itc_yi": parse_number(col(10)),
                    "tpex_dealer_yi": parse_number(col(11)),
                    "tpex_total_yi": parse_number(col(12)),
                    "margin_balance_yi": _parse_optional_float(col(13)),
                    "margin_change_yi": _parse_optional_float(col(14)),
                    "est_margin_ratio_pct": _parse_optional_float(col(15)),
                    "margin_ratio_is_manual": 0,
                    "updated_at": col(16) or now_taipei_str(),
                }
            )
            imported += 1
        return imported

    # --- Institutional Cache & Fetch Calendar ---

    def save_institutional_day(
        self, trade_date: str, market: str, rows: list[dict[str, Any]]
    ) -> None:
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO daily_institutional_cache
                (trade_date, market, code, foreign_lots, itc_lots, dealer_lots)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date, market, code) DO UPDATE SET
                    foreign_lots = excluded.foreign_lots,
                    itc_lots = excluded.itc_lots,
                    dealer_lots = excluded.dealer_lots
                """,
                [
                    (
                        trade_date,
                        market,
                        str(r["code"]).strip(),
                        int(r.get("foreign_lots", 0)),
                        int(r.get("itc_lots", 0)),
                        int(r.get("dealer_lots", 0)),
                    )
                    for r in rows
                ],
            )

    def mark_fetch_calendar(self, trade_date: str, market: str, status: str) -> None:
        now = now_taipei_str()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO market_fetch_calendar (trade_date, market, status, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trade_date, market) DO UPDATE SET
                    status = excluded.status,
                    fetched_at = excluded.fetched_at
                """,
                (trade_date, market, status, now),
            )

    def get_fetch_calendar_status(self, trade_date: str, market: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT status FROM market_fetch_calendar WHERE trade_date = ? AND market = ?",
                (trade_date, market),
            ).fetchone()
            return str(row["status"]) if row else None

    def get_stock_institutional_history(
        self, market: str, code: str, up_to_date: str, limit: int = 40
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT trade_date, foreign_lots, itc_lots, dealer_lots
                FROM daily_institutional_cache
                WHERE market = ? AND code = ? AND trade_date <= ?
                ORDER BY trade_date DESC
                LIMIT ?
                """,
                (market, code.strip(), up_to_date, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- MOPS ---

    def replace_mops_for_date(self, trade_date: str, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM daily_mops_announcements WHERE trade_date = ?", (trade_date,))
            conn.executemany(
                """
                INSERT INTO daily_mops_announcements (
                    trade_date, market, speak_date, speak_time, code, name,
                    is_watched, event_tags, subject, clause, happen_date, description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        trade_date,
                        r.get("market", ""),
                        r.get("speak_date", ""),
                        r.get("speak_time", ""),
                        str(r.get("code", "")).strip(),
                        r.get("name", ""),
                        1 if r.get("is_watched") else 0,
                        r.get("event_tags", ""),
                        r.get("subject", ""),
                        r.get("clause", ""),
                        r.get("happen_date", ""),
                        r.get("description", ""),
                    )
                    for r in rows
                ],
            )

    def has_mops_for_date(self, trade_date: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM daily_mops_announcements WHERE trade_date = ? LIMIT 1",
                (trade_date,),
            ).fetchone()
            return row is not None

    def get_mops_for_date(
        self,
        trade_date: str,
        watched_only: bool = False,
        tag: str | None = None,
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["trade_date = ?"]
        params: list[Any] = [trade_date]
        if watched_only:
            clauses.append("is_watched = 1")
        if tag:
            clauses.append("event_tags LIKE ?")
            params.append(f"%{tag}%")
        if keyword:
            clauses.append("(code LIKE ? OR name LIKE ? OR subject LIKE ? OR description LIKE ?)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw, kw])
        sql = (
            "SELECT * FROM daily_mops_announcements WHERE "
            + " AND ".join(clauses)
            + " ORDER BY is_watched DESC, speak_time DESC, id DESC"
        )
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_mops_dates(self, limit: int = 30) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT trade_date FROM daily_mops_announcements ORDER BY trade_date DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [str(r["trade_date"]) for r in rows]

    # --- Screener Results ---

    def replace_screener_results(self, trade_date: str, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM daily_screener_results WHERE trade_date = ?", (trade_date,))
            conn.executemany(
                """
                INSERT INTO daily_screener_results
                (trade_date, rank, code, name, market, itc_lots, volume_lots, ratio_pct)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        trade_date,
                        int(r["rank"]),
                        str(r["code"]).strip(),
                        r.get("name", ""),
                        r.get("market", ""),
                        int(r.get("itc_lots", 0)),
                        int(r.get("volume_lots", 0)),
                        float(r.get("ratio_pct", 0.0)),
                    )
                    for r in rows
                ],
            )

    def get_screener_results(self, trade_date: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM daily_screener_results WHERE trade_date = ? ORDER BY rank ASC",
                (trade_date,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Analysis Runs ---

    def create_run(self, trade_date: str, run_type: str) -> int:
        now = now_taipei_str()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO daily_analysis_runs (trade_date, run_type, status, started_at)
                VALUES (?, ?, 'running', ?)
                """,
                (trade_date, run_type, now),
            )
            return int(cur.lastrowid)

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "status", "watchlist_count", "champion_stock", "payload_json",
            "report_markdown", "report_html", "model_used", "gmail_status",
            "line_status", "warnings_json", "error_message", "duration_ms", "finished_at",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if not filtered:
            return
        assignments = ", ".join(f"{k} = ?" for k in filtered)
        params = list(filtered.values()) + [run_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE daily_analysis_runs SET {assignments} WHERE id = ?", params)

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_analysis_runs WHERE id = ?", (run_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_latest_run(
        self, run_type: str | None = None, status: str | None = None
    ) -> dict[str, Any] | None:
        clauses: list[str] = []
        params: list[Any] = []
        if run_type:
            clauses.append("run_type = ?")
            params.append(run_type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT * FROM daily_analysis_runs {where} ORDER BY id DESC LIMIT 1",
                params,
            ).fetchone()
            return dict(row) if row else None

    def list_runs(self, limit: int = 50, run_type: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if run_type:
                rows = conn.execute(
                    "SELECT * FROM daily_analysis_runs WHERE run_type = ? ORDER BY id DESC LIMIT ?",
                    (run_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM daily_analysis_runs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def has_completed_postmarket_run(self, trade_date: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM daily_analysis_runs
                WHERE trade_date = ? AND run_type = 'postmarket' AND status = 'completed'
                LIMIT 1
                """,
                (trade_date,),
            ).fetchone()
            return row is not None
