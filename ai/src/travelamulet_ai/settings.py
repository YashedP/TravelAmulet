"""Settings, read from environment variables."""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # An empty variable counts as unset, so a ConfigMap can hold "".
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, populate_by_name=True)

    host: str = "0.0.0.0"  # noqa: S104 - the container is reached through its Service.
    port: int = Field(default=8000, ge=1, le=65535)
    app_env: Literal["development", "production"] = "development"
    app_version: str = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    service_name: str = Field(default="travelamulet-ai", validation_alias="OTEL_SERVICE_NAME")
    # Without a database, only search is off.
    database_url: str = Field(default="", repr=False)
    # Where `python -m travelamulet_ai.models` put the models. Empty: the library's own cache,
    # which downloads what is missing.
    models_dir: str = ""
    model_threads: int = Field(default=4, ge=1, le=64)
    search_timeout_seconds: float = Field(default=5, gt=0, le=60)
    # For a whole answer. The Go API gives up after 90 seconds and has to hear the ending first.
    answer_timeout_seconds: float = Field(
        default=75, gt=0, le=85, validation_alias="ANSWER_TOTAL_TIMEOUT_SECONDS"
    )
    otlp_endpoint: str = Field(default="", validation_alias="OTEL_EXPORTER_OTLP_ENDPOINT")
