from __future__ import annotations

import re
from dataclasses import dataclass

from ai import ANTHROPIC_VERSION, AIError, AIResult, http_json


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    emoji: str
    kind: str                       # anthropic | openai | gemini
    base_url: str
    default_model: str
    key_url: str                    # gdzie użytkownik wygeneruje klucz
    note: str = ""                  # krótka wskazówka na liście wyboru (max ~80 znaków)
    token_param: str = "max_tokens"
    family: str = ""                # regex "głównej linii" modeli do automatycznego wyboru
    context_cap: int | None = None  # maks. znaków kontekstu (dostawcy z małymi limitami tokenów)
    validate_path: str = ""         # alternatywny endpoint sprawdzający klucz (gdy /models jest publiczny)


PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("claude", "Claude (Anthropic)", "🟠", "anthropic", "https://api.anthropic.com", "claude-sonnet-5-5",
             "https://console.anthropic.com/settings/keys", "Klucz API z console.anthropic.com",
             family=r"^claude-.*(sonnet|opus)"),
    Provider("chatgpt", "ChatGPT (OpenAI)", "🟢", "openai", "https://api.openai.com/v1", "gpt-4o-mini",
             "https://platform.openai.com/api-keys", "Klucz API z platform.openai.com",
             token_param="max_completion_tokens", family=r"^gpt-\d"),
    Provider("gemini", "Gemini (Google)", "🔵", "gemini", "https://generativelanguage.googleapis.com/v1beta",
             "gemini-flash-latest", "https://aistudio.google.com/apikey", "Klucz z Google AI Studio (często darmowy limit)",
             family=r"^gemini-[\d.]+-(flash|pro)"),
    Provider("mistral", "Mistral", "🟡", "openai", "https://api.mistral.ai/v1", "mistral-large-latest",
             "https://console.mistral.ai/api-keys", "Klucz z console.mistral.ai", family=r"^mistral-(large|medium)"),
    Provider("deepseek", "DeepSeek", "🐋", "openai", "https://api.deepseek.com/v1", "deepseek-chat",
             "https://platform.deepseek.com/api_keys", "Klucz z platform.deepseek.com", family=r"^deepseek-chat"),
    Provider("grok", "Grok (xAI)", "⚫", "openai", "https://api.x.ai/v1", "grok-4",
             "https://console.x.ai", "Klucz z console.x.ai", family=r"^grok-\d"),
    Provider("groq", "Groq (szybkie modele open)", "⚡", "openai", "https://api.groq.com/openai/v1",
             "llama-3.3-70b-versatile", "https://console.groq.com/keys", "Klucz z console.groq.com (darmowy poziom)",
             family=r"llama.*versatile", context_cap=12_000),
    Provider("openrouter", "OpenRouter (wiele modeli)", "🌐", "openai", "https://openrouter.ai/api/v1",
             "openrouter/auto", "https://openrouter.ai/keys", "Jeden klucz do wielu modeli, także darmowych",
             validate_path="auth/key"),
)}

_EXCLUDE = re.compile(r"preview|audio|realtime|image|tts|transcribe|embed|moderation|search|vision|codex|"
                      r"instruct|whisper|guard|-\d{4}-\d{2}-\d{2}$|-\d{8}$|-\d{3}$|exp\b|thinking", re.I)


def _headers(p: Provider, key: str) -> dict:
    if p.kind == "anthropic":
        return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    if p.kind == "gemini":
        return {"x-goog-api-key": key}
    return {"Authorization": f"Bearer {key}"}


# ───────────────────────── rozmowa ─────────────────────────

def build_request(p: Provider, key: str, model: str, system: str, messages: list[dict],
                  max_tokens: int) -> tuple[str, dict, dict]:
    """(url, nagłówki, body) dla danego protokołu. `messages` = [{role: user|assistant, content}]."""
    if p.kind == "anthropic":
        return (f"{p.base_url}/v1/messages", _headers(p, key),
                {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages})
    if p.kind == "gemini":
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in messages]
        return (f"{p.base_url}/models/{model}:generateContent", _headers(p, key),
                {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                 "generationConfig": {"maxOutputTokens": max_tokens}})
    return (f"{p.base_url}/chat/completions", _headers(p, key),
            {"model": model, "messages": [{"role": "system", "content": system}, *messages],
             p.token_param: max_tokens})


