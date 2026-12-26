import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

load_dotenv(BASE_DIR / ".env")


def _parse_id_list(raw: str) -> list[int]:
    ids: list[int] = []
    for part in raw.replace(",", " ").split():
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            pass
    return ids


def _parse_channel_list(raw: str) -> list[str]:
    return [c.strip() for c in raw.replace(",", " ").split() if c.strip()]


BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
OWNER_IDS: list[int] = _parse_id_list(os.getenv("OWNER_ID", ""))
DEFAULT_CHANNEL_IDS: list[str] = _parse_channel_list(os.getenv("CHANNEL_ID", ""))

ANIHOME_API_BASE: str = os.getenv("ANIHOME_API_BASE", "https://anihome-guj8.onrender.com").rstrip("/")
DEFAULT_BUTTON_TEXT: str = os.getenv("BUTTON_TEXT", "Watch Now").strip() or "Watch Now"
AUTO_POST_DEFAULT: bool = os.getenv("AUTO_POST", "true").strip().lower() in ("true", "1", "yes")

MONGO_URI: str = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME: str = os.getenv("MONGO_DB_NAME", "anihome_poster_bot").strip()

PORT: int = int(os.getenv("PORT", "10000"))
REQUEST_TIMEOUT: float = float(os.getenv("REQUEST_TIMEOUT", "35"))
POST_DELAY_SECONDS: int = max(0, int(os.getenv("POST_DELAY_SECONDS", "300")))
SCHEDULE_POLL_FALLBACK_SECONDS: int = max(60, int(os.getenv("SCHEDULE_POLL_FALLBACK_SECONDS", "120")))

DEFAULT_CAPTION_TEMPLATE: str = os.getenv(
    "CAPTION_TEMPLATE",
    (
        "<blockquote>〄 {title} •</blockquote>\n"
        "<blockquote>╭━━━━━━━━━━━━━━━━━━━━━\n"
        "➣ Season: {season}\n"
        "➣ Episodes: {episode} [ Latest Episode ]\n"
        "➣ Genres : {genres}\n"
        "➣ Audio: Japanese\n"
        "➣ Quality: Multi Quality [Hindi Sub]\n"
        "╰━━━━━━━━━━━━━━━━━━━━━</blockquote>\n"
        "╭━━━━━━━━━━━━━━━━━╮\n"
        '🔥 ♡<a href="https://t.me/DarkSoulAcademy">DαɾƙSσυʅAƈαԃҽɱყ</a>✦ 🔥\n'
        "╰━━━━━━━━━━━━━━━━━╯"
    ),
).replace("\\n", "\n")
