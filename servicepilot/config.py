from re import fullmatch
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

SIMULATED_RECIPIENT = "+12065550100"
DEFAULT_ADVISOR_MODEL = "gpt-6-luna"
DEFAULT_ADVISOR_REASONING_EFFORT = "low"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_ignore_empty=True, hide_input_in_errors=True,
    )

    database_url: str
    dealership_api_keys: dict[str, SecretStr] = Field(default_factory=dict)
    enable_sms_simulation: bool = False
    staff_browser_origin: str | None = None
    enable_staff_sms_demo: bool = False
    enable_guided_demo: bool = False
    public_demo: bool = False
    demo_invite_code: SecretStr | None = None
    demo_session_minutes: int = Field(default=120, ge=10, le=480)
    demo_turn_limit: int = Field(default=65, ge=20, le=150)
    demo_reset_limit: int = Field(default=8, ge=0, le=20)
    demo_active_sessions: int = Field(default=15, ge=1, le=100)
    demo_sessions_per_hour: int = Field(default=30, ge=1, le=500)
    demo_retained_runs: int = Field(default=1000, ge=11, le=10000)
    demo_retention_hours: int = Field(default=24, ge=1, le=168)
    feedback_origin: str = "http://127.0.0.1:5173"
    appointment_reminder_hours: int = Field(default=24, ge=4, le=72)
    outreach_start_hour: int = Field(default=9, ge=0, le=22)
    outreach_end_hour: int = Field(default=18, ge=1, le=23)
    openai_api_key: SecretStr | None = None
    agent_model: str = Field(default=DEFAULT_ADVISOR_MODEL, min_length=1, max_length=120)
    agent_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    agent_max_output_tokens: int | None = Field(default=None, ge=256, le=8192)
    agent_timeout_seconds: float = Field(default=45, ge=1, le=120)
    agent_max_turns: int = Field(default=7, ge=1, le=10)
    agent_max_attempts: int = Field(default=3, ge=1, le=10)
    worker_poll_seconds: float = Field(default=1, ge=0.1, le=30)
    worker_heartbeat_file: str | None = None
    worker_concurrency: int = Field(default=4, ge=1, le=16)
    worker_retry_base_seconds: float = Field(default=2, ge=0.1, le=60)
    sms_delivery_max_attempts: int = Field(default=5, ge=1, le=10)
    sms_messages_per_minute: int = Field(default=12, ge=1, le=120)
    sms_transport: Literal["simulation", "twilio"] = "simulation"
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_number_routes: dict[str, str] = Field(default_factory=dict)
    sms_public_webhook_base_url: str | None = None

    @field_validator("staff_browser_origin", "feedback_origin")
    @classmethod
    def validate_browser_origin(cls, origin: str | None, info: ValidationInfo) -> str | None:
        if origin is None:
            return None
        url = urlsplit(origin)
        if (
            url.scheme not in ("http", "https") or not url.hostname or url.username or url.password
            or origin != f"{url.scheme}://{url.netloc}"
            or (url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"))
        ):
            raise ValueError(f"{info.field_name.upper()} must be an HTTPS origin or a loopback HTTP origin")
        return origin

    @model_validator(mode="after")
    def validate_twilio(self) -> "Settings":
        if self.outreach_start_hour >= self.outreach_end_hour:
            raise ValueError("Outreach end hour must follow the start hour")
        if self.public_demo and (
            not self.enable_guided_demo or not self.openai_api_key or self.dealership_api_keys
            or self.enable_staff_sms_demo or self.twilio_number_routes or self.twilio_auth_token
            or self.twilio_account_sid or self.sms_public_webhook_base_url
            or not self.feedback_origin.startswith("https://")
        ):
            raise ValueError("PUBLIC_DEMO requires guided demo, OpenAI, HTTPS and dedicated simulation settings")
        if self.enable_guided_demo and (
            not self.enable_sms_simulation or self.sms_transport != "simulation"
            or self.staff_browser_origin != self.feedback_origin
        ):
            raise ValueError("Guided demo requires simulation and matching staff and feedback origins")
        if self.sms_transport != "twilio":
            return self
        if not fullmatch(r"AC[0-9a-fA-F]{32}", self.twilio_account_sid or "") or not (
            self.twilio_auth_token and self.twilio_auth_token.get_secret_value()
        ):
            raise ValueError("Twilio requires an account SID and auth token")
        if not self.twilio_number_routes or any(
            number == SIMULATED_RECIPIENT or not fullmatch(r"\+[1-9][0-9]{1,14}", number) or not slug.strip()
            for number, slug in self.twilio_number_routes.items()
        ):
            raise ValueError("Twilio requires a mapping from real E.164 numbers to dealership slugs")
        base = self.sms_public_webhook_base_url or ""
        url = urlsplit(base)
        if (
            url.scheme != "https" or not url.hostname or url.username or url.password
            or any(char.isspace() for char in base) or "?" in base or "#" in base
        ):
            raise ValueError("Twilio requires an HTTPS public webhook base URL")
        self.sms_public_webhook_base_url = base.rstrip("/")
        self.twilio_account_sid = "AC" + self.twilio_account_sid[2:].lower()
        return self

    @field_validator("dealership_api_keys")
    @classmethod
    def validate_api_keys(cls, keys: dict[str, SecretStr]) -> dict[str, SecretStr]:
        values = [key.get_secret_value() for key in keys.values()]
        if any(not key or any(not 33 <= ord(char) <= 126 for char in key) for key in values):
            raise ValueError("Dealership API keys must contain visible ASCII characters only")
        if len(set(values)) != len(values):
            raise ValueError("Dealership API keys must be unique")
        return keys

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        try:
            url = make_url(value)
        except ArgumentError:
            raise ValueError("DATABASE_URL must be a PostgreSQL URL") from None
        if url.drivername != "postgresql+asyncpg" or not url.database:
            raise ValueError("DATABASE_URL must use postgresql+asyncpg and name a database")
        return value
