import asyncio
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, quote_plus

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import agent, browser, contacts, db, llm, mailsync, models, security, writer
from .config import ALLOWED_RESUME_EXT, APP_NAME, COUNTRY, MAX_RESUME_BYTES, session_secret, user_dir
from .prefs import from_form, suggest_from_profile, with_defaults
from .profile import build_profile, profile_from_form
from .resume import extract_text
from .sources.companies import COMPANIES

APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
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
templates.env.filters["gmail_draft"] = lambda kit: (
    "https://mail.google.com/mail/?view=cm&fs=1&to=" + quote(kit.get("email_to") or "")
    + "&su=" + quote(kit.get("email_subject") or "")
    + "&body=" + quote(kit.get("email_body") or ""))

STATUS_LABELS = {
    "ready": "Ready to apply", "matched": "Matched", "applied": "Applied", "interview": "Interview",
    "offer": "Offer", "rejected": "Rejected", "low": "Low match", "skipped": "Skipped", "new": "Unscored",
    "filtered": "Filtered out", "duplicate": "Same job, listed twice",
}
ALL_TAB_JOBS = 30
TEMPLATE_USED = "Gemini isn't available right now, so this is a basic template. You can rewrite it later."
MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MANUAL_STATUSES = ["matched", "ready", "applied", "interview", "offer", "rejected", "skipped"]

# Onboarding steps stored in profiles.onboarded
STEP_RESUME, STEP_PROFILE, STEP_PREFS, STEP_DONE = 0, 1, 2, 3


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await agent.stop_all()
    await browser.shutdown_all()


app = FastAPI(title=APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=session_secret(), session_cookie="jobradar_session",
                   same_site="strict", https_only=False, max_age=14 * 24 * 3600)


