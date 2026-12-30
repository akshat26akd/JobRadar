"""The connection to the AI: API key checks, paced JSON prompts, retries, a stand-in model and the daily usage budget.

No tools are ever enabled in requests, so the model can only read the prompt and return text.
"""
import asyncio
import json
import logging
import random
import re
import time
from typing import Any

import httpx

from . import models
from .providers import PROVIDERS, BudgetExceeded, InvalidKey, LLMBadResponse, LLMUnavailable
from ..core import db, security
from ..core.config import ssl_context
from ..core.prefs import with_defaults

log = logging.getLogger("jobradar.llm")

MAX_RETRY_WAIT = 90
PAUSE_WITHOUT_CREDIT = 600  # seconds before a company without credit is asked again


def parse_json(text: str) -> Any:
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON found")


def _error_info(resp: httpx.Response) -> tuple[str, str, float | None, bool]:
    """Returns (message, reason, retry delay in seconds, whether a per-day quota ran out)."""
    delay = None
    try:
        delay = float(resp.headers.get("retry-after") or "")
    except ValueError:
        pass
    try:
        error = resp.json()["error"]
        details = [d for d in error.get("details") or [] if isinstance(d, dict)] if isinstance(error.get("details"), list) else []
        message = str(error.get("message") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return f"HTTP {resp.status_code}", "", delay, False
    reason = next((d["reason"] for d in details if d.get("reason")), "") or f"{error.get('code') or ''} {error.get('type') or ''}".strip()
    for d in details:
        match = re.fullmatch(r"([\d.]+)s", str(d.get("retryDelay") or ""))
        if match:
            delay = float(match.group(1))
    daily = any("perday" in str(v.get("quotaId", "")).lower() for d in details for v in d.get("violations") or [])
    return message[:300] or f"HTTP {resp.status_code}", reason, delay, daily


def _secret(provider: str) -> str:
    return f"{provider}_api_key"


class AIService:
    def __init__(self, user_id: int):
        self.user_id = user_id
        self._lock = asyncio.Lock()
        self._next_at: dict[str, float] = {}
        self._used_up: dict[str, str] = {}  # model -> quota day on which its daily limit ran out
        self._no_credit: dict[str, float] = {}  # company -> when it may be asked again
        self._key_errors: dict[str, str] = {}
        self.tokens_read = self.tokens_written = 0  # since the app started, as reported by the AI
        for row in db.query("SELECT provider, models_json FROM ai_models WHERE user_id=?", (user_id,)):
            models.remember(row["provider"], json.loads(row["models_json"]))

    def _http(self, timeout: int = 60) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20), verify=ssl_context())

    def _key(self, provider: str) -> str | None:
        return security.get_secret(self.user_id, _secret(provider))

    # ---------- API keys ----------

    async def _check_key(self, provider: str, key: str) -> None:
        """Reads the list of models, which is free everywhere, and keeps it for the choice in Settings."""
        company = PROVIDERS[provider]
        async with self._http() as http:
            for url in filter(None, (company.key_url, company.models_url)):
                resp = await http.get(url, headers=company.headers(key))
                if resp.status_code != 200:
                    break
        if resp.status_code != 200:
            message, reason, _, _ = _error_info(resp)
            if company.key_refused(resp.status_code, reason):
                raise InvalidKey(f"{company.label} rejected the API key: {message}")
            raise LLMUnavailable(message)
        try:
            listed = company.listed(resp.json())
        except (ValueError, AttributeError, TypeError) as exc:
            raise LLMUnavailable("the list of models couldn't be read") from exc
        models.remember(provider, listed)
        db.execute("INSERT INTO ai_models (user_id, provider, models_json) VALUES (?, ?, ?) "
                   "ON CONFLICT(user_id, provider) DO UPDATE SET models_json=excluded.models_json",
                   (self.user_id, provider, json.dumps(listed)))

    async def connect(self, provider: str, key: str) -> str | None:
        """Save a key. Raises InvalidKey if the company rejects it; returns a warning if it couldn't be checked."""
        warning = None
        try:
            await self._check_key(provider, key)
        except InvalidKey:
            raise
        except (LLMUnavailable, httpx.HTTPError) as exc:
            warning = str(exc) or type(exc).__name__
        security.set_secret(self.user_id, _secret(provider), key)
        self._key_errors.pop(provider, None)
        self._no_credit.pop(provider, None)
        return warning

    def disconnect(self, provider: str) -> None:
        security.set_secret(self.user_id, _secret(provider), None)
        db.execute("DELETE FROM ai_models WHERE user_id=? AND provider=?", (self.user_id, provider))
        self._key_errors.pop(provider, None)

    def _in_use(self) -> list[str]:
        """The companies of the chosen models, then Gemini, which stands in for the others."""
        prefs = with_defaults(db.get_profile_row(self.user_id)["prefs"])
        chosen = [models.get(prefs[k]).provider for k in ("score_model", "letter_model")]
        return list(dict.fromkeys([*chosen, "gemini"]))

    async def status(self, refresh: bool = False) -> dict[str, Any]:
        """Whether the AI can be used. Without refresh this never touches the network. Only a rejected key counts as
        disconnected, so a temporary outage doesn't switch the AI off."""
        connected, error = False, None
        for provider in self._in_use():
            key = self._key(provider)
            if not key:
                continue
            if refresh:
                try:
                    await self._check_key(provider, key)
                    self._key_errors.pop(provider, None)
                except InvalidKey as exc:
                    self._key_errors[provider] = str(exc)
                except (LLMUnavailable, httpx.HTTPError):
                    log.debug("key check failed", exc_info=True)
            connected = connected or provider not in self._key_errors
            error = error or self._key_errors.get(provider)
        return {"connected": connected, "error": error}

    def companies(self) -> list[dict[str, Any]]:
        """Every company with its key state and models, for Settings."""
        listed = {r["provider"]: json.loads(r["models_json"]) for r in
                  db.query("SELECT provider, models_json FROM ai_models WHERE user_id=?", (self.user_id,))}
        out = []
        for provider, company in PROVIDERS.items():
            found = models.remember(provider, listed.get(provider) or [])
            if provider == "gemini":
                found = [*models.MODELS.values(), *(m for m in found if m.id not in models.MODELS)]
            out.append({"key": provider, "label": company.label, "company": company.company, "free": company.free, "price": company.price,
                        "key_page": company.key_page, "has_key": bool(self._key(provider)),
                        "error": self._key_errors.get(provider), "models": found})
        return out

    # ---------- prompting ----------

    async def _wait_turn(self, model: models.Model) -> None:
        wait = self._next_at.get(model.id, 0) - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._next_at[model.id] = time.monotonic() + model.gap

    def _known_problem(self, model: models.Model) -> str:
        """Why the model can't be used for now, as found out by an earlier request."""
        company = PROVIDERS[model.provider]
        if self._used_up.get(model.id) == db.quota_day():
            return f"{model.label}'s daily limit is used up. It resets at midnight Pacific time"
        if self._no_credit.get(model.provider, 0) > time.monotonic():
            return f"{company.label} has no credit left or its limit is used up"
        if model.provider != "gemini" and model.provider in self._key_errors:
            return self._key_errors[model.provider]
        return ""

    async def _generate(self, key: str, model: models.Model, body: dict, daily_budget: int | None) -> dict:
        company = PROVIDERS[model.provider]
        if known := self._known_problem(model):
            raise LLMUnavailable(known)
        problem = ""
        async with self._http(company.timeout) as http:
            for wait in (*model.waits, None):
                if daily_budget is not None and db.llm_calls_today(self.user_id) >= daily_budget:
                    raise BudgetExceeded(f"Daily AI budget of {daily_budget} requests reached")
                await self._wait_turn(model)
                db.add_llm_call(self.user_id, model.id)
                delay = None
                try:
                    resp = await http.post(company.url(model), headers=company.headers(key), json=body)
                except httpx.HTTPError as exc:
                    problem = f"Could not reach {company.label} ({type(exc).__name__})"
                else:
                    if resp.status_code == 200:
                        try:
                            data = resp.json()
                        except ValueError as exc:
                            raise LLMBadResponse(f"{company.label} returned an unreadable response") from exc
                        read, written = company.tokens(data)
                        self.tokens_read += read
                        self.tokens_written += written
                        return data
                    problem, reason, delay, daily = _error_info(resp)
                    if company.key_refused(resp.status_code, reason):
                        raise InvalidKey(f"{company.label} rejected the API key: {problem}")
                    if daily:
                        self._used_up[model.id] = db.quota_day()
                    if company.out_of_credit(resp.status_code, reason, problem):
                        self._no_credit[model.provider] = time.monotonic() + PAUSE_WITHOUT_CREDIT
                    if known := self._known_problem(model):
                        raise LLMUnavailable(known)
                    if resp.status_code not in (408, 409, 429) and resp.status_code < 500:
                        raise LLMUnavailable(f"{company.label} error {resp.status_code}: {problem}")
                if wait is None or (delay or 0) > MAX_RETRY_WAIT:
                    break
                await asyncio.sleep(delay if delay is not None else wait + random.random())
        raise LLMUnavailable(f"{model.label} is busy or unreachable: {problem}")

    async def ask_json(self, prompt: str, system: str, *, model: str | None = None,
                       daily_budget: int | None = None) -> tuple[Any, models.Model]:
        """Returns the parsed answer and the model that gave it.

        If the chosen model is used up, busy, without credit or answers badly, the base Gemini model takes over.
        """
        chosen, base = models.get(model), models.get(models.BASE)
        async with self._lock:
            if chosen is not base:
                already_known = self._known_problem(chosen)
                try:
                    return await self._answer(chosen, prompt, system, daily_budget), chosen
                except BudgetExceeded:
                    raise
                except LLMUnavailable as exc:
                    same_key = isinstance(exc, InvalidKey) and chosen.provider == base.provider
                    if same_key or not self._key(base.provider):
                        raise
                    if not already_known:
                        db.log_event(self.user_id, f"{exc}. {base.label} is used instead", "warn")
            return await self._answer(base, prompt, system, daily_budget), base

    async def _answer(self, model: models.Model, prompt: str, system: str, daily_budget: int | None) -> Any:
        company = PROVIDERS[model.provider]
        key = self._key(model.provider)
        if not key:
            raise LLMUnavailable(f"No {company.label} API key is saved")
        try:
            data = await self._generate(key, model, company.body(model, system, prompt), daily_budget)
        except InvalidKey as exc:
            self._key_errors[model.provider] = str(exc)
            raise
        text = company.text(data)
        if not text.strip():
            raise LLMBadResponse(f"{model.label} gave an empty answer")
        try:
            return parse_json(text)
        except ValueError as exc:
            raise LLMBadResponse(f"{model.label} returned invalid JSON: {exc}") from exc


_services: dict[int, AIService] = {}


def service(user_id: int) -> AIService:
    if user_id not in _services:
        _services[user_id] = AIService(user_id)
    return _services[user_id]
