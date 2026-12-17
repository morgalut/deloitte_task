from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "postgresql+psycopg://airport:airport_dev@127.0.0.1:5440/airport"
    database_readonly_url: str = "postgresql+psycopg://airport_reader:airport_reader_dev@127.0.0.1:5440/airport"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash"
    gemini_fallback_model: str | None = "gemini-3.5-flash-lite"  # used when the main model fails
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    frontend_origin: str = "http://localhost:5173"
    raw_dir: Path = ROOT / "data" / "raw"
