"""LinkedIn messages for jobs with a contact, and a cover letter, email and interview help when the user asks for them."""
import json
import re
from urllib.parse import quote_plus

from ..ai import llm
from ..candidate.profile import resume_name
from ..core import db
from ..core.privacy import NAME_TOKEN, redact, restore_name
from ..search import matching

KIT_SYSTEM = ("You are a senior career coach writing job application material. Write in first person as the "
              "candidate, concise and specific, grounded ONLY in facts from the candidate profile and resume. "
              "Never invent employers, numbers, degrees or skills. Sound like a real, friendly professional: warm, plain "
              "and confident, never like a list of keywords or a sales pitch.")

NOTE_LIMIT = 200  # characters LinkedIn allows in an invitation on a free account
BY_AI = "gemini"  # saved with every text an AI wrote, whichever AI it was; Gemini was the first
MESSAGES, LETTER = "messages", "letter"
DESCRIPTION_CHARS = {MESSAGES: 1200, LETTER: 3000}  # of each job post, sent to the AI
MESSAGE_FIELDS = ("connection_note", "recruiter_message", "referral_message", "email_body")

PROMPT = """CANDIDATE PROFILE
{profile}
{details}
JOBS
{jobs}

Write a separate answer for every job above. Tailor each one to its own posting, never mention another job's company, and
don't reuse the same opening or sentences between jobs.

Rules:
- Show why the candidate is a great fit: pick the two or three skills this job needs most and say what the candidate really
  did with each one. Then say what that would bring to this team.
- Never use percentages or a % sign. Describe the result in words, such as "made releases much faster".
- Introduce the candidate by name, written exactly as {name_token} (the real name is filled in later).
- Don't say the candidate has already applied. Mention the notice period only as "I can join immediately" or similar.
- Messages to people start with "Hi there," because the person's name is filled in later.
Return JSON: {{"kits": [<one object per job>]}}, each object with keys:
"id": the job id,
"""

KEYS = {
    MESSAGES: """"connection_note": LinkedIn invitation, one or two full sentences, max 180 characters in total: name, the role and the strongest matching skill,
"recruiter_message": LinkedIn message to the recruiter or hiring manager, 80-120 words, in two short paragraphs, naming the role and company, ending with a friendly question and then {name_token},
"referral_message": LinkedIn message to someone who works at the company but doesn't recruit, 60-90 words: a short introduction, why the role fits, and a polite question whether they would be open to referring the candidate or sharing advice. End with {name_token}
Always write the connection_note. Write the other two only if the job lists them after "write:", otherwise use "".
""",
    LETTER: """"cover_letter": 180-250 words, no placeholders like [Company], ending with a sign-off and then exactly {name_token} (the real name is filled in later),
"email_subject": subject line with the role and {name_token},
"email_body": email to the recruiter or hiring manager, 130-170 words, in short paragraphs, ending with a sign-off and {name_token},
"why_fit": [3-5 bullet strings mapping candidate evidence to job requirements],
"resume_tips": [3-5 concrete edits to emphasise for this job, e.g. which bullets/keywords to move up],
"screening_answers": {{"Why are you interested in this role?": str, "Describe a relevant achievement": str, "Notice period": str, "Expected compensation": str}},
"interview_prep": [4-6 likely interview topics/questions for this job]
""",
}


def messages_needed(people: list[dict]) -> list[str]:
    """The LinkedIn messages these contacts call for. None without someone who can be messaged on LinkedIn."""
    kinds = {p["kind"] for p in people if p.get("url")}
    return (["recruiter_message"] if kinds - {"employee"} else []) + (["referral_message"] if "employee" in kinds else [])


def messages_missing(job: dict, people: list[dict]) -> bool:
    kit = json.loads(job.get("kit_json") or "{}")
    needed = messages_needed(people)
    return bool(needed) and not all(kit.get(k) for k in ("connection_note", *needed))


def recruiter_links(company: str, country: str = "") -> dict[str, str]:
    q = f"{company} recruiter {country}".strip()
    return {
        "Search recruiters": "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(q),
        "Search on Google": "https://www.google.com/search?q=" + quote_plus(f'site:linkedin.com/in "{company}" recruiter {country}'),
    }


