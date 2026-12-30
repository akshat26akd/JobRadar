"""Filtering and scoring. Cheap local filters run first so only promising jobs reach the AI."""
import re
from datetime import datetime, timedelta, timezone

from ..ai import llm
from ..core.config import COUNTRY
from ..core.privacy import redact

GENERIC_WORDS = {"engineer", "engineering", "developer", "specialist", "senior", "sr", "jr", "junior", "ii", "iii",
                 "iv", "i", "lead", "staff", "and", "of", "the", "for", "&", "-", "/", "manager", "associate"}
CITY_ALIASES = {"bangalore": "bengaluru", "bengaluru": "bangalore", "gurgaon": "gurugram", "gurugram": "gurgaon",
                "bombay": "mumbai", "mumbai": "bombay", "delhi": "new delhi", "ncr": "delhi"}
CITY_NAMES = {"bangalore": "bengaluru", "gurgaon": "gurugram", "bombay": "mumbai", "new delhi": "delhi",
              "trivandrum": "thiruvananthapuram", "mysore": "mysuru"}  # one spelling per city, to compare jobs
COMPANY_NOISE = {"pvt", "private", "ltd", "limited", "llp", "inc", "corp", "corporation", "gmbh", "co", "kg", "company",
                 "group", "india", "technologies", "technology"}
DESCRIPTION_CHARS = 1600  # of each job post, sent to the AI for scoring
TITLE_ONLY_MAX = 74  # highest score for a job whose description couldn't be read
INDIA_ONLY_PORTALS = {"naukri", "indeed", "instahyre", "companies"}  # only their jobs in India are searched
INDIAN_PLACES = ("india", "bengaluru", "bangalore", "mumbai", "pune", "hyderabad", "chennai", "delhi", "new delhi",
                 "ncr", "gurgaon", "gurugram", "noida", "kolkata", "ahmedabad", "jaipur", "kochi", "coimbatore",
                 "indore", "chandigarh", "mohali", "thiruvananthapuram", "trivandrum", "nagpur", "bhubaneswar",
                 "vadodara", "surat", "lucknow", "mysuru", "mysore", "visakhapatnam", "goa")


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9+#.]+", text.lower()) if w]


_DEVOPS = re.compile(r"\bdev[\s-]*op['\u2019]?s\b|\bdevelopment operations\b")
_DEVSECOPS = re.compile(r"\bdev[\s-]*sec[\s-]*ops\b")
_SRE = re.compile(r"\bsre\b|\bsite reliability\b")


def _spelled_out(title: str) -> str:
    """The title in small letters, with every usual name of DevOps and SRE work added, so either spelling matches."""
    text = _DEVOPS.sub("devops", title.lower())
    if _DEVSECOPS.search(text):
        text += " devsecops devops"
    return text + " sre site reliability" if _SRE.search(text) else text


def _spellings(phrase: str) -> list[str]:
    """'Site Reliability Engineer (SRE)' means either name, not both."""
    parts = [re.sub(r"\([^)]*\)", " ", phrase), *re.findall(r"\(([^)]*)\)", phrase)]
    return [p for p in (" ".join(_DEVOPS.sub("devops", part.lower()).split()) for part in parts) if p]


def title_matches(title: str, phrases: list[str]) -> bool:
    text = _spelled_out(title)
    title_words = set(_words(text))
    for phrase in (s for p in phrases for s in _spellings(p)):
        if phrase in text:
            return True
        core = [w for w in _words(phrase) if w not in GENERIC_WORDS]
        if core and all(w in title_words for w in core):
            return True
    return False


SEARCH_TITLES = 6


def search_titles(prefs: dict, profile: dict) -> list[str]:
    """The job titles to search for. One that an earlier title already covers is left out: 'DevOps Engineer' finds 'AWS DevOps Engineer' too."""
    picked: list[str] = []
    for role in prefs.get("target_roles") or profile.get("suggested_roles") or []:
        title = " ".join(re.sub(r"\([^)]*\)", " ", role).split()) or role
        if not title_matches(title, picked):
            picked.append(title)
    return picked[:SEARCH_TITLES]


