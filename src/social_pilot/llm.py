"""Minimal OpenAI-compatible chat client over urllib. No third-party SDK, no streaming."""
from __future__ import annotations

import json
import urllib.request

from .config import Settings


class LLMError(RuntimeError):
    """The configured provider did not return a usable answer."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def llm_configured(cfg: Settings) -> bool:
    return cfg.llm_provider == "openai-compatible"


def chat_completion(
    cfg: Settings,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 1200,
    response_format: dict[str, str] | None = None,
) -> object:
    """Make one non-streaming chat completion and return its decoded response."""
    if not llm_configured(cfg):
        raise LLMError("No LLM provider configured")
    payload: dict[str, object] = {
        "model": cfg.llm_model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if response_format is not None:
        payload["response_format"] = response_format
    request = urllib.request.Request(
        cfg.llm_base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.llm_api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=cfg.llm_timeout) as response:
        if response.status != 200:
            raise LLMError(f"Provider returned HTTP {response.status}", status_code=response.status)
        return json.loads(response.read(2 * 1024 * 1024))


def chat_json(cfg: Settings, system: str, user: str, *, max_tokens: int = 1200) -> dict:
    """One chat completion that must answer with a single JSON object."""
    if not llm_configured(cfg):
        raise LLMError("No LLM provider configured")
    try:
        body = chat_completion(
            cfg,
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
    except OSError as exc:
        raise LLMError(f"Provider unreachable ({type(exc).__name__})") from exc
    except ValueError as exc:
        raise LLMError("Provider returned invalid JSON") from exc
    try:
        content = body["choices"][0]["message"]["content"]
        parsed = json.loads(content)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise LLMError("Provider answer was not a JSON object") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Provider answer was not a JSON object")
    return parsed
