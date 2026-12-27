"""The dashboard, starting and stopping a run, and the run log."""
import json
import re
from datetime import datetime
from urllib.parse import quote, quote_plus

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..ai import llm
from ..core import db
from ..core.config import COUNTRY
from ..core.prefs import with_defaults
from ..search import agent, browser
from .common import also_on, contact_context, flash, portal_context, render, require_user, week_progress

router = APIRouter()

ALL_TAB_JOBS = 30
TIPS = (
    "Start with the jobs marked New. Early applications are easier for a recruiter to notice.",
    "One good application today is better than ten rushed ones tomorrow.",
    "Found a contact? A short, friendly message takes two minutes.",
    "Change one line of the letter so it sounds like you, then send it.",
    "No reply yet? A polite follow-up after a week is perfectly normal.",
    "Keep your best achievement in the first lines of your resume.",
    "A rejection is about one role on one day. Open the next match.",
)


def quick_search_links(prefs: dict, profile: dict) -> list[dict]:
    links = []
    roles = (prefs.get("target_roles") or [])[:3]
    locs = (prefs.get("locations") or [COUNTRY])[:2]
    years = int(float(profile.get("years_experience") or 0))
    for role in roles:
        for loc in locs:
            slug_r = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
            slug_l = re.sub(r"[^a-z0-9]+", "-", loc.lower()).strip("-")
            item = {"label": f"{role} - {loc}", "links": {
                "LinkedIn": f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(role)}&location={quote_plus(loc)}&f_TPR=r604800",
                "Indeed": f"https://in.indeed.com/jobs?q={quote_plus(role)}&l={quote_plus(loc)}&fromage=7",
            }}
            item["links"]["Naukri"] = f"https://www.naukri.com/{slug_r}-jobs-in-{slug_l}?experience={years}"
            item["links"]["Instahyre"] = f"https://www.instahyre.com/search-jobs/?q={quote(role)}"
            item["links"]["Wellfound"] = f"https://wellfound.com/role/l/{slug_r}/{slug_l}"
            links.append(item)
    return links


def match_tabs(user_id: int, prefs: dict, run_no: int) -> list[dict]:
    """'All', then one tab per portal that is switched on or has open matches."""
    counts = {r["source"]: r for r in db.query(
        "SELECT source, COUNT(*) AS n, SUM(COALESCE(first_run, 0)=?) AS fresh FROM jobs WHERE user_id=? "
        "AND status IN ('ready','matched') GROUP BY source", (run_no, user_id))}
    tabs = [{"key": k, "label": p["label"], "total": counts[k]["n"] if k in counts else 0,
             "fresh": counts[k]["fresh"] if k in counts else 0}
            for k, p in browser.PLATFORMS.items() if k in prefs["portals"] or k in counts]
    everything = {"key": "all", "label": "All", **{k: sum(t[k] for t in tabs) for k in ("total", "fresh")}}
    return [everything, *tabs] if tabs else []


def top_matches(user_id: int, platform: str, run_no: int, limit: int) -> list[dict]:
    """Best open matches. A portal's tab starts with jobs first found in the latest run; 'all' is purely by score."""
    if platform == "all":
        names = list(browser.PLATFORMS)
        jobs = db.query("SELECT * FROM jobs WHERE user_id=? AND status IN ('ready','matched') AND source IN "
                        f"({','.join('?' * len(names))}) ORDER BY score DESC, found_at DESC LIMIT ?", (user_id, *names, limit))
    else:
        jobs = db.query("SELECT * FROM jobs WHERE user_id=? AND status IN ('ready','matched') AND source=? "
                        "ORDER BY COALESCE(first_run, 0)=? DESC, score DESC, found_at DESC LIMIT ?",
                        (user_id, platform, run_no, limit))
    for j in jobs:
        j["is_new"] = j["first_run"] == run_no
        j["found_again"] = not j["is_new"] and j["last_run"] == run_no
        j.update(contact_context(j))
        j["missing"] = json.loads(j["missing_skills"] or "[]")
        j["also_on"] = also_on(user_id, j["id"])
    return jobs