@app.middleware("http")
async def _revalidate_static(request: Request, call_next):
    """Make browsers check for a newer script or stylesheet, so an updated app never runs with old ones."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


@app.exception_handler(Redirect)
async def _redirect_handler(request: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    message = "That page or job doesn't exist any more." if exc.status_code == 404 else str(exc.detail)
    response = render(request, "error.html", message=message)
    response.status_code = exc.status_code
    return response


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append([kind, message])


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


# ---------------- auth ----------------

@app.get("/")
async def index(request: Request):
    return RedirectResponse("/dashboard" if current_user(request) else "/login", status_code=303)


@app.get("/api/ping")
async def ping():
    """Lets a second start.bat find the copy that is already running."""
    return JSONResponse({"app": APP_NAME})


@app.get("/login")
async def login_page(request: Request):
    has_users = db.one("SELECT 1 FROM users LIMIT 1") is not None
    if not has_users:
        return RedirectResponse("/register", status_code=303)
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request, email: str = Form(...), password: str = Form(...)):
    row = db.one("SELECT * FROM users WHERE email=?", (email.strip(),))
    if not row or not security.verify_password(password, row["pw_hash"]):
        flash(request, "Invalid email or password", "error")
        return RedirectResponse("/login", status_code=303)
    request.session.clear()
    request.session["uid"] = row["id"]
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/register")
async def register_page(request: Request):
    return render(request, "register.html")


@app.post("/register")
async def register(request: Request, name: str = Form(...), email: str = Form(...), password: str = Form(...),
                   password2: str = Form(...)):
    email, name = email.strip(), name.strip()
    if not name:
        flash(request, "Please enter your name", "error")
        return RedirectResponse("/register", status_code=303)
    if len(password) < 8 or password != password2:
        flash(request, "Passwords must match and be at least 8 characters", "error")
        return RedirectResponse("/register", status_code=303)
    if not re.match(r"[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        flash(request, "Please enter a valid email", "error")
        return RedirectResponse("/register", status_code=303)
    if db.one("SELECT 1 FROM users WHERE email=?", (email,)):
        flash(request, "An account with this email already exists", "error")
        return RedirectResponse("/register", status_code=303)
    uid = db.execute("INSERT INTO users (email, name, pw_hash, created_at) VALUES (?, ?, ?, ?)",
                     (email, name, security.hash_password(password), db.now()))
    db.get_profile_row(uid)
    request.session.clear()
    request.session["uid"] = uid
    return RedirectResponse("/onboarding", status_code=303)


@app.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------------- onboarding ----------------

@app.get("/onboarding")
async def onboarding(request: Request):
    user = require_user(request, onboarded=False)
    step = db.get_profile_row(user["id"])["onboarded"]
    return RedirectResponse({STEP_RESUME: "/onboarding/resume", STEP_PROFILE: "/onboarding/profile",
                             STEP_PREFS: "/onboarding/preferences"}.get(step, "/dashboard"), status_code=303)


@app.get("/onboarding/resume")
async def onboarding_resume(request: Request):
    user = require_user(request, onboarded=False)
    status = await llm.service(user["id"]).status()
    return render(request, "onboarding_resume.html", ai=status, step=1)


async def _handle_resume_upload(user_id: int, upload: UploadFile) -> str:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in ALLOWED_RESUME_EXT:
        raise ValueError("Please upload a PDF, DOCX or TXT resume")
    data = await upload.read()
    if not data or len(data) > MAX_RESUME_BYTES:
        raise ValueError("Resume must be between 1 byte and 5 MB")
    folder = user_dir(user_id)
    upload_path = folder / f"upload{ext}"
    try:
        # Check the new file before touching the current resume.
        upload_path.write_bytes(data)
        try:
            text = await asyncio.to_thread(extract_text, upload_path)
        except Exception as exc:  # noqa: BLE001 - damaged or password-protected files fail in many ways
            raise ValueError("This file couldn't be opened. It may be damaged or password-protected.") from exc
        if len(text) >= 200:
            for old in folder.glob("resume.*"):
                old.unlink()
            path = upload_path.replace(folder / f"resume{ext}")
    finally:
        upload_path.unlink(missing_ok=True)
    if len(text) < 200:
        raise ValueError("Could not read enough text from this file. Is it a scanned image? Try a text-based PDF.")
    prefs = with_defaults(db.get_profile_row(user_id)["prefs"])
    account = db.one("SELECT name FROM users WHERE id=?", (user_id,))
    profile, method = await build_profile(user_id, text, account["name"], prefs["letter_model"])
    db.execute("UPDATE profiles SET resume_filename=?, resume_path=?, resume_text=?, updated_at=? WHERE user_id=?",
               (Path(upload.filename).name[:200], str(path), text, db.now(), user_id))
    db.save_profile(user_id, profile)
    db.save_prefs(user_id, suggest_from_profile(profile, prefs))
    db.log_event(user_id, f"Resume processed ({'AI' if method == 'gemini' else 'basic'} parsing)")
    return method


@app.post("/onboarding/resume")
async def onboarding_resume_post(request: Request, resume: UploadFile = File(...)):
    user = require_user(request, onboarded=False)
    try:
        method = await _handle_resume_upload(user["id"], resume)
    except ValueError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse("/onboarding/resume", status_code=303)
    if method != "gemini":
        flash(request, "Resume read with basic parsing. Connect Gemini, then re-upload your resume for richer profile extraction.", "info")
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PROFILE:
        db.execute("UPDATE profiles SET onboarded=? WHERE user_id=?", (STEP_PROFILE, user["id"]))
    return RedirectResponse("/onboarding/profile", status_code=303)


@app.get("/onboarding/profile")
async def onboarding_profile(request: Request):
    user = require_user(request, onboarded=False)
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PROFILE:
        return RedirectResponse("/onboarding/resume", status_code=303)
    return render(request, "onboarding_profile.html", profile=row["profile"], step=2)


@app.post("/onboarding/profile")
async def onboarding_profile_post(request: Request):
    user = require_user(request, onboarded=False)
    form = dict(await request.form())
    row = db.get_profile_row(user["id"])
    profile = profile_from_form(form, row["profile"])
    db.save_profile(user["id"], profile)
    db.save_name(user["id"], profile.get("name") or user["name"])
    db.save_prefs(user["id"], suggest_from_profile(profile, row["prefs"]))
    if row["onboarded"] < STEP_PREFS:
        db.execute("UPDATE profiles SET onboarded=? WHERE user_id=?", (STEP_PREFS, user["id"]))
    return RedirectResponse("/onboarding/preferences", status_code=303)


@app.get("/onboarding/preferences")
async def onboarding_prefs(request: Request):
    user = require_user(request, onboarded=False)
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PREFS:
        return RedirectResponse("/onboarding", status_code=303)
    return render(request, "onboarding_prefs.html", prefs=with_defaults(row["prefs"]), step=3)


@app.post("/onboarding/preferences")
async def onboarding_prefs_post(request: Request):
    user = require_user(request, onboarded=False)
    form = dict(await request.form())
    row = db.get_profile_row(user["id"])
    db.save_prefs(user["id"], from_form(form, row["prefs"]))
    db.execute("UPDATE profiles SET onboarded=? WHERE user_id=?", (STEP_DONE, user["id"]))
    flash(request, "Setup complete! Follow the steps below to start your first search.", "success")
    return RedirectResponse("/dashboard", status_code=303)


# ---------------- dashboard & agent ----------------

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


def contact_context(job: dict) -> dict:
    """The people to contact and the letters addressed to them."""
    people = contacts.people_for(job)
    kit = writer.present(json.loads(job["kit_json"]) if job["kit_json"] else None, people)
    return {"kit": kit, "people": people, "company_url": contacts.saved(job).get("company_url", ""),
            "looked_up": bool(job["contacts_at"]), "search_links": writer.recruiter_links(job["company"] or "", COUNTRY)}


def also_on(user_id: int, job_id: int) -> list[dict]:
    """Links to other listings of the same job."""
    return [{"label": browser.PLATFORMS[r["source"]]["label"], "url": r["url"]} for r in db.query(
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


@app.get("/dashboard")
async def dashboard(request: Request, tab: str = ""):
    user = require_user(request)
    row = db.get_profile_row(user["id"])
    prefs = with_defaults(row["prefs"])
    tabs = match_tabs(user["id"], prefs, row["run_no"])
    if tab not in {t["key"] for t in tabs}:
        tab = "all" if tabs else ""
    limit = ALL_TAB_JOBS if tab == "all" else int(prefs.get("portal_top_jobs") or 15)
    portals = portal_context(request, user["id"])
    ai = await llm.service(user["id"]).status()
    can_search = bool(prefs["portals"] and prefs["portal_risk_ack"])
    connected = any(s["connected"] for s in portals["portal_status"].values())
    steps = [
        {"done": True, "title": "Add your resume and preferences"},
        {"done": ai["connected"], "title": "Connect Gemini", "url": "/ai?next=/dashboard", "action": "Add key",
         "text": "Free AI that scores jobs and writes your messages and letters."},
        {"done": connected or can_search, "title": "Connect a job portal", "url": "#portals", "action": "Choose",
         "text": "Log in to LinkedIn, Naukri or others in your own browser."},
        {"done": can_search, "title": "Allow searching", "url": "/settings#portals", "action": "Review",
         "text": "Pick the portals to search and accept the note about their rules."},
        {"done": row["run_no"] > 0, "title": "Run your first search", "text": "Press Run once at the top of this page."},
    ]
    return render(request, "dashboard.html", tabs=tabs, tab=tab, run_no=row["run_no"], ai=ai,
                  jobs=top_matches(user["id"], tab, row["run_no"], limit), steps=steps,
                  setup_done=row["run_no"] > 0, counts=db.job_counts(user["id"]),
                  fresh=tabs[0]["fresh"] if tabs else 0, **portals,
                  quick_links=quick_search_links(prefs, row["profile"]))


@app.get("/api/status")
async def api_status(request: Request):
    user = require_user(request)
    return JSONResponse({"agent": agent.state(user["id"]).as_dict(), "counts": db.job_counts(user["id"]),
                         "warnings": db.last_run_warnings(user["id"])})


@app.get("/run-log")
async def run_log(request: Request):
    user = require_user(request)
    return render(request, "run_log.html", events=db.query(
        "SELECT ts, level, message FROM events WHERE user_id=? ORDER BY id DESC LIMIT 200", (user["id"],)))


@app.post("/agent/stop")
async def agent_stop(request: Request):
    user = require_user(request)
    await agent.stop(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/agent/run-now")
async def agent_run_now(request: Request):
    user = require_user(request)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    if not (prefs["portals"] and prefs["portal_risk_ack"]):
        flash(request, "The search didn't start. Finish the portal settings below first.", "error")
        return RedirectResponse("/settings#portals", status_code=303)
    agent.start(user["id"])
    return RedirectResponse("/dashboard", status_code=303)


# ---------------- jobs ----------------

@app.get("/jobs")
async def jobs_page(request: Request, status: str = "active", q: str = ""):
    user = require_user(request)
    groups = {"active": ("ready", "matched"), "all": tuple(s for s in STATUS_LABELS if s not in ("filtered", "duplicate"))}
    statuses = groups.get(status, (status,) if status in STATUS_LABELS else ("ready", "matched"))
    sql = (f"SELECT id, title, company, location, remote, score, status, source, posted_at, found_at FROM jobs "
           f"WHERE user_id=? AND status IN ({','.join('?' * len(statuses))})")
    args: list = [user["id"], *statuses]
    if q.strip():
        sql += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
        args += [f"%{q.strip()}%"] * 3
    sql += " ORDER BY COALESCE(score, heuristic_score, 0) DESC, found_at DESC LIMIT 300"
    return render(request, "jobs.html", jobs=db.query(sql, args), counts=db.job_counts(user["id"]),
                  current=status, q=q)


def _get_job(user_id: int, job_id: int) -> dict:
    job = db.one("SELECT * FROM jobs WHERE id=? AND user_id=?", (job_id, user_id))
    if not job:
        raise HTTPException(404, "Job not found")
    return job


@app.get("/jobs/{job_id}")
async def job_detail(request: Request, job_id: int):
    user = require_user(request)
    job = _get_job(user["id"], job_id)
    emails = db.query("SELECT ts, sender, subject, classification FROM email_events WHERE job_id=? ORDER BY ts DESC",
                      (job_id,))
    return render(request, "job_detail.html", job=job, also_on=also_on(user["id"], job_id), **contact_context(job),
                  missing=json.loads(job["missing_skills"] or "[]"), manual_statuses=MANUAL_STATUSES, emails=emails)


@app.post("/jobs/{job_id}/kit")
async def job_kit(request: Request, job_id: int, next_url: str = Form("")):
    user = require_user(request)
    job = _get_job(user["id"], job_id)
    row = db.get_profile_row(user["id"])
    kits = await agent.write(writer.LETTER, user["id"], [job], row["profile"], with_defaults(row["prefs"]),
                             row.get("resume_text") or "")
    if kits[job_id]["generated_by"] != "gemini":
        flash(request, TEMPLATE_USED, "info")
    return RedirectResponse(_local_path(next_url, f"/jobs/{job_id}"), status_code=303)


async def _write_messages(request: Request, user_id: int, job: dict) -> None:
    row = db.get_profile_row(user_id)
    kits = await agent.write(writer.MESSAGES, user_id, [job], row["profile"], with_defaults(row["prefs"]),
                             row.get("resume_text") or "")
    if kits[job["id"]]["messages_by"] != "gemini":
        flash(request, TEMPLATE_USED, "info")


@app.post("/jobs/{job_id}/messages")
async def job_messages(request: Request, job_id: int, next_url: str = Form("")):
    user = require_user(request)
    await _write_messages(request, user["id"], _get_job(user["id"], job_id))
    return RedirectResponse(_local_path(next_url, f"/jobs/{job_id}"), status_code=303)


@app.post("/jobs/{job_id}/contacts")
async def job_contacts(request: Request, job_id: int, next_url: str = Form("")):
    user = require_user(request)
    job = _get_job(user["id"], job_id)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    try:
        found, _ = await contacts.find(user["id"], prefs, [job])
        job = _get_job(user["id"], job_id)
        if prefs["auto_messages"] and writer.messages_missing(job, contacts.people_for(job)):
            await _write_messages(request, user["id"], job)
        if not found:
            flash(request, f"No contact at {job['company'] or 'this company'} was found on LinkedIn. You can use the search links instead.", "info")
    except (contacts.LookupUnavailable, browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_local_path(next_url, f"/jobs/{job_id}#contacts"), status_code=303)


@app.post("/jobs/{job_id}/status")
async def job_status(request: Request, job_id: int, status: str = Form(...), next_url: str = Form("")):
    user = require_user(request)
    _get_job(user["id"], job_id)
    if status not in MANUAL_STATUSES:
        raise HTTPException(400, "Invalid status")
    applied = ", applied_at=COALESCE(applied_at, ?)" if status == "applied" else ""
    args = [status, db.now()] + ([db.now()] if applied else []) + [job_id]
    db.execute(f"UPDATE jobs SET status=?, updated_at=?{applied} WHERE id=?", args)
    return RedirectResponse(_local_path(next_url, f"/jobs/{job_id}"), status_code=303)


@app.post("/jobs/{job_id}/notes")
async def job_notes(request: Request, job_id: int, notes: str = Form("")):
    user = require_user(request)
    _get_job(user["id"], job_id)
    db.execute("UPDATE jobs SET notes=?, updated_at=? WHERE id=?", (notes[:5000], db.now(), job_id))
    flash(request, "Notes saved", "success")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.get("/applications")
async def applications(request: Request):
    user = require_user(request)
    rows = db.query("SELECT id, title, company, location, score, status, applied_at, updated_at FROM jobs "
                    "WHERE user_id=? AND status IN ('applied','interview','offer','rejected') "
                    "ORDER BY COALESCE(applied_at, updated_at) DESC", (user["id"],))
    emails = db.query("SELECT e.ts, e.sender, e.subject, e.classification, j.id AS job_id, j.company FROM "
                      "email_events e LEFT JOIN jobs j ON j.id=e.job_id WHERE e.user_id=? ORDER BY e.ts DESC LIMIT 50",
                      (user["id"],))
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    return render(request, "applications.html", rows=rows, emails=emails, gmail=prefs.get("gmail_enabled"),
                  manual_statuses=MANUAL_STATUSES)


@app.post("/mail/sync")
async def mail_sync(request: Request):
    user = require_user(request)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    try:
        msg = await mailsync.sync(user["id"], prefs)
        flash(request, msg, "success")
    except Exception as exc:  # noqa: BLE001
        flash(request, f"Gmail sync failed: {type(exc).__name__}: {str(exc)[:200]}", "error")
    return RedirectResponse("/applications", status_code=303)


# ---------------- settings ----------------

@app.get("/settings")
async def settings(request: Request):
    user = require_user(request)
    row = db.get_profile_row(user["id"])
    uid = user["id"]
    return render(request, "settings.html", profile=row["profile"], prefs=with_defaults(row["prefs"]),
                  resume_filename=row["resume_filename"],
                  has_gmail=security.has_secret(uid, "gmail_app_password"),
                  company_names=sorted((c.name for c in COMPANIES), key=str.lower),
                  **portal_context(request, uid))


@app.post("/settings/profile")
async def settings_profile(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    profile = profile_from_form(form, db.get_profile_row(user["id"])["profile"])
    db.save_profile(user["id"], profile)
    db.save_name(user["id"], profile.get("name") or user["name"])
    flash(request, "Profile saved", "success")
    return RedirectResponse("/settings#profile", status_code=303)


@app.post("/settings/preferences")
async def settings_prefs(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    db.save_prefs(user["id"], from_form(form, db.get_profile_row(user["id"])["prefs"]))
    flash(request, "Preferences saved. They apply from the next run.", "success")
    return RedirectResponse("/settings#preferences", status_code=303)


@app.post("/settings/rescore")
async def settings_rescore(request: Request):
    user = require_user(request)
    names = list(browser.PLATFORMS)
    n = db.execute("UPDATE jobs SET status='new', heuristic_score=NULL, score=NULL, score_reason=NULL, "
                   "duplicate_of=NULL WHERE user_id=? "
                   f"AND status IN ('new','filtered','low','matched','duplicate') AND source IN ({','.join('?' * len(names))})",
                   (user["id"], *names))
    limit = with_defaults(db.get_profile_row(user["id"])["prefs"])["portal_top_jobs"]
    flash(request, f"{n} jobs will be checked again, up to {limit} per portal on each run.", "success")
    return RedirectResponse("/settings#preferences", status_code=303)


@app.post("/settings/resume")
async def settings_resume(request: Request, resume: UploadFile = File(...)):
    user = require_user(request)
    try:
        method = await _handle_resume_upload(user["id"], resume)
        flash(request, f"Resume updated ({'AI' if method == 'gemini' else 'basic'} parsing). Review your profile.",
              "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings#profile", status_code=303)


@app.post("/settings/integrations")
async def settings_integrations(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    uid = user["id"]
    row = db.get_profile_row(uid)
    prefs = with_defaults(row["prefs"])
    prefs["gmail_enabled"] = form.get("gmail_enabled") == "on"
    prefs["gmail_address"] = str(form.get("gmail_address", "")).strip()
    db.save_prefs(uid, prefs)
    password = str(form.get("gmail_app_password", "")).replace(" ", "")
    if password:
        security.set_secret(uid, "gmail_app_password", password)
    elif form.get("clear_gmail_app_password") == "on":
        security.set_secret(uid, "gmail_app_password", None)
    flash(request, "Integrations saved", "success")
    return RedirectResponse("/settings#integrations", status_code=303)


@app.post("/settings/portals")
async def settings_portals(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    uid = user["id"]
    prefs = with_defaults(db.get_profile_row(uid)["prefs"])
    prefs["portals"] = [p for p in browser.PLATFORMS if form.get(f"portal_{p}") == "on"]
    prefs["portal_risk_ack"] = form.get("portal_risk_ack") == "on"
    prefs["portal_show_browser"] = form.get("portal_show_browser") == "on"
    prefs["auto_contacts"] = form.get("auto_contacts") == "on"
    try:
        prefs["portal_top_jobs"] = max(1, min(25, int(form.get("portal_top_jobs") or prefs["portal_top_jobs"])))
    except ValueError:
        pass
    db.save_prefs(uid, prefs)
    if prefs["portals"] and not prefs["portal_risk_ack"]:
        flash(request, "Tick the acknowledgement box to let the agent search the portals.", "error")
    else:
        flash(request, "Portal settings saved.", "success")
    return RedirectResponse("/settings#portals", status_code=303)


@app.post("/portals/{platform}/connect")
async def portal_connect(request: Request, platform: str, next_url: str = Form("")):
    user = require_user(request)
    if platform not in browser.LOGIN_PLATFORMS:
        raise HTTPException(404)
    try:
        await browser.manager(user["id"]).open_login(platform)
    except (browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_local_path(next_url, "/settings#portals"), status_code=303)


@app.post("/portals/finish")
async def portal_finish(request: Request, next_url: str = Form("")):
    user = require_user(request)
    mgr = browser.manager(user["id"])
    await mgr.finish_login()
    if mgr.connecting:
        flash(request, "The browser window is still open. Please close it yourself.", "error")
    return RedirectResponse(_local_path(next_url, "/settings#portals"), status_code=303)


@app.get("/api/portals")
async def api_portals(request: Request):
    user = require_user(request)
    return JSONResponse({"connecting": browser.manager(user["id"]).connecting})


@app.post("/portals/{platform}/disconnect")
async def portal_disconnect(request: Request, platform: str, next_url: str = Form("")):
    user = require_user(request)
    if platform not in browser.LOGIN_PLATFORMS:
        raise HTTPException(404)
    try:
        await browser.manager(user["id"]).disconnect(platform)
        flash(request, f"{browser.PLATFORMS[platform]['label']} disconnected", "success")
    except (browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_local_path(next_url, "/settings#portals"), status_code=303)


def _photo_type(data: bytes) -> str | None:
    """The file extension, judged by content rather than by the uploaded name."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return ".webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


