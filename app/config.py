import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    database_url = os.getenv("DATABASE_URL", "sqlite:///./paysplit.db")
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    jwt_secret_key = os.getenv("JWT_SECRET_KEY")
    jwt_algorithm = "HS256"
    access_token_minutes = int(os.getenv("ACCESS_TOKEN_MINUTES", "60"))
    beneficiary_encryption_key = os.getenv("BENEFICIARY_ENCRYPTION_KEY")
    smile_id_partner_id = os.getenv("SMILE_ID_PARTNER_ID") or os.getenv(
        "SMILE_PARTNER_ID"
    )
    smile_id_api_key = os.getenv("SMILE_ID_API_KEY") or os.getenv("SMILE_API_KEY")
    smile_id_base_url = os.getenv(
        "SMILE_ID_BASE_URL", "https://testapi.smileidentity.com"
    )
    smile_id_callback_url = os.getenv("SMILE_ID_CALLBACK_URL") or (
        f"{os.environ['RENDER_EXTERNAL_URL'].rstrip('/')}/api/v1/kyc/webhook"
        if os.getenv("RENDER_EXTERNAL_URL")
        else None
    )
    smile_id_privacy_policy_url = os.getenv("SMILE_ID_PRIVACY_POLICY_URL")
    paystack_secret_key = os.getenv("PAYSTACK_SECRET_KEY")
    paystack_base_url = os.getenv("PAYSTACK_BASE_URL", "https://api.paystack.co")
    enable_transfers = os.getenv("ENABLE_TRANSFERS", "false").lower() == "true"
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_username = os.getenv("SMTP_USERNAME")
    smtp_password = os.getenv("SMTP_PASSWORD")
    smtp_from_email = os.getenv("SMTP_FROM_EMAIL")
    smtp_starttls = os.getenv("SMTP_STARTTLS", "true").lower() == "true"
    smtp_use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() == "true"
    password_reset_url = os.getenv(
        "PASSWORD_RESET_URL", "http://localhost:3000/reset-password"
    )
    auto_create_tables = os.getenv("AUTO_CREATE_TABLES", "true").lower() == "true"


settings = Settings()