def why_empty(user_id: int, run_no: int, prefs: dict) -> list[str]:
    """What happened to the jobs of the latest run, in plain words, for when there is nothing to review."""
    rows = db.query("SELECT status, score, score_reason FROM jobs WHERE user_id=? AND last_run=?", (user_id, run_no))
    if not rows:
        return ["No jobs were found. The run log shows what each portal answered."]
    lines = [f"Jobs found: {len(rows)}"]
    reasons = [r["score_reason"] or "" for r in rows if r["status"] == "filtered"]
    known = (("Filtered: title", "Other job titles"), ("Filtered: location", "In other cities or work modes"),
             ("Filtered: too old", f"Posted more than {prefs['posted_within_days']} days ago"),
             ("Filtered: needs", "Asking for far more experience"), ("Filtered: excluded", "With a word or company you skip"),
             ("Filtered: general", "With a general title and too few of your skills"))
    lines += [f"{text}: {n}" for start, text in known if (n := sum(r.startswith(start) for r in reasons))]
    low = [r["score"] or 0 for r in rows if r["status"] == "low"]
    if low:
        lines.append(f"Below your minimum score of {prefs['min_match_score']}: {len(low)}. The best one got {max(low)}.")
    waiting = sum(r["status"] == "new" for r in rows)
    if waiting:
        lines.append(f"Still waiting to be scored: {waiting}. Run again to continue.")
    return lines


@router.get("/dashboard")
async def dashboard(request: Request, tab: str = ""):
    user = require_user(request)
    row = db.get_profile_row(user["id"])
    prefs = with_defaults(row["prefs"])
    tabs = match_tabs(user["id"], prefs, row["run_no"])
    if tab not in {t["key"] for t in tabs}:
        tab = "all" if tabs else ""
    limit = ALL_TAB_JOBS if tab == "all" else int(prefs.get("portal_top_jobs") or 15)
    portals = portal_context(request, user["id"])
    jobs = top_matches(user["id"], tab, row["run_no"], limit)
    ai = await llm.service(user["id"]).status()
    can_search = bool(prefs["portals"] and prefs["portal_risk_ack"])
    now = datetime.now()
    connected = any(s["connected"] for s in portals["portal_status"].values())
    steps = [
        {"done": True, "title": "Add your resume and preferences"},
        {"done": ai["connected"], "title": "Connect Gemini", "url": "/settings#ai", "action": "Add key",
         "text": "Free AI that scores jobs and writes your messages and letters."},
        {"done": connected or can_search, "title": "Connect a job portal", "url": "#portals", "action": "Choose",
         "text": "Log in to LinkedIn, Naukri or others in your own browser."},
        {"done": can_search, "title": "Allow searching", "url": "/settings#portals", "action": "Review",
         "text": "Pick the portals to search and accept the note about their rules."},
        {"done": row["run_no"] > 0, "title": "Run your first search", "text": "Press Run once at the top of this page."},
    ]
    return render(request, "dashboard/dashboard.html", tabs=tabs, tab=tab, run_no=row["run_no"], ai=ai,
                  jobs=jobs, steps=steps,
                  week=week_progress(user["id"], prefs["weekly_goal"]), tip=TIPS[now.toordinal() % len(TIPS)],
                  greeting="Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening",
                  next_job=db.one("SELECT id, title, company, score FROM jobs WHERE user_id=? AND status IN ('ready','matched') "
                                  "ORDER BY score DESC, found_at DESC LIMIT 1", (user["id"],)),
                  why_empty=[] if jobs or not row["run_no"] else why_empty(user["id"], row["run_no"], prefs),
                  setup_done=row["run_no"] > 0, counts=db.job_counts(user["id"]),
                  fresh=tabs[0]["fresh"] if tabs else 0, **portals,
                  quick_links=quick_search_links(prefs, row["profile"]))


@router.get("/api/status")
async def api_status(request: Request):
    user = require_user(request)
    return JSONResponse({"agent": agent.state(user["id"]).as_dict(), "counts": db.job_counts(user["id"]),
                         "warnings": db.last_run_warnings(user["id"])})


@router.get("/run-log")
async def run_log(request: Request):
    user = require_user(request)
    return render(request, "dashboard/run_log.html", events=db.query(
        "SELECT ts, level, message FROM events WHERE user_id=? ORDER BY id DESC LIMIT 200", (user["id"],)))


@router.post("/agent/stop")
async def agent_stop(request: Request):
    user = require_user(request)
    await agent.stop(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/agent/run-now")
async def agent_run_now(request: Request):
    user = require_user(request)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    if not (prefs["portals"] and prefs["portal_risk_ack"]):
        flash(request, "The search didn't start. Finish the portal settings below first.", "error")
        return RedirectResponse("/settings#portals", status_code=303)
    agent.start(user["id"])
    return RedirectResponse("/dashboard", status_code=303)
