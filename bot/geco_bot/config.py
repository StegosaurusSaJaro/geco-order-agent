import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    db_url: str
    model: str
    fallback_model: str
    review_threshold_usd: Decimal
    quantity_factor: Decimal
    quantity_min_history: int
    poll_seconds: float
    FLOOD_MAX_MESSAGES: int = 8
    FLOOD_WINDOW_SECONDS: int = 60
    REPEAT_MAX_MESSAGES: int = 3
    business_days: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
    business_start_hour: int = 8
    business_end_hour: int = 17
    business_timezone: str = "Asia/Manila"
    team_seconds: float = 5.0
    question_seconds: float = 1.0


def load_settings() -> Settings:
    load_dotenv(ENV_FILE)
    return Settings(
        telegram_bot_token=os.environ["TELEGRAM_BOT_TOKEN"],
        db_url=os.environ["SUPABASE_DB_URL"],
        model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        fallback_model=os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite"),
        review_threshold_usd=Decimal(os.environ.get("REVIEW_THRESHOLD_USD") or "2000"),
        quantity_factor=Decimal(os.environ.get("QUANTITY_FACTOR") or "3"),
        quantity_min_history=int(os.environ.get("QUANTITY_MIN_HISTORY") or "2"),
        poll_seconds=float(os.environ.get("POLL_SECONDS") or "5"),
        FLOOD_MAX_MESSAGES=int(os.environ.get("FLOOD_MAX_MESSAGES") or "8"),
        FLOOD_WINDOW_SECONDS=int(os.environ.get("FLOOD_WINDOW_SECONDS") or "60"),
        REPEAT_MAX_MESSAGES=int(os.environ.get("REPEAT_MAX_MESSAGES") or "3"),
        business_days=tuple(
            int(d.strip())
            for d in (os.environ.get("BUSINESS_DAYS") or "0,1,2,3,4,5").split(",")
            if d.strip()
        ),
        business_start_hour=int(os.environ.get("BUSINESS_START_HOUR") or "8"),
        business_end_hour=int(os.environ.get("BUSINESS_END_HOUR") or "17"),
        business_timezone=os.environ.get("BUSINESS_TIMEZONE") or "Asia/Manila",
        team_seconds=float(os.environ.get("TEAM_SECONDS") or "5"),
        question_seconds=float(os.environ.get("QUESTION_SECONDS") or "1"),
    )