@app.post("/settings/account")
async def settings_account(request: Request, name: str = Form(""), photo: UploadFile | None = File(None),
                           remove_photo: str = Form("")):
    user = require_user(request)
    name = " ".join(name.split())[:100]
    data = await photo.read(MAX_PHOTO_BYTES + 1) if photo and photo.filename else b""
    ext = _photo_type(data)
    error = ("Please enter your name." if not name else
             "The photo must be smaller than 5 MB." if len(data) > MAX_PHOTO_BYTES else
             "Please choose a JPG, PNG or WebP photo." if data and not ext else "")
    if error:
        flash(request, error, "error")
        return RedirectResponse("/settings#account", status_code=303)
    db.save_name(user["id"], name)
    if data or remove_photo == "on":
        folder = user_dir(user["id"])
        for old in folder.glob("photo-*"):
            old.unlink()
        filename = f"photo-{datetime.now():%Y%m%d%H%M%S%f}{ext}" if data else None  # a new name, so browsers don't show the old one
        if filename:
            (folder / filename).write_bytes(data)
        db.execute("UPDATE users SET photo=? WHERE id=?", (filename, user["id"]))
    flash(request, "Account saved. New letters are signed with this name.", "success")
    return RedirectResponse("/settings#account", status_code=303)


@app.get("/account/photo")
async def account_photo(request: Request):
    user = require_user(request, onboarded=False)
    path = user_dir(user["id"]) / (user["photo"] or "none")
    if not user["photo"] or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type=PHOTO_TYPES[path.suffix],
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})


