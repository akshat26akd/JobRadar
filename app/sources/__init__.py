"""Helpers shared by the job portal searches in portals.py."""
import html
import re
from datetime import datetime, timezone
from typing import Any

TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(value)
    text = re.sub(r"<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", text, flags=re.I)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def to_iso(value: Any) -> str | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            ts = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0).isoformat()
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def make_job(**kw) -> dict[str, Any]:
    job = {"source": "", "external_id": "", "company": "", "title": "", "location": "", "remote": False,
           "url": "", "apply_url": "", "description": "", "posted_at": None, "salary": ""}
    job.update(kw)
    job["external_id"] = str(job["external_id"])
    job["description"] = (job["description"] or "")[:8000]
    for key in ("url", "apply_url"):
        if not str(job[key] or "").startswith(("https://", "http://")):
            job[key] = ""
    job["apply_url"] = job["apply_url"] or job["url"]
    return job
