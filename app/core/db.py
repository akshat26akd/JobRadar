import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import DATA_DIR, DB_PATH

if not DB_PATH.exists():
    # Until 27 Dec 2026 the database had another name. The -wal file holds the latest changes, so it moves first.
    for _part in ("-wal", "-shm", ""):
        _old = DATA_DIR / f"jobhunt.db{_part}"
        if _old.exists():
            _old.replace(DATA_DIR / f"{DB_PATH.name}{_part}")

_lock = threading.RLock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")
_conn.execute("PRAGMA foreign_keys=ON")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    pw_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    resume_filename TEXT,
    resume_path TEXT,
    resume_text TEXT,
    profile_json TEXT NOT NULL DEFAULT '{}',
    prefs_json TEXT NOT NULL DEFAULT '{}',
    onboarded INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS secrets (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value BLOB NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS ai_models (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    models_json TEXT NOT NULL,
    PRIMARY KEY (user_id, provider)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    company TEXT,
    title TEXT,
    location TEXT,
    remote INTEGER NOT NULL DEFAULT 0,
    url TEXT,
    apply_url TEXT,
    description TEXT,
    posted_at TEXT,
    salary TEXT,
    found_at TEXT NOT NULL,
    heuristic_score INTEGER,
    score INTEGER,
    score_reason TEXT,
    missing_skills TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    kit_json TEXT,
    notes TEXT,
    applied_at TEXT,
    updated_at TEXT,
    UNIQUE (user_id, source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_user_status ON jobs(user_id, status);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id, id);
CREATE TABLE IF NOT EXISTS llm_usage (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS model_usage (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day, model)
);
CREATE TABLE IF NOT EXISTS email_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    msg_id TEXT NOT NULL,
    ts TEXT,
    sender TEXT,
    subject TEXT,
    classification TEXT,
    UNIQUE (user_id, msg_id)
);
CREATE TABLE IF NOT EXISTS portal_status (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    logged_in INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT,
    last_search_at TEXT,
    last_result TEXT,
    PRIMARY KEY (user_id, platform)
);
CREATE TABLE IF NOT EXISTS company_sites (
    site TEXT PRIMARY KEY,
    searched_at TEXT,
    filter_json TEXT,
    filter_at TEXT
);
CREATE TABLE IF NOT EXISTS found_companies (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    system TEXT,
    site TEXT,
    checked_at TEXT
);
"""

# Columns added after the first release, so existing databases are upgraded in place.
ADDED_COLUMNS = {
    "users": {"photo": "TEXT"},
    "profiles": {"run_no": "INTEGER NOT NULL DEFAULT 0", "lookups_day": "TEXT", "lookups_forgotten": "INTEGER NOT NULL DEFAULT 0"},
    "jobs": {"first_run": "INTEGER", "last_run": "INTEGER", "seen_count": "INTEGER NOT NULL DEFAULT 1",
             "duplicate_of": "INTEGER", "contacts_json": "TEXT", "contacts_at": "TEXT",
             "review_run": "INTEGER", "kept": "INTEGER NOT NULL DEFAULT 0",
             "recommended": "INTEGER NOT NULL DEFAULT 0"},
    "portal_status": {"browser": "TEXT"},
}

# The run in which a job came up for review. It can be later than the run that found it, because scoring may wait.
REVIEW_RUN = "COALESCE(review_run, first_run, 0)"

with _lock:
    _conn.executescript(SCHEMA)
    for _table, _columns in ADDED_COLUMNS.items():
        _existing = {r["name"] for r in _conn.execute(f"PRAGMA table_info({_table})")}
        for _name, _type in _columns.items():
            if _name not in _existing:
                _conn.execute(f"ALTER TABLE {_table} ADD COLUMN {_name} {_type}")
    _conn.execute("DELETE FROM secrets WHERE key IN ('adzuna_app_id', 'adzuna_app_key')")  # source was removed


@contextmanager
def transaction():
    """Group many writes into one commit. Don't await inside the block."""
    with _lock:
        _conn.execute("BEGIN")
        try:
            yield
        except BaseException:
            _conn.execute("ROLLBACK")
            raise
        _conn.execute("COMMIT")


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def query(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def one(sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
    with _lock:
        row = _conn.execute(sql, args).fetchone()
        return dict(row) if row else None


def execute(sql: str, args: tuple | list = ()) -> int:
    """Returns the new row id for an INSERT, otherwise the number of rows changed."""
    with _lock:
        cur = _conn.execute(sql, args)
        return cur.lastrowid if sql.lstrip()[:6].upper() == "INSERT" else cur.rowcount


def insert_returning_new(sql: str, args: tuple | list) -> bool:
    """Run an INSERT OR IGNORE and report whether a row was actually inserted."""
    with _lock:
        return _conn.execute(sql, args).rowcount > 0


# ---------- domain helpers ----------

def get_profile_row(user_id: int) -> dict[str, Any]:
    row = one("SELECT * FROM profiles WHERE user_id=?", (user_id,))
    if not row:
        execute("INSERT INTO profiles (user_id, updated_at) VALUES (?, ?)", (user_id, now()))
        row = one("SELECT * FROM profiles WHERE user_id=?", (user_id,))
    row["profile"] = json.loads(row.get("profile_json") or "{}")
    row["prefs"] = json.loads(row.get("prefs_json") or "{}")
    return row


def save_profile(user_id: int, profile: dict) -> None:
    get_profile_row(user_id)
    execute("UPDATE profiles SET profile_json=?, updated_at=? WHERE user_id=?",
            (json.dumps(profile), now(), user_id))


def save_name(user_id: int, name: str) -> None:
    """The account and the profile share one name, which signs the letters."""
    execute("UPDATE users SET name=? WHERE id=?", (name, user_id))
    save_profile(user_id, {**get_profile_row(user_id)["profile"], "name": name})


def save_prefs(user_id: int, prefs: dict) -> None:
    get_profile_row(user_id)
    execute("UPDATE profiles SET prefs_json=?, updated_at=? WHERE user_id=?",
            (json.dumps(prefs), now(), user_id))


def log_event(user_id: int, message: str, level: str = "info") -> None:
    execute("INSERT INTO events (user_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (user_id, now(), level, message[:1000]))
    execute("DELETE FROM events WHERE user_id=? AND id < (SELECT COALESCE(MAX(id),0) - 2000 FROM events WHERE user_id=?)",
            (user_id, user_id))


def last_run_warnings(user_id: int) -> int:
    return one("SELECT COUNT(*) AS n FROM events WHERE user_id=? AND level<>'info' AND id > (SELECT COALESCE(MAX(id), 0) "
               "FROM events WHERE user_id=? AND message='Run started')", (user_id, user_id))["n"]


def llm_calls_today(user_id: int) -> int:
    day = datetime.now().strftime("%Y-%m-%d")
    row = one("SELECT calls FROM llm_usage WHERE user_id=? AND day=?", (user_id, day))
    return row["calls"] if row else 0


def quota_day() -> str:
    """Google counts its daily limits per day in UTC-8."""
    return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


def model_calls_today(user_id: int) -> dict[str, int]:
    rows = query("SELECT model, calls FROM model_usage WHERE user_id=? AND day=?", (user_id, quota_day()))
    return {r["model"]: r["calls"] for r in rows}


def add_llm_call(user_id: int, model: str) -> None:
    execute("INSERT INTO model_usage (user_id, day, model, calls) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(user_id, day, model) DO UPDATE SET calls = calls + 1", (user_id, quota_day(), model))
    day = datetime.now().strftime("%Y-%m-%d")
    execute("INSERT INTO llm_usage (user_id, day, calls) VALUES (?, ?, 1) "
            "ON CONFLICT(user_id, day) DO UPDATE SET calls = calls + 1", (user_id, day))


def record_search(user_id: int, platform: str, result: str) -> None:
    execute("INSERT INTO portal_status (user_id, platform, last_search_at, last_result) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, platform) DO UPDATE SET last_search_at=excluded.last_search_at, "
            "last_result=excluded.last_result", (user_id, platform, now(), result[:300]))


def job_counts(user_id: int) -> dict[str, int]:
    rows = query("SELECT status, COUNT(*) AS n FROM jobs WHERE user_id=? GROUP BY status", (user_id,))
    return {r["status"]: r["n"] for r in rows}
