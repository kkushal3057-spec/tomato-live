import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./tomato.db")
    jwt_secret: str = os.getenv("JWT_SECRET", "dev-jwt-secret-change-me")
    webhook_secret: str = os.getenv(
        "WEBHOOK_SECRET", "whsec_aiopen_r2_test"
    )
    eval_enabled: bool = os.getenv("ENABLE_EVAL_ACTORS", "true").lower() in {
        "1",
        "true",
        "yes",
    }
    dispatch_radius_km: float = float(
        os.getenv("DISPATCH_RADIUS_KM", "8")
    )
    offer_timeout_seconds: float = float(
        os.getenv("OFFER_TIMEOUT_SECONDS", "30")
    )


settings = Settings()
