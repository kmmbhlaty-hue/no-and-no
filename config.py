import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    bot_token: str
    ivasms_api_key: str
    ivasms_base_url: str
    admin_ids: tuple[int, ...]
    default_number_price: float
    otp_timeout_minutes: int
    poll_interval_seconds: int
    db_path: str
    default_referral_reward: float
    default_daily_bonus: float
    default_required_channels: str
    default_activations_channel: str
    default_support_username: str
    developer_name: str


def load_config() -> Config:
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    ivasms_api_key = os.getenv("IVASMS_API_KEY", "").strip()
    if not bot_token or bot_token == "your_telegram_bot_token_here":
        raise RuntimeError("يرجى وضع BOT_TOKEN الصحيح في ملف .env")
    if not ivasms_api_key or ivasms_api_key == "your_ivasms_api_key_here":
        raise RuntimeError("يرجى وضع IVASMS_API_KEY الصحيح في ملف .env")

    raw_admins = os.getenv("ADMIN_IDS", "")
    admin_ids = tuple(
        int(x.strip()) for x in raw_admins.split(",") if x.strip().isdigit()
    )

    env_db_path = os.getenv("DB_PATH", "").strip()
    if env_db_path:
        db_path = env_db_path
    elif os.path.isdir("/app/data"):
        db_path = "/app/data/bot_data.db"
    else:
        db_path = "bot_data.db"

    return Config(
        bot_token=bot_token,
        ivasms_api_key=ivasms_api_key,
        ivasms_base_url=os.getenv("IVASMS_BASE_URL", "https://www.ivasms.com/api/v1").rstrip("/"),
        admin_ids=admin_ids,
        default_number_price=float(os.getenv("DEFAULT_NUMBER_PRICE", "1.0")),
        otp_timeout_minutes=int(os.getenv("OTP_TIMEOUT_MINUTES", "10")),
        poll_interval_seconds=max(7, int(os.getenv("POLL_INTERVAL_SECONDS", "12"))),
        db_path=db_path,
        default_referral_reward=float(os.getenv("REFERRAL_REWARD", "0.25")),
        default_daily_bonus=float(os.getenv("DAILY_BONUS", "0.10")),
        default_required_channels=os.getenv("REQUIRED_CHANNELS", "@hhhhhhhhhhhhhxd").strip(),
        default_activations_channel=os.getenv("ACTIVATIONS_CHANNEL", "@hhhhhhhhhhhhhxd").strip(),
        default_support_username=os.getenv("SUPPORT_USERNAME", "").strip(),
        developer_name="NO AND NO",
    )
