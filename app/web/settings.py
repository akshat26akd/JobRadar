"""The settings page: preferences, portals, AI, resume, profile and Gmail."""
import re

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse

from ..ai import llm, models
from ..ai.providers import PROVIDERS
from ..candidate.profile import profile_from_form
from ..core import db, security
from ..core.prefs import from_form, with_defaults
from ..search import browser
from ..search.companies import finder
from ..search.companies.listing import COMPANIES
from .common import flash, local_path, portal_context, render, require_user, saved
from .setup import save_resume

router = APIRouter()


@router.get("/settings")
async def settings(request: Request):
    user = require_user(request)
    row = db.get_profile_row(user["id"])
    uid = user["id"]
    prefs = with_defaults(row["prefs"])
    return render(request, "settings/settings.html", profile=row["profile"], prefs=prefs,
                  ai=await llm.service(uid).status(), companies=llm.service(uid).companies(),
                  score_model=models.get(prefs["score_model"]), letter_model=models.get(prefs["letter_model"]),
                  base=models.get(models.BASE), best=models.get(models.BEST_FOR_LETTERS),
                  used=db.model_calls_today(uid), calls_today=db.llm_calls_today(uid), budget=prefs["max_llm_calls_per_day"],
                  resume_filename=row["resume_filename"],
                  has_gmail=security.has_secret(uid, "gmail_app_password"),
                  company_names=sorted((c.name for c in COMPANIES), key=str.lower), added_companies=[c.name for c in finder.added()],
                  **portal_context(request, uid))


