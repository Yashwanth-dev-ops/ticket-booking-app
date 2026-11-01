"""Application settings.

All configuration comes from environment variables prefixed with TB_
(or a local .env file during development). Nothing environment-specific
is hard-coded, so the same code runs on a laptop, in staging and in
production with different settings.
"""

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="TB_", extra="ignore")

    env: str = "development"  # development | production | test
    secret_key: str = "change-me"
    base_url: str = "http://localhost:8000"
    display_timezone: str = "Asia/Kolkata"

    database_url: str = "postgresql+psycopg://ticketing:ticketing@localhost:5432/ticketing"
    db_pool_size: int = 5
    db_max_overflow: int = 10

    redis_url: str = "redis://localhost:6379/0"
    queue_name: str = "default"
    queue_sync: bool = False  # run background jobs inline (tests only)

    storage_backend: str = "local"  # local | s3
    local_media_dir: str = "./media"
    s3_bucket: str = ""
    s3_region: str = "ap-south-1"
    max_poster_bytes: int = 5 * 1024 * 1024

    email_backend: str = "console"  # console | smtp | memory
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "tickets@example.com"
    smtp_starttls: bool = True

    payment_backend: str = "fake"
    convenience_fee_percent: float = 4.0  # demo pricing
    gst_percent: float = 18.0  # demo: GST charged on the convenience fee
    company_name: str = "TicketBox (demo)"
    company_gstin: str = "DEMO-GSTIN-0000"

    seat_hold_minutes: int = 10
    max_seats_per_booking: int = 8
    events_cache_seconds: int = 30

    log_level: str = "INFO"
    log_json: bool = True
    session_cookie_secure: bool = False

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @model_validator(mode="after")
    def _check_production_safety(self) -> "Settings":
        # Refuse to start in production with unsafe defaults.
        if self.env == "production":
            if self.secret_key == "change-me" or len(self.secret_key) < 32:
                raise ValueError("TB_SECRET_KEY must be set to a random value of at least 32 characters in production")
            if self.email_backend == "memory" or self.queue_sync:
                raise ValueError("test-only settings (memory email, sync queue) are not allowed in production")
            if self.payment_backend == "fake":
                raise ValueError("the fake payment gateway is not allowed in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
