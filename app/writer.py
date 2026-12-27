"""Application kits: tailored cover letter, recruiter outreach, screening answers and resume tips."""
import json
import re
from urllib.parse import quote_plus

from . import db, llm
from .privacy import NAME_TOKEN, redact, restore_name
from .profile import resume_name

KIT_SYSTEM = ("You are a senior career coach writing job application material. Write in first person as the "
              "candidate, concise and specific, grounded ONLY in facts from the candidate profile and resume. "
              "Never invent employers, numbers, degrees or skills. Sound like a real, friendly professional: warm, plain "
              "and confident, never like a list of keywords or a sales pitch.")

NOTE_LIMIT = 200  # characters LinkedIn allows in an invitation on a free account
MESSAGE_FIELDS = ("connection_note", "recruiter_message", "referral_message", "email_body")

KIT_PROMPT = """CANDIDATE PROFILE
{profile}

RESUME (excerpt)
{resume}

APPLICATION DETAILS: expected salary={salary}; notice period={notice}

JOBS
{jobs}

Write a separate kit for every job above. Tailor each one to its own posting, never mention another job's company, and
don't reuse the same opening or sentences between letters.

Rules for the letter, the notes and the email:
- Show why the candidate is a great fit: pick the two or three skills this job needs most and say what the candidate really
  did with each one. Then say what that would bring to this team.
- Never use percentages or a % sign. Describe the result in words, such as "made releases much faster".
- Introduce the candidate by name, written exactly as {name_token} (the real name is filled in later).
- Don't say the candidate has already applied. Mention the notice period only as "I can join immediately" or similar.
- Messages to people start with "Hi there," because the person's name is filled in later.
Return JSON: {{"kits": [<one object per job>]}}, each object with keys:
"id": the job id,
"cover_letter": 180-250 words, no placeholders like [Company], ending with a sign-off and then exactly {name_token} (the real name is filled in later),
"connection_note": LinkedIn invitation, one or two full sentences, max 180 characters in total: name, the role and the strongest matching skill,
"recruiter_message": LinkedIn message to the recruiter or hiring manager, 80-120 words, in two short paragraphs, ending with a friendly question and then {name_token},
"referral_message": LinkedIn message to someone who works at the company but doesn't recruit, 60-90 words: a short introduction, why the role fits, and a polite question whether they would be open to referring the candidate or sharing advice. End with {name_token},
"email_subject": subject line with the role and {name_token},
"email_body": email to the recruiter or hiring manager, 130-170 words, in short paragraphs, ending with a sign-off and {name_token},
"why_fit": [3-5 bullet strings mapping candidate evidence to job requirements],
"resume_tips": [3-5 concrete edits to emphasise for this job, e.g. which bullets/keywords to move up],
"screening_answers": {{"Why are you interested in this role?": str, "Describe a relevant achievement": str, "Notice period": str, "Expected compensation": str}},
"interview_prep": [4-6 likely interview topics/questions for this job]
"""


def recruiter_links(company: str, country: str = "") -> dict[str, str]:
    q = f"{company} recruiter {country}".strip()
    return {
        "Search recruiters": "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(q),
        "Search on Google": "https://www.google.com/search?q=" + quote_plus(f'site:linkedin.com/in "{company}" recruiter {country}'),
    }


def fallback_kit(job: dict, profile: dict, prefs: dict) -> dict:
    name = profile.get("name") or ""
    skills = ", ".join((profile.get("skills") or [])[:6])
    years = float(profile.get("years_experience") or 0)
    experience = f"{int(years)}+ years of experience" if years >= 1 else "hands-on experience"
    title = profile.get("current_title") or "an engineer"
    cover = (f"Dear Hiring Team,\n\nI am excited to apply for the {job['title']} role at {job['company']}. "
             f"I bring {experience} as {title}, working with "
             f"{skills}. {profile.get('summary', '')}\n\nI would welcome the chance to discuss how I can contribute "
             f"to {job['company']}.\n\nBest regards,\n{name}")
    intro = f"I'm {name}, {title} with {experience}, mostly in {skills}."
    role = f"the {job['title']} role at {job['company']}"
    message = (f"Hi there,\n\n{intro} I'm very interested in {role}, and I believe my background fits what the team needs.\n\n"
               f"Would you be open to a short chat about it?\n\n{name}")
    return {"cover_letter": cover, "recruiter_message": message,
            "connection_note": f"Hi there, I'm {name}, {title}. I'm interested in {role} and would love to connect.",
            "referral_message": (f"Hi there,\n\n{intro} I'm interested in {role}. Would you be open to referring me, or sharing "
                                 f"any advice about the team?\n\nThank you,\n{name}"),
            "email_subject": f"{job['title']} - {name}", "email_body": message,
            "why_fit": [], "resume_tips": [], "screening_answers": {
                "Notice period": prefs.get("notice_period", ""),
                "Expected compensation": prefs.get("expected_salary", "")},
            "interview_prep": [], "generated_by": "template"}


