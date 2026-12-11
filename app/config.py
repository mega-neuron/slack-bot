from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_csv(value: str) -> list[str]:
    return [part.strip().lower() for part in value.split(",") if part.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database
    database_url: str = "postgresql+psycopg://salesbot:salesbot@localhost:5432/salesbot"

    # Company
    company_domains: str = ""  # comma-separated, e.g. "acme.com,acme.io"
    timezone: str = "America/New_York"
    reps_file: str = "reps.yaml"

    # Google
    google_service_account_file: str = "secrets/google-sa.json"
    # Comma-separated keywords; when set, only calendar events whose title contains one count as sales calls.
    sales_call_title_keywords: str = ""
    poll_lookback_hours: int = 48
    # How long after a meeting ends to wait for Meet's own transcript before using the fallback.
    transcript_wait_minutes: int = 90
    max_processing_attempts: int = 3

    # Transcription fallback
    transcription_provider: Literal["none", "deepgram"] = "none"
    deepgram_api_key: SecretStr | None = None
    deepgram_model: str = "nova-3"

    # Claude
    anthropic_api_key: SecretStr | None = None
    analysis_model: str = "claude-opus-5-5"
    analysis_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"

    # Slack
    slack_bot_token: SecretStr | None = None
    slack_app_token: SecretStr | None = None  # xapp-..., for Socket Mode (question bot)
    slack_report_channel: str = ""  # channel ID, e.g. C0123456789
    slack_ops_channel: str = ""  # optional; pipeline failures are posted here
    slack_calls_channel: str = ""  # optional; a card is posted here for every newly analyzed call

    # Question bot
    qa_model: str = "claude-opus-5-5"
    qa_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # all: everyone in Slack can ask about every call.
    # own: reps only see their own calls; managers see everything; people not in reps.yaml are refused.
    qa_visibility: Literal["all", "own"] = "all"

    # Airtable payments (Phase 3). When not configured, "closed" falls back to the AI-detected outcome.
    airtable_token: SecretStr | None = None
    airtable_base_id: str = ""
    airtable_table: str = ""  # table name or ID
    airtable_view: str = ""  # optional view to read from, e.g. "Paid"
    airtable_filter_formula: str = ""  # optional, e.g. {Status}='Paid'
    airtable_email_field: str = "Email"
    airtable_phone_field: str = "Phone"
    airtable_name_field: str = "Name"
    airtable_date_field: str = "Payment Date"  # falls back to the record's created time when empty
    airtable_amount_field: str = "Amount"
    airtable_product_field: str = ""
    airtable_sync_interval_minutes: int = 60
    # A payment closes a call when it happens within this many days after the call.
    attribution_window_days: int = 30
    # Flag calls the AI judged closed when no payment shows up after this many days.
    discrepancy_after_days: int = 7
    slack_review_channel: str = ""  # channel ID where uncertain matches and unidentified calls are posted

    # Weekly report schedule (local time in `timezone`)
    report_day_of_week: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "sat"
    report_hour: int = 9
    poll_interval_minutes: int = 15

    @property
    def airtable_enabled(self) -> bool:
        return bool(self.airtable_token and self.airtable_base_id and self.airtable_table)

    @property
    def company_domain_list(self) -> list[str]:
        return _split_csv(self.company_domains)

    @property
    def sales_title_keyword_list(self) -> list[str]:
        return _split_csv(self.sales_call_title_keywords)


@lru_cache
def get_settings() -> Settings:
    return Settings()
