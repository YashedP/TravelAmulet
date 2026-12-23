"""Settings of the model interface, read from environment variables."""

from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelSettings(BaseSettings):
    # An empty variable counts as unset, so a ConfigMap can hold "".
    model_config = SettingsConfigDict(env_ignore_empty=True, frozen=True, populate_by_name=True)

    provider: Literal["none", "local", "openai"] = Field(
        default="none", validation_alias="ANSWER_MODEL_PROVIDER"
    )
    model: str = Field(default="", validation_alias="ANSWER_MODEL")
    local_url: str = Field(
        default="http://localhost:11434/v1", validation_alias="ANSWER_MODEL_LOCAL_URL"
    )
    openai_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="OPENAI_API_KEY")
    # Empty leaves the choice to the provider. Models differ in what they accept.
    reasoning_effort: str = Field(default="", validation_alias="ANSWER_REASONING_EFFORT")
    max_output_tokens: int = Field(default=2000, ge=16, validation_alias="ANSWER_MAX_OUTPUT_TOKENS")

    # For one call, its retries and its repair included.
    timeout_seconds: float = Field(default=45, gt=0, validation_alias="ANSWER_TIMEOUT_SECONDS")
    max_retries: int = Field(default=2, ge=0, le=5, validation_alias="ANSWER_MAX_RETRIES")
    breaker_failures: int = Field(default=5, ge=1, validation_alias="ANSWER_BREAKER_FAILURES")
    breaker_open_seconds: float = Field(
        default=30, gt=0, validation_alias="ANSWER_BREAKER_OPEN_SECONDS"
    )

    # US dollars per million tokens, from the provider's price list.
    price_input: float = Field(default=0, ge=0, validation_alias="ANSWER_PRICE_INPUT")
    price_cached_input: float | None = Field(
        default=None, ge=0, validation_alias="ANSWER_PRICE_CACHED_INPUT"
    )
    price_cache_write: float | None = Field(
        default=None, ge=0, validation_alias="ANSWER_PRICE_CACHE_WRITE"
    )
    price_output: float = Field(default=0, ge=0, validation_alias="ANSWER_PRICE_OUTPUT")

    daily_answers: int = Field(default=200, ge=0, validation_alias="ANSWER_DAILY_LIMIT")
    daily_cost_usd: float = Field(default=1, ge=0, validation_alias="ANSWER_DAILY_COST_USD")
    database_url: SecretStr = Field(default=SecretStr(""), validation_alias="DATABASE_URL")

    debug_content: bool = Field(default=False, validation_alias="ANSWER_DEBUG_LOG_CONTENT")
    app_env: Literal["development", "production"] = Field(
        default="development", validation_alias="APP_ENV"
    )

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.debug_content and self.app_env == "production":
            raise ValueError("ANSWER_DEBUG_LOG_CONTENT is for local use only")
        if self.provider != "none" and not self.model:
            raise ValueError(f"ANSWER_MODEL is required with the provider {self.provider}")
        if self.provider == "openai":
            missing = [
                name
                for name, value in (
                    ("OPENAI_API_KEY", self.openai_api_key.get_secret_value()),
                    ("ANSWER_PRICE_INPUT", self.price_input),
                    ("ANSWER_PRICE_OUTPUT", self.price_output),
                    ("DATABASE_URL", self.database_url.get_secret_value()),
                )
                if not value
            ]
            # Without prices or a database the daily limit would silently limit nothing.
            if missing:
                raise ValueError(f"the provider openai also needs {', '.join(missing)}")
        return self
