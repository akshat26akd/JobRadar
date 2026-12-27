import os
import secrets
import ssl
from pathlib import Path

APP_NAME = "JobRadar"  # shown everywhere in the app

BASE_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("JOBRADAR_DATA_DIR", BASE_DIR / "data"))
USERS_DIR = DATA_DIR / "users"
DB_PATH = DATA_DIR / "jobradar.db"

HOST = "127.0.0.1"
PORT = int(os.environ.get("JOBRADAR_PORT", "8765"))

GEMINI_MODEL = os.environ.get("JOBRADAR_GEMINI_MODEL", "gemini-3.5-flash-lite")

COUNTRY = "India"  # every portal search and location filter is limited to this country
MAX_RESUME_BYTES = 5 * 1024 * 1024
ALLOWED_RESUME_EXT = {".pdf", ".docx", ".txt"}

DATA_DIR.mkdir(parents=True, exist_ok=True)
USERS_DIR.mkdir(parents=True, exist_ok=True)


def user_dir(user_id: int) -> Path:
    path = USERS_DIR / str(int(user_id))
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_secret() -> str:
    key_file = DATA_DIR / ".session_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_urlsafe(48), encoding="utf-8")
    return key_file.read_text(encoding="utf-8").strip()


def ssl_context() -> ssl.SSLContext:
    # Uses the OS trust store, so corporate TLS-inspection certificates installed
    # in Windows are honoured without disabling verification.
    return ssl.create_default_context()
