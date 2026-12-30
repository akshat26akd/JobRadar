"""Read-only job search on LinkedIn, Indeed, Naukri, Instahyre and Wellfound using the user's own
browser session. Only jobs in India are searched. Conservative by design: few pages per run, pauses between
pages, and no applying or messaging."""
import asyncio
import json
import random
import re
from typing import Callable
from urllib.parse import quote, quote_plus

from . import browser, matching
from ..core import db
from ..core.config import COUNTRY
from .postings import html_to_text, make_job, relative_to_iso, slug, to_iso

SPARE_JOBS = 10  # extra jobs that may be opened to replace ones that turn out not to fit
RESULT_PAGES = 10  # result pages opened per portal and run
FOR_YOU_PAGES = 2  # of each of LinkedIn's lists for the user
FULL_TEXT_CHARS = 300
# A job found before whose full description still has to be read.
UNREAD = ("status IN ('new','matched','low') AND kit_json IS NULL "
          f"AND LENGTH(COALESCE(description, '')) < {FULL_TEXT_CHARS}")
REMOTE = "Remote"  # stands in for a city when searching remote jobs
FOR_YOU = "For you"  # stands in for a city when reading LinkedIn's own lists for this user
DOUBLE = {"linkedin", "companies"}  # these have the most good jobs, so twice as many are read and scored


class PortalBlocked(Exception):
    pass


def most_jobs(source: str, limit: int) -> int:
    return limit * 2 if source in DOUBLE else limit


async def pause(lo: float = 2.5, hi: float = 6.0) -> None:
    await asyncio.sleep(random.uniform(lo, hi))


async def human_scroll(page, times: int = 3) -> None:
    for _ in range(times):
        await page.mouse.wheel(0, random.randint(1500, 2800))
        await page.wait_for_timeout(random.randint(700, 1500))


# ---------------- LinkedIn ----------------

LINKEDIN_JS = r"""() => {
  const NOISE = /^(promoted|actively hiring|easy apply|viewed|applied|be an early applicant|.*with verification|new|save|dismiss.*|\d+ applicants?|over \d+ applicants)$/i;
  const out = {};
  // Signed-in results page (2026 design): one element per job whose texts are title, company, location, extras.
  for (const card of document.querySelectorAll('[componentkey^="job-card-component-ref-"]')) {
    const id = card.getAttribute('componentkey').split('-').pop();
    const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) { const t = walker.currentNode.nodeValue.trim(); if (t) texts.push(t); }
    if (!/^\d+$/.test(id) || !texts.length) continue;
    const title = texts[0].replace(/^Selected, /, '').replace(/\s*\(Verified job\)$/, '');
    const rest = texts.slice(1).filter(t => t !== title);
    out[id] = { id, title, company: rest[0] || '', location: rest[1] || '', posted: rest.find(t => /\bago$/i.test(t)) || '' };
  }
  if (Object.keys(out).length) return Object.values(out);
  // Older signed-in design and the guest page.
  for (const a of document.querySelectorAll('a[href*="/jobs/view/"]')) {
    const holder = a.closest('[data-occludable-job-id],[data-job-id],[data-entity-urn]');
    let id = holder && (holder.getAttribute('data-occludable-job-id') || holder.getAttribute('data-job-id') ||
             (holder.getAttribute('data-entity-urn') || '').split(':').pop());
    if (!id) { const m = a.href.match(/(\d{8,})/); id = m && m[1]; }
    if (!id || out[id]) continue;
    const card = a.closest('li') || holder || a.parentElement;
    const pick = sel => { const el = card.querySelector(sel); return el ? el.innerText.trim() : ''; };
    let lines = card.innerText.split('\n').map(s => s.trim()).filter(s => s && !NOISE.test(s));
    lines = lines.filter((s, i) => s !== lines[i - 1]);
    const title = (a.innerText.split('\n')[0] || lines[0] || '').trim();
    const rest = lines.filter(s => s !== title);
    const time = card.querySelector('time');
    out[id] = {
      id, title,
      company: pick('.base-search-card__subtitle, .artdeco-entity-lockup__subtitle, .job-card-container__primary-description') || rest[0] || '',
      location: pick('.job-search-card__location, .artdeco-entity-lockup__caption, .job-card-container__metadata-item') || rest[1] || '',
      posted: time ? (time.getAttribute('datetime') || time.innerText) : (rest.find(s => /ago$/i.test(s)) || ''),
    };
  }
  return Object.values(out);
}"""


