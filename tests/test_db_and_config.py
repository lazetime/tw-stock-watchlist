from pathlib import Path
from app.constants import (
    normalize_industry_name,
    parse_number,
    format_date_hyphen,
    to_roc_date,
    to_roc_compact,
    classify_material_info_tags,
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

    # Reorder & delete
    db.reorder_core_watchlist(["2308", "6271"])
    reordered = db.get_core_watchlist()
    assert reordered[0]["code"] == "2308"
    assert reordered[1]["code"] == "6271"
    db.delete_core_stock("6683")
    assert len(db.get_core_watchlist()) == 7

    # Institutional cache & calendar
    db.save_institutional_day("2026-12-04", "TWSE", [
        {"code": "6271", "foreign_lots": -283, "itc_lots": 500, "dealer_lots": 10},
    ])
    db.mark_fetch_calendar("2026-12-04", "TWSE", "open")
    assert db.get_fetch_calendar_status("2026-12-04", "TWSE") == "open"
    hist = db.get_stock_institutional_history("TWSE", "6271", "2026-12-04")
    assert hist == [{"trade_date": "2026-12-04", "foreign_lots": -283, "itc_lots": 500, "dealer_lots": 10}]

    # MOPS, screener, runs
    db.replace_mops_for_date("2026-12-04", [
        {
            "market": "上市", "speak_date": "1151204", "speak_time": "143000",
            "code": "2317", "name": "鴻海", "is_watched": True,
            "event_tags": "處分資產/業外", "subject": "取得廠房",
            "clause": "20", "happen_date": "1151204", "description": "詳情",
        }
    ])
    assert db.has_mops_for_date("2026-12-04") is True
    assert len(db.get_mops_for_date("2026-12-04", watched_only=True)) == 1
    assert len(db.get_mops_for_date("2026-12-04", keyword="廠房")) == 1

    db.replace_screener_results("2026-12-04", [
        {"rank": 1, "code": "2890", "name": "永豐金", "market": "上市", "itc_lots": 11378, "volume_lots": 20000, "ratio_pct": 56.89}
    ])
    assert db.get_screener_results("2026-12-04")[0]["code"] == "2890"

    run_id = db.create_run("2026-12-04", "postmarket")
    assert db.has_completed_postmarket_run("2026-12-04") is False
    db.update_run(run_id, status="completed", champion_stock="6271 同欣電", watchlist_count=16)
    assert db.has_completed_postmarket_run("2026-12-04") is True
    assert db.get_latest_run(run_type="postmarket")["champion_stock"] == "6271 同欣電"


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

    db.update_margin_fields("2026-12-04", 4370.0, 0.19, 142.5, is_manual=True)
    updated = db.get_market_chip_by_date("2026-12-04")
    assert updated["est_margin_ratio_pct"] == 142.5
    assert updated["margin_ratio_is_manual"] == 1
