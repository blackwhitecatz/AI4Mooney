"""Application configuration loaded from environment variables / a local .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_RUN_TIME = "15:10"
EARLIEST_DAILY_RUN_TIME = "15:10"  # Beijing time, after the A-share close
APP_NAME = "AI4Mooney"
APP_VERSION = "0.1.0"


@dataclass
class Settings:
    db_path: Path
    hithink_api_key: str = ""
    hithink_base_url: str = "https://fuyao.aicubes.cn"
    deepseek_api_key: str = ""
    deepseek_model: str = DEFAULT_MODEL
    deepseek_base_url: str = "https://api.deepseek.com"
    host: str = "127.0.0.1"
    port: int = 8000
    project_dir: Path = BASE_DIR
    run_time: str = DEFAULT_RUN_TIME
    initial_capital: float = 200000.0

    def __post_init__(self) -> None:
        self.db_path = Path(self.db_path)
        self.project_dir = Path(self.project_dir)

    def with_db(self, path: str | Path) -> "Settings":
        return replace(self, db_path=Path(path))


def load_settings() -> Settings:
    db_env = os.getenv("AI4MOONEY_DB")
    db_path = Path(db_env) if db_env else BASE_DIR / "data" / "ai4mooney.sqlite3"
    return Settings(
        db_path=db_path,
        hithink_api_key=os.getenv("HITHINK_FINANCE_API_KEY", "").strip(),
        hithink_base_url=os.getenv("HITHINK_BASE_URL", "https://fuyao.aicubes.cn").strip(),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip(),
        host=os.getenv("APP_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=int(os.getenv("APP_PORT", "8000") or "8000"),
        initial_capital=float(os.getenv("AI4MOONEY_INITIAL_CAPITAL", "200000") or "200000"),
    )