# LinkedIn ignores a city's name for signed-in users and searches near their home instead. Only its own number works.
LINKEDIN_PLACES = {"india": "102713980", "bengaluru": "90009633", "gurugram": "115884833", "pune": "114806696",
                   "hyderabad": "105556991", "mumbai": "106164952", "noida": "104869687", "chennai": "106888327",
                   "delhi": "106187582"}
LINKEDIN_PLACES_URL = "https://www.linkedin.com/jobs-guest/api/typeaheadHits?typeaheadType=GEO&query="
LINKEDIN_LISTS_JS = """() => {
  const lists = {};
  for (const a of document.querySelectorAll('a[href*="/jobs/search-results/"]')) {
    const origin = new URL(a.href).searchParams.get('origin') || '';
    if (origin.endsWith('_LANDING') && !a.href.includes('currentJobId=')) lists[origin] = a.href;
  }
  return Object.values(lists);
}"""


async def _linkedin_place(page, loc: str) -> str:
    """LinkedIn's number for a city, or for India if it doesn't know the city."""
    city = loc.lower().strip()
    city = matching.CITY_NAMES.get(city, city)
    if city not in LINKEDIN_PLACES:
        if "linkedin.com" not in page.url:
            await page.goto("https://www.linkedin.com/jobs/search/", wait_until="domcontentloaded")
        hits = await page.evaluate("async (u) => { const r = await fetch(u); return r.ok ? await r.json() : []; }",
                                   LINKEDIN_PLACES_URL + quote(f"{loc}, {COUNTRY}"))
        number = next((str(h["id"]) for h in hits if city in h["displayName"].lower() and h["displayName"].endswith(COUNTRY)), "")
        if not number:
            return LINKEDIN_PLACES["india"]
        LINKEDIN_PLACES[city] = number
    return LINKEDIN_PLACES[city]


async def linkedin_search(page, role: str, loc: str, prefs: dict, profile: dict, page_no: int = 0) -> list[dict]:
    if loc == FOR_YOU:
        return [] if page_no else await linkedin_for_you(page, prefs)
    place = await _linkedin_place(page, COUNTRY if loc == REMOTE else loc)
    url = (f"https://www.linkedin.com/jobs/search/?keywords={quote(role)}&geoId={place}{_linkedin_age(prefs)}"
           + ("&f_WT=2" if loc == REMOTE else "") + (f"&start={25 * page_no}" if page_no else ""))
    jobs = await _linkedin_results(page, url)
    if sum(map(matching.in_india, jobs)) * 2 > len(jobs):
        for job in jobs:  # a village near the city, or a post that names only the state
            if not matching.in_india(job):
                job["location"] += f", {COUNTRY}" if loc in (REMOTE, COUNTRY) else f" (near {loc})"
    return jobs


async def linkedin_for_you(page, prefs: dict) -> list[dict]:
    """The lists on the user's own Jobs page: based on their job preferences, and matching their profile."""
    await page.goto("https://www.linkedin.com/jobs/", wait_until="domcontentloaded")
    await page.wait_for_timeout(8000)
    jobs: dict[str, dict] = {}
    for url in (await page.evaluate(LINKEDIN_LISTS_JS))[:2]:
        for page_no in range(FOR_YOU_PAGES):
            await pause()
            try:
                batch = await _linkedin_results(page, url + _linkedin_age(prefs) + (f"&start={25 * page_no}" if page_no else ""))
            except Exception:  # noqa: BLE001
                if not jobs:
                    raise
                return list(jobs.values())
            fresh = [j for j in batch if j["external_id"] not in jobs]
            jobs.update((j["external_id"], {**j, "recommended": True}) for j in fresh)
            if not fresh:
                break
    return list(jobs.values())


