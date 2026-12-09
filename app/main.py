from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings, load_default_yaml
from app.db import Database
from app.web.routes import router as web_router

WEB_DIR = Path(__file__).parent / "web"


def create_app(
    db_path: str | Path | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    resolved_db = Path(db_path) if db_path is not None else Path(cfg.db_path)
    db = Database(resolved_db)
    db.init_schema()
    db.seed_from_yaml(load_default_yaml(cfg.default_config_path))

    application = FastAPI(title="台股盤後雙軌量化籌碼系統", version="1.0.0")
    application.state.db = db
    application.state.settings = cfg

    static_dir = WEB_DIR / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    application.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    application.include_router(web_router)
    return application


app = create_app()
