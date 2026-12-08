"""Process-level configuration (from environment / .env).

Things that you tune while the service is running (budget, neighbourhoods, profile,
thresholds) live in the database and are editable from the dashboard; see
``app/settings_store.py``. This file only holds deployment wiring.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    data_dir: Path = Path("data")
    timezone: str = "Europe/Amsterdam"

    # Safety switch: while true, nothing is ever submitted to a website.
    # Applications are logged and you get a Telegram message saying what *would* happen.
    dry_run: bool = True

    # Dashboard (reach it over Tailscale; basic auth is an extra layer).
    dashboard_user: str = "admin"
    dashboard_password: str = ""
    port: int = 8000

    # Set by the Docker build (git commit). Shown on the dashboard and in /healthz.
    app_version: str = "dev"

    # Fernet key for credentials at rest. Generated into data/secret.key if empty.
    secret_key: str = ""

    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Outgoing mail (daily report)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    report_email_to: str = ""

    # Incoming mail (Pararius search alerts)
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"

    # Optional JSON file used to seed the applicant profile on first start.
    profile_file: Path = Path("config/profile.local.json")

    user_agent: str = (
        "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36"
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"


@lru_cache
def get_config() -> Config:
    cfg = Config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.sessions_dir.mkdir(parents=True, exist_ok=True)
    return cfg