def _linkedin_age(prefs: dict) -> str:
    return f"&f_TPR=r{int(prefs.get('posted_within_days') or 14) * 86400}"


async def _linkedin_results(page, url: str) -> list[dict]:
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(4000)
    if "authwall" in page.url or "checkpoint" in page.url:
        raise PortalBlocked("LinkedIn asked to sign in / verify. Log in again from Settings → Job portals.")
    await human_scroll(page)
    await page.evaluate("() => { const el = document.querySelector('.jobs-search-results-list, .scaffold-layout__list > div'); if (el) el.scrollTop = el.scrollHeight; }")
    await page.wait_for_timeout(1500)
    jobs = []
    for c in await page.evaluate(LINKEDIN_JS):
        if not c["title"]:
            continue
        posted = to_iso(c["posted"]) if re.match(r"\d{4}-\d{2}-\d{2}", c["posted"] or "") else relative_to_iso(c["posted"])
        jobs.append(make_job(source="linkedin", external_id=c["id"], company=c["company"], title=c["title"],
                             location=c["location"], remote="remote" in c["location"].lower(),
                             url=f"https://www.linkedin.com/jobs/view/{c['id']}/", posted_at=posted))
    return jobs


async def linkedin_detail(page, job: dict, logged_in: bool) -> str:
    await page.goto(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job['external_id']}",
                    wait_until="domcontentloaded")
    text = await page.evaluate("() => document.querySelector('.show-more-less-html__markup, .description__text')?.innerText || ''")
    if not text and logged_in:
        await page.goto(job["url"], wait_until="domcontentloaded")
        await page.wait_for_timeout(3500)
        text = await page.evaluate("() => document.querySelector('#job-details, .jobs-description__content, .jobs-box__html-content')?.innerText || ''")
    return text


# ---------------- Indeed ----------------

INDEED_HOST = "in.indeed.com"


async def indeed_search(page, role: str, loc: str, prefs: dict, profile: dict, page_no: int = 0) -> list[dict]:
    host = INDEED_HOST
    days = int(prefs.get("posted_within_days") or 14)
    url = (f"https://{host}/jobs?q={quote_plus(role)}&l={quote_plus(loc)}&fromage={days}"
           + (f"&start={10 * page_no}" if page_no else ""))
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(4500)
    results = await page.evaluate("() => { try { return window.mosaic.providerData['mosaic-provider-jobcards']"
                                  ".metaData.mosaicProviderJobCardsModel.results } catch (e) { return null } }")
    if results is None:
        title = await page.title()
        if re.search(r"blocked|just a moment|verify|security check", title, re.I):
            raise PortalBlocked(f"Indeed showed a verification page ('{title[:50]}')")
        return []
    jobs = []
    for r in results:
        salary = (r.get("salarySnippet") or {}).get("text") or ""
        place = r.get("formattedLocation") or ""
        if loc not in (REMOTE, COUNTRY) and not r.get("jobLocationCity") and loc.lower() not in place.lower():
            place = f"{place} (near {loc})"  # some posts only name the state, but came up in a search around this city
        jobs.append(make_job(
            source="indeed", external_id=r["jobkey"], company=r.get("company", ""),
            title=r.get("displayTitle") or r.get("title", ""), location=place,
            remote=bool(r.get("remoteLocation")) or "remote" in (r.get("formattedLocation") or "").lower(),
            url=f"https://{host}/viewjob?jk={r['jobkey']}", description=html_to_text(r.get("snippet")),
            posted_at=to_iso(r.get("pubDate")), salary=salary))
    return jobs


async def indeed_detail(page, job: dict, logged_in: bool) -> str:
    if not logged_in:
        return ""  # Indeed requires sign-in for full job pages
    resp = await page.goto(job["url"], wait_until="domcontentloaded")
    if resp and resp.status == 401:
        raise PortalBlocked("Indeed session expired. Log in again from Settings → Job portals.")
    description = page.locator("#jobDescriptionText, .simple-job-description-html").first
    await description.wait_for(state="attached", timeout=12000)
    return await description.inner_text()


