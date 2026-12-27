"""Read-only Gmail (IMAP) sync that detects application replies and updates job statuses."""
import asyncio
import email
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime

from ..core import db, security
from ..core.config import ssl_context

RULES = [
    ("offer", ("offer letter", "pleased to offer", "extend an offer", "offer of employment")),
    ("rejected", ("unfortunately", "not moving forward", "not to move forward", "other candidates",
                  "regret to inform", "decided to pursue", "will not be proceeding", "position has been filled")),
    ("interview", ("interview", "schedule a call", "your availability", "next steps", "assessment",
                   "coding challenge", "phone screen", "hackerrank", "codility")),
    ("acknowledged", ("application received", "thank you for applying", "thanks for applying",
                      "we have received your application", "received your application")),
]
JOB_ALERT_SENDER = re.compile(r"job-?_?alert|jobs-listings|newsletter|recommend", re.I)
STATUS_RANK = {"applied": 1, "interview": 2, "offer": 3}


def classify(text: str) -> str | None:
    lower = text.lower()
    for label, phrases in RULES:
        if any(p in lower for p in phrases):
            return label
    return None


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        return value


def _body(msg: email.message.Message) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_type() in ("text/plain", "text/html") and not part.get_filename():
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
            if part.get_content_type() == "text/html":
                text = re.sub(r"<[^>]+>", " ", text)
            return re.sub(r"\s+", " ", text)[:4000]
    return ""


def _fetch(address: str, password: str, days: int) -> list[dict]:
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    out = []
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ssl_context(), timeout=30) as imap:
        imap.login(address, password)
        imap.select("INBOX", readonly=True)
        _, data = imap.search(None, "SINCE", since)
        ids = (data[0] or b"").split()[-300:]
        for num in ids:
            _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            if not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            try:
                ts = parsedate_to_datetime(msg.get("Date")).isoformat()
            except (TypeError, ValueError):
                ts = None
            out.append({"msg_id": msg.get("Message-ID") or f"{num.decode()}-{ts}", "ts": ts,
                        "sender": _decode(msg.get("From")), "subject": _decode(msg.get("Subject")),
                        "body": _body(msg)})
    return out


def _parse_ts(value: str | None) -> datetime | None:
    try:
        ts = datetime.fromisoformat(value or "")
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _match_job(message: dict, jobs: list[dict]) -> dict | None:
    """The application an email is about: same company, applied before the email, title mentioned if possible."""
    if JOB_ALERT_SENDER.search(message["sender"]):
        return None
    text = f"{message['sender']} {message['subject']} {message['body']}".lower()
    sent = _parse_ts(message["ts"])
    found = []
    for job in jobs:
        company = (job["company"] or "").lower()
        applied = _parse_ts(job["applied_at"])
        if len(company) < 3 or not re.search(r"(?<![a-z])" + re.escape(company) + r"(?![a-z])", text):
            continue
        if sent and applied and sent < applied - timedelta(hours=12):
            continue
        found.append(job)
    return next((j for j in found if j["title"] and j["title"].lower() in text), found[0] if found else None)


async def sync(user_id: int, prefs: dict) -> str:
    address = prefs.get("gmail_address")
    password = security.get_secret(user_id, "gmail_app_password")
    if not address or not password:
        return "Gmail not configured"
    messages = await asyncio.to_thread(_fetch, address, password, int(prefs.get("email_lookback_days") or 14))
    jobs = db.query("SELECT id, company, title, status, applied_at FROM jobs WHERE user_id=? AND status IN "
                    "('applied','interview','offer')", (user_id,))
    updated = 0
    for m in messages:
        if db.one("SELECT 1 FROM email_events WHERE user_id=? AND msg_id=?", (user_id, m["msg_id"])):
            continue
        job = _match_job(m, jobs)
        if not job:
            continue
        label = classify(f"{m['subject']} {m['body']}")
        db.execute("INSERT OR IGNORE INTO email_events (user_id, job_id, msg_id, ts, sender, subject, classification) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (user_id, job["id"], m["msg_id"], m["ts"], m["sender"][:200], m["subject"][:300], label))
        new_status = None
        if label == "rejected":
            new_status = "rejected"
        elif label in ("interview", "offer") and STATUS_RANK[label] > STATUS_RANK.get(job["status"], 0):
            new_status = label
        if new_status:
            db.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?", (new_status, db.now(), job["id"]))
            job["status"] = new_status
            updated += 1
            db.log_event(user_id, f"Email from {job['company']}: '{m['subject'][:80]}' -> {new_status}")
    return f"Checked {len(messages)} emails, updated {updated} applications"