@router.post("/settings/profile")
async def settings_profile(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    profile = profile_from_form(form, db.get_profile_row(user["id"])["profile"])
    db.save_profile(user["id"], profile)
    db.save_name(user["id"], profile.get("name") or user["name"])
    return saved(request, "/settings#profile", "Profile saved")


@router.post("/settings/preferences")
async def settings_prefs(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    db.save_prefs(user["id"], from_form(form, db.get_profile_row(user["id"])["prefs"]))
    return saved(request, "/settings#preferences", "Preferences saved. They apply from the next run.")


@router.post("/settings/rescore")
async def settings_rescore(request: Request):
    user = require_user(request)
    names = list(browser.PLATFORMS)
    n = db.execute("UPDATE jobs SET status='new', heuristic_score=NULL, score=NULL, score_reason=NULL, "
                   f"duplicate_of=NULL, review_run=CASE WHEN status IN ('matched','cleared') THEN {db.REVIEW_RUN} ELSE review_run END "
                   "WHERE user_id=? "
                   f"AND status IN ('new','filtered','low','matched','duplicate','cleared') AND source IN ({','.join('?' * len(names))})",
                   (user["id"], *names))
    limit = with_defaults(db.get_profile_row(user["id"])["prefs"])["portal_top_jobs"]
    flash(request, f"{n} jobs will be checked again, up to {limit} per portal on each run.", "success")
    return RedirectResponse("/settings#preferences", status_code=303)


@router.post("/settings/resume")
async def settings_resume(request: Request, resume: UploadFile = File(...)):
    user = require_user(request)
    try:
        method = await save_resume(user["id"], resume)
        flash(request, f"Resume updated ({'AI' if method == 'ai' else 'basic'} parsing). Review your profile.",
              "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings#profile", status_code=303)


@router.post("/settings/integrations")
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
    return saved(request, "/settings#integrations", "Gmail settings saved", reload=bool(password))


@router.post("/settings/gmail-password/remove")
async def remove_gmail_password(request: Request):
    user = require_user(request)
    security.set_secret(user["id"], "gmail_app_password", None)
    flash(request, "Gmail app password removed", "success")
    return RedirectResponse("/settings#integrations", status_code=303)


@router.post("/settings/portals")
async def settings_portals(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    uid = user["id"]
    prefs = with_defaults(db.get_profile_row(uid)["prefs"])
    prefs["portals"] = [p for p in browser.PLATFORMS if form.get(f"portal_{p}") == "on"]
    prefs["portal_risk_ack"] = form.get("portal_risk_ack") == "on"
    prefs["portal_show_browser"] = form.get("portal_show_browser") == "on"
    prefs["auto_contacts"] = form.get("auto_contacts") == "on"
    prefs["auto_companies"] = form.get("auto_companies") == "on"
    try:
        prefs["portal_top_jobs"] = max(1, min(25, int(form.get("portal_top_jobs") or prefs["portal_top_jobs"])))
    except ValueError:
        pass
    db.save_prefs(uid, prefs)
    return saved(request, "/settings#portals", "Portal settings saved", searching=bool(prefs["portals"] and prefs["portal_risk_ack"]))


@router.post("/portals/{platform}/connect")
async def portal_connect(request: Request, platform: str, next_url: str = Form("")):
    user = require_user(request)
    if platform not in browser.LOGIN_PLATFORMS:
        raise HTTPException(404)
    try:
        await browser.manager(user["id"]).open_login(platform)
    except (browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(local_path(next_url, "/settings#portals"), status_code=303)


@router.post("/portals/finish")
async def portal_finish(request: Request, next_url: str = Form("")):
    user = require_user(request)
    mgr = browser.manager(user["id"])
    await mgr.finish_login()
    if mgr.connecting:
        flash(request, "The browser window is still open. Please close it yourself.", "error")
    return RedirectResponse(local_path(next_url, "/settings#portals"), status_code=303)


@router.get("/api/portals")
async def api_portals(request: Request):
    user = require_user(request)
    return JSONResponse({"connecting": browser.manager(user["id"]).connecting})


@router.post("/portals/{platform}/disconnect")
async def portal_disconnect(request: Request, platform: str, next_url: str = Form("")):
    user = require_user(request)
    if platform not in browser.LOGIN_PLATFORMS:
        raise HTTPException(404)
    try:
        await browser.manager(user["id"]).disconnect(platform)
        flash(request, f"{browser.PLATFORMS[platform]['label']} disconnected", "success")
    except (browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(local_path(next_url, "/settings#portals"), status_code=303)


@router.post("/settings/ai/key")
async def ai_key(request: Request, key: str = Form(...), provider: str = Form("gemini"), next_url: str = Form("")):
    user = require_user(request, onboarded=False)
    if provider not in PROVIDERS:
        raise HTTPException(404)
    company = PROVIDERS[provider]
    back = RedirectResponse(local_path(next_url, "/settings#ai"), status_code=303)
    key = key.strip()
    if not re.fullmatch(r"[\x21-\x7e]{10,500}", key):
        flash(request, f"That doesn't look like an API key. Copy the whole key from {company.company}'s page.", "error")
        return back
    try:
        warning = await llm.service(user["id"]).connect(provider, key)
    except llm.InvalidKey as exc:
        flash(request, f"{exc} The key was not saved. If you just created it, wait a minute and try again.", "error")
        return back
    if warning:
        flash(request, f"Key saved, but it couldn't be checked yet: {warning}. If no {company.label} models show up below, save the key again.", "info")
        return back
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    chosen = {models.get(prefs[k]).provider for k in ("score_model", "letter_model")}
    flash(request, f"{company.label} connected" + ("" if provider in chosen else ". Choose where to use it under \"Choose your AI models\"."), "success")
    db.log_event(user["id"], f"Connected {company.label}")
    return back


@router.post("/settings/ai/models")
async def ai_models(request: Request, score_model: str = Form(...), letter_model: str = Form(...)):
    user = require_user(request)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    offered = {m.id for c in llm.service(user["id"]).companies() if c["has_key"] or c["free"] for m in c["models"]}
    if not {score_model, letter_model} <= offered | {prefs["score_model"], prefs["letter_model"]}:
        raise HTTPException(400, "Unknown model")
    prefs.update(score_model=score_model, letter_model=letter_model)
    db.save_prefs(user["id"], prefs)
    return saved(request, "/settings#ai", f"Saved. {models.get(score_model).label} scores jobs and "
                                        f"{models.get(letter_model).label} writes messages and letters.")


@router.post("/settings/ai/scoring")
async def ai_settings(request: Request):
    user = require_user(request)
    form = dict(await request.form())
    db.save_prefs(user["id"], from_form(form, db.get_profile_row(user["id"])["prefs"]))
    return saved(request, "/settings#ai", "AI settings saved. They apply from the next run.")


@router.post("/settings/ai/disconnect")
async def ai_disconnect(request: Request, provider: str = Form("gemini")):
    user = require_user(request)
    if provider not in PROVIDERS:
        raise HTTPException(404)
    llm.service(user["id"]).disconnect(provider)
    prefs = with_defaults(db.get_profile_row(user["id"])["prefs"])
    if provider != "gemini":
        for name, default in (("score_model", models.BASE), ("letter_model", models.BEST_FOR_LETTERS)):
            if models.get(prefs[name]).provider == provider:
                prefs[name] = default
        db.save_prefs(user["id"], prefs)
    flash(request, f"{PROVIDERS[provider].label} API key removed from this app", "success")
    return RedirectResponse("/settings#ai", status_code=303)