def _template(kind: str, job: dict, profile: dict, prefs: dict) -> dict:
    name = profile.get("name") or ""
    skills = ", ".join((profile.get("skills") or [])[:6])
    years = float(profile.get("years_experience") or 0)
    experience = f"{int(years)}+ years of experience" if years >= 1 else "hands-on experience"
    title = profile.get("current_title") or "an engineer"
    intro = f"I'm {name}, {title} with {experience}, mostly in {skills}."
    role = f"the {job['title']} role at {job['company']}"
    message = (f"Hi there,\n\n{intro} I'm very interested in {role}, and I believe my background fits what the team needs.\n\n"
               f"Would you be open to a short chat about it?\n\n{name}")
    if kind == MESSAGES:
        return {"connection_note": f"Hi there, I'm {name}, {title}. I'm interested in {role} and would love to connect.",
                "recruiter_message": message,
                "referral_message": (f"Hi there,\n\n{intro} I'm interested in {role}. Would you be open to referring me, or "
                                     f"sharing any advice about the team?\n\nThank you,\n{name}")}
    cover = (f"Dear Hiring Team,\n\nI am excited to apply for the {job['title']} role at {job['company']}. "
             f"I bring {experience} as {title}, working with "
             f"{skills}. {profile.get('summary', '')}\n\nI would welcome the chance to discuss how I can contribute "
             f"to {job['company']}.\n\nBest regards,\n{name}")
    return {"cover_letter": cover, "email_subject": f"{job['title']} - {name}", "email_body": message,
            "why_fit": [], "resume_tips": [], "screening_answers": {
                "Notice period": prefs.get("notice_period", ""),
                "Expected compensation": prefs.get("expected_salary", "")},
            "interview_prep": []}


def _clean(kind: str, answer, needed: list[str]) -> dict:
    """Make sure the required texts are there and each field has the type the pages expect."""
    required = ["connection_note", *needed] if kind == MESSAGES else ["cover_letter", "email_body"]
    if not isinstance(answer, dict) or not all(isinstance(answer.get(k), str) and answer[k].strip() for k in required):
        raise llm.LLMBadResponse("The AI returned an incomplete answer")
    if kind == MESSAGES:
        return {k: str(answer.get(k) or "") for k in ("connection_note", "recruiter_message", "referral_message")}
    out = {k: str(answer.get(k) or "") for k in ("cover_letter", "email_subject", "email_body")}
    for key in ("why_fit", "resume_tips", "interview_prep"):
        value = answer.get(key)
        out[key] = [str(x) for x in value] if isinstance(value, list) else []
    answers = answer.get("screening_answers")
    out["screening_answers"] = {str(k): str(v) for k, v in answers.items()} if isinstance(answers, dict) else {}
    return out


def _sign(letter: str, name: str, closing: str = "Sincerely") -> str:
    """Make sure the text ends with the candidate's name."""
    letter = letter.strip()
    if not name or name.lower() in letter[-150:].lower():
        return letter
    lines = letter.splitlines()
    has_sign_off = len(lines[-1].split()) <= 4 and lines[-1].rstrip().endswith(",")
    return letter + ("\n" if has_sign_off else f"\n\n{closing},\n") + name


def _short_note(note: str) -> str:
    """Cut an invitation that is too long after the last full sentence or word that fits."""
    note = " ".join(note.split())
    if len(note) <= NOTE_LIMIT:
        return note
    cut = note[:NOTE_LIMIT - 1]
    sentence = max(cut.rfind(end) for end in (". ", "! ", "? "))
    return cut[:sentence + 1] if sentence > 80 else cut[:cut.rfind(" ")].rstrip(",;:-") + "…"


def _without_percentages(text: str) -> str:
    """'cutting deploy time by 35%' -> 'cutting deploy time'. Figures the sentence can't do without are kept."""
    figure = r"~?\d+(?:\.\d+)?\+?(?:\s?[-–]\s?\d+)?\s?(?:%|percent)\+?"
    text = re.sub(rf"\b(?:at|with)\s+{figure}\s+uptime", "with high uptime", text, flags=re.I)
    text = re.sub(rf"{figure}\s+uptime", "high uptime", text, flags=re.I)
    text = re.sub(r"\b100\s?% of\b", "all", text)
    text = re.sub(r"(?<![\w-])[-–−]\d+(?:\.\d+)?\s?%(?=\s+[a-z])", "lower", text)
    text = re.sub(rf"\s+by\s+(?:(?:about|around|over|up to|nearly|more than|almost)\s+)?{figure}", "", text, flags=re.I)
    return re.sub(rf"\s+{figure}(?=\s*(?:[.,;:!)—–]|$|\band\b))", "", text, flags=re.I | re.M)


