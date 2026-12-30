"""The job list, one job with its messages and contacts, and the applications."""
import json

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..core import db
from ..core.prefs import with_defaults
from ..outreach import contacts, mailsync, writer
from ..search import agent, browser
from .common import (APPLIED_STATUSES, MANUAL_STATUSES, STATUS_LABELS, TEMPLATE_USED, also_on, contact_context, flash, local_path,
                     render, require_user, saved, week_progress)

router = APIRouter()


@router.get("/jobs")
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
    return render(request, "jobs/jobs.html", jobs=db.query(sql, args), counts=db.job_counts(user["id"]),
                  current=status, q=q)


def _get_job(user_id: int, job_id: int) -> dict:
    job = db.one("SELECT * FROM jobs WHERE id=? AND user_id=?", (job_id, user_id))
    if not job:
        raise HTTPException(404, "Job not found")
    return job


@router.get("/jobs/{job_id}")
async def job_detail(request: Request, job_id: int):
    user = require_user(request)
    job = _get_job(user["id"], job_id)
    emails = db.query("SELECT ts, sender, subject, classification FROM email_events WHERE job_id=? ORDER BY ts DESC",
                      (job_id,))
    return render(request, "jobs/job.html", job=job, also_on=also_on(user["id"], job_id), **contact_context(job),
                  missing=json.loads(job["missing_skills"] or "[]"), manual_statuses=MANUAL_STATUSES, emails=emails)


@router.post("/jobs/{job_id}/kit")
async def job_kit(request: Request, job_id: int, next_url: str = Form("")):
    user = require_user(request)
    job = _get_job(user["id"], job_id)
    row = db.get_profile_row(user["id"])
    kits = await agent.write(writer.LETTER, user["id"], [job], row["profile"], with_defaults(row["prefs"]),
                             row.get("resume_text") or "")
    db.execute("UPDATE jobs SET kept=1 WHERE id=?", (job_id,))
    if kits[job_id]["generated_by"] != writer.BY_AI:
        flash(request, TEMPLATE_USED, "info")
    return RedirectResponse(local_path(next_url, f"/jobs/{job_id}"), status_code=303)


async def _write_messages(request: Request, user_id: int, job: dict) -> None:
    row = db.get_profile_row(user_id)
    kits = await agent.write(writer.MESSAGES, user_id, [job], row["profile"], with_defaults(row["prefs"]),
                             row.get("resume_text") or "")
    if kits[job["id"]]["messages_by"] != writer.BY_AI:
        flash(request, TEMPLATE_USED, "info")


@router.post("/jobs/{job_id}/messages")
async def job_messages(request: Request, job_id: int, next_url: str = Form("")):
    user = require_user(request)
    await _write_messages(request, user["id"], _get_job(user["id"], job_id))
    return RedirectResponse(local_path(next_url, f"/jobs/{job_id}"), status_code=303)


@router.post("/jobs/{job_id}/contacts")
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
    return RedirectResponse(local_path(next_url, f"/jobs/{job_id}#contacts"), status_code=303)


@router.post("/jobs/{job_id}/status")
async def job_status(request: Request, job_id: int, status: str = Form(...), next_url: str = Form("")):
    user = require_user(request)
    before = _get_job(user["id"], job_id)["status"]
    if status not in MANUAL_STATUSES:
        raise HTTPException(400, "Invalid status")
    applied = ", applied_at=COALESCE(applied_at, ?)" if status == "applied" else ""
    kept = ", kept=1" if status in ("matched", "ready") else ""  # brought back by hand, so no run clears it again
    args = [status, db.now()] + ([db.now()] if applied else []) + [job_id]
    db.execute(f"UPDATE jobs SET status=?, updated_at=?{applied}{kept} WHERE id=?", args)
    if status == "applied" and before not in APPLIED_STATUSES:
        week = week_progress(user["id"], with_defaults(db.get_profile_row(user["id"])["prefs"])["weekly_goal"])
        flash(request, f"Application number {week['total']} sent! {week['text']}", "celebrate")
    elif status in ("interview", "offer") and before != status:
        flash(request, "You got an interview. Well done!" if status == "interview" else "You got an offer. Congratulations!",
              "celebrate")
    return RedirectResponse(local_path(next_url, f"/jobs/{job_id}"), status_code=303)


@router.post("/jobs/{job_id}/notes")
async def job_notes(request: Request, job_id: int, notes: str = Form("")):
    user = require_user(request)
    _get_job(user["id"], job_id)
    db.execute("UPDATE jobs SET notes=?, updated_at=? WHERE id=?", (notes[:5000], db.now(), job_id))
    return saved(request, f"/jobs/{job_id}", "Notes saved")


@router.get("/applications")
async def applications(request: Request):
    user = require_user(request)
    rows = db.query("SELECT id, title, company, location, score, status, applied_at, updated_at FROM jobs "
                    "WHERE user_id=? AND status IN ('applied','interview','offer','rejected') "
                    "ORDER BY COALESCE(applied_at, updated_at) DESC", (user["id"],))
    emails = db.query("SELECT e.ts, e.sender, e.subject, e.classification, j.id AS job_id, j.company FROM "
                      "email_events e LEFT JOIN jobs j ON j.id=e.job_id WHERE e.user_id=? ORDER BY e.ts DESC LIMIT 50",
                      (user["id"],))
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    return render(request, "jobs/applications.html", rows=rows, emails=emails, gmail=prefs.get("gmail_enabled"),
                  manual_statuses=MANUAL_STATUSES)


@router.post("/mail/sync")
async def mail_sync(request: Request):
    user = require_user(request)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    try:
        msg = await mailsync.sync(user["id"], prefs)
        flash(request, msg, "success")
    except Exception as exc:  # noqa: BLE001
        flash(request, f"Gmail sync failed: {type(exc).__name__}: {str(exc)[:200]}", "error")
    return RedirectResponse("/applications", status_code=303)