# ---------------- Naukri ----------------

def _naukri_job_age(days: int) -> int:
    return next((d for d in (1, 3, 7, 15, 30) if d >= days), 30)


async def naukri_search(page, role: str, loc: str, prefs: dict, profile: dict, page_no: int = 0) -> list[dict]:
    years = int(float(profile.get("years_experience") or 0))
    path = f"{slug(role)}-jobs" + (f"-in-{slug(loc)}" if loc not in (REMOTE, COUNTRY) else "")
    path += f"-{page_no + 1}" if page_no else ""
    url = f"https://www.naukri.com/{path}?experience={years}&jobAge={_naukri_job_age(int(prefs.get('posted_within_days') or 15))}"
    if loc == REMOTE:
        url += "&wfhType=2"
    try:
        async with page.expect_response(lambda r: "jobapi/v3/search" in r.url, timeout=30000) as info:
            await page.goto(url, wait_until="domcontentloaded")
        data = await (await info.value).json()
    except Exception as exc:  # noqa: BLE001
        title = await page.title()
        if re.search(r"access denied|captcha|verify", title, re.I):
            raise PortalBlocked(f"Naukri blocked the request ('{title[:50]}')") from exc
        raise
    jobs = []
    for j in data.get("jobDetails") or []:
        ph = {p.get("type"): p.get("label", "") for p in j.get("placeholders") or []}
        desc = "\n".join(filter(None, [html_to_text(j.get("jobDescription")), "Skills: " + (j.get("tagsAndSkills") or ""),
                                       "Experience: " + ph.get("experience", "")]))
        loc_text = ph.get("location", "")
        jobs.append(make_job(
            source="naukri", external_id=j.get("jobId"), company=j.get("companyName", ""), title=j.get("title", ""),
            location=loc_text, remote=bool(re.search(r"remote|work from home", loc_text, re.I)),
            url="https://www.naukri.com" + (j.get("jdURL") or ""), description=desc,
            posted_at=to_iso(j.get("createdDate")) or relative_to_iso(j.get("footerPlaceholderLabel", "")),
            salary="" if ph.get("salary", "").lower() == "not disclosed" else ph.get("salary", "")))
    return jobs


async def naukri_detail(page, job: dict, logged_in: bool) -> str:
    async with page.expect_response(lambda r: "jobapi/v4/job/" in r.url, timeout=25000) as info:
        await page.goto(job["url"], wait_until="domcontentloaded")
    data = (await (await info.value).json()).get("jobDetails") or {}
    skills = ", ".join(s.get("label", "") for s in ((data.get("keySkills") or {}).get("other") or []) +
                       ((data.get("keySkills") or {}).get("preferred") or []))
    return "\n".join(filter(None, [html_to_text(data.get("description")), f"Key skills: {skills}" if skills else "",
                                   f"Experience: {data.get('experienceText', '')}", f"Role: {data.get('jobRole', '')}"]))


# ---------------- Instahyre ----------------

async def instahyre_search(page, role: str, loc: str, prefs: dict, profile: dict, page_no: int = 0) -> list[dict]:
    if "instahyre.com" not in page.url:
        await page.goto("https://www.instahyre.com/search-jobs/", wait_until="domcontentloaded")
        await page.wait_for_timeout(4000)
    api = ("https://www.instahyre.com/api/v1/candidate_opportunities/job_search?company_size=0&job_type=0"
           f"&offset={35 * page_no}&skills={quote(role)}")
    data = await page.evaluate("async (u) => { const r = await fetch(u, {credentials: 'include'}); "
                               "return r.ok ? await r.json() : {error: r.status}; }", api)
    if "error" in data:
        raise PortalBlocked(f"Instahyre returned HTTP {data['error']}")
    jobs = []
    for o in data.get("objects") or []:
        emp = o.get("employer") or {}
        kws = o.get("keywords") or []
        kws = ", ".join(k if isinstance(k, str) else (k.get("name") or k.get("keyword") or "") for k in kws)
        locs = o.get("locations") or ""
        locs = locs if isinstance(locs, str) else ", ".join(map(str, locs))
        jobs.append(make_job(
            source="instahyre", external_id=o.get("id"), company=emp.get("company_name", ""),
            title=o.get("candidate_title") or o.get("title", ""), location=locs,
            remote=bool(re.search(r"remote|work from home", locs, re.I)), url=o.get("public_url", ""),
            description=f"Skills: {kws}\nAbout the company: {emp.get('instahyre_note') or ''}"))
    return jobs


