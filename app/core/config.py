"""
Central app configuration.
All tunable/global settings (risk limits, ratios, toggles) that the user
asked to be "configurable globally, not hardcoded" should eventually be
moved into a DB-backed Settings table (see app/db/models) so they can be
changed from the dashboard without a redeploy. This file only holds the
infra-level config that legitimately belongs in environment variables.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "OptionsMirror"
    ENV: str = "development"
    DEBUG: bool = True

    SECRET_KEY: str
    CREDENTIAL_ENCRYPTION_KEY: str
    # 30 days -- was 480 (8 hours), extended for local single-user testing
    # convenience so a long testing day doesn't force a re-login partway
    # through. Reasonable for this local, personal-use setup; would need
    # reconsidering for a multi-user internet-facing deployment.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 43200

    DATABASE_URL: str = "sqlite:///./optionsmirror.db"

    # Global paper/live toggle default; actual runtime value should live in DB
    # so it can be flipped from the dashboard without restarting the app.
    TRADING_MODE: str = "paper"

    # WhatsApp alerts via Meta's Cloud API (direct, not a paid reseller --
    # see app/services/whatsapp.py for why). PHONE_NUMBER_ID and
    # ACCESS_TOKEN come from the Meta developer dashboard; ALERT_TO_NUMBER
    # is the recipient (in international format, e.g. 91XXXXXXXXXX, no
    # leading +).
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_ALERT_TO_NUMBER: str = ""
    WHATSAPP_API_VERSION: str = "v21.0"

    FRONTEND_ORIGIN: str = "http://localhost:5173"

    # Used once on first startup to create the very first admin account,
    # since invite codes can only be issued by an existing admin. Safe to
    # leave set permanently; bootstrap is a no-op once any admin exists.
    ADMIN_EMAIL: str = "admin@optionsmirror.app"
    ADMIN_PASSWORD: str = "changeme"


settings = Settings()
