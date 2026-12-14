from unittest.mock import patch

import pytest

from social_pilot.config import Settings
from social_pilot.intelligence import analyze_page, classify_failure, rank_controls, summarize_page, wait_plan
from social_pilot.llm import LLMError
from social_pilot.queue import Queue


@pytest.mark.parametrize(("body", "expected"), [
    ("Sign in to continue", "login_required"),
    ("Uploading your video, please wait", "processing"),
    ("An error occurred; publishing failed", "error"),
    ("Complete the security check to verify you're human", "captcha"),
])
def test_page_state_detection(body, expected):
    snapshot = {"url": "https://example.com/create", "title": "Studio", "readyState": "complete",
                "body": body, "controls": [{"text": "Publish", "disabled": False}]}
    result = summarize_page(snapshot)
    assert result["state"] == expected
    assert 0 < result["confidence"] <= 1


def test_analysis_is_deterministic_when_llm_is_disabled(tmp_path):
    result = analyze_page({"body": "Processing upload", "controls": []}, Settings(tmp_path))
    assert result["source"] == "heuristic"
    assert result["state"] == "processing"


def test_llm_analysis_falls_back_cleanly(tmp_path):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="key")
    with patch("social_pilot.intelligence.chat_json", side_effect=LLMError("offline")):
        result = analyze_page({"body": "Upload failed", "controls": []}, cfg)
    assert result["source"] == "heuristic"
    assert result["state"] == "error"
    assert result["llm_error"] == "offline"


def test_intelligence_events_are_bounded_and_persisted(tmp_path):
    q = Queue(tmp_path)
    for i in range(130):
        q.record_intelligence("test", {"state": "processing", "confidence": 0.8, "index": i})
    events = q.intelligence_history(100)
    assert len(events) == 100
    assert events[0]["analysis"]["index"] == 129
    assert events[-1]["analysis"]["index"] == 30


def test_wait_policy_never_authorizes_write_retries():
    assert wait_plan("processing", 3)["retry_write"] is False
    assert wait_plan("captcha", 0)["retry_write"] is False
    assert wait_plan("error", 0)["timeout"] == 10
    assert wait_plan("ready", 2)["retry_write"] is True


def test_failure_analysis_requires_operator_confirmation():
    result = classify_failure("timeout waiting for scheduled confirmation", "/tmp/shot.png", "/tmp/dom.json")
    assert result["state"] == "processing"
    assert result["retry_write"] is False
    assert result["capture_screenshot"] is True


def test_control_ranking_prefers_exact_visible_enabled_button():
    controls = [
        {"tag": "button", "role": "button", "text": "Cancel", "disabled": False},
        {"tag": "button", "role": "button", "text": "Next", "disabled": True},
        {"tag": "button", "role": "button", "text": "Next", "aria": "Next", "disabled": False},
        {"tag": "a", "role": "link", "text": "Skip next step", "disabled": False},
    ]
    ranked = rank_controls(controls, ["next", "continue"], forbidden=["skip"])
    assert ranked[0]["text"] == "Next"
    assert ranked[0]["score"] >= 100
    assert all(item["text"] != "Skip next step" for item in ranked)
