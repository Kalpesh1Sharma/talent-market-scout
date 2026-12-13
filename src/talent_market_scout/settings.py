import os
from pathlib import Path
from typing import Annotated

from pydantic import AliasChoices, BaseModel, Field, PositiveInt, SecretStr, StringConstraints, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TimeoutSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class PublicSettings(BaseModel):
    scout_public_demo: bool = False
    scout_public_sandbox: bool = False
    scout_demo_report_dir: Path | None = None

    @classmethod
    def from_process(cls) -> "PublicSettings":
        return cls(**{name: value for name in cls.model_fields if (value := os.getenv(name.upper()))})


class Settings(BaseSettings, PublicSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    adzuna_app_id: SecretStr | None = None
    adzuna_app_key: SecretStr | None = None
    adzuna_request_budget: int = Field(default=25, ge=0)
    adzuna_historical_requests: int = Field(default=6, ge=0)
    adzuna_run_request_budget: PositiveInt = 6
    adzuna_max_requests_per_search: PositiveInt = 5
    adzuna_page_size: PositiveInt = 20
    adzuna_timeout_seconds: TimeoutSeconds = 10

    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("gemini_api_key", "GOOGLE_API_KEY"),
    )
    gemini_model: ModelName = "gemini-3.5-flash-lite"
    groq_api_key: SecretStr | None = None
    groq_model: ModelName = "openai/gpt-oss-20b"
    llm_timeout_seconds: TimeoutSeconds = 30
    llm_max_retries: int = Field(default=0, ge=0, le=3)

    scout_enable_live: bool = False
    scout_read_only: bool = False
    scout_db_path: Path = Path(".scout/checkpoints.sqlite3")
    scout_budget_path: Path = Path(".scout/adzuna-budget.sqlite3")
    scout_require_approval: bool = False
    scout_max_clarifications: int = Field(default=2, ge=1, le=3)
    scout_target_postings: int = Field(default=40, ge=1, le=200)
    scout_min_postings: int = Field(default=20, ge=1, le=200)
    scout_max_queries: int = Field(default=5, ge=1, le=10)
    scout_tool_rounds: int = Field(default=2, ge=1, le=4)
    scout_initial_recency_days: int = Field(default=30, ge=1, le=90)
    scout_max_recency_days: int = Field(default=90, ge=1, le=180)
    scout_reports_db_path: Path = Path(".scout/reports.sqlite3")
    scout_enable_analysis_models: bool = False
    scout_skill_batch_size: int = Field(default=4, ge=1, le=24)
    scout_skill_concurrency: int = Field(default=2, ge=1, le=8)
    scout_skill_batch_timeout_seconds: TimeoutSeconds = 75
    scout_skill_description_chars: int = Field(default=1800, ge=200, le=4000)
    scout_skill_output_tokens: int = Field(default=6144, ge=1024, le=16384)
    scout_skill_split_depth: int = Field(default=2, ge=0, le=3)

    @model_validator(mode="after")
    def check_collection_limits(self) -> "Settings":
        if self.scout_min_postings > self.scout_target_postings:
            raise ValueError("SCOUT_MIN_POSTINGS must be at most SCOUT_TARGET_POSTINGS")
        if self.scout_initial_recency_days > self.scout_max_recency_days:
            raise ValueError("SCOUT_INITIAL_RECENCY_DAYS must be at most SCOUT_MAX_RECENCY_DAYS")
        return self

    @field_validator("adzuna_app_id", "adzuna_app_key", "gemini_api_key", "groq_api_key", mode="before")
    @classmethod
    def strip_secrets(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value
