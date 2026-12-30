"""Finds people to contact about a job: the hiring team first, then a recruiter, then someone who works there.

Read-only. It uses the user's own LinkedIn login, opens at most MAX_PAGES pages per job and never messages anyone.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import quote

from ..core import db
from ..core.privacy import EMAIL_RE
from ..search import browser, matching
from ..search.portals import PortalBlocked, pause

log = logging.getLogger("jobradar.contacts")

MAX_PAGES = 3
MAX_LOOKUPS_PER_DAY = 15  # free LinkedIn accounts have a monthly limit on people searches
KEEP = 3  # people kept per job
REUSE_DAYS = 30
INDIA_ON_LINKEDIN = "102713980"
KIND_LABELS = {"hiring": "Hiring team", "recruiter": "Recruiter or HR", "employee": "Works there"}

HR_TITLE = re.compile(r"recruit|talent (?:acqui|partner|specialist|manager|lead)|human resource|\bhr(?:bp)?\b|\bta\b"
                      r"|people (?:ops|operations|partner)|staffing|sourcer|\bhiring (?:manager|lead)", re.I)
TECH_TITLE = re.compile(r"engineer|developer|devops|\bsre\b|cloud|software|architect|technical|infrastructure", re.I)
NOT_A_TITLE = re.compile(r"^(?:[\W_]*|·?\s*(?:1st|2nd|3rd)\+?\b.*|connect|message|follow(?:ing)?|pending|.*mutual connections?"
                         r"|.*on your profile|provides services.*)$", re.I)
HIDDEN_COMPANY = re.compile(r"^\W*$|confidential|\bclient\b|leading (?:mnc|company)|company not shown", re.I)
NOT_FOR_JOBS = re.compile(r"no-?reply|support|privacy|accommodat|abuse|legal|info@|example\.", re.I)

GUEST_JOB_JS = r"""() => {
  const box = document.querySelector('.message-the-recruiter');
  const link = box && box.querySelector('a[href*="/in/"]');
  const company = document.querySelector('a[href*="/company/"]');
  return {
    company: company ? company.href : '',
    poster: link ? {url: link.href, lines: [(box.querySelector('h3') || link).innerText.trim(),
                                            (box.querySelector('h4') || {innerText: ''}).innerText.trim()]} : null,
  };
}"""

COMPANIES_JS = r"""() => [...document.querySelectorAll('main [role=listitem], main li')]
  .filter(e => e.querySelector('a[href*="/company/"]'))
  .map(e => ({url: e.querySelector('a[href*="/company/"]').href,
              lines: e.innerText.split('\n').map(s => s.trim()).filter(Boolean).slice(0, 4)}))"""

# LinkedIn's class names change, so a person's card is the largest block that links to only that person.
PEOPLE_JS = r"""() => {
  const main = document.querySelector('main') || document.body, out = {};
  const id = a => (a.getAttribute('href').match(/\/in\/([^/?#]+)/) || [])[1];
  const people = el => new Set([...el.querySelectorAll('a[href*="/in/"]')].map(id).filter(Boolean)).size;
  for (const a of main.querySelectorAll('a[href*="/in/"]')) {
    const key = id(a);
    if (!key || out[key]) continue;
    let card = a.closest('[role=listitem], li');
    if (!card || people(card) > 1) {
      card = a;
      while (card.parentElement && card.parentElement !== main && people(card.parentElement) <= 1) card = card.parentElement;
    }
    out[key] = {url: a.href, lines: card.innerText.split('\n').map(s => s.trim()).filter(Boolean).slice(0, 8)};
  }
  return Object.values(out);
}"""


class LookupUnavailable(Exception):
    """Contacts can't be looked up now. The message says what the user can do."""


# ---------------- reading people ----------------

def _profile_url(url: str) -> str:
    match = re.search(r"/in/([^/?#]+)", url or "")
    return f"https://www.linkedin.com/in/{match.group(1)}/" if match else ""


def _person(card: dict) -> dict | None:
    lines = card.get("lines") or []
    name = re.split(r"\s*·", lines[0])[0].strip() if lines else ""
    url = _profile_url(card.get("url", ""))
    if not url or not re.search(r"[^\W\d_]", name) or len(name) > 80 or name.lower() == "linkedin member":
        return None
    title = next((x for x in lines[1:] if not NOT_A_TITLE.match(x) and not x.startswith(name)), "")
    degree = re.search(r"\b(1st|2nd|3rd)\b", " ".join(lines[:3]))
    return {"name": name, "title": title[:160], "url": url, "degree": degree.group(1) if degree else ""}


def _field_words(job_title: str) -> set[str]:
    skip = matching.GENERIC_WORDS | {"years", "year", "experience", "remote", "hybrid", "with"}
    return {w for w in matching._words(job_title) if len(w) > 2 and w.isalpha() and w not in skip}


def rank(people: list[dict], job_title: str) -> list[dict]:
    """Recruiters first, then people in the job's own field, then anyone else. Closer connections win ties."""
    wanted = _field_words(job_title)
    near = {"1st": 2, "2nd": 1}

    def order(p: dict) -> tuple:
        words = set(matching._words(p["title"]))
        return (p["kind"] == "recruiter", len(wanted & words), bool(TECH_TITLE.search(p["title"])), near.get(p["degree"], 0))

    for p in people:
        p["kind"] = "recruiter" if HR_TITLE.search(p["title"]) else "employee"
    ranked = sorted(people, key=order, reverse=True)
    recruiters = [p for p in ranked if p["kind"] == "recruiter"][:2]
    return recruiters + [p for p in ranked if p["kind"] == "employee"][:KEEP - len(recruiters)]


def post_email(description: str) -> str:
    """An address the job post itself gives for applications."""
    found = (m.group(0).rstrip(".-") for m in EMAIL_RE.finditer(description or ""))
    return next((e for e in found if not NOT_FOR_JOBS.search(e)), "")


# ---------------- LinkedIn pages ----------------

async def _open(page, url: str, settle: int = 5000) -> None:
    response = await page.goto(url, wait_until="domcontentloaded")
    if re.search(r"authwall|checkpoint|/login|/uas/", page.url):
        raise PortalBlocked("LinkedIn asked to sign in or verify. Connect it again in Settings → Job portals.")
    if response and response.status in (403, 429, 999):
        raise PortalBlocked("LinkedIn is limiting requests. Wait a day before looking up more contacts.")
    await page.wait_for_timeout(settle)


async def _company_page(page, company: str) -> str:
    """The company's LinkedIn address, or '' unless the name matches exactly. An Indian office wins over a namesake."""
    await _open(page, "https://www.linkedin.com/search/results/companies/?keywords=" + quote(company))
    wanted = matching.company_key(company)
    same = [c for c in await page.evaluate(COMPANIES_JS) if c["lines"] and matching.company_key(c["lines"][0]) == wanted]
    same.sort(key=lambda c: matching.in_india({"location": " ".join(c["lines"][1:])}), reverse=True)
    return same[0]["url"] if same else ""


async def _people_page(page, slug: str, keywords: str, india_only: bool) -> list[dict]:
    region = f"facetGeoRegion={INDIA_ON_LINKEDIN}&" if india_only else ""
    await _open(page, f"https://www.linkedin.com/company/{slug}/people/?{region}keywords={quote(keywords)}")
    await page.mouse.wheel(0, 1500)
    await page.wait_for_timeout(2500)
    return [p for p in map(_person, await page.evaluate(PEOPLE_JS)) if p]


async def look_up(page, job: dict, known: list[dict]) -> dict:
    """Contacts for one job. `known` are colleagues already found for another job at the same company."""
    hiring: list[dict] = []
    company_url, pages = "", 0
    if job["source"] == "linkedin":
        await _open(page, f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job['external_id']}", settle=500)
        pages += 1
        post = await page.evaluate(GUEST_JOB_JS)
        company_url = post["company"]
        poster = _person(post["poster"]) if post["poster"] else None
        hiring = [{**poster, "kind": "hiring"}] if poster else []
    if known:
        return {"people": (hiring + known)[:KEEP], "company_url": company_url, "reused": not hiring}
    if not company_url and not HIDDEN_COMPANY.search(job.get("company") or ""):
        if pages:
            await pause()
        company_url = await _company_page(page, job["company"])
        pages += 1
    slug = re.search(r"/company/([^/?#]+)", company_url)
    people: list[dict] = []
    field = max(_field_words(job.get("title") or "") or {"engineer"}, key=len)
    for keywords, india_only in (("recruiter", True), (field, False)):
        if not slug or pages >= MAX_PAGES or people:
            break
        await pause()
        people = await _people_page(page, slug.group(1), keywords, india_only)
        pages += 1
    seen = {p["url"] for p in hiring}
    ranked = rank([p for p in people if p["url"] not in seen], job.get("title") or "")
    return {"people": (hiring + ranked)[:KEEP],
            "company_url": f"https://www.linkedin.com/company/{slug.group(1)}/" if slug else ""}


# ---------------- saving and running ----------------

def saved(job: dict) -> dict:
    return json.loads(job.get("contacts_json") or "{}")


def people_for(job: dict) -> list[dict]:
    """Everyone to contact about a job, best first."""
    email = post_email(job.get("description") or "")
    listed = [{"kind": "hiring", "name": "", "title": "Email address in the job post", "url": "", "email": email}] if email else []
    people = listed + saved(job).get("people", [])
    for p in people:
        p["label"] = KIND_LABELS[p["kind"]]
    return people


def _known_colleagues(user_id: int, job: dict) -> list[dict]:
    key = matching.company_key(job.get("company") or "")
    since = (datetime.now(timezone.utc) - timedelta(days=REUSE_DAYS)).isoformat()
    for other in db.query("SELECT company, contacts_json FROM jobs WHERE user_id=? AND id<>? AND contacts_at >= ? "
                          "ORDER BY contacts_at DESC", (user_id, job["id"], since)):
        if key and matching.company_key(other["company"] or "") == key:
            people = [p for p in saved(other).get("people", []) if p["kind"] != "hiring"]
            if people:
                return people
    return []


def _lookups_left(user_id: int) -> int:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.query("SELECT contacts_json FROM jobs WHERE user_id=? AND contacts_at >= ?",
                    (user_id, midnight.astimezone(timezone.utc).isoformat()))
    row = db.get_profile_row(user_id)
    forgotten = row["lookups_forgotten"] if row["lookups_day"] == str(midnight.date()) else 0
    return MAX_LOOKUPS_PER_DAY - forgotten - sum(not saved(r).get("reused") for r in rows)


def deleting_jobs(user_id: int, delete: Callable[[], None]) -> None:
    """Runs `delete` without giving back today's lookups, which are counted from the saved jobs."""
    left = _lookups_left(user_id)
    delete()
    today, row = str(datetime.now().date()), db.get_profile_row(user_id)
    before = row["lookups_forgotten"] if row["lookups_day"] == today else 0
    db.execute("UPDATE profiles SET lookups_day=?, lookups_forgotten=? WHERE user_id=?",
               (today, before + _lookups_left(user_id) - left, user_id))


def _check(user_id: int, prefs: dict) -> None:
    if not prefs.get("portal_risk_ack"):
        raise LookupUnavailable("Tick the note about the sites' rules in Settings → Job portals first.")
    if not browser.portal_status(user_id).get("linkedin", {}).get("connected"):
        raise LookupUnavailable("Contacts come from LinkedIn. Connect LinkedIn in Settings → Job portals first.")
    if _lookups_left(user_id) <= 0:
        raise LookupUnavailable(f"{MAX_LOOKUPS_PER_DAY} contact lookups were made today. More could get your LinkedIn "
                                "account limited, so try again tomorrow.")


async def find(user_id: int, prefs: dict, jobs: list[dict], progress: Callable[[str], None] = lambda text: None) -> tuple[int, int]:
    """Look up and save contacts for these jobs, as far as today's limit allows.

    Returns how many jobs got at least one, and how many have to wait for another day.
    """
    if not jobs:
        return 0, 0
    _check(user_id, prefs)
    helped = waiting = failures = 0
    left = _lookups_left(user_id)  # counts failed lookups too, because they also open pages
    mgr = browser.manager(user_id)
    async with mgr.session(visible=bool(prefs.get("portal_show_browser"))) as ctx:
        if not (await mgr.detect_logins(ctx)).get("linkedin"):
            raise LookupUnavailable("LinkedIn has logged you out. Connect it again in Settings → Job portals.")
        page = await ctx.new_page()
        for n, job in enumerate(jobs, 1):
            known = _known_colleagues(user_id, job)
            free = bool(known) and job["source"] != "linkedin"  # opens no page
            if not free and (left <= 0 or failures >= 3):
                waiting += 1
                continue
            progress(f"Finding contacts on LinkedIn: job {n} of {len(jobs)}")
            if not free:
                left -= 1
                if n > 1:
                    await pause()
            try:
                result = await look_up(page, job, known)
                failures = 0
            except PortalBlocked as exc:
                raise LookupUnavailable(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001 - one unreadable page shouldn't stop the others
                log.warning("contact lookup failed", exc_info=True)
                if len(jobs) == 1:
                    raise LookupUnavailable("LinkedIn's page couldn't be read. Try again later.") from exc
                failures += 1
                continue
            helped += bool(result["people"])
            db.execute("UPDATE jobs SET contacts_json=?, contacts_at=? WHERE id=?",
                       (json.dumps(result), db.now(), job["id"]))
    return helped, waiting


async def find_for_run(user_id: int, prefs: dict, emit: Callable[..., None], progress: Callable[[str], None]) -> int:
    """Contacts for every job to review that hasn't been looked up yet, best first."""
    jobs = db.query("SELECT * FROM jobs WHERE user_id=? AND status IN ('ready','matched') AND contacts_json IS NULL "
                    "ORDER BY score DESC, found_at DESC", (user_id,))
    try:
        found, waiting = await find(user_id, prefs, jobs, progress)
    except (LookupUnavailable, browser.BrowserBusy, browser.BrowserUnavailable) as exc:
        emit(f"Contacts not looked up: {exc}", "warn")
        return 0
    if jobs:
        later = f". {waiting} more wait for another day to protect your LinkedIn account" if waiting else ""
        emit(f"Contacts found for {found} of {len(jobs) - waiting} jobs{later}")
    return found
