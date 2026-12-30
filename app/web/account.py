"""Registering, logging in, and the account settings."""
import re
import shutil
from datetime import datetime

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from ..core import db, security
from ..core.config import user_dir
from ..outreach import contacts
from ..search import agent, browser
from .common import APPLIED_STATUSES, current_user, flash, render, require_user, saved

router = APIRouter()

MAX_PHOTO_BYTES = 5 * 1024 * 1024
PHOTO_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


@router.get("/")
async def index(request: Request):
    return RedirectResponse("/dashboard" if current_user(request) else "/login", status_code=303)


@router.get("/login")
async def login_page(request: Request):
    has_users = db.one("SELECT 1 FROM users LIMIT 1") is not None
    if not has_users:
        return RedirectResponse("/register", status_code=303)
    return render(request, "account/login.html")


@router.post("/login")
async def login(request: Request, email: str = Form(...), password: str = Form(...)):
    row = db.one("SELECT * FROM users WHERE email=?", (email.strip(),))
    if not row or not security.verify_password(password, row["pw_hash"]):
        flash(request, "Invalid email or password", "error")
        return RedirectResponse("/login", status_code=303)
    request.session.clear()
    request.session["uid"] = row["id"]
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/register")
async def register_page(request: Request):
    return render(request, "account/register.html")


@router.post("/register")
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


@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def _photo_type(data: bytes) -> str | None:
    """The file extension, judged by content rather than by the uploaded name."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return ".webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


@router.post("/settings/account")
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
        return saved(request, "/settings#account", error, "error")
    db.save_name(user["id"], name)
    if data or remove_photo == "on":
        folder = user_dir(user["id"])
        for old in folder.glob("photo-*"):
            old.unlink()
        filename = f"photo-{datetime.now():%Y%m%d%H%M%S%f}{ext}" if data else None  # a new name, so browsers don't show the old one
        if filename:
            (folder / filename).write_bytes(data)
        db.execute("UPDATE users SET photo=? WHERE id=?", (filename, user["id"]))
    return saved(request, "/settings#account", "Account saved. New letters are signed with this name.", reload=bool(data))


@router.get("/account/photo")
async def account_photo(request: Request):
    user = require_user(request, onboarded=False)
    path = user_dir(user["id"]) / (user["photo"] or "none")
    if not user["photo"] or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type=PHOTO_TYPES[path.suffix],
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})


@router.post("/settings/password")
async def settings_password(request: Request, current: str = Form(...), new: str = Form(...)):
    user = require_user(request)
    row = db.one("SELECT pw_hash FROM users WHERE id=?", (user["id"],))
    if not security.verify_password(current, row["pw_hash"]) or len(new) < 8:
        flash(request, "Current password wrong or new password shorter than 8 characters", "error")
    else:
        db.execute("UPDATE users SET pw_hash=? WHERE id=?", (security.hash_password(new), user["id"]))
        flash(request, "Password changed", "success")
    return RedirectResponse("/settings#account", status_code=303)


def _applications(user_id: int) -> int:
    return db.one(f"SELECT COUNT(*) AS n FROM jobs WHERE user_id=? AND status IN ({','.join('?' * len(APPLIED_STATUSES))})",
                  (user_id, *APPLIED_STATUSES))["n"]


@router.get("/settings/clear-jobs")
async def clear_jobs_page(request: Request):
    """The second step before anything is deleted: what will go, what stays, and the final button."""
    user = require_user(request)
    applications = _applications(user["id"])
    return render(request, "settings/clear_jobs.html", applications=applications,
                  others=sum(db.job_counts(user["id"]).values()) - applications)


@router.post("/settings/clear-jobs")
async def clear_jobs(request: Request, confirm: str = Form(""), with_applications: str = Form("")):
    user = require_user(request)
    uid = user["id"]
    if confirm != "yes":
        return RedirectResponse("/settings/clear-jobs", status_code=303)
    if agent.state(uid).running:
        flash(request, "A run is in progress. Stop it or wait until it has finished, then clear the data.", "error")
        return RedirectResponse("/settings/clear-jobs", status_code=303)
    keep = () if with_applications == "on" else APPLIED_STATUSES
    going = f"user_id=? AND status NOT IN ({','.join('?' * len(keep))})"
    count = 0

    def delete() -> None:
        nonlocal count
        with db.transaction():
            db.execute(f"DELETE FROM email_events WHERE user_id=? AND (job_id IS NULL OR job_id IN (SELECT id FROM jobs WHERE {going}))",
                       (uid, uid, *keep))
            count = db.execute(f"DELETE FROM jobs WHERE {going}", (uid, *keep))
            db.execute("UPDATE jobs SET first_run=NULL, last_run=NULL, review_run=NULL WHERE user_id=?", (uid,))
            db.execute("DELETE FROM events WHERE user_id=?", (uid,))
            db.execute("UPDATE portal_status SET last_search_at=NULL, last_result=NULL WHERE user_id=?", (uid,))

    contacts.deleting_jobs(uid, delete)
    db.log_event(uid, f"Job data cleared: {count} jobs deleted")
    flash(request, f"{count} jobs deleted. Press Run once to start fresh.", "success")
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/settings/delete-account")
async def delete_account(request: Request, confirm: str = Form("")):
    user = require_user(request, onboarded=False)
    if confirm != "DELETE":
        flash(request, "Type DELETE to confirm", "error")
        return RedirectResponse("/settings#account", status_code=303)
    await agent.stop(user["id"])
    await browser.manager(user["id"]).shutdown()
    db.execute("DELETE FROM users WHERE id=?", (user["id"],))
    shutil.rmtree(user_dir(user["id"]), ignore_errors=True)
    request.session.clear()
    return RedirectResponse("/register", status_code=303)