def _clean_kit(kit) -> dict:
    """Make sure each field has the type the job page expects."""
    if not isinstance(kit, dict) or not isinstance(kit.get("cover_letter"), str) or not kit["cover_letter"].strip():
        raise llm.LLMBadResponse("Gemini returned an incomplete kit")
    out = {k: str(kit.get(k) or "") for k in ("cover_letter", "email_subject", *MESSAGE_FIELDS)}
    for key in ("why_fit", "resume_tips", "interview_prep"):
        value = kit.get(key)
        out[key] = [str(x) for x in value] if isinstance(value, list) else []
    answers = kit.get("screening_answers")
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
    for p in people:
        own = kit["referral_message"] if p["kind"] == "employee" else ""
        p["message"] = _greet(own or kit["recruiter_message"], first_name(p["name"]))
    name = next((first_name(p["name"]) for p in people if p["kind"] != "employee" and p["name"]), "")
    kit["recruiter_message"] = _greet(kit["recruiter_message"], name)
    kit["connection_note"] = _short_note(_greet(kit["connection_note"], name))
    kit["email_to"] = next((p["email"] for p in people if p.get("email")), "")
    if not kit["email_to"]:  # an address from the job post may belong to someone else
        kit["email_body"] = _greet(kit["email_body"], name)
    return kit


def _about_other_job(kit: dict, job: dict, jobs: list[dict]) -> bool:
    text = kit["cover_letter"].lower()
    names = {j["id"]: (j.get("company") or "").lower() for j in jobs}
    own = names[job["id"]]
    return bool(own) and own not in text and any(n and n != own and n in text for n in names.values())


async def build_kits(user_id: int, jobs: list[dict], profile: dict, prefs: dict, resume_text: str,
                     template_if_unavailable: bool = True) -> dict[int, dict]:
    """Kits by job id, written in one AI request. Jobs the AI skips or gets wrong receive a basic template.

    With template_if_unavailable=False, a temporary AI outage raises LLMUnavailable instead.
    """
    name = db.one("SELECT name FROM users WHERE id=?", (user_id,))["name"]
    profile = {**profile, "name": name}
    on_resume = resume_name(resume_text)

    def private(text: str) -> str:
        return redact(redact(text, on_resume), name)

    compact = {k: profile.get(k) for k in ("headline", "summary", "years_experience", "current_title",
                                           "current_company", "skills", "highlights", "education")}
    blocks = []
    for j in jobs:
        text = re.sub(r"\s+", " ", j.get("description") or "")[:4000]
        blocks.append(f"[id={j['id']}] {j['title']} at {j['company']} ({j.get('location') or ''})\n"
                      + (text or "(no description available: don't claim to know what the job requires)"))
    prompt = KIT_PROMPT.format(
        profile=private(json.dumps(compact, ensure_ascii=False)), resume=private(resume_text)[:5000],
        name_token=NAME_TOKEN, jobs="\n\n".join(blocks),
        salary=prefs.get("expected_salary") or "not specified", notice=prefs.get("notice_period") or "not specified")
    answers: dict[int, dict] = {}
    model = None
    try:
        data, model = await llm.service(user_id).ask_json(prompt, KIT_SYSTEM, model=prefs.get("letter_model"),
                                                          daily_budget=prefs.get("max_llm_calls_per_day"))
        items = data.get("kits", [data]) if isinstance(data, dict) else data
        for item in items if isinstance(items, list) else []:
            try:
                answers[jobs[0]["id"] if len(jobs) == 1 else int(item["id"])] = _clean_kit(item)
            except (KeyError, TypeError, ValueError, llm.LLMBadResponse):
                continue
    except llm.LLMBadResponse:
        pass
    except llm.LLMUnavailable:
        if not template_if_unavailable:
            raise
    kits = {}
    for job in jobs:
        kit = answers.get(job["id"])
        if kit and not _about_other_job(kit, job, jobs):
            kit = restore_name(kit, name)
            for key in ("cover_letter", "recruiter_message", "referral_message", "email_body"):
                kit[key] = _sign(kit[key], name, "Sincerely" if key == "cover_letter" else "Thanks") if kit[key] else ""
            kit["connection_note"] = _short_note(kit["connection_note"])
            kit["generated_by"] = "gemini"
            kit["model"] = model.label
        else:
            kit = fallback_kit(job, profile, prefs)
        kits[job["id"]] = kit
    return kits
