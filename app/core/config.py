from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    app_name: str = "PaySplit API"
    app_env: str = "development"
    debug: bool = True
    api_v1_prefix: str = "/api/v1"
    frontend_url: str = "http://localhost:3000"

    # Database (Supabase PostgreSQL)
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/paysplit"

    # Redis & Celery (Upstash Redis)
    redis_url: str = "redis://localhost:6379/0"
    celery_task_always_eager: bool = False

    # JWT Authentication
    jwt_secret_key: str = "change-me-in-env-before-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # Email (Resend)
    resend_api_key: str = ""
    email_from: str = "PaySplit <onboarding@resend.dev>"

    # Payments (Paystack)
    paystack_secret_key: str = ""
    paystack_public_key: str = ""
    paystack_base_url: str = "https://api.paystack.co"
    paystack_webhook_secret: str = ""

    # KYC & Liveness (Dojah)
    dojah_app_id: str = ""
    dojah_secret_key: str = ""
    dojah_base_url: str = "https://sandbox.dojah.io"
    dojah_webhook_secret: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
