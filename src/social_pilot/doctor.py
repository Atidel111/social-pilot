"""Health-check OpenAI-compatible LLM endpoints."""
from __future__ import annotations

import os
import time
import urllib.error
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .config import Settings
from .llm import LLMError, chat_completion


@dataclass(frozen=True)
class ProbeResult:
    host: str
    model: str
    latency_ms: int
    reachable: bool
    next_action: str = ""


def _host(base_url: str) -> str:
    try:
        return urlsplit(base_url).hostname or "unknown"
    except ValueError:
        return "unknown"


def _secure_base_url(base_url: str) -> bool:
    try:
        parsed = urlsplit(base_url)
    except ValueError:
        return False
    return bool(parsed.hostname) and (
        parsed.scheme == "https" or parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    )


def _safe_text(value: str, api_key: str) -> str:
    value = value.replace("\r", " ").replace("\n", " ")
    return value.replace(api_key, "[redacted]") if api_key else value


def _failure_action(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        status = exc.code
    elif isinstance(exc, LLMError):
        status = exc.status_code
    else:
        status = None
    if status in {401, 403}:
        return "check SOCIAL_PILOT_LLM_API_KEY"
    if status in {404, 422}:
        return "check SOCIAL_PILOT_LLM_MODEL"
    if isinstance(exc, TimeoutError) or (
        isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)
    ):
        return "raise SOCIAL_PILOT_LLM_TIMEOUT or try later"
    if isinstance(exc, (urllib.error.URLError, OSError, ValueError)):
        return "check SOCIAL_PILOT_LLM_BASE_URL and network"
    return "check the provider endpoint and model"


def probe_endpoint(
    cfg: Settings,
    base_url: str,
    model: str,
    api_key: str,
    api_key_env: str | None = None,
) -> ProbeResult:
    host = _host(base_url)
    if not _secure_base_url(base_url):
        return ProbeResult(host, model, 0, False, "check SOCIAL_PILOT_LLM_BASE_URL and network")
    if not api_key:
        key_source = api_key_env or "SOCIAL_PILOT_LLM_API_KEY"
        return ProbeResult(host, model, 0, False, f"set {key_source}")
    probe_cfg = replace(
        cfg,
        llm_provider="openai-compatible",
        llm_base_url=base_url,
        llm_model=model,
        llm_api_key=api_key,
    )
    started = time.monotonic()
    try:
        body = chat_completion(
            probe_cfg,
            [{"role": "user", "content": "Reply with: ok"}],
            max_tokens=8,
        )
        if not isinstance(body, dict):
            raise ValueError("Provider response is not an object")
        content = body["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Provider answer is empty or malformed")
    except (
        LLMError,
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
    ) as exc:
        latency_ms = round((time.monotonic() - started) * 1000)
        if isinstance(exc, (ValueError, KeyError, IndexError, TypeError)) and not isinstance(exc, LLMError):
            action = "provider is not fully OpenAI-compatible"
        else:
            action = _failure_action(exc)
        return ProbeResult(host, model, latency_ms, False, action)
    return ProbeResult(host, model, round((time.monotonic() - started) * 1000), True)


def run_doctor(
    cfg: Settings,
    base_urls: list[str],
    model: str | None,
    api_key_env: str | None,
) -> int:
    if cfg.llm_provider == "none" and not base_urls:
        print(
            "No LLM provider is configured. Set SOCIAL_PILOT_LLM_PROVIDER=openai-compatible "
            "and SOCIAL_PILOT_LLM_API_KEY; optionally set SOCIAL_PILOT_LLM_BASE_URL and SOCIAL_PILOT_LLM_MODEL."
        )
        return 1

    probes: list[tuple[str, str, str, str | None]] = []
    if cfg.llm_provider == "openai-compatible":
        probes.append((cfg.llm_base_url, cfg.llm_model, cfg.llm_api_key, None))
    probe_model = model or cfg.llm_model
    probe_key = cfg.llm_api_key if api_key_env is None else os.environ.get(api_key_env, "")
    probes.extend((base_url, probe_model, probe_key, api_key_env) for base_url in base_urls)

    all_reachable = True
    for base_url, probe_model, probe_key, key_env in probes:
        result = probe_endpoint(cfg, base_url, probe_model, probe_key, key_env)
        host_text = _safe_text(result.host, probe_key)
        model_text = _safe_text(result.model, probe_key)
        action_text = _safe_text(result.next_action, probe_key)
        line = (
            f"LLM probe: reachable={'yes' if result.reachable else 'no'} host={host_text} "
            f"model={model_text} latency_ms={result.latency_ms}"
        )
        if action_text:
            line += f" next_action={action_text}"
        print(line)
        all_reachable = all_reachable and result.reachable
    return 0 if all_reachable else 1
