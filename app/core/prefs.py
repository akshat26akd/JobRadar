"""Default job preferences and helpers to read/write them from HTML forms."""
from typing import Any

from ..ai import models

DEFAULT_PREFS: dict[str, Any] = {
    "target_roles": [],
    "title_keywords": [],
    "exclude_title_keywords": ["intern", "principal", "director", "vp ", "head of"],
    "locations": [],
    "work_modes": ["onsite", "hybrid", "remote"],
    "exclude_companies": [],
    "min_experience_fit": True,
    "posted_within_days": 21,
    "expected_salary": "",
    "notice_period": "",
    "min_match_score": 70,
    "clear_below": 85,
    "weekly_goal": 10,
    "auto_messages": True,
    "use_llm": True,
    "max_llm_calls_per_day": 150,
    "score_model": models.BASE,
    "letter_model": models.BEST_FOR_LETTERS,
    "gmail_enabled": False,
    "gmail_address": "",
    "email_lookback_days": 14,
    "portals": [],
    "portal_risk_ack": False,
    "portal_top_jobs": 15,
    "auto_contacts": True,
    "auto_companies": True,
    "portal_show_browser": False,
}

LIST_FIELDS = {"target_roles", "title_keywords", "exclude_title_keywords", "locations", "exclude_companies"}
INT_FIELDS = {"posted_within_days": (1, 90), "min_match_score": (0, 100), "clear_below": (0, 100), "weekly_goal": (1, 100),
              "max_llm_calls_per_day": (0, 2000), "email_lookback_days": (1, 60)}
AI_BOOL_FIELDS = ("auto_messages", "use_llm")
RENAMED = {"auto_messages": "auto_prepare_kits", "auto_contacts": "contacts_per_run"}  # new name: old name, on or off
TEXT_FIELDS = {"expected_salary", "notice_period"}


def with_defaults(prefs: dict | None) -> dict:
    """Saved preferences plus defaults. Settings that no longer exist are dropped."""
    prefs = dict(prefs or {})
    for new, old in RENAMED.items():
        if new not in prefs and old in prefs:
            prefs[new] = bool(prefs[old])
    return {key: prefs.get(key, default) for key, default in DEFAULT_PREFS.items()}


def split_list(value: str) -> list[str]:
    items = [x.strip() for chunk in (value or "").splitlines() for x in chunk.split(",")]
    seen, out = set(), []
    for item in items:
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


def from_form(form: dict, current: dict) -> dict:
    prefs = with_defaults(current)
    for key in LIST_FIELDS:
        if key in form:
            prefs[key] = split_list(form[key])
    for key, (lo, hi) in INT_FIELDS.items():
        if key in form and str(form[key]).strip():
            try:
                prefs[key] = max(lo, min(hi, int(form[key])))
            except ValueError:
                pass
    for key in TEXT_FIELDS:
        if key in form:
            prefs[key] = str(form[key]).strip()
    if form.get("_prefs_form"):
        prefs["min_experience_fit"] = form.get("min_experience_fit") == "on"
        prefs["work_modes"] = [m for m in ("onsite", "hybrid", "remote") if form.get(f"mode_{m}") == "on"]
    if form.get("_ai_form"):
        for key in AI_BOOL_FIELDS:
            prefs[key] = form.get(key) == "on"
    return prefs


def suggest_from_profile(profile: dict, prefs: dict) -> dict:
    prefs = with_defaults(prefs)
    if not prefs["target_roles"]:
        prefs["target_roles"] = profile.get("suggested_roles") or ([profile["headline"].split("|")[0].strip()]
                                                                   if profile.get("headline") else [])
    if not prefs["locations"] and profile.get("location"):
        prefs["locations"] = [profile["location"].split(",")[0].strip()]  # "Pune, India" -> "Pune"
    if not prefs["exclude_companies"] and profile.get("current_company"):
        prefs["exclude_companies"] = [profile["current_company"]]
    return prefs
