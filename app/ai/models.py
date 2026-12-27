"""The Gemini models a user can choose from, with their limits and published ratings."""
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
    index: int | None = None  # Artificial Analysis Intelligence Index v5.1, at the model's highest thinking level
    work: int | None = None  # GDPval-AA v2.1, a rating of realistic office work
    wait: int | None = None  # seconds until the first answer, measured by Artificial Analysis


RATINGS_CHECKED = "23 Dec 2026"
MODELS = {m.id: m for m in (
    Model("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", "Fastest, with a very high free limit. Good for scoring many jobs.",
          free_per_day=500, gap=4.5, waits=(6, 20, 45), score_batch=12, message_batch=8, work=1000, wait=4),
    Model("gemini-helium", "Gemini Helium", "Google's newest free model, with the highest intelligence rating here.",
          free_per_day=20, thinking="high", index=55, wait=26),
    Model("gemini-4-hydrogen", "Gemini 4 Hydrogen", "Slightly older than Helium. Useful as a second free allowance.",
          free_per_day=20, thinking="high", index=50, wait=38),
    Model("gemini-3.8-flash", "Gemini 3.8 Flash", "Older, but much stronger than Flash Lite at office work.",
          free_per_day=20, thinking="high", work=1453, wait=16),
)}
# Used when nothing else is chosen, and as the stand-in when a chosen model is busy or used up.
BASE = GEMINI_MODEL
MODELS.setdefault(BASE, Model(BASE, BASE, "Set with JOBRADAR_GEMINI_MODEL."))
BEST_FOR_LETTERS = "gemini-helium"


def get(model_id: str | None) -> Model:
    return MODELS.get(model_id or "") or MODELS[BASE]
