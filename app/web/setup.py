"""The first steps after registering: resume, profile and preferences."""
import asyncio
from pathlib import Path

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import RedirectResponse

from ..ai import llm
from ..candidate.profile import build_profile, profile_from_form
from ..candidate.resume import extract_text
from ..core import db
from ..core.config import ALLOWED_RESUME_EXT, MAX_RESUME_BYTES, user_dir
from ..core.prefs import from_form, suggest_from_profile, with_defaults
from .common import STEP_DONE, STEP_PREFS, STEP_PROFILE, STEP_RESUME, flash, render, require_user

router = APIRouter()


@router.get("/onboarding")
async def onboarding(request: Request):
    user = require_user(request, onboarded=False)
    step = db.get_profile_row(user["id"])["onboarded"]
    return RedirectResponse({STEP_RESUME: "/onboarding/resume", STEP_PROFILE: "/onboarding/profile",
                             STEP_PREFS: "/onboarding/preferences"}.get(step, "/dashboard"), status_code=303)


@router.get("/onboarding/resume")
async def onboarding_resume(request: Request):
    user = require_user(request, onboarded=False)
    status = await llm.service(user["id"]).status()
    return render(request, "account/setup_resume.html", ai=status, step=1)


async def save_resume(user_id: int, upload: UploadFile) -> str:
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
    db.log_event(user_id, f"Resume processed ({'AI' if method == 'ai' else 'basic'} parsing)")
    return method


@router.post("/onboarding/resume")
async def onboarding_resume_post(request: Request, resume: UploadFile = File(...)):
    user = require_user(request, onboarded=False)
    try:
        method = await save_resume(user["id"], resume)
    except ValueError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse("/onboarding/resume", status_code=303)
    if method != "ai":
        flash(request, "Resume read with basic parsing. Connect an AI in Settings, then re-upload your resume for richer profile extraction.", "info")
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PROFILE:
        db.execute("UPDATE profiles SET onboarded=? WHERE user_id=?", (STEP_PROFILE, user["id"]))
    return RedirectResponse("/onboarding/profile", status_code=303)


@router.get("/onboarding/profile")
async def onboarding_profile(request: Request):
    user = require_user(request, onboarded=False)
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PROFILE:
        return RedirectResponse("/onboarding/resume", status_code=303)
    return render(request, "account/setup_profile.html", profile=row["profile"], step=2)


@router.post("/onboarding/profile")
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


@router.get("/onboarding/preferences")
async def onboarding_prefs(request: Request):
    user = require_user(request, onboarded=False)
    row = db.get_profile_row(user["id"])
    if row["onboarded"] < STEP_PREFS:
        return RedirectResponse("/onboarding", status_code=303)
    return render(request, "account/setup_preferences.html", prefs=with_defaults(row["prefs"]), step=3)


@router.post("/onboarding/preferences")
async def onboarding_prefs_post(request: Request):
    user = require_user(request, onboarded=False)
    form = dict(await request.form())
    row = db.get_profile_row(user["id"])
    db.save_prefs(user["id"], from_form(form, row["prefs"]))
    db.execute("UPDATE profiles SET onboarded=? WHERE user_id=?", (STEP_DONE, user["id"]))
    flash(request, "Setup complete! Follow the steps below to start your first search.", "success")
    return RedirectResponse("/dashboard", status_code=303)
