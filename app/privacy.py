"""Removes direct contact details from text before it is sent to the AI provider."""
import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LINK_RE = re.compile(r"(?:https?://|www\.)\S+|\b(?:linkedin|github)\.com/\S+", re.I)
_PHONE_RE = re.compile(r"\(?\+?\d[\d \t().-]{8,}\d")

# The model signs with this token and the real name is filled in locally.
NAME_TOKEN = "CANDIDATE_NAME"


def _is_phone(candidate: str) -> bool:
    groups = re.findall(r"\d+", candidate)
    if all(re.fullmatch(r"(?:19|20)\d\d", g) for g in groups):
        return False  # a run of years, e.g. employment dates
    return 10 <= sum(map(len, groups)) <= 15


def find_phone(text: str) -> str:
    return next((m.group(0).strip() for m in _PHONE_RE.finditer(text) if _is_phone(m.group(0))), "")


def redact(text: str, name: str = "") -> str:
    text = EMAIL_RE.sub("[email]", text or "")
    text = LINK_RE.sub("[link]", text)
    text = _PHONE_RE.sub(lambda m: "[phone]" if _is_phone(m.group(0)) else m.group(0), text)
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if parts:
        text = re.sub(r"(?<!\w)" + r"\s+".join(map(re.escape, parts)) + r"(?!\w)", NAME_TOKEN, text, flags=re.I)
    for part in parts:
        if len(part) >= 3:
            # Case-sensitive so a name like "Will" does not blank out the ordinary word "will".
            text = re.sub(rf"(?<!\w)(?:{'|'.join(map(re.escape, {part.title(), part.upper()}))})(?!\w)", NAME_TOKEN, text)
    return text


def restore_name(value, name: str):
    """Put the real name back into every string of an AI response."""
    if isinstance(value, str):
        return value.replace(NAME_TOKEN, name)
    if isinstance(value, list):
        return [restore_name(v, name) for v in value]
    if isinstance(value, dict):
        return {k: restore_name(v, name) for k, v in value.items()}
    return value