async def instahyre_detail(page, job: dict, logged_in: bool) -> str:
    """Reads the public version of the job page. Signed-in candidates with an unfinished profile are sent elsewhere."""
    source = await page.evaluate("async (u) => { const r = await fetch(u, {credentials: 'omit'}); "
                                 "return r.ok ? await r.text() : ''; }", job["url"])
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", source, re.S):
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            job["posted_at"] = to_iso(data.get("datePosted")) or job["posted_at"]
            years = re.search(r"\b(\d{1,2}\s*-\s*\d{1,2})\s+years\b", html_to_text(source), re.I)
            return "\n".join(filter(None, [f"Experience: {years.group(1)} years" if years else "",
                                           html_to_text(data.get("description")), job["description"].split("\n")[0]]))
    return ""


# ---------------- Wellfound ----------------

WELLFOUND_JS = r"""() => {
  const re = /\/jobs\/(\d+)-/;
  const jobIds = el => new Set([...el.querySelectorAll('a[href*="/jobs/"]')]
    .map(x => (x.getAttribute('href') || '').match(re)).filter(Boolean).map(m => m[1]));
  const anchors = [...document.querySelectorAll('a[href*="/jobs/"]')].filter(a => re.test(a.getAttribute('href') || ''));
  const out = {};
  for (const a of anchors) {
    const id = a.getAttribute('href').match(re)[1];
    if (out[id]) continue;
    // Job block: climb until the next level would include another job or the company header (h2).
    let row = a;
    while (row.parentElement && jobIds(row.parentElement).size <= 1 && !row.parentElement.querySelector('h2')) {
      row = row.parentElement;
    }
    let company = '';
    for (let el = row.parentElement; el && !company; el = el.parentElement) {
      const h = el.querySelector('h2');
      if (h) company = h.innerText.trim().split('\n')[0];
    }
    out[id] = { id, href: a.href, title: a.innerText.trim().split('\n')[0],
                lines: row.innerText.split('\n').map(s => s.trim()).filter(Boolean), company };
  }
  return Object.values(out);
}"""


WELLFOUND_CITY = {"bengaluru": "bangalore", "gurugram": "gurgaon", "new-delhi": "delhi", "mumbai": "mumbai"}


async def wellfound_search(page, role: str, loc: str, prefs: dict, profile: dict, page_no: int = 0) -> list[dict]:
    remote_only = loc == REMOTE
    city = WELLFOUND_CITY.get(slug(loc), slug(loc))
    url = (f"https://wellfound.com/role/r/{slug(role)}" if remote_only
           else f"https://wellfound.com/role/l/{slug(role)}/{city}")
    url += f"?page={page_no + 1}" if page_no else ""
    resp = await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(4500)
    if resp and resp.status in (403, 429):
        raise PortalBlocked(f"Wellfound returned HTTP {resp.status}")
    if resp and resp.status == 404:
        return []
    await human_scroll(page, 2)
    jobs = []
    for c in await page.evaluate(WELLFOUND_JS):
        lines = [l for l in c["lines"] if l not in (c["title"], "Save", "Apply")]
        salary = next((l for l in lines if re.search(r"[₹$€£]", l)), "")
        posted = next((l for l in lines if re.search(r"\bago$|today|yesterday", l, re.I)), "")
        location = next((l for l in lines if l not in (salary, posted) and not re.search(
            r"years? of exp|full-time|part-time|contract|internship|equity", l, re.I)), "")
        jobs.append(make_job(source="wellfound", external_id=c["id"], company=c["company"], title=c["title"],
                             location=location, remote="remote" in location.lower(), url=c["href"].split("?")[0],
                             description="\n".join(lines), posted_at=relative_to_iso(posted), salary=salary))
    return jobs


