"""Minimal OpenAI-compatible chat client over urllib. No third-party SDK, no streaming."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .config import Settings


class LLMError(RuntimeError):
    """The configured provider did not return a usable answer."""


def llm_configured(cfg: Settings) -> bool:
    return cfg.llm_provider == "openai-compatible"


def chat_json(cfg: Settings, system: str, user: str, *, max_tokens: int = 1200) -> dict:
    """One chat completion that must answer with a single JSON object."""
    if not llm_configured(cfg):
        raise LLMError("No LLM provider configured")
    request = urllib.request.Request(
        cfg.llm_base_url.rstrip("/") + "/chat/completions",
        data=json.dumps({
            "model": cfg.llm_model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.llm_api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=cfg.llm_timeout) as response:
            if response.status != 200:
                raise LLMError(f"Provider returned HTTP {response.status}")
            body = json.loads(response.read(2 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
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
