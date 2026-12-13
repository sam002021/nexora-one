import os
from functools import lru_cache


class Settings:
    APP_NAME: str = "NEXORA ONE"
    APP_TAGLINE: str = "Business. Intelligence. Forward."
    API_PREFIX: str = "/api/v1"
    SECRET_KEY: str = os.getenv("NEXORA_SECRET_KEY", "nexora-dev-secret-change-in-production")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))
    DATABASE_PATH: str = os.getenv("NEXORA_DB_PATH", os.path.join(os.getcwd(), "nexora_one.db"))
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    AI_TIMEOUT_SECONDS: float = float(os.getenv("AI_TIMEOUT_SECONDS", "25.0"))


@lru_cache()
def get_settings() -> Settings:
    return Settings()
