"""Environment-backed application settings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated runtime configuration."""

    app_name: str = "FlowPilot"
    environment: str = "development"
    database_url: str = "sqlite:///./flowpilot.db"
    jwt_secret: SecretStr = Field(default=SecretStr("local-development-only-change-me"))
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 720  # one shift; tokens live in the tab (sessionStorage)
    llm_provider: Literal["gemini", "groq", "ollama"] = "ollama"
    llm_model: str = "llama3.2"
    llm_api_key: SecretStr = SecretStr("")
    llm_base_url: str = "http://localhost:11434/v1"
    llm_temperature: float = 0.2
    # live: call the provider and record responses; replay: recorded only; off: templates only
    llm_mode: Literal["live", "replay", "off"] = "live"
    llm_recordings_dir: str = "data/llm_recordings"
    llm_timeout_seconds: float = 30.0
    # Fallback chain used by backend/harness/router.py, tried in order; then the replay cache.
    # Providers without a key are skipped. Empty = only LLM_PROVIDER above.
    llm_chain: str = "gemini,groq,ollama"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash"
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_model: str = ""  # empty = LLM_MODEL when LLM_PROVIDER=ollama, else skip Ollama
    ollama_base_url: str = "http://localhost:11434/v1"
    # Agent harness
    harness_max_steps: int = 6
    harness_agent_timeout_seconds: float = 45.0
    trace_enabled: bool = True
    # Accounts
    login_max_attempts: int = 5
    login_lock_minutes: int = 15
    # Scripted 3-minute tour at /demo (presentations only)
    demo_mode_enabled: bool = False
    # Prototype only: role picker on the sign-in screen signs in without a password (refused in production)
    quick_signin_enabled: bool = False
    # Dummy accounts (one per role, published password) listed on the sign-in screen; refused in production
    dummy_accounts_enabled: bool = False
    # Integrations (docs/specs/14-integrations.md)
    facility_stale_hours: float = 12.0
    ihip_mode: Literal["mock", "manual"] = "manual"  # manual: submit needs the IHIP portal acknowledgement number
    abdm_mode: Literal["mock", "sandbox"] = "mock"
    abdm_gateway_url: str = "https://dev.abdm.gov.in/gateway"
    abdm_client_id: str = ""
    abdm_client_secret: SecretStr = SecretStr("")
    # Speech-to-text (Whisper). auto: Groq if a Groq key is set, else local faster-whisper if installed.
    stt_provider: Literal["auto", "groq", "faster_whisper", "none"] = "auto"
    stt_model: str = "whisper-large-v3"
    stt_api_key: SecretStr = SecretStr("")
    stt_base_url: str = "https://api.groq.com/openai/v1"
    stt_local_model: str = "small"
    # Minutes a doctor would typically spend writing these by hand (time-saved estimate).
    scribe_manual_note_minutes: float = 8.0
    scribe_manual_document_minutes: float = 4.0
    # Staffing and reports
    staffing_weekly_hours_cap: float = 48.0
    reports_nightly_at: str = "23:30"  # IST wall clock; set "" to disable the nightly job
    # Smart OPD
    abha_mock_otp: str = "123456"  # mock ABHA lookup only; real ABDM sends an OTP to the linked mobile
    twilio_account_sid: str = ""
    twilio_auth_token: SecretStr = SecretStr("")
    twilio_whatsapp_from: str = ""  # e.g. whatsapp:+14155238886 (Twilio sandbox)
    public_base_url: str = ""  # public URL Twilio calls, used to verify its request signature
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    # Also allow the app when opened from another device on the hospital network (private IPs, *.local).
    # Set CORS_ORIGIN_REGEX="" to allow only CORS_ORIGINS.
    cors_origin_regex: str = (r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|"
                              r"172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|[A-Za-z0-9-]+\.local)(:\d+)?$")

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    @model_validator(mode="after")
    def require_production_jwt_secret(self) -> "Settings":
        """Prevent the development signing key from being used in production."""
        secret = self.jwt_secret.get_secret_value()
        if self.environment.casefold() == "production" and (
            secret in ("local-development-only-change-me", "replace-with-a-long-random-secret") or len(secret) < 32
        ):
            raise ValueError("Production requires a unique JWT_SECRET of 32+ characters")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return one cached settings instance."""
    return Settings()
