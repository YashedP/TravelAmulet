"""Settings of the climate and advisory tools, read from environment variables."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ToolSettings(BaseSettings):
    # An empty variable counts as unset, so a ConfigMap can hold "".
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, populate_by_name=True)

    database_url: SecretStr = Field(default=SecretStr(""), validation_alias="DATABASE_URL")
    open_meteo_url: str = Field(
        default="https://archive-api.open-meteo.com/v1/archive", validation_alias="OPEN_METEO_URL"
    )
    # Open-Meteo allows 10,000 weighted calls a day for each address. One place takes 40.
    open_meteo_daily_calls: int = Field(
        default=9000, ge=0, validation_alias="OPEN_METEO_DAILY_CALLS"
    )
    climate_timeout_seconds: float = Field(
        default=30, gt=0, validation_alias="CLIMATE_TIMEOUT_SECONDS"
    )
    advisory_url: str = Field(
        default="https://cadataapi.state.gov/api/TravelAdvisories", validation_alias="ADVISORY_URL"
    )
    advisory_stale_hours: float = Field(default=72, gt=0, validation_alias="ADVISORY_STALE_HOURS")
