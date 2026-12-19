from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "postgresql+psycopg://airport:airport_dev@127.0.0.1:5440/airport"
    database_readonly_url: str = "postgresql+psycopg://airport_reader:airport_reader_dev@127.0.0.1:5440/airport"
    database_query_url: str = "postgresql+psycopg://airport_query:airport_query_dev@127.0.0.1:5440/airport"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str | None = "gemini-3.5-flash"  # used when the main model fails
    gemini_call_seconds: float = 4  # per call to the main model, before moving to the fallback
    gemini_fallback_call_seconds: float = 8  # per call to the fallback model
    gemini_run_seconds: float = 28  # all model calls of one run together
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # Longest time for one database statement. A small cloud database needs more, see render.yaml.
    database_timeout_seconds: int = Field(default=15, ge=1, le=120)
    query_timeout_seconds: int = Field(default=3, ge=1, le=60)
    frontend_origin: str = "http://localhost:5173"  # several are separated by commas
    raw_dir: Path = ROOT / "data" / "raw"

    @property
    def frontend_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.frontend_origin.split(",") if o.strip()]
