from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# services/api/app/config.py -> project root is three levels up from app/
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    database_url: str = "sqlite:///./dev.db"
    founder_token: str = ""
    model_mode: str = "mock"

    max_task_retries: int = 2  # extra attempts after the first failure
    max_rework_rounds: int = 2  # QA FAIL -> rework loops before escalating to the founder
    approval_ttl_hours: int = 72


settings = Settings()