@app.post("/settings/password")
async def settings_password(request: Request, current: str = Form(...), new: str = Form(...)):
    user = require_user(request)
    row = db.one("SELECT pw_hash FROM users WHERE id=?", (user["id"],))
    if not security.verify_password(current, row["pw_hash"]) or len(new) < 8:
        flash(request, "Current password wrong or new password shorter than 8 characters", "error")
    else:
        db.execute("UPDATE users SET pw_hash=? WHERE id=?", (security.hash_password(new), user["id"]))
        flash(request, "Password changed", "success")
    return RedirectResponse("/settings#account", status_code=303)


@app.post("/settings/delete-account")
async def delete_account(request: Request, confirm: str = Form("")):
    user = require_user(request, onboarded=False)
    if confirm != "DELETE":
        flash(request, "Type DELETE to confirm", "error")
        return RedirectResponse("/settings#account", status_code=303)
    await agent.stop(user["id"])
    await browser.manager(user["id"]).shutdown()
    db.execute("DELETE FROM users WHERE id=?", (user["id"],))
    import shutil
    shutil.rmtree(user_dir(user["id"]), ignore_errors=True)
    request.session.clear()
    return RedirectResponse("/register", status_code=303)


# ---------------- Gemini connection ----------------

def _local_path(url: str, default: str) -> str:
    return url if url.startswith("/") and not url.startswith(("//", "/\\")) else default


