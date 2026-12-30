"""The AI models a user can choose from. The Gemini ones listed here have known limits; their published ratings are in README.md.

All others come from the list each company gives for the user's key, so new ones appear without a change here.
"""
from dataclasses import dataclass

from ..core.config import GEMINI_MODEL


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    about: str = ""
    free_per_day: int | None = None  # free-tier requests a day, as shown in Google AI Studio on 22 Dec 2026
    gap: float = 13  # seconds between requests; most models allow 5 a minute for free
    waits: tuple[int, ...] = (8,)  # pauses before each retry; few, because failed requests may count too
    thinking: str | None = None
    score_batch: int = 20  # jobs per request
    message_batch: int = 10  # jobs per request when writing LinkedIn messages
    provider: str = "gemini"
    max_tokens: int | None = None

    @property
    def name(self) -> str:
        """The id without the company in front, as the company knows it."""
        return self.id.split(":", 1)[-1]


MODELS = {m.id: m for m in (
    Model("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", "Fastest, with the highest free limit",
          free_per_day=500, gap=4.5, waits=(6, 20, 45), score_batch=12, message_batch=8),
    Model("gemini-helium", "Gemini Helium", "Newest, with the highest intelligence rating",
          free_per_day=20, thinking="high"),
    Model("gemini-4-hydrogen", "Gemini 4 Hydrogen", "Slightly older than Helium",
          free_per_day=20, thinking="high"),
    Model("gemini-3.8-flash", "Gemini 3.8 Flash", "Older, but strong at office work",
          free_per_day=20, thinking="high"),
)}
# Used when nothing else is chosen, and as the stand-in when a chosen model is busy or used up.
BASE = GEMINI_MODEL
MODELS.setdefault(BASE, Model(BASE, BASE, "Set with JOBRADAR_GEMINI_MODEL"))
BEST_FOR_LETTERS = "gemini-helium"


PACE = {
    "gemini": {},
    "openrouter": {"gap": 4, "waits": (8, 20)},  # its free models allow 20 requests a minute
    "groq": {"gap": 30, "waits": (20, 40), "score_batch": 8, "message_batch": 4},  # its free plan allows 8,000 tokens a minute
}
OTHERS: dict[str, Model] = {}


def remember(provider: str, listed: list[dict]) -> list[Model]:
    """Makes the models a company listed known here. Ids of companies other than Google start with its key, such as 'openai:'."""
    found = []
    for m in listed:
        model_id = m["id"] if provider == "gemini" else f"{provider}:{m['id']}"
        if model_id not in MODELS:
            OTHERS[model_id] = _other(provider, model_id, m["label"], m.get("max_tokens"))
        found.append(get(model_id))
    return found


def _other(provider: str, model_id: str, label: str, max_tokens: int | None = None) -> Model:
    # Those that aren't listed are paid by use, so fewer retries and hardly any waiting between requests.
    pace = PACE.get(provider, {"gap": 1, "waits": (6,)})
    return Model(model_id, label, provider=provider, max_tokens=max_tokens, **pace)


def get(model_id: str | None) -> Model:
    model_id = model_id or ""
    known = MODELS.get(model_id) or OTHERS.get(model_id)
    if not known and ":" in model_id:
        provider, name = model_id.split(":", 1)
        known = _other(provider, model_id, name)
    return known or MODELS[BASE]