# Titles that don't say what the job is about, such as "SDE II" or "Software Engineer III - Payments".
_GENERAL_WORDS = {"software", "development", "dev", "developer", "engineer", "engineering", "sde", "swe", "mts", "smts", "programmer",
                  "member", "technical", "staff", "system", "systems", "platform", "infrastructure", "production", "backend", "back",
                  "end", "full", "fullstack", "stack", "application", "applications", "automation", "build", "release"}
_LEVEL_WORDS = {"senior", "sr", "junior", "jr", "lead", "associate", "expert", "specialist", "i", "ii", "iii", "iv", "v", "of", "and", "the"}
_ENGINEERING = re.compile(r"engineer|developer|devops|\bsre\b|\bsde\b|software|programmer|architect", re.I)
ENOUGH_SKILLS = 3
GENERAL_TITLE_SOURCES = {"companies", "linkedin"}


def general_title(title: str) -> bool:
    """True for an engineering title that could be almost any software job. Only the part before a comma or dash counts."""
    head = re.split(r"[,|(:/\u2013\u2014]|\s-|-\s", title)[0]
    words = [w for w in re.findall(r"[a-z]+", head.lower()) if w not in _LEVEL_WORDS]
    return bool(words) and all(w in _GENERAL_WORDS for w in words) and bool(
        set(words) & {"engineer", "engineering", "developer", "programmer", "sde", "swe", "mts", "smts", "member"})


def text_decides(job: dict, prefs: dict) -> bool:
    """True if the title isn't one of the wanted ones, but the description may still show a fit.

    Companies post many engineering jobs as "SDE", and LinkedIn recommends jobs with other titles for the same skills.
    """
    wanted = _wanted(prefs)
    if not wanted or title_matches(job.get("title") or "", wanted):
        return False
    return bool(job.get("recommended")) or (
        job.get("source") in GENERAL_TITLE_SOURCES and wants_engineering(prefs) and general_title(job.get("title") or ""))


def _wanted(prefs: dict) -> list[str]:
    return list(prefs.get("target_roles") or []) + list(prefs.get("title_keywords") or [])


def wants_engineering(prefs: dict) -> bool:
    return any(_ENGINEERING.search(role) for role in prefs.get("target_roles") or [])


def skills_named(job: dict, profile: dict) -> list[str]:
    text = f"{job.get('title') or ''}\n{job.get('description') or ''}".lower()
    return [s for s in (profile.get("skills") or [])[:40] if s.strip() and _contains_word(text, s.lower().strip())]


