"""Google Gemini API client: API key check, paced JSON prompts, retries and daily usage budget.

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
from ..core import db, security
from ..core.config import ssl_context

log = logging.getLogger("jobradar.llm")

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/"
SECRET_KEY = "gemini_api_key"
MAX_RETRY_WAIT = 90


class LLMUnavailable(Exception):
    """The AI can't be used right now (no key, no quota, network down). Worth trying again later."""


class BudgetExceeded(LLMUnavailable):
    pass


class LLMBadResponse(LLMUnavailable):
    """The AI answered this particular prompt with something unusable; other prompts may still work."""


class InvalidKey(LLMUnavailable):
    pass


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
    try:
        error = resp.json()["error"]
        details = [d for d in error.get("details") or [] if isinstance(d, dict)]
        message = str(error.get("message") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return f"HTTP {resp.status_code}", "", None, False
    reason = next((d["reason"] for d in details if d.get("reason")), "")
    delay = None
    for d in details:
        match = re.fullmatch(r"([\d.]+)s", str(d.get("retryDelay") or ""))
        if match:
            delay = float(match.group(1))
    daily = any("perday" in str(v.get("quotaId", "")).lower() for d in details for v in d.get("violations") or [])
    return message[:300] or f"HTTP {resp.status_code}", reason, delay, daily


def _raise_for_key(resp: httpx.Response, message: str, reason: str) -> None:
    if resp.status_code in (401, 403) or reason == "API_KEY_INVALID":
        raise InvalidKey(f"Gemini rejected the API key: {message}")


def _extract_text(data: dict) -> str:
    blocked = (data.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise LLMBadResponse(f"Gemini blocked the prompt ({blocked})")
    candidate = (data.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise LLMBadResponse(f"Empty response from Gemini ({candidate.get('finishReason') or 'no reason given'})")
    return text


class GeminiService:
    def __init__(self, user_id: int):
        self.user_id = user_id
        self._lock = asyncio.Lock()
        self._next_at: dict[str, float] = {}
        self._used_up: dict[str, str] = {}  # model -> quota day on which its daily limit ran out
        self._key_error: str | None = None
        self.tokens_read = self.tokens_written = 0  # since the app started, as reported by Gemini

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(180, connect=20), verify=ssl_context())

    # ---------- API key ----------

    async def _check_key(self, key: str) -> None:
        """Reads the model's metadata, which is free and uses no generation quota."""
        async with self._http() as http:
            resp = await http.get(API_URL + models.BASE, headers={"x-goog-api-key": key})
        if resp.status_code != 200:
            message, reason, _, _ = _error_info(resp)
            _raise_for_key(resp, message, reason)
            raise LLMUnavailable(message)

    async def connect(self, key: str) -> str | None:
        """Save a key. Raises InvalidKey if Gemini rejects it; returns a warning if it couldn't be checked."""
        warning = None
        try:
            await self._check_key(key)
        except InvalidKey:
            raise
        except (LLMUnavailable, httpx.HTTPError) as exc:
            warning = str(exc) or type(exc).__name__
        security.set_secret(self.user_id, SECRET_KEY, key)
        self._key_error = None
        return warning

    def disconnect(self) -> None:
        security.set_secret(self.user_id, SECRET_KEY, None)
        self._key_error = None

    async def status(self, refresh: bool = False) -> dict[str, Any]:
        """Without refresh this never touches the network. Only a rejected key counts as disconnected,
        so a temporary outage doesn't switch the AI off."""
        key = security.get_secret(self.user_id, SECRET_KEY)
        if not key:
            return {"connected": False, "error": None}
        if refresh:
            try:
                await self._check_key(key)
                self._key_error = None
            except InvalidKey as exc:
                self._key_error = str(exc)
            except (LLMUnavailable, httpx.HTTPError):
                log.debug("key check failed", exc_info=True)
        return {"connected": self._key_error is None, "error": self._key_error}

    # ---------- prompting ----------

    async def _wait_turn(self, model: models.Model) -> None:
        wait = self._next_at.get(model.id, 0) - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._next_at[model.id] = time.monotonic() + model.gap

    def _count_tokens(self, data: dict) -> None:
        usage = data.get("usageMetadata") or {}
        self.tokens_read += usage.get("promptTokenCount") or 0
        self.tokens_written += (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)

    async def _generate(self, key: str, model: models.Model, body: dict, daily_budget: int | None) -> dict:
        used_up = f"{model.label}'s daily limit is used up. It resets at midnight Pacific time"
        if self._used_up.get(model.id) == db.quota_day():
            raise LLMUnavailable(used_up)
        if model.thinking:
            body = {**body, "generationConfig": {**body["generationConfig"],
                                                 "thinkingConfig": {"thinkingLevel": model.thinking}}}
        problem = ""
        async with self._http() as http:
            for wait in (*model.waits, None):
                if daily_budget is not None and db.llm_calls_today(self.user_id) >= daily_budget:
                    raise BudgetExceeded(f"Daily AI budget of {daily_budget} requests reached")
                await self._wait_turn(model)
                db.add_llm_call(self.user_id, model.id)
                delay = None
                try:
                    resp = await http.post(f"{API_URL}{model.id}:generateContent",
                                           headers={"x-goog-api-key": key}, json=body)
                except httpx.HTTPError as exc:
                    problem = f"Could not reach Gemini ({type(exc).__name__})"
                else:
                    if resp.status_code == 200:
                        try:
                            data = resp.json()
                        except ValueError as exc:
                            raise LLMBadResponse("Gemini returned an unreadable response") from exc
                        self._count_tokens(data)
                        return data
                    problem, reason, delay, daily = _error_info(resp)
                    _raise_for_key(resp, problem, reason)
                    if daily:
                        self._used_up[model.id] = db.quota_day()
                        raise LLMUnavailable(used_up)
                    if resp.status_code not in (408, 429) and resp.status_code < 500:
                        raise LLMUnavailable(f"Gemini error {resp.status_code}: {problem}")
                if wait is None or (delay or 0) > MAX_RETRY_WAIT:
                    break
                await asyncio.sleep(delay if delay is not None else wait + random.random())
        raise LLMUnavailable(f"{model.label} is busy or unreachable: {problem}")

    async def ask_json(self, prompt: str, system: str, *, model: str | None = None,
                       daily_budget: int | None = None) -> tuple[Any, models.Model]:
        """Returns the parsed answer and the model that gave it.

        If the chosen model is used up, busy or answers badly, the base model takes over.
        """
        key = security.get_secret(self.user_id, SECRET_KEY)
        if not key:
            raise LLMUnavailable("No Gemini API key is saved")
        body = {
            "systemInstruction": {"parts": [{"text": system + "\nRespond with valid JSON only."}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        chosen, base = models.get(model), models.get(models.BASE)
        async with self._lock:
            if chosen is not base:
                known_used_up = self._used_up.get(chosen.id) == db.quota_day()
                try:
                    return await self._answer(key, chosen, body, daily_budget), chosen
                except (InvalidKey, BudgetExceeded):
                    raise
                except LLMUnavailable as exc:
                    if not known_used_up:
                        db.log_event(self.user_id, f"{exc}. {base.label} is used instead", "warn")
            return await self._answer(key, base, body, daily_budget), base

    async def _answer(self, key: str, model: models.Model, body: dict, daily_budget: int | None) -> Any:
        try:
            data = await self._generate(key, model, body, daily_budget)
        except InvalidKey as exc:
            self._key_error = str(exc)
            raise
        try:
            return parse_json(_extract_text(data))
        except ValueError as exc:
            raise LLMBadResponse(f"{model.label} returned invalid JSON: {exc}") from exc


_services: dict[int, GeminiService] = {}


def service(user_id: int) -> GeminiService:
    if user_id not in _services:
        _services[user_id] = GeminiService(user_id)
    return _services[user_id]