@app.get("/ai")
async def ai_page(request: Request):
    user = require_user(request, onboarded=False)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    return render(request, "ai.html", models=models.MODELS.values(), base=models.BASE, best=models.BEST_FOR_LETTERS,
                  ratings_checked=models.RATINGS_CHECKED, used=db.model_calls_today(user["id"]), prefs=prefs,
                  status=await llm.service(user["id"]).status(refresh=True),
                  has_key=security.has_secret(user["id"], llm.SECRET_KEY),
                  calls_today=db.llm_calls_today(user["id"]),
                  budget=prefs["max_llm_calls_per_day"],
                  next_url=_local_path(request.query_params.get("next", ""), ""))


@app.post("/ai/key")
async def ai_key(request: Request, key: str = Form(...), next_url: str = Form("")):
    user = require_user(request, onboarded=False)
    back = "/ai" + (f"?next={quote(next_url)}" if _local_path(next_url, "") else "")
    key = key.strip()
    if not re.fullmatch(r"[\x21-\x7e]{10,500}", key):
        flash(request, "That doesn't look like an API key. Copy the whole key from Google AI Studio.", "error")
        return RedirectResponse(back, status_code=303)
    try:
        warning = await llm.service(user["id"]).connect(key)
    except llm.InvalidKey as exc:
        flash(request, f"{exc} The key was not saved. If you just created it, wait a minute and try again.", "error")
        return RedirectResponse(back, status_code=303)
    if warning:
        flash(request, f"Key saved, but it couldn't be checked yet: {warning}", "info")
    else:
        flash(request, "Gemini connected", "success")
        db.log_event(user["id"], "Connected Google Gemini")
    return RedirectResponse(_local_path(next_url, "/ai"), status_code=303)


@app.post("/ai/models")
async def ai_models(request: Request, score_model: str = Form(...), letter_model: str = Form(...)):
    user = require_user(request, onboarded=False)
    if score_model not in models.MODELS or letter_model not in models.MODELS:
        raise HTTPException(400, "Unknown model")
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    prefs.update(score_model=score_model, letter_model=letter_model)
    db.save_prefs(user["id"], prefs)
    flash(request, f"Saved. {models.get(score_model).label} scores jobs and {models.get(letter_model).label} writes "
                   "letters.", "success")
    return RedirectResponse("/ai#models", status_code=303)


@app.post("/ai/settings")
async def ai_settings(request: Request):
    user = require_user(request, onboarded=False)
    form = dict(await request.form())
    db.save_prefs(user["id"], from_form(form, db.get_profile_row(user["id"])["prefs"]))
    flash(request, "AI settings saved. They apply from the next run.", "success")
    return RedirectResponse("/ai#settings", status_code=303)


@app.post("/ai/disconnect")
async def ai_disconnect(request: Request):
    user = require_user(request, onboarded=False)
    llm.service(user["id"]).disconnect()
    flash(request, "Gemini API key removed from this app", "success")
    return RedirectResponse("/ai", status_code=303)