def _contains_word(text: str, word: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def in_india(job: dict) -> bool:
    loc = (job.get("location") or "").lower()
    return job.get("source") in INDIA_ONLY_PORTALS or any(_contains_word(loc, p) for p in INDIAN_PLACES)


def cities(job: dict) -> set[str]:
    loc = (job.get("location") or "").lower()
    return {CITY_NAMES.get(p, p) for p in INDIAN_PLACES if p not in ("india", "ncr") and _contains_word(loc, p)}


def company_key(name: str) -> str:
    """'Acme Mobile Pvt. Ltd.' and 'Acme Mobile' both become 'acme mobile'."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    return " ".join([w for w in words if w not in COMPANY_NOISE] or words)


def job_key(job: dict) -> tuple[str, str] | None:
    """Company and title in a form that is equal for the same job on different portals."""
    company = company_key(job.get("company") or "")
    title = re.findall(r"[a-z0-9+#]+", (job.get("title") or "").lower())
    return (company, " ".join(title)) if company and title else None


def same_job(a: dict, b: dict) -> bool:
    """Same company and title, unless both name cities and have none in common."""
    if job_key(a) is None or job_key(a) != job_key(b):
        return False
    ca, cb = cities(a), cities(b)
    return not ca or not cb or bool(ca & cb)


_SPELLINGS = {"sr": "senior", "jr": "junior", "engg": "engineer", "engineering": "engineer"}
_NOT_IN_TITLE = {"and", "of", "for", "the", "in", "at", "remote", "hybrid", "onsite", "wfh", "hiring", "urgent", "immediate", "joiner", "joiners"}


def nearly_same_job(a: dict, b: dict) -> bool:
    """Like same_job, but 'Sr. DevOps Engineer - Pune' and 'Senior DevOps Engineer' count as one."""
    def words(job: dict) -> set[str]:
        title = (job.get("title") or "").lower()
        for place in INDIAN_PLACES:
            title = re.sub(rf"\b{place}\b", " ", title)
        return {_SPELLINGS.get(w, w) for w in re.findall(r"[a-z0-9+#]+", title)} - _NOT_IN_TITLE

    company = company_key(a.get("company") or "")
    if not company or company != company_key(b.get("company") or "") or not words(a) or words(a) != words(b):
        return False
    ca, cb = cities(a), cities(b)
    return not ca or not cb or bool(ca & cb)


def location_ok(job: dict, prefs: dict) -> bool:
    loc = (job.get("location") or "").lower()
    title = (job.get("title") or "").lower()
    modes = set(prefs.get("work_modes") or [])
    tokens = set()
    for city in prefs.get("locations") or []:
        city_l = city.lower().strip()
        if city_l:
            tokens.add(city_l)
            tokens.add(CITY_ALIASES.get(city_l, city_l))
    # "India" next to real cities adds nothing: leaving the list empty is how to accept all of India.
    tokens.discard(COUNTRY.lower())
    anywhere = not tokens
    place_match = in_india(job) if anywhere else any(t in loc for t in tokens)
    if job.get("remote") or "remote" in loc:
        if "remote" not in modes:
            return place_match and bool(modes & {"onsite", "hybrid"})
        # A location of just "Remote" is fine because the search itself was limited to India.
        unspecified = not re.sub(r"remote|work from home|everywhere|anywhere|first|only|[^a-z]+", " ", loc).strip()
        return place_match or unspecified or in_india(job)
    if "hybrid" in loc or "hybrid" in title:
        return "hybrid" in modes and place_match
    return bool(modes & {"onsite", "hybrid"}) and place_match


# Used by brief() to pick what matters in a job post.
_COMPANY_HEADING = re.compile(
    r"^\W*(?:about (?!the (?:role|job|position|team|opportunity)|this|you\b)|who we are|why (?:join|work|us\b|you.ll love)"
    r"|(?:our |the |employee )?(?:benefits|perks|culture|values)\b|what (?:we|you.ll) (?:offer|get)\b|what.s in it for you"
    r"|we offer|company (?:overview|profile|description)|how to apply|disclaimer)", re.I)
_NEEDS_HEADING = re.compile(r"requirement|qualification|responsib|skills|experience|must.have|nice.to.have|good.to.have"
                            r"|what you.ll (?:do|bring|need)|who you are|looking for|tech(?:nology)? stack|you have", re.I)
_NEEDS = re.compile(r"\b(?:years?|yrs?|experienced?|knowledge|proficien\w+|expertise|skills?|must|required?|requires"
                    r"|hands.on|familiar\w*|degree|certifi\w+|responsib\w+)\b", re.I)
_LEGAL = re.compile(r"equal.opportunit|without regard to|regardless of (?:race|gender|age)|sexual orientation|protected veteran"
                    r"|reasonable accommodation|privacy (?:policy|notice)|(?:never|not) (?:ask|charge|request)\w* .{0,40}"
                    r"(?:money|payment|fee)|recruitment (?:fraud|scam)", re.I)


def brief(description: str | None, limit: int) -> str:
    """The parts of a job post that say what the job needs, in their original order and at most `limit` characters.

    Company introductions, benefits and legal notes are left out, so they don't push the requirements out.
    """
    parts: list[tuple[int, str]] = []  # (0 needed, 1 other, 2 left out), text
    section, after_gap, has_text = 1, False, False
    for raw in (description or "").splitlines():
        line = " ".join(raw.split())
        if not line:
            after_gap = True
            continue
        if len(line) <= 60 and not line.endswith("."):
            if _NEEDS_HEADING.search(line):
                section, has_text = 0, False
            elif _COMPANY_HEADING.match(line):
                section, has_text = 2, False
            elif line.endswith(":") or (section == 2 and after_gap and has_text):
                section, has_text = 1, False  # probably the next heading
            else:
                has_text = True
        else:
            has_text = True
        after_gap = False
        for text in [line] if len(line) <= 300 else re.split(r"(?<=[.;!?])\s+", line):
            rank = 2 if _LEGAL.search(text) else section
            if rank == section and _NEEDS.search(text):
                rank = max(0, section - 1)  # a requirement under a company heading is still kept
            parts.append((rank, text))
    useful = [p for p in parts if p[0] < 2]
    if sum(len(text) for _, text in parts) < 400 or sum(len(text) for rank, text in parts if rank == 0) < 100:
        useful = parts  # a short post, or one whose requirements weren't recognised
    picked: dict[int, str] = {}
    room = limit
    for i in sorted(range(len(useful)), key=lambda i: useful[i][0]):
        if room < 30:
            break
        picked[i] = useful[i][1][:room]
        room -= len(picked[i]) + 1
    return "\n".join(picked[i] for i in sorted(picked))


def required_years(text: str) -> float | None:
    found = []
    for m in re.finditer(r"(\d{1,2})(?:\.\d)?\s*\+?\s*(?:-|to|–)?\s*(?:\d{1,2})?\s*\+?\s*years?", text.lower()):
        window = text.lower()[m.end():m.end() + 60]
        if "experience" in window or "exp" in window:
            found.append(float(m.group(1)))
    # Portals also show it as "Experience: 3-6 Yrs".
    found += [float(y) for y in re.findall(r"experience\s*:\s*(\d{1,2})\b[^\n]{0,8}?(?:yrs?|years?)\b", text.lower())]
    return min(found) if found else None


def passes_filters(job: dict, prefs: dict, profile: dict) -> tuple[bool, str]:
    title = job.get("title") or ""
    title_l = title.lower()
    wanted = _wanted(prefs)
    if wanted and not title_matches(title, wanted):
        if not text_decides(job, prefs):
            return False, "title"
        if len(skills_named(job, profile)) < min(ENOUGH_SKILLS, max(1, len(profile.get("skills") or []))):
            return False, "general title without enough of your skills"
    for kw in prefs.get("exclude_title_keywords") or []:
        kw_l = kw.lower()
        if kw_l and (_contains_word(title_l, kw_l.strip()) if len(kw_l.strip()) <= 4 else kw_l in title_l):
            return False, f"excluded keyword '{kw}'"
    company = (job.get("company") or "").lower()
    for ex in prefs.get("exclude_companies") or []:
        if ex.lower().strip() and ex.lower().strip() in company:
            return False, "excluded company"
    if not location_ok(job, prefs):
        return False, "location"
    days = prefs.get("posted_within_days") or 0
    if days and job.get("posted_at"):
        try:
            posted = datetime.fromisoformat(job["posted_at"])
            if posted < datetime.now(timezone.utc) - timedelta(days=days):
                return False, "too old"
        except ValueError:
            pass
    if prefs.get("min_experience_fit"):
        need = required_years(job.get("description") or "")
        have = float(profile.get("years_experience") or 0)
        if need is not None and have and need > have + 3:
            return False, f"needs {need:g}+ years"
    return True, ""


def heuristic_score(job: dict, prefs: dict, profile: dict) -> int:
    text = ((job.get("title") or "") + "\n" + (job.get("description") or "")).lower()
    skills = [s.lower() for s in (profile.get("skills") or [])][:40]
    hits = [s for s in skills if s and _contains_word(text, s)]
    denom = max(6.0, min(15.0, len(skills) * 0.5))
    skill_part = min(1.0, len(hits) / denom) * 60
    title = _spelled_out(job.get("title") or "")
    exact = [i for i, p in enumerate(prefs.get("target_roles") or []) if any(s in title for s in _spellings(p))]
    title_part = 15 if not exact else 25 if exact[0] == 0 else 22  # the first job title is the one wanted most
    need = required_years(job.get("description") or "")
    have = float(profile.get("years_experience") or 0)
    exp_part = 15 if (need is None or not have or need <= have + 1) else 5
    level = 0
    if have and have < 6 and re.search(r"\b(senior|sr|lead|staff|architect|manager|head)\b", title):
        level = -8
    elif have >= 2 and re.search(r"\b(junior|jr|fresher|trainee|graduate|apprentice)\b", title):
        level = -10
    liked = 5 if job.get("recommended") else 0  # LinkedIn already compared it with the user's profile
    return max(0, min(100, int(round(skill_part + title_part + exp_part + level + liked + _freshness(job)))))


def _freshness(job: dict) -> int:
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(job.get("posted_at") or "")
    except (TypeError, ValueError):
        return 0
    return 5 if age < timedelta(days=4) else 3 if age < timedelta(days=8) else 0


SCORE_SYSTEM = ("You are a meticulous technical recruiter scoring how well a candidate fits job postings. "
                "Be honest and calibrated; do not inflate scores.")

SCORE_PROMPT = """CANDIDATE
Headline: {headline}
Years of experience: {years}
Seniority: {seniority}
Skills: {skills}
Summary: {summary}
Highlights: {highlights}
Preferences: roles={roles}; locations={locations}; work modes={modes}

Score each job 0-100 for fit (90+ excellent, 75-89 strong, 60-74 partial, <60 weak). Consider core tech stack
overlap, seniority and years required, domain, and location/work-mode fit. Judge every job on its own, using only
what its posting says. Titles such as SDE or Software Engineer are general, so judge those by the duties and skills. Never assume a skill is required or matched if the posting doesn't mention it.
Return JSON: {{"results": [{{"id": <job id>, "score": <int>, "reason": "<max 20 words, or max 8 words if the score is below 60>", "missing": ["<key missing skill>", at most 5]}}]}}

JOBS
{jobs}
"""


def candidate_context(profile: dict, prefs: dict) -> dict:
    context = {
        "headline": profile.get("headline", ""), "years": profile.get("years_experience", ""),
        "seniority": profile.get("seniority", ""), "skills": ", ".join((profile.get("skills") or [])[:35]),
        "summary": (profile.get("summary") or "")[:500],
        "highlights": "; ".join((profile.get("highlights") or [])[:5])[:600],
        "roles": ", ".join(prefs.get("target_roles") or []), "locations": ", ".join(prefs.get("locations") or []),
        "modes": ", ".join(prefs.get("work_modes") or []),
    }
    return {k: redact(str(v), profile.get("name") or "") for k, v in context.items()}


async def llm_score_batch(user_id: int, jobs: list[dict], profile: dict, prefs: dict) -> dict[int, dict]:
    blocks = []
    for j in jobs:
        desc = brief(j.get("description"), DESCRIPTION_CHARS) or "(description not available)"
        blocks.append(f"[id={j['id']}] {j['title']} | {j['company']} | {j['location']}\n{desc}")
    prompt = SCORE_PROMPT.format(jobs="\n\n".join(blocks), **candidate_context(profile, prefs))
    data, _ = await llm.service(user_id).ask_json(prompt, SCORE_SYSTEM, model=prefs.get("score_model"),
                                                  daily_budget=prefs.get("max_llm_calls_per_day"))
    results = data.get("results", data) if isinstance(data, dict) else data
    unread = {j["id"] for j in jobs if len(j.get("description") or "") < 100}
    out = {}
    for item in results or []:
        try:
            job_id, score = int(item["id"]), max(0, min(100, int(item.get("score", 0))))
            reason = str(item.get("reason", ""))[:400]
            if job_id in unread:
                score, reason = min(score, TITLE_ONLY_MAX), "The description couldn't be read, so this is based on the title only."
            out[job_id] = {"score": score, "reason": reason, "missing": [str(x) for x in (item.get("missing") or [])][:8]}
        except (KeyError, TypeError, ValueError):
            continue
    return out
