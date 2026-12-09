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
            assert resp.status_code == 200, f"{path} failed: {resp.text[:200]}"

        # Watchlist CRUD
        wl = client.get("/api/watchlist").json()
        assert len(wl) == 8
        add_resp = client.post("/api/watchlist", json={"code": "2330", "name": "台積電", "manual_issued_lots": 0})
        assert add_resp.status_code == 200
        assert any(s["code"] == "2330" for s in client.get("/api/watchlist").json())
        reord = client.put("/api/watchlist/reorder", json={"codes": ["2330", "6271"]})
        assert reord.status_code == 200
        assert client.get("/api/watchlist").json()[0]["code"] == "2330"
        del_resp = client.delete("/api/watchlist/2330")
        assert del_resp.status_code == 200

        # Settings update
        upd = client.put(
            "/api/settings",
            json={
                "screener": {"min_volume_lots": 800, "min_itc_volume_ratio_pct": 10.0, "screener_limit": 8},
                "notifications": {"enable_gmail": True, "enable_line": False},
            },
        )
        assert upd.status_code == 200
        assert client.get("/api/settings").json()["screener"]["min_volume_lots"] == 800

        # CSV import + Margin ratio calibration
        csv_body = (
            "交易日期,加權指數,漲跌點數,上市成交金額(億),上市外資(億),上市投信(億),"
            "上市自營-自行(億),上市自營-避險(億),上市法人合計(億),上櫃外資(億),上櫃投信(億),"
            "上櫃自營商(億),上櫃法人合計(億),上市融資餘額(億),上市融資增減(億),大盤融資維持率(%),系統寫入時間\n"
            "2026-12-04,40963.46,-1079.63,8833.72,-412.18,74.05,0,0,-338.13,-242.70,22.24,0,-220.46,4369.81,-12.5,141.03,2026-12-04 21:00:00\n"
        )
        imp = client.post(
            "/api/market-chips/import-csv",
            files={"file": ("chips.csv", csv_body.encode("utf-8"), "text/csv")},
        )
        assert imp.status_code == 200 and imp.json()["imported"] == 1
        cal = client.post(
            "/api/market-chips/calibrate-margin",
            json={"trade_date": "2026-12-04", "est_margin_ratio_pct": 143.20},
        )
        assert cal.status_code == 200
        chips = client.get("/api/market-chips").json()
        assert chips[0]["est_margin_ratio_pct"] == 143.20


def test_trigger_pipeline_and_notify_test_endpoints(tmp_path: Path):
    settings = Settings(db_path=str(tmp_path / "web2.db"))
    app = create_app(db_path=tmp_path / "web2.db", settings=settings)
    with patch(
        "app.web.routes.run_postmarket_pipeline",
        new=AsyncMock(return_value={"id": 1, "status": "ai_done"}),
    ) as mock_run, patch(
        "app.web.routes.test_notification_channels",
        new=AsyncMock(return_value={"gmail": "✅ 成功", "line": "✅ 成功"}),
    ) as mock_notify:
        with TestClient(app) as client:
            resp = client.post(
                "/api/pipeline/run",
                json={"target_date": "20261204", "notify": False, "force": True},
            )
            assert resp.status_code == 202
            notify_resp = client.post("/api/notify/test")
            assert notify_resp.status_code == 200
            assert notify_resp.json()["gmail"] == "✅ 成功"
        mock_run.assert_called_once()
        mock_notify.assert_called_once()