async def wellfound_detail(page, job: dict, logged_in: bool) -> str:
    await page.goto(job["url"], wait_until="domcontentloaded")
    await page.wait_for_timeout(3500)
    return await page.evaluate("""() => { const els = [...document.querySelectorAll('div,section')]
        .filter(e => /description/i.test(e.className || '') && e.innerText.length > 200)
        .sort((a, b) => b.innerText.length - a.innerText.length);
      return (els[0] || document.querySelector('main') || document.body).innerText.slice(0, 7000); }""")


SEARCH = {"linkedin": linkedin_search, "indeed": indeed_search, "naukri": naukri_search,
          "instahyre": instahyre_search, "wellfound": wellfound_search}
FULL_TEXT_NEEDS_LOGIN = {"indeed"}
DETAIL = {"linkedin": linkedin_detail, "indeed": indeed_detail, "naukri": naukri_detail,
          "instahyre": instahyre_detail, "wellfound": wellfound_detail}


def search_plan(prefs: dict, profile: dict) -> list[tuple[str, str]]:
    """(title, place) searches that cover every title and city: the first title in each city, the others India-wide."""
    roles = matching.search_titles(prefs, profile)
    places = [c for c in prefs.get("locations") or [] if c.strip().lower() != COUNTRY.lower()][:5]
    modes = prefs.get("work_modes") or []
    plan = []
    if roles and ("onsite" in modes or "hybrid" in modes):
        plan = [(roles[0], p) for p in places or [COUNTRY]] + [(r, COUNTRY) for r in roles[1:]]
    if "remote" in modes:
        plan += [(r, REMOTE) for r in (roles[:1] if plan else roles)]
    return plan