def first_name(name: str) -> str:
    """'Dr. Priya S Rao' -> 'Priya'. '' when there is no usable first name."""
    words = [w for w in re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", name or "") if w.lower() not in ("dr", "mr", "mrs", "ms", "er", "ca")]
    word = next((w for w in words if len(w) > 2), words[0] if words else "")
    return word.title() if word.isupper() or word.islower() else word


def _greet(text: str, name: str) -> str:
    if not name:
        return text
    return re.sub(r"^\s*(?:hi|hello|hey|dear)\b[^,!\n]{0,40}[,!]", lambda _: f"Hi {name},", text, count=1, flags=re.I)


def present(kit: dict | None, people: list[dict]) -> dict | None:
    """The kit as shown: greeting the best contact by name, with a message ready for each person in `people`."""
    if not kit:
        return None
    kit = {**kit, **{k: _without_percentages(kit.get(k) or "") for k in ("cover_letter", *MESSAGE_FIELDS)}}
    kit.setdefault("messages_by", kit.get("generated_by"))  # older kits were written in one go
    to_recruiter, to_employee = kit["recruiter_message"], kit["referral_message"]
    for p in people:
        text = (to_employee or to_recruiter) if p["kind"] == "employee" else (to_recruiter or to_employee)
        p["message"] = _greet(text, first_name(p["name"]))
    name = next((first_name(p["name"]) for p in people if p["kind"] != "employee" and p["name"]), "")
    kit["linkedin_message"] = _greet(to_recruiter, name) or to_employee
    kit["connection_note"] = _short_note(_greet(kit["connection_note"], name))
    kit["email_to"] = next((p["email"] for p in people if p.get("email")), "")
    if not kit["email_to"]:  # an address from the job post may belong to someone else
        kit["email_body"] = _greet(kit["email_body"], name)
    return kit


def _about_other_job(texts: dict, job: dict, jobs: list[dict]) -> bool:
    text = " ".join(v for v in texts.values() if isinstance(v, str)).lower()

    def named(j: dict) -> bool:
        company = (j.get("company") or "").lower()
        return bool(company) and re.search(rf"(?<!\w){re.escape(company)}(?!\w)", text) is not None

    return bool(job.get("company")) and not named(job) and any(named(j) for j in jobs if j["company"] != job["company"])


async def write(kind: str, user_id: int, jobs: list[dict], profile: dict, prefs: dict, resume_text: str,
                needed: dict[int, list[str]] | None = None, template_if_unavailable: bool = True) -> dict[int, dict]:
    """Messages or letters by job id, written in one AI request. Jobs the AI skips or gets wrong receive a basic template.

    `needed` lists the LinkedIn messages to write per job id; both if it isn't given.
    With template_if_unavailable=False, a temporary AI outage raises LLMUnavailable instead.
    """
    name = db.one("SELECT name FROM users WHERE id=?", (user_id,))["name"]
    profile = {**profile, "name": name}
    on_resume = resume_name(resume_text)
    wanted = {j["id"]: (needed or {}).get(j["id"]) or ["recruiter_message", "referral_message"] for j in jobs}

    def private(text: str) -> str:
        return redact(redact(text, on_resume), name)

    compact = {k: profile.get(k) for k in ("headline", "summary", "years_experience", "current_title",
                                           "current_company", "skills", "highlights", "education")}
    details = "" if kind == MESSAGES else (  # the profile is enough for short messages
        f"\nRESUME (excerpt)\n{private(resume_text)[:5000]}\n\nAPPLICATION DETAILS: expected salary="
        f"{prefs.get('expected_salary') or 'not specified'}; notice period={prefs.get('notice_period') or 'not specified'}\n")
    blocks = []
    for j in jobs:
        text = matching.brief(j.get("description"), DESCRIPTION_CHARS[kind])
        extra = f" write: {', '.join(wanted[j['id']])}" if kind == MESSAGES else ""
        blocks.append(f"[id={j['id']}] {j['title']} at {j['company']} ({j.get('location') or ''}){extra}\n"
                      + (text or "(no description available: don't claim to know what the job requires)"))
    prompt = (PROMPT + KEYS[kind]).format(profile=private(json.dumps(compact, ensure_ascii=False)), details=details,
                                          name_token=NAME_TOKEN, jobs="\n\n".join(blocks))
    answers: dict[int, dict] = {}
    model = None
    try:
        data, model = await llm.service(user_id).ask_json(prompt, KIT_SYSTEM, model=prefs.get("letter_model"),
                                                          daily_budget=prefs.get("max_llm_calls_per_day"))
        items = data.get("kits", [data]) if isinstance(data, dict) else data
        for item in items if isinstance(items, list) else []:
            try:
                job_id = jobs[0]["id"] if len(jobs) == 1 else int(item["id"])
                answers[job_id] = _clean(kind, item, wanted[job_id])
            except (KeyError, TypeError, ValueError, llm.LLMBadResponse):
                continue
    except llm.LLMBadResponse:
        pass
    except llm.LLMUnavailable:
        if not template_if_unavailable:
            raise
    written = {}
    for job in jobs:
        texts = answers.get(job["id"])
        by_ai = bool(texts) and not _about_other_job(texts, job, jobs)
        if by_ai:
            texts = restore_name(texts, name)
            for key in ("cover_letter", "recruiter_message", "referral_message", "email_body"):
                if texts.get(key):
                    texts[key] = _sign(texts[key], name, "Sincerely" if key == "cover_letter" else "Thanks")
            if kind == MESSAGES:
                texts["connection_note"] = _short_note(texts["connection_note"])
        else:
            texts = _template(kind, job, profile, prefs)
        by, label = (BY_AI, model.label) if by_ai else ("template", "")
        written[job["id"]] = {**texts, **({"messages_by": by, "messages_model": label} if kind == MESSAGES
                                          else {"generated_by": by, "model": label})}
    return written
