"""One search of the company sites. A company whose site can't be read is skipped and named in the run log."""
from typing import Callable

from . import finder
from .. import matching
from ...core import db
from ...core.config import COUNTRY
from .listing import COMPANIES, SOURCE, Company
from .systems import LIST, READ, Busy, by_system, open_web

SEARCH_TITLES = 3  # job titles searched on sites that can't list all their jobs at once
# Workday refuses everyone after about 50 requests in a short time, so its companies take turns between runs. Ten need up to
# 30 requests, which leaves room to read their jobs.
WORKDAY_PER_RUN = 10
READ_LIMIT = 60  # job descriptions read per run, spread over the companies
# Jobs with a general title such as "SDE" are opened too, because only their description shows whether they fit.
GENERAL_LIMIT = 60
GENERAL_LIMIT_WORKDAY = 8
GENERAL_SEARCH = {"amazon": "Software Development Engineer", "google": "Software Engineer"}  # these send full descriptions


def whose_turn(companies: list[Company]) -> list[Company]:
    """All companies, except that only the Workday ones searched longest ago get a turn."""
    last = {r["site"]: r["searched_at"] or "" for r in db.query("SELECT site, searched_at FROM company_sites")}
    waiting = sorted((c for c in companies if c.system == "workday"), key=lambda c: last.get(c.site, ""))
    return [c for c in companies if c.system != "workday"] + waiting[:WORKDAY_PER_RUN]


def _had_turn(c: Company) -> None:
    db.execute("INSERT INTO company_sites (site, searched_at) VALUES (?, ?) ON CONFLICT(site) DO UPDATE SET "
               "searched_at=excluded.searched_at", (c.site, db.now()))


def _spread(jobs: list[dict]) -> list[dict]:
    """Every company's best job first, then every company's second best, so one big company can't fill the list."""
    seen: dict[str, int] = {}
    turns = []
    for job in jobs:
        seen[job["company"]] = seen.get(job["company"], 0) + 1
        turns.append(seen[job["company"]])
    return [job for _, job in sorted(zip(turns, jobs), key=lambda x: x[0])]


async def run(user_id: int, prefs: dict, profile: dict, shortlist: Callable[[list[dict]], list[dict]],
              fits: Callable[[dict], bool], emit: Callable[..., None], progress: Callable[[str], None],
              save: Callable[[list[dict]], None]) -> None:
    """Search all companies, read the most promising jobs and save those, plus the ones found in earlier runs."""
    if SOURCE not in (prefs.get("portals") or []) or not prefs.get("portal_risk_ack"):
        return
    titles = matching.search_titles(prefs, profile)
    if not titles:
        emit("Company sites skipped: add target job titles in Settings", "warn")
        return
    skip = [x.lower().strip() for x in prefs.get("exclude_companies") or [] if x.strip()]
    chosen = whose_turn([c for c in COMPANIES + finder.added() if not any(x in c.name.lower() for x in skip)])
    wanted = titles + list(prefs.get("target_roles") or []) + list(prefs.get("title_keywords") or [])
    engineering = matching.wants_engineering({"target_roles": titles})
    known = {r["external_id"] for r in db.query("SELECT external_id FROM jobs WHERE user_id=? AND source=?", (user_id, SOURCE))}
    found: dict[str, dict] = {}
    read: list[dict] = []
    failed: list[str] = []
    done = 0

    async def search(c: Company) -> None:
        nonlocal done
        done += 1
        progress(f"Company sites: searching {done} of {len(chosen)}")
        extra = [GENERAL_SEARCH[c.system]] if engineering and c.system in GENERAL_SEARCH else []
        try:
            jobs = await LIST[c.system](web, c, titles[:SEARCH_TITLES] + extra)
        except Busy:
            raise  # keeps its turn for the next run
        except Exception as exc:
            _had_turn(c)
            if c not in COMPANIES and str(exc) == "HTTP 404":
                finder.forget(c)
            raise
        _had_turn(c)
        for job in jobs:
            job["_general"] = not matching.title_matches(job["title"], wanted)
            if job["title"] and (not job["_general"] or engineering and matching.general_title(job["title"])):
                found.setdefault(job["external_id"], job)

    def general_jobs(jobs: list[dict]) -> list[dict]:
        """Those in the right place and recent enough. The ones that came with their text cost nothing to check."""
        listed = shortlist([{**j, "title": f"{titles[0]} {j['title']}", "_job": j} for j in jobs])
        ordered = _spread([j["_job"] for j in listed])
        to_open = [j for j in ordered if not j["_text"]]
        workday = [j for j in to_open if j["_company"].system == "workday"][:GENERAL_LIMIT_WORKDAY]
        others = [j for j in to_open if j["_company"].system != "workday"]
        return [j for j in ordered if j["_text"]] + workday + others[:GENERAL_LIMIT - len(workday)]

    async def open_job(job: dict) -> None:
        c = job["_company"]
        text = job["_text"] or await READ[c.system](web, c, job)
        if text.strip():
            job["description"] = text.strip()[:8000]
            read.append(job)
        progress(f"Company sites: {len(read)} of the best jobs read")

    try:
        async with open_web() as web:
            await by_system(chosen, lambda c: c.system, search, lambda c: failed.append(c.name))
            fresh = [j for key, j in found.items() if key not in known]
            city = next((x for x in prefs.get("locations") or [] if x.strip().lower() != COUNTRY.lower()), COUNTRY)
            for job in fresh:
                if job["_open_place"]:
                    job["location"] = city  # assume it fits; reading it shows the real place
            best = _spread(shortlist([j for j in fresh if not j["_general"]]))[:READ_LIMIT]
            best += general_jobs([j for j in fresh if j["_general"]])
            await by_system(best, lambda j: j["_company"].system, open_job, lambda j: None)
        good = sum(map(fits, read))
        general = sum(j["_general"] and fits(j) for j in read)
        msg = (f"{len(found)} jobs with your titles or a general one at {len({j['company'] for j in found.values()})} of the {len(chosen)} companies searched, "
               f"{len(fresh)} new, {len(read)} of the best {len(best)} read in full, {good} suitable, {general} of them "
               f"with a general title such as SDE")
        emit(f"Company sites: {msg}")
        if failed:
            names = sorted(failed)
            more = f" and {len(names) - 12} more" if len(names) > 12 else ""
            emit(f"Company sites that couldn't be read this time: {', '.join(names[:12])}{more}", "warn")
        db.record_search(user_id, SOURCE, msg)
    finally:
        # Jobs that weren't read are left out, so the next run looks at them again.
        save(read + [{**j, "description": ""} for key, j in found.items() if key in known])