async def _search(page, platform: str, searches: list[tuple[str, str]], prefs: dict, profile: dict,
                  found: dict[str, dict], progress: Callable[[int], None]) -> tuple[str, bool]:
    """Adds every posting to `found`. Returns what went wrong, if anything, and whether searching stopped early.

    One failed search is skipped. A block, or two failures in a row, ends the searching but keeps what was found.
    """
    pages = max(1, min(3, RESULT_PAGES // len(searches)))
    problem: Exception | None = None
    skipped = in_a_row = 0
    note, stopped = "", False
    for n, (role, loc) in enumerate(searches, 1):
        progress(n)
        try:
            for page_no in range(pages):
                batch = await SEARCH[platform](page, role, loc, prefs, profile, page_no)
                fresh = [j for j in batch if j["external_id"] not in found]
                found.update((j["external_id"], j) for j in fresh)
                await pause()
                if not fresh:
                    break
            in_a_row = 0
        except PortalBlocked as exc:
            problem, stopped = exc, True
            note = f"stopped at search {n} of {len(searches)}: {exc}"
        except Exception as exc:  # noqa: BLE001
            problem = exc
            skipped += 1
            in_a_row += 1
            stopped = in_a_row == 2
            note = (f"stopped at search {n} of {len(searches)} after two failures in a row ({type(exc).__name__})" if stopped
                    else f"{skipped} of {len(searches)} searches failed and were skipped ({type(exc).__name__})")
            await pause()
        if stopped:
            break
    if problem and not found:
        raise problem
    return note, stopped


async def run(user_id: int, prefs: dict, profile: dict, shortlist: Callable[[list[dict]], list[dict]],
              fits: Callable[[dict], bool], emit: Callable[[str, str], None], progress: Callable[[str], None],
              save: Callable[[list[dict]], None]) -> None:
    """Search the enabled portals. After each one, `save` gets every posting found there, known ones included, even if
    the portal failed partway or the user pressed Stop.

    `shortlist` orders the postings worth opening. They are read until enough of them still pass `fits`.
    """
    top = int(prefs.get("portal_top_jobs") or 15)
    enabled = [p for p in prefs.get("portals") or [] if p in SEARCH]
    if not enabled and "companies" in (prefs.get("portals") or []):
        return  # companies.py searches those
    if not enabled:
        emit("Nothing to search: connect and tick at least one portal in Settings → Job portals", "warn")
        return
    if not prefs.get("portal_risk_ack"):
        emit("Portals not searched: tick the acknowledgement in Settings → Job portals", "warn")
        return
    plan = search_plan(prefs, profile)
    if not plan:
        emit("Portal search skipped: add target job titles and a work mode in Settings", "warn")
        return
    rows = db.query("SELECT source, external_id, " + UNREAD + " AS unread "
                    f"FROM jobs WHERE user_id=? AND source IN ({','.join('?' * len(enabled))})", (user_id, *enabled))
    known = {(r["source"], r["external_id"]) for r in rows}
    unread = {(r["source"], r["external_id"]) for r in rows if r["unread"]}
    mgr = browser.manager(user_id)
    try:
        async with mgr.session(visible=bool(prefs.get("portal_show_browser"))) as ctx:
            logins = await mgr.detect_logins(ctx)
            page = await ctx.new_page()
            for portal_no, platform in enumerate(enabled, 1):
                label = browser.PLATFORMS[platform]["label"]
                where = f"{label} (portal {portal_no} of {len(enabled)})"
                found: dict[str, dict] = {}
                most = most_jobs(platform, top)
                try:
                    # Instahyre searches by skill only, so each role is searched once whatever the city.
                    searches = list({r: (r, l) for r, l in plan}.values()) if platform == "instahyre" else plan
                    if platform == "linkedin" and logins.get(platform):
                        searches = [("", FOR_YOU), *searches]
                    try:
                        note, stopped = await _search(
                            page, platform, searches, prefs, profile, found,
                            lambda n: progress(f"Searching {where}: search {n} of {len(searches)}"))
                        if note:
                            emit(f"{label}: {note}", "warn")
                        new = [j for j in found.values() if (platform, j["external_id"]) not in known]
                        candidates = shortlist([j for j in found.values()
                                                if (platform, j["external_id"]) not in known - unread])[:most + SPARE_JOBS]
                        # After an early stop the site is left alone. Unread jobs are opened in the next run.
                        if stopped or (platform in FULL_TEXT_NEEDS_LOGIN and not logins.get(platform)):
                            candidates = []
                        detailed = failed = good = 0
                        for opened, job in enumerate(candidates, 1):
                            if good >= most:
                                break
                            progress(f"Reading the best jobs on {where}: opening job {opened}, {good} suitable so far, stops at {most}")
                            try:
                                text = await DETAIL[platform](page, job, logins.get(platform))
                                if text and len(text) > len(job["description"] or ""):
                                    job["description"] = text.strip()[:8000]
                                    detailed += 1
                            except PortalBlocked as exc:
                                emit(f"{label}: {exc}", "warn")
                                break
                            except Exception:  # noqa: BLE001
                                failed += 1
                            good += fits(job)
                            await pause()
                        extra = f", {failed} couldn't be opened" if failed else ""
                        msg = (f"{len(found)} jobs, {len(new)} new, {len(found) - len(new)} already listed earlier, "
                               f"{detailed} read in full{extra}{', search stopped early' if stopped else ''}"
                               f"{'' if logins.get(platform) else ' (not connected, searched as a guest)'}")
                        emit(f"{label}: {msg}", "info")
                        db.record_search(user_id, platform, msg)
                    finally:
                        # Left out until its description has been read, so the next run looks at it again.
                        save([j for j in found.values() if (platform, j["external_id"]) in known or j["description"]
                              or not matching.text_decides(j, prefs)])
                except PortalBlocked as exc:
                    emit(f"{label}: {exc}", "warn")
                    db.record_search(user_id, platform, f"Blocked: {exc}")
                except Exception as exc:  # noqa: BLE001
                    emit(f"{label} failed: {type(exc).__name__}: {str(exc)[:160]}", "warn")
                    db.record_search(user_id, platform, f"Error: {type(exc).__name__}")
    except browser.BrowserBusy as exc:
        emit(f"Portals not searched: {exc}", "warn")
    except browser.BrowserUnavailable as exc:
        emit(str(exc), "error")
