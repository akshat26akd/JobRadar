"""What the pages share: templates, messages, the signed-in user and a few summaries."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..core import db
from ..core.config import APP_NAME, COUNTRY
from ..outreach import contacts, writer
from ..search import browser

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.globals["app_name"] = APP_NAME


def day(value: str | None) -> str:
    """'2026-12-22T20:10:00+00:00' -> '23 Dec' in this computer's time zone (with the year if it isn't this year)."""
    try:
        local = datetime.fromisoformat(value or "").astimezone()
    except ValueError:
        return ""
    return f"{local.day} {local:%b}" + ("" if local.year == datetime.now().year else f" {local.year}")


def clock(value: str | None) -> str:
    """'2026-12-22T20:10:00+00:00' -> '23 Dec, 01:40' in this computer's time zone."""
    return f"{day(value)}, {datetime.fromisoformat(value).astimezone():%H:%M}" if day(value) else ""


templates.env.filters["day"] = day
templates.env.filters["clock"] = clock
templates.env.filters["tint"] = lambda name: sum(map(ord, name or "")) % 6  # a steady colour for each company
templates.env.filters["gmail_draft"] = lambda kit: (
    "https://mail.google.com/mail/?view=cm&fs=1&to=" + quote(kit.get("email_to") or "")
    + "&su=" + quote(kit.get("email_subject") or "")
    + "&body=" + quote(kit.get("email_body") or ""))
STATUS_LABELS = {
    "ready": "Ready to apply", "matched": "Matched", "applied": "Applied", "interview": "Interview",
    "offer": "Offer", "rejected": "Rejected", "low": "Low match", "skipped": "Skipped", "new": "Unscored",
    "filtered": "Filtered out", "cleared": "Cleared", "duplicate": "Same job, listed twice",
}
TEMPLATE_USED = "Gemini isn't available right now, so this is a basic template. You can rewrite it later."
APPLIED_STATUSES = ("applied", "interview", "offer", "rejected")
MANUAL_STATUSES = ["matched", "ready", "applied", "interview", "offer", "rejected", "skipped"]
# Onboarding steps stored in profiles.onboarded
STEP_RESUME, STEP_PROFILE, STEP_PREFS, STEP_DONE = 0, 1, 2, 3


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append([kind, message])


def saved(request: Request, url: str, message: str, kind: str = "success", **extra):
    """The answer to a settings form: JSON if the page saved it by itself, otherwise a message on the reloaded page."""
    if request.headers.get("x-autosave"):
        return JSONResponse({"ok": kind != "error", "message": message, **extra})
    flash(request, message, kind)
    return RedirectResponse(url, status_code=303)


def current_user(request: Request) -> dict | None:
    uid = request.session.get("uid")
    return db.one("SELECT id, email, name, photo FROM users WHERE id=?", (uid,)) if uid else None


def require_user(request: Request, onboarded: bool = True) -> dict:
    user = current_user(request)
    if not user:
        raise Redirect("/login")
    if onboarded and db.get_profile_row(user["id"])["onboarded"] < STEP_DONE:
        raise Redirect("/onboarding")
    return user


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("user", current_user(request))
    ctx["flashes"] = request.session.pop("flash", [])
    ctx["status_labels"] = STATUS_LABELS
    ctx["platforms"] = browser.PLATFORMS
    return templates.TemplateResponse(request, name, ctx)


def contact_context(job: dict) -> dict:
    """The people to contact and the letters addressed to them."""
    people = contacts.people_for(job)
    kit = writer.present(json.loads(job["kit_json"]) if job["kit_json"] else None, people)
    return {"kit": kit, "people": people, "company_url": contacts.saved(job).get("company_url", ""),
            "looked_up": bool(job["contacts_at"]), "search_links": writer.recruiter_links(job["company"] or "", COUNTRY)}


def also_on(user_id: int, job_id: int) -> list[dict]:
    """Links to other listings of the same job."""
    return [{"key": r["source"], "label": browser.PLATFORMS[r["source"]]["label"], "url": r["url"]} for r in db.query(
        "SELECT source, url FROM jobs WHERE user_id=? AND duplicate_of=? AND status='duplicate' ORDER BY id",
        (user_id, job_id)) if r["source"] in browser.PLATFORMS and r["url"]]


def portal_context(request: Request, user_id: int) -> dict:
    """What the portal connection panel needs. Also shows the result of the last connection attempt."""
    mgr = browser.manager(user_id)
    if mgr.notice:
        flash(request, mgr.notice[1], mgr.notice[0])
        mgr.notice = None
    return {"portal_status": browser.portal_status(user_id),
            "connecting": [browser.PLATFORMS[p]["label"] for p in mgr.connecting]}


def week_progress(user_id: int, goal: int) -> dict:
    """Applications sent this week, day by day, and how many weeks in a row had at least one."""
    today = datetime.now().astimezone().date()
    monday = today - timedelta(days=today.weekday())
    sent = [datetime.fromisoformat(r["applied_at"]).astimezone().date() for r in db.query(
        "SELECT applied_at FROM jobs WHERE user_id=? AND applied_at IS NOT NULL AND status IN "
        f"({','.join('?' * len(APPLIED_STATUSES))})", (user_id, *APPLIED_STATUSES))]
    counts = [sum(d == monday + timedelta(days=i) for d in sent) for i in range(7)]
    weeks = {d - timedelta(days=d.weekday()) for d in sent}
    week, streak = monday if monday in weeks else monday - timedelta(days=7), 0
    while week in weeks:
        streak += 1
        week -= timedelta(days=7)
    done = sum(counts)
    text = ("Goal reached. Great work this week!" if done >= goal else
            f"{goal - done} more to reach your goal." if done else "A fresh week. Your first application starts the chart.")
    return {"done": done, "goal": goal, "percent": min(100, round(100 * done / goal)), "total": len(sent), "streak": streak,
            "text": text, "days": [{"name": name, "count": n, "height": round(100 * n / max(1, *counts)), "today": i == today.weekday()}
                                   for i, (name, n) in enumerate(zip(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), counts))]}


def local_path(url: str, default: str) -> str:
    return url if url.startswith("/") and not url.startswith(("//", "/\\")) else default