def parse_response(p: Provider, data: dict) -> AIResult:
    if p.kind == "anthropic":
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        u = data.get("usage") or {}
        return _result(text, u.get("input_tokens"), u.get("output_tokens"), data.get("stop_reason") == "max_tokens")
    if p.kind == "gemini":
        cands = data.get("candidates") or []
        if not cands:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "")
            raise AIError("odpowiedź zablokowana przez filtr dostawcy" + (f" ({reason})" if reason else ""))
        parts = (cands[0].get("content") or {}).get("parts") or []
        u = data.get("usageMetadata") or {}
        return _result("".join(x.get("text", "") for x in parts), u.get("promptTokenCount"),
                       u.get("candidatesTokenCount"), cands[0].get("finishReason") == "MAX_TOKENS")
    choices = data.get("choices") or []
    if not choices:
        raise AIError("pusta odpowiedź modelu")
    content = (choices[0].get("message") or {}).get("content") or ""
    if isinstance(content, list):                                # niektórzy dostawcy zwracają listę części
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    u = data.get("usage") or {}
    return _result(content, u.get("prompt_tokens"), u.get("completion_tokens"),
                   choices[0].get("finish_reason") == "length")


def _result(text: str, tin, tout, truncated: bool) -> AIResult:
    text = (text or "").strip()
    if not text:
        raise AIError("pusta odpowiedź modelu")
    return AIResult(text=text, input_tokens=int(tin or 0), output_tokens=int(tout or 0), truncated=truncated)


def complete(p: Provider, key: str, model: str, system: str, messages: list[dict], max_tokens: int,
             timeout: int = 120) -> AIResult:
    url, headers, body = build_request(p, key, model, system, messages, max_tokens)
    return parse_response(p, http_json(url, headers, body, timeout))


class ProviderClient:
    """Klient z kluczem konkretnego użytkownika (ten sam interfejs `.complete` co AIClient)."""

    def __init__(self, provider: Provider, key: str, model: str, timeout: int = 120) -> None:
        self.provider, self.key, self.model, self.timeout = provider, key, model, timeout

    @property
    def label(self) -> str:
        return f"{self.provider.label.split(' (')[0]} · {self.model}"

    def complete(self, system: str, messages: list[dict], max_tokens: int = 1500) -> AIResult:
        return complete(self.provider, self.key, self.model, system, messages, max_tokens, self.timeout)


# ───────────────────────── modele i walidacja klucza ─────────────────────────

def list_models(p: Provider, key: str, timeout: int = 20) -> list[str]:
    """Identyfikatory modeli dostępnych dla klucza (darmowe zapytanie, nie zużywa tokenów)."""
    if p.kind == "anthropic":
        data = http_json(f"{p.base_url}/v1/models?limit=100", _headers(p, key), None, timeout, "GET", 2)
        return [m["id"] for m in data.get("data", []) if m.get("id")]
    if p.kind == "gemini":
        data = http_json(f"{p.base_url}/models?pageSize=200", _headers(p, key), None, timeout, "GET", 2)
        return [m["name"].split("/", 1)[-1] for m in data.get("models", [])
                if "generateContent" in (m.get("supportedGenerationMethods") or ["generateContent"])]
    data = http_json(f"{p.base_url}/models", _headers(p, key), None, timeout, "GET", 2)
    return [m["id"] for m in data.get("data", []) if m.get("id")]


def _natural(name: str) -> list:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", name) if x]


def pick_model(p: Provider, available: list[str]) -> str | None:
    """Domyślny model, a gdy go nie ma na liście (wycofany) - najnowszy z głównej linii dostawcy."""
    if p.default_model in available or not available:
        return p.default_model if p.default_model in available else None
    if not p.family:
        return None
    fam = re.compile(p.family)
    cands = [m for m in available if fam.search(m) and not _EXCLUDE.search(m)]
    if not cands:
        return None
    cands.sort(key=lambda m: (_natural(m), -len(m)), reverse=True)   # najwyższa wersja, a przy remisie krótsza nazwa
    return cands[0]


def validate_key(p: Provider, key: str, timeout: int = 25) -> tuple[str, str]:
    """Sprawdza klucz i wybiera model. Zwraca (model, uwaga). Rzuca AIError (status 401/403 = zły klucz)."""
    if p.validate_path:                                          # np. OpenRouter: /models jest publiczne
        http_json(f"{p.base_url}/{p.validate_path}", _headers(p, key), None, timeout, "GET", 2)
    try:
        models = list_models(p, key, timeout)
    except AIError as e:
        if e.status in (401, 403):
            raise
        models = []                                              # dostawca nie wspiera listy modeli: sprawdź próbną rozmową
        try:
            complete(p, key, p.default_model, "Reply with: ok", [{"role": "user", "content": "ping"}], 16, timeout)
        except AIError as e2:
            if e2.status in (401, 403):
                raise
            raise AIError(f"nie udało się zweryfikować klucza: {e2}", e2.status) from e2
        return p.default_model, "Klucz działa (dostawca nie udostępnia listy modeli)."
    model = pick_model(p, models)
    if model:
        note = "" if model == p.default_model else f"Model domyślny jest niedostępny - wybrano {model}."
        return model, note
    if not models:
        return p.default_model, "Lista modeli jest pusta - użyto modelu domyślnego."
    return p.default_model, (f"Nie znalazłem modelu domyślnego ({p.default_model}) wśród dostępnych. "
                             "Ustaw własny: `/ai model`, lista: `/ai models`.")
