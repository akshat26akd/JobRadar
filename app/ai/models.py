"""The Gemini models a user can choose from, with their limits. Their published ratings are in README.md."""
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


def get(model_id: str | None) -> Model:
    return MODELS.get(model_id or "") or MODELS[BASE]
