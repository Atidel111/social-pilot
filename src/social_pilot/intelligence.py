"""Deterministic page diagnostics and optional bounded LLM analysis."""
from __future__ import annotations

import json
import re
from typing import Any

from .config import Settings
from .llm import LLMError, chat_json, llm_configured

ERROR_WORDS = (
    "error", "failed", "failure", "couldn't", "cannot", "not available",
    "خطأ", "فشل", "تعذر", "غير متاح", "مرفوض",
)
LOGIN_WORDS = (
    "sign in", "log in", "login", "continue with", "authentication",
    "تسجيل الدخول", "سجّل الدخول", "تسجيل دخول",
)
PROGRESS_WORDS = (
    "uploading", "processing", "publishing", "scheduled", "saving",
    "جارٍ", "تحميل", "معالجة", "نشر",
)
CAPTCHA_WORDS = ("captcha", "verify you're human", "security check", "التحقق الأمني")


def summarize_page(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Reduce a page snapshot to bounded signals. It never sends or executes page actions."""
    body = re.sub(r"\s+", " ", str(snapshot.get("body", ""))).strip()[:12000]
    lower = body.casefold()
    controls = snapshot.get("controls", [])
    if not isinstance(controls, list):
        controls = []
    controls = controls[:100]
    enabled = [control for control in controls if isinstance(control, dict) and not control.get("disabled")]
    labels = []
    for control in enabled:
        label = control.get("aria") or control.get("text") or control.get("placeholder") or control.get("name")
        label = re.sub(r"\s+", " ", str(label)).strip()[:120]
        if label:
            labels.append(label)
    state = "ready"
    confidence = 0.55
    signals = []
    if any(word in lower for word in CAPTCHA_WORDS):
        state, confidence = "captcha", 0.98
        signals.append("human_verification")
    elif any(word in lower for word in ERROR_WORDS):
        state, confidence = "error", 0.86
        signals.append("error_language")
    elif any(word in lower for word in LOGIN_WORDS):
        state, confidence = "login_required", 0.82
        signals.append("login_language")
    elif any(word in lower for word in PROGRESS_WORDS):
        state, confidence = "processing", 0.74
        signals.append("progress_language")
    actions = {
        "captcha": ["pause", "require_operator_attention"],
        "error": ["capture_screenshot", "capture_visible_controls", "do_not_retry_write"],
        "login_required": ["wait_for_authenticated_session", "do_not_submit_credentials"],
        "processing": ["wait_adaptively", "monitor_progress", "do_not_click_publish_again"],
        "ready": ["continue_known_platform_flow", "prefer_visible_enabled_controls"],
    }[state]
    return {
        "state": state,
        "confidence": confidence,
        "signals": signals,
        "url": str(snapshot.get("url", ""))[:500],
        "title": str(snapshot.get("title", ""))[:300],
        "ready_state": str(snapshot.get("readyState", "")),
        "enabled_control_labels": labels[:40],
        "recommended_actions": actions,
    }


def rank_controls(controls: list[Any], labels: list[str], *,
                  forbidden: list[str] | None = None) -> list[dict[str, Any]]:
    """Rank visible, enabled controls for a human-readable action label."""
    normalized_labels = [re.sub(r"\s+", " ", str(label)).strip().casefold()
                         for label in labels if str(label).strip()]
    forbidden_labels = [re.sub(r"\s+", " ", str(label)).strip().casefold()
                        for label in (forbidden or []) if str(label).strip()]
    ranked = []
    for index, control in enumerate(controls):
        if not isinstance(control, dict) or control.get("disabled"):
            continue
        fields = (
            control.get("text"), control.get("aria"), control.get("title"),
            control.get("placeholder"), control.get("name"), control.get("role"),
        )
        normalized_fields = [re.sub(r"\s+", " ", str(field)).strip().casefold()
                             for field in fields if field]
        haystack = " ".join(normalized_fields)
        if not haystack or any(word in haystack for word in forbidden_labels):
            continue
        score = 0
        reasons = []
        for label in normalized_labels:
            if not label:
                continue
            if label in normalized_fields:
                score = max(score, 100)
                reasons.append("exact")
            elif re.search(rf"(^|\W){re.escape(label)}($|\W)", haystack):
                score = max(score, 82)
                reasons.append("whole_phrase")
            elif label in haystack:
                score = max(score, 72)
                reasons.append("contains")
            elif haystack in label:
                score = max(score, 48)
                reasons.append("partial")
        if control.get("role") in {"button", "tab", "menuitem"}:
            score += 4
        if control.get("tag") == "button":
            score += 3
        if score:
            ranked.append({
                "index": index,
                "tag": str(control.get("tag", "")),
                "type": str(control.get("type", "")),
                "role": str(control.get("role", "")),
                "text": str(control.get("text", ""))[:120],
                "aria": str(control.get("aria", ""))[:120],
                "name": str(control.get("name", ""))[:120],
                "placeholder": str(control.get("placeholder", ""))[:120],
                "score": score,
                "reasons": list(dict.fromkeys(reasons)),
            })
    ranked.sort(key=lambda item: (-item["score"], item["index"]))
    return ranked[:30]


def analyze_page(snapshot: dict[str, Any], cfg: Settings) -> dict[str, Any]:
    """Deterministic analysis, optionally enhanced by the configured text provider."""
    result = summarize_page(snapshot)
    if not llm_configured(cfg):
        result["source"] = "heuristic"
        return result
    system = (
        "Analyze a bounded social publishing page snapshot for safe automation. "
        "Return exactly one JSON object with state (captcha|login_required|processing|error|ready), "
        "confidence (0 to 1), signals (array), and recommended_actions (array). "
        "Never recommend credentials, bypassing verification, retries after writes, or DOM/script bypass."
    )
    user = {
        "url": result["url"],
        "title": result["title"],
        "body": str(snapshot.get("body", ""))[:6000],
        "controls": snapshot.get("controls", [])[:60],
    }
    try:
        enhanced = chat_json(cfg, system, json.dumps(user, ensure_ascii=False), max_tokens=500)
        state = enhanced.get("state")
        allowed = {"captcha", "login_required", "processing", "error", "ready"}
        if state not in allowed:
            raise LLMError("Provider returned an unsupported page state")
        confidence = enhanced.get("confidence")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise LLMError("Provider returned an invalid confidence")
        signals = enhanced.get("signals")
        actions = enhanced.get("recommended_actions")
        if not isinstance(signals, list) or not all(isinstance(item, str) for item in signals):
            raise LLMError("Provider returned invalid signals")
        if not isinstance(actions, list) or not all(isinstance(item, str) for item in actions):
            raise LLMError("Provider returned invalid actions")
        return {
            **result,
            "state": state,
            "confidence": min(1.0, float(confidence)),
            "signals": list(dict.fromkeys(signals[:20])),
            "recommended_actions": list(dict.fromkeys(actions[:20])),
            "source": "llm",
        }
    except LLMError as exc:
        return {**result, "source": "heuristic", "llm_error": str(exc)}


def wait_plan(state: str, attempt: int = 0) -> dict[str, Any]:
    """A bounded wait policy: it never authorizes an unsafe write retry."""
    attempt = max(0, min(attempt, 8))
    plan = {
        "captcha": {"timeout": 300, "interval": 2.0, "retry_write": False},
        "login_required": {"timeout": 180, "interval": 2.0, "retry_write": False},
        "processing": {"timeout": 240, "interval": 1.0 + attempt * 0.25, "retry_write": False},
        "error": {"timeout": 10, "interval": 1.0, "retry_write": False},
        "ready": {"timeout": 30, "interval": 0.2 + attempt * 0.1, "retry_write": True},
    }
    selected = plan.get(state, plan["ready"])
    return {**selected, "attempt": attempt}


def classify_failure(exception_text: str, screenshot: str = "", dom_dump: str = "") -> dict[str, Any]:
    lower = re.sub(r"\s+", " ", exception_text).casefold()
    state = "error"
    if any(word in lower for word in LOGIN_WORDS):
        state = "login_required"
    elif any(word in lower for word in CAPTCHA_WORDS):
        state = "captcha"
    elif any(word in lower for word in ("timeout", "waiting", "processing")):
        state = "processing"
    return {
        "state": state,
        "retry_write": False,
        "capture_screenshot": bool(screenshot),
        "capture_dom": bool(dom_dump),
        "operator_action": "check_platform_state_before_retry"
        if state in {"login_required", "captcha", "processing"} else "review_failure_evidence",
    }
