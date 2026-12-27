"""Adds more companies to the search by itself.

After each run a few employers are checked: first those behind the user's own good matches, then well-known names. One is added if
it publishes its jobs on a system that can be read by company name, the name really is the same company, and it has several jobs in
India or one that suits the user. Only the company's name is sent, nothing about the user.
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from .. import matching
from ...core import db
from .listing import COMPANIES, Company
from .systems import LIST, Busy, Web, open_web

log = logging.getLogger("jobradar.companies")

CHECKS_PER_RUN = 20
MOST_ADDED = 150
RETRY_DAYS = 60
SEVERAL = 3  # jobs in India that make a company worth searching even without a suitable one today
SYSTEMS = ("greenhouse", "lever", "ashby", "smartrecruiters")  # their addresses contain the company's name
HIDDEN = re.compile(r"^\W*$|confidential|\bclient\b|leading (?:mnc|company)|company not shown|consult|staffing|recruit|manpower", re.I)

# Known employers that had a readable job page but too few jobs in India on 27 Dec 2026. Others were checked too and have no such page.
IDEAS = """Thoughtworks, Qualtrics, Redis, SigNoz, Upstox, Cars24, Whatfix, Pocket FM, PagerDuty, Workato, Tanium, Sentry, Snyk, Navi, slice,
Porter"""


def added() -> list[Company]:
    """The companies found so far."""
    return [Company(r["name"], r["system"], r["site"]) for r in db.query(
        "SELECT name, system, site FROM found_companies WHERE site IS NOT NULL ORDER BY name COLLATE NOCASE")]


def forget(company: Company) -> None:
    """Its job page is gone. It may be checked again after RETRY_DAYS."""
    db.execute("UPDATE found_companies SET site=NULL, checked_at=? WHERE site=? AND system=?", (db.now(), company.site, company.system))


def candidates(user_id: int, skip: list[str]) -> list[str]:
    """Companies to check next: employers of the user's best jobs first, then the well-known names."""
    since = (datetime.now(timezone.utc) - timedelta(days=RETRY_DAYS)).isoformat()
    done = {matching.company_key(c.name) for c in COMPANIES} | {r["key"] for r in db.query(
        "SELECT key FROM found_companies WHERE site IS NOT NULL OR checked_at >= ?", (since,))}
    employers = [r["company"] for r in db.query(
        "SELECT company, MAX(COALESCE(score, heuristic_score, 0)) AS best FROM jobs WHERE user_id=? AND source<>'companies' "
        "AND status NOT IN ('filtered','skipped') AND company<>'' GROUP BY company ORDER BY best DESC LIMIT 300", (user_id,))]
    picked: dict[str, str] = {}
    for name in employers + [x.strip() for x in IDEAS.split(",")]:
        key = matching.company_key(name)
        if key not in done and not HIDDEN.search(name) and not any(x in name.lower() for x in skip):
            picked.setdefault(key, name)
    return list(picked.values())


def _addresses(name: str) -> list[str]:
    """'Acme Mobile Pvt. Ltd.' -> ['acmemobile', 'acme-mobile']"""
    words = matching.company_key(name).split()
    return list(dict.fromkeys(("".join(words), "-".join(words))))


async def _same_company(web: Web, company: Company, jobs: list[dict]) -> bool:
    """The address alone isn't enough, because another company may own it."""
    key = matching.company_key(company.name)
    if company.system == "greenhouse":
        board = await web.json(company.system, f"https://boards-api.greenhouse.io/v1/boards/{company.site}")
        return matching.company_key(board.get("name") or "") == key
    if company.system == "smartrecruiters":
        data = await web.json(company.system, f"https://api.smartrecruiters.com/v1/companies/{company.site}/postings?country=in&limit=1")
        return any(matching.company_key(j["company"]["name"]) == key for j in data["content"])
    name = re.compile(r"(?<!\w)" + r"\W*".join(map(re.escape, key.split())) + r"(?!\w)", re.I)
    return all(name.search(j["_text"]) for j in jobs[:3])


async def _check(web: Web, name: str, titles: list[str]) -> Company | None:
    async def on(system: str) -> Company | None:
        for site in _addresses(name):
            company = Company(name, system, site)
            try:
                jobs = await LIST[system](web, company, titles)
                suits = any(matching.title_matches(j["title"], titles) or matching.general_title(j["title"]) for j in jobs)
                if (suits or len(jobs) >= SEVERAL) and await _same_company(web, company, jobs):
                    return company
            except (ValueError, KeyError, TypeError):  # usually HTTP 404: no such page
                continue
        return None

    return next(filter(None, await asyncio.gather(*map(on, SYSTEMS))), None)


async def find_more(user_id: int, prefs: dict, emit, progress) -> None:
    """Check the next few companies and add those that can be searched from now on."""
    titles = (prefs.get("target_roles") or [])[:2]
    room = MOST_ADDED - len(added())
    if not titles or room <= 0:
        return
    skip = [x.lower().strip() for x in prefs.get("exclude_companies") or [] if x.strip()]
    names = candidates(user_id, skip)[:CHECKS_PER_RUN]
    new: list[str] = []
    async with open_web() as web:
        for n, name in enumerate(names, 1):
            progress(f"Looking for more companies: {n} of {len(names)}")
            try:
                company = await _check(web, name, titles)
            except Busy:
                break
            except Exception:  # noqa: BLE001 - tried again after the next run
                log.info("%s could not be checked", name, exc_info=True)
                continue
            db.execute("INSERT INTO found_companies (key, name, system, site, checked_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(key) DO "
                       "UPDATE SET name=excluded.name, system=excluded.system, site=excluded.site, checked_at=excluded.checked_at",
                       (matching.company_key(name), name, company.system if company else None, company.site if company else None, db.now()))
            if company:
                new.append(name)
                if len(new) >= room:
                    break
    if new:
        emit(f"New companies added to the company sites: {', '.join(new)}. They are searched from the next run")
