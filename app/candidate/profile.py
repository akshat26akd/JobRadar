"""Build a structured candidate profile from resume text (Gemini when available, heuristics otherwise)."""
import re

from ..ai import llm
from ..core.prefs import split_list
from ..core.privacy import EMAIL_RE, find_phone, redact

SKILL_VOCAB = [
    "python", "java", "javascript", "typescript", "go", "golang", "rust", "c++", "c#", "c", "bash", "shell",
    "powershell", "groovy", "sql", "nosql", "scala", "kotlin", "ruby", "php", "perl", "r",
    "jenkins", "github actions", "gitlab ci", "azure devops", "circleci", "teamcity", "bamboo", "argo cd", "argocd",
    "spinnaker", "tekton", "ci/cd", "git", "github", "gitlab", "bitbucket", "gerrit", "svn",
    "aws", "azure", "gcp", "google cloud", "ec2", "s3", "iam", "vpc", "lambda", "eks", "ecs", "aks", "gke",
    "cloudformation", "terraform", "pulumi", "ansible", "chef", "puppet", "saltstack", "packer", "vagrant",
    "docker", "kubernetes", "helm", "openshift", "istio", "linux", "unix", "windows", "nginx", "apache",
    "prometheus", "grafana", "elk", "elasticsearch", "logstash", "kibana", "splunk", "datadog", "new relic",
    "nagios", "zabbix", "opentelemetry", "sonarqube", "artifactory", "nexus", "jfrog", "maven", "gradle", "cmake",
    "make", "bazel", "yocto", "autosar", "embedded", "flask", "django", "fastapi", "spring", "spring boot",
    "react", "react native", "angular", "vue", "node.js", "html", "css", "postgresql", "mysql", "mongodb",
    "redis", "kafka", "rabbitmq", "spark", "hadoop", "airflow", "snowflake", "databricks", "machine learning",
    "deep learning", "pytorch", "tensorflow", "llm", "nlp", "mlops", "agile", "scrum", "devops", "sre",
    "devsecops", "microservices", "rest", "graphql", "networking", "security", "vault", "release management",
    "build automation", "automation", "monitoring", "incident management", "selenium", "pytest", "junit",
]

PROFILE_SYSTEM = (
    "You are an expert technical recruiter. Extract a structured candidate profile from a resume. "
    "Be factual: never invent experience that is not in the resume."
)

PROFILE_PROMPT = """Extract the candidate profile from this resume as JSON with exactly these keys:
{{
 "location": str (city, country if known),
 "headline": str (one line), "summary": str (max 3 sentences),
 "years_experience": number, "current_title": str, "current_company": str,
 "skills": [str] (max 40, most important first),
 "education": str (one line),
 "suggested_roles": [str] (4-8 job titles this person should target, realistic for their seniority),
 "seniority": "entry" | "mid" | "senior" | "lead",
 "highlights": [str] (3-6 strongest quantified achievements, short)
}}
Use "" or [] when unknown.

RESUME:
{resume}
"""


def heuristic_profile(text: str) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lower = text.lower()
    email = EMAIL_RE.search(text)
    linkedin = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[\w-]+", text, re.I)
    github = re.search(r"(?:https?://)?(?:www\.)?github\.com/[\w-]+", text, re.I)
    years = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*years", lower)
    skills = [s for s in SKILL_VOCAB if re.search(r"(?<![\w+#])" + re.escape(s) + r"(?![\w+#])", lower)]
    headline = lines[1] if len(lines) > 1 else ""
    first_title = headline.split("|")[0].strip()
    return {
        "name": lines[0] if lines else "",
        "email": email.group(0) if email else "",
        "phone": find_phone(text),
        "location": "",
        "headline": headline,
        "summary": "",
        "years_experience": float(years.group(1)) if years else 0,
        "current_title": first_title,
        "current_company": "",
        "skills": skills[:40],
        "education": "",
        "links": {"linkedin": linkedin.group(0) if linkedin else "", "github": github.group(0) if github else "",
                  "portfolio": ""},
        "suggested_roles": [first_title] if first_title else [],
        "seniority": "",
        "highlights": [],
    }


def _looks_like_name(line: str) -> bool:
    words = line.split()
    return (2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_][^\W\d_.'-]*\.?", w) for w in words)
            and not re.search(r"resume|curriculum|vitae|profile|engineer|developer|manager", line, re.I))


def resume_name(resume_text: str) -> str:
    first = next((ln.strip() for ln in (resume_text or "").splitlines() if ln.strip()), "")
    return first if _looks_like_name(first) else ""


async def build_profile(user_id: int, resume_text: str, account_name: str = "", model: str | None = None) -> tuple[dict, str]:
    """Returns (profile, method) where method is 'gemini' or 'basic'.

    Name, email, phone and links are read locally and never sent to the AI.
    """
    base = heuristic_profile(resume_text)
    text = redact(redact(resume_text, resume_name(resume_text)), account_name)
    base["name"] = account_name or resume_name(resume_text)
    try:
        data, _ = await llm.service(user_id).ask_json(PROFILE_PROMPT.format(resume=text[:12000]), PROFILE_SYSTEM,
                                                      model=model)
        if isinstance(data, dict):
            for key, default in base.items():
                value = data.get(key)
                if key in ("name", "email", "phone", "links") or not value:
                    continue
                if key == "years_experience":
                    try:
                        base[key] = float(value)
                    except (TypeError, ValueError):
                        pass
                elif isinstance(default, list) and isinstance(value, list):
                    base[key] = [str(x) for x in value]
                elif isinstance(default, str) and isinstance(value, str):
                    base[key] = value
            return base, "gemini"
    except llm.LLMUnavailable:
        pass
    return base, "basic"


def profile_from_form(form: dict, current: dict) -> dict:
    profile = dict(current)
    for key in ("name", "email", "phone", "location", "headline", "summary", "current_title", "current_company",
                "education", "seniority"):
        if key in form:
            profile[key] = str(form[key]).strip()
    if "years_experience" in form:
        try:
            profile["years_experience"] = float(form["years_experience"] or 0)
        except ValueError:
            pass
    for key in ("skills", "suggested_roles", "highlights"):
        if key in form:
            profile[key] = split_list(form[key]) if key != "highlights" else [
                x.strip() for x in str(form[key]).splitlines() if x.strip()]
    links = dict(profile.get("links") or {})
    for key in ("linkedin", "github", "portfolio"):
        if f"link_{key}" in form:
            links[key] = str(form[f"link_{key}"]).strip()
    profile["links"] = links
    return profile
