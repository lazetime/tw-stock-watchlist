from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    gemini_api_key: str = ""
    gemini_primary_models: str = "gemini-4-hydrogen,gemini-3.8-flash"

    gmail_sender: str = ""
    gmail_app_password: str = ""
    gmail_recipient: str = ""

    line_channel_access_token: str = ""
    line_user_id: str = ""

    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_base_url: str = "http://127.0.0.1:8000"
    db_path: str = "data/postmarket.db"
    default_config_path: str = "config/default_config.yaml"

    @property
    def primary_model_list(self) -> list[str]:
        return [m.strip() for m in self.gemini_primary_models.split(",") if m.strip()]

    @property
    def gmail_recipient_list(self) -> list[str]:
        raw = self.gmail_recipient.strip() or self.gmail_sender.strip()
        return [addr.strip() for addr in raw.split(",") if addr.strip()]


def get_settings() -> Settings:
    return Settings()


def load_default_yaml(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {}
    with p.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}
