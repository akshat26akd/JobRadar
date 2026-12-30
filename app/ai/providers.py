"""What differs between the AI companies: their addresses, requests, answers and errors."""
import re
from typing import Any

from .models import Model


class LLMUnavailable(Exception):
    """The AI can't be used right now (no key, no quota, network down). Worth trying again later."""


class BudgetExceeded(LLMUnavailable):
    pass


class LLMBadResponse(LLMUnavailable):
    """The AI answered this particular prompt with something unusable; other prompts may still work."""


class InvalidKey(LLMUnavailable):
    pass


JSON_ONLY = "\nRespond with valid JSON only."
MOST_ANSWER_TOKENS = 16000  # Claude needs a limit; the longest answers here use about a quarter of it


class Gemini:
    key, label, company = "gemini", "Gemini", "Google"
    free = True
    price = "free"
    key_url = ""
    key_page = "https://aistudio.google.com/api-keys"
    models_url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"
    timeout = 180

    def url(self, model: Model) -> str:
        return f"https://generativelanguage.googleapis.com/v1beta/models/{model.name}:generateContent"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"x-goog-api-key": api_key}

    def body(self, model: Model, system: str, prompt: str) -> dict:
        config: dict[str, Any] = {"responseMimeType": "application/json"}
        if model.thinking:
            config["thinkingConfig"] = {"thinkingLevel": model.thinking}
        return {"systemInstruction": {"parts": [{"text": system + JSON_ONLY}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config}

    def text(self, data: dict) -> str:
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        if blocked:
            raise LLMBadResponse(f"Gemini blocked the prompt ({blocked})")
        candidate = (data.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    def tokens(self, data: dict) -> tuple[int, int]:
        usage = data.get("usageMetadata") or {}
        return usage.get("promptTokenCount") or 0, (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)

    def listed(self, data: dict) -> list[dict]:
        """The text models a key can use, as {id, label}."""
        out = []
        for m in data.get("models") or []:
            name = str(m.get("name") or "").removeprefix("models/")
            if name.startswith("gemini-") and "generateContent" in (m.get("supportedGenerationMethods") or []) and not re.search(
                    r"image|tts|audio|live|embedding|robotics|computer|-latest$", name):
                out.append({"id": name, "label": m.get("displayName") or name})
        return out

    def key_refused(self, status: int, reason: str) -> bool:
        return status in (401, 403) or reason == "API_KEY_INVALID"

    def out_of_credit(self, status: int, reason: str, message: str) -> bool:
        return False


class OpenAI:
    key, label, company = "openai", "ChatGPT", "OpenAI"
    free = False
    price = "paid"
    key_url = ""
    key_page = "https://platform.openai.com/api-keys"
    models_url = "https://api.openai.com/v1/models"
    timeout = 300

    def url(self, model: Model) -> str:
        return "https://api.openai.com/v1/responses"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"}

    def body(self, model: Model, system: str, prompt: str) -> dict:
        return {"model": model.name, "instructions": system + JSON_ONLY, "input": prompt, "store": False}

    def text(self, data: dict) -> str:
        return "".join(c.get("text", "") for item in data.get("output") or [] if item.get("type") == "message"
                       for c in item.get("content") or [] if c.get("type") == "output_text")

    def tokens(self, data: dict) -> tuple[int, int]:
        usage = data.get("usage") or {}
        return usage.get("input_tokens") or 0, usage.get("output_tokens") or 0

    def listed(self, data: dict) -> list[dict]:
        found = [m for m in data.get("data") or [] if re.match(r"gpt-|o\d", str(m.get("id"))) and not re.search(
            r"audio|realtime|image|transcribe|tts|search|instruct|codex|live|\d{4}-\d{2}-\d{2}$|-\d{4}$", m["id"])]
        return [{"id": m["id"], "label": m["id"].replace("gpt", "GPT")}
                for m in sorted(found, key=lambda m: m.get("created") or 0, reverse=True)]

    def key_refused(self, status: int, reason: str) -> bool:
        return status == 401

    def out_of_credit(self, status: int, reason: str, message: str) -> bool:
        return status == 429 and bool(
            re.search(r"credit_balance|insufficient_quota|(?:spend|usage)_limit_exceeded", reason))


class Claude:
    key, label, company = "anthropic", "Claude", "Anthropic"
    free = False
    price = "paid"
    key_url = ""
    key_page = "https://platform.claude.com/keys/api-keys"
    models_url = "https://api.anthropic.com/v1/models?limit=100"
    timeout = 300

    def url(self, model: Model) -> str:
        return "https://api.anthropic.com/v1/messages"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"x-api-key": api_key, "anthropic-version": "2026-10-21"}

    def body(self, model: Model, system: str, prompt: str) -> dict:
        return {"model": model.name, "max_tokens": min(model.max_tokens or MOST_ANSWER_TOKENS, MOST_ANSWER_TOKENS),
                "system": system + JSON_ONLY, "messages": [{"role": "user", "content": prompt}]}

    def text(self, data: dict) -> str:
        return "".join(c.get("text", "") for c in data.get("content") or [] if c.get("type") == "text")

    tokens = OpenAI.tokens

    def listed(self, data: dict) -> list[dict]:
        return [{"id": m["id"], "label": m.get("display_name") or m["id"], "max_tokens": m.get("max_tokens")}
                for m in data.get("data") or [] if m.get("id") and m.get("lifecycle", "active") == "active"]

    def key_refused(self, status: int, reason: str) -> bool:
        return status == 401

    def out_of_credit(self, status: int, reason: str, message: str) -> bool:
        return status == 402 or status == 400 and bool(re.search(r"credit balance|(?:spend|usage) limit", message, re.I))


class ChatCompletions:
    """Companies that use OpenAI's older and widely copied way of asking."""
    free = False
    timeout = 300
    key_url = ""  # checked first where the list of models is public

    def url(self, model: Model) -> str:
        return f"{self.base}/chat/completions"

    @property
    def models_url(self) -> str:
        return f"{self.base}/models"

    def headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"}

    def body(self, model: Model, system: str, prompt: str) -> dict:
        return {"model": model.name, "stream": False,
                "messages": [{"role": "system", "content": system + JSON_ONLY}, {"role": "user", "content": prompt}]}

    def text(self, data: dict) -> str:
        choice = (data.get("choices") or [{}])[0]
        error = data.get("error") or choice.get("error")  # OpenRouter reports late problems in an answer that looks fine
        if error:
            raise LLMUnavailable(f"{self.label} error: {str(error.get('message') if isinstance(error, dict) else error)[:300]}")
        return (choice.get("message") or {}).get("content") or ""

    def tokens(self, data: dict) -> tuple[int, int]:
        usage = data.get("usage") or {}
        return usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0

    def key_refused(self, status: int, reason: str) -> bool:
        return status == 401

    def out_of_credit(self, status: int, reason: str, message: str) -> bool:
        return status == 402 or status == 429 and bool(re.search(r"per[ -]day", message, re.I))


class OpenRouter(ChatCompletions):
    key, label, company = "openrouter", "OpenRouter", "OpenRouter"
    price = "free models"
    key_page = "https://openrouter.ai/settings/keys"
    base = "https://openrouter.ai/api/v1"
    key_url = "https://openrouter.ai/api/v1/key"

    def listed(self, data: dict) -> list[dict]:
        """Only the free models: there are hundreds of paid ones. Those starting with ~ are second names, and small ones can't do the work."""
        return [{"id": m["id"], "label": re.sub(r"\s*\(free\)", "", m.get("name") or m["id"])} for m in data.get("data") or []
                if str(m.get("id")).endswith(":free") and not m["id"].startswith("~") and "toolcall" not in m["id"] and (m.get("context_length") or 0) >= 32_000
                and ((m.get("top_provider") or {}).get("max_completion_tokens") or MOST_ANSWER_TOKENS) >= MOST_ANSWER_TOKENS]


class Groq(ChatCompletions):
    key, label, company = "groq", "Groq", "Groq"
    price = "small free plan"
    key_page = "https://console.groq.com/keys"
    base = "https://api.groq.com/openai/v1"

    def listed(self, data: dict) -> list[dict]:
        found = [m for m in data.get("data") or [] if m.get("id") and m.get("active", True) and not re.search(
            r"whisper|guard|orpheus|tts|compound", m["id"])]
        return [{"id": m["id"], "label": m["id"].split("/")[-1]} for m in sorted(found, key=lambda m: m.get("created") or 0, reverse=True)]


class DeepSeek(ChatCompletions):
    key, label, company = "deepseek", "DeepSeek", "DeepSeek"
    price = "paid, cheap"
    key_page = "https://platform.deepseek.com/api_keys"
    base = "https://api.deepseek.com"

    def listed(self, data: dict) -> list[dict]:
        return [{"id": m["id"], "label": m.get("name") or m["id"]} for m in data.get("data") or []
                if m.get("id") and "text" in (m.get("output_modalities") or ["text"])]


PROVIDERS = {p.key: p for p in (Gemini(), OpenRouter(), Groq(), DeepSeek(), OpenAI(), Claude())}
