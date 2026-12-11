import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# Часовой пояс в часах от UTC (например, 3 = Москва, 7 = Новосибирск/Красноярск)
TZ_OFFSET_HOURS = int(os.getenv("TZ_OFFSET_HOURS", "7"))
LOCAL_TZ = timezone(timedelta(hours=TZ_OFFSET_HOURS))

# Облачная база PostgreSQL (Neon / Supabase). Если не задана — используется локальный SQLite.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# Путь к локальной базе SQLite (если DATABASE_URL не задан)
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "tasks.db")))

# Порт для встроенного healthcheck (Render / Koyeb / Railway задают PORT автоматически)
PORT = int(os.getenv("PORT", "0"))

if not TELEGRAM_BOT_TOKEN:
    raise RuntimeError("Не найден TELEGRAM_BOT_TOKEN в файле .env")

if not GEMINI_API_KEY:
    raise RuntimeError("Не найден GEMINI_API_KEY в файле .env")


def now_local() -> datetime:
    """Возвращает текущее локальное время (naive) с учётом TZ_OFFSET_HOURS, независимо от часового пояса сервера."""
    return datetime.now(LOCAL_TZ).replace(tzinfo=None)
