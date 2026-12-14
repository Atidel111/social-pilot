from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from social_pilot.brand import build_brand_kit, handle_candidates, write_brand_kit
from social_pilot.config import Settings
from social_pilot.llm import LLMError
from social_pilot.mail_source import Attachment
from social_pilot.niche import NicheAnswers, choose_niche, heuristic_pick
from social_pilot.onboarding import load_niche, onboard, rebuild_brand_kit
from social_pilot.queue import Queue
from social_pilot.seo import SeoError, apply_to_job, optimize
from social_pilot.setup_guide import checklist, mark_done, pins_ready, reset_platform, summary
from social_pilot.worker import poll

VIDEO = Attachment("demo.mp4", b"\x00\x00\x00\x18ftypmp42")
JOB = {"video": VIDEO.filename, "platform": "youtube", "title": "شرح", "options": {"visibility": "private"}}


def pack(*jobs):
    return [Attachment("jobs.json", json.dumps({"jobs": jobs}).encode()), VIDEO]


class Mail:
    def __init__(self, *batches):
        self.messages = {str(i): b for i, b in enumerate(batches)}
        self.receipts = []

    def candidates(self):
        return list(reversed(self.messages))

    def attachments(self, mid):
        return self.messages[mid]

    def report(self, state, ref):
        self.receipts.append((state, ref))

ANSWERS = NicheAnswers(interests="أحب الذكاء الاصطناعي وتجربة أدوات ai tools الجديدة", languages=("ar",))


def llm_settings(tmp_path, **over):
    base = dict(llm_provider="openai-compatible", llm_api_key="sk-test", llm_model="m", llm_timeout=5)
    return Settings(tmp_path, **(base | over))


def test_heuristic_pick_is_deterministic(tmp_path):
    one, two = heuristic_pick(ANSWERS), heuristic_pick(ANSWERS)
    assert one == two
    assert one.niche_key == "ai-tools-ar"
    assert one.source == "heuristic" and one.rationale
    assert len(one.keywords_ar) == 5 and len(one.keywords_en) == 5


def test_heuristic_falls_back_to_safe_niche_without_matches(tmp_path):
    proposal = heuristic_pick(NicheAnswers(interests="zzzz", languages=("ar",)))
    assert proposal.niche_key == "tech-explainers-ar" and proposal.source == "heuristic"


def test_choose_niche_uses_llm_when_configured(tmp_path):
    payload = {
        "niche_en": "AI tools for students", "niche_ar": "أدوات ذكاء اصطناعي للطلاب",
        "audience_en": "students", "audience_ar": "طلاب",
        "pillars": ["a", "b", "c"],
        "keywords_en": ["ai for students", "study ai", "ai notes", "ai tools", "student ai"],
        "keywords_ar": ["ذكاء للطلاب", "أدوات دراسة", "تلخيص بالذكاء", "أدوات ai", "دراسة ذكية"],
        "rationale": ["fit"],
    }
    with patch("social_pilot.niche.chat_json", return_value=payload):
        proposal = choose_niche(ANSWERS, llm_settings(tmp_path))
    assert proposal.source == "llm" and proposal.niche_ar == "أدوات ذكاء اصطناعي للطلاب"


def test_choose_niche_falls_back_on_llm_failure(tmp_path):
    with patch("social_pilot.niche.chat_json", side_effect=LLMError("down")):
        proposal = choose_niche(ANSWERS, llm_settings(tmp_path))
    assert proposal.source == "heuristic" and proposal.llm_error == "down"


def test_llm_settings_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("SOCIAL_PILOT_HOME", str(tmp_path))
    monkeypatch.setenv("SOCIAL_PILOT_LLM_PROVIDER", "other")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_LLM_PROVIDER", "openai-compatible")
    monkeypatch.delenv("SOCIAL_PILOT_LLM_API_KEY", raising=False)
    with pytest.raises(ValueError, match="API_KEY"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_LLM_API_KEY", "k")
    monkeypatch.setenv("SOCIAL_PILOT_LLM_BASE_URL", "http://api.example.com")
    with pytest.raises(ValueError, match="HTTPS"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    assert Settings.from_env().llm_base_url.startswith("http://127.0.0.1")


def test_vpn_provider_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("SOCIAL_PILOT_HOME", str(tmp_path))
    monkeypatch.delenv("SOCIAL_PILOT_VPN", raising=False)
    assert Settings.from_env().vpn_provider == "none"
    monkeypatch.setenv("SOCIAL_PILOT_VPN", "warp")
    assert Settings.from_env().vpn_provider == "warp"
    monkeypatch.setenv("SOCIAL_PILOT_VPN", "vpngate")
    assert Settings.from_env().vpn_provider == "vpngate"
    monkeypatch.setenv("SOCIAL_PILOT_VPN", "unknown")
    with pytest.raises(ValueError, match="SOCIAL_PILOT_VPN"):
        Settings.from_env()


def test_brand_kit_handles_and_files(tmp_path):
    proposal = heuristic_pick(ANSWERS)
    kit = build_brand_kit(proposal, brand_hint="Atidel")
    assert kit.platforms["youtube"].handle.startswith("atidel")
    assert kit.platforms["facebook"].handle == ""
    for p in kit.platforms.values():
        assert p.bio_ar and p.bio_en and p.description and p.keywords
    data_path, md_path = write_brand_kit(kit, tmp_path / "brand")
    loaded = json.loads(data_path.read_text(encoding="utf-8"))
    assert loaded["platforms"]["tiktok"]["handle"] == kit.platforms["tiktok"].handle
    assert "الكلمات المفتاحية" in md_path.read_text(encoding="utf-8")


def test_handle_candidates_are_unique_and_rule_checked():
    proposal = heuristic_pick(ANSWERS)
    candidates = handle_candidates(proposal, "Tech Time")
    assert len(candidates) == len(set(candidates))
    kit = build_brand_kit(proposal, "")
    for name in ("youtube", "tiktok", "instagram"):
        assert 2 <= len(kit.platforms[name].handle) <= 30


def test_onboarding_stores_everything(tmp_path):
    cfg = Settings(tmp_path, owner="owner@example.com")
    result = onboard(Queue(cfg.home), cfg, ANSWERS, "Atidel")
    assert result.proposal.source == "heuristic"
    q = Queue(cfg.home)
    assert load_niche(q).niche_key == result.proposal.niche_key
    assert rebuild_brand_kit(q, cfg) is not None
    assert result.setup_progress["youtube"] == f"0/{len([r for r in checklist(q) if r['platform'] == 'youtube'])}"


def test_setup_checklist_flow(tmp_path):
    q = Queue(tmp_path)
    rows = checklist(q)
    assert {r["platform"] for r in rows} == {
        "youtube", "tiktok", "instagram", "facebook", "mastodon", "bluesky",
    }
    first = rows[0]
    assert mark_done(q, first["platform"], first["step_index"])
    assert not mark_done(q, first["platform"], first["step_index"])  # idempotent
    assert summary(q)[first["platform"]].startswith("1/")
    assert reset_platform(q, first["platform"]) >= 1
    assert summary(q)[first["platform"]].startswith("0/")
    pin_steps = pins_ready(q)
    assert set(pin_steps) == {"youtube", "tiktok", "facebook", "mastodon", "bluesky"} and not any(pin_steps.values())


def test_seo_deterministic_respects_platform_limits(tmp_path):
    topic = "أفضل 5 أدوات ذكاء اصطناعي للطلاب " + "طويل " * 60
    out = optimize(topic, ["youtube", "tiktok", "facebook", "bluesky"], Settings(tmp_path),
                   extra_keywords=["أدوات ذكاء اصطناعي", "ai tools"])
    yt = out["youtube"]
    assert yt["source"] == "heuristic"
    assert len(yt["title"]) <= 100 and len(yt["caption"]) <= 5000
    assert len(",".join(yt["tags"])) <= 500 and len(yt["tags"]) <= 15
    assert len(out["tiktok"]["hashtags"]) <= 5 and yt["title"] == _strip(yt["title"])
    assert len(out["bluesky"]["caption"]) <= 300 and len(out["bluesky"]["hashtags"]) <= 8
    assert "<" not in yt["title"] and ">" not in yt["caption"]


def _strip(text: str) -> str:
    return text.strip(" .،-")


def test_seo_llm_output_is_clamped_and_falls_back(tmp_path):
    draft = {"title": "t " * 80, "caption": "c", "tags": ["a#b", "c"] * 20, "hashtags": ["#x"] * 9}
    with patch("social_pilot.seo.chat_json", return_value=draft):
        out = optimize("topic", ["youtube"], llm_settings(tmp_path))
    yt = out["youtube"]
    assert yt["source"] == "llm" and len(yt["title"]) <= 100
    assert len(yt["tags"]) <= 15 and len(",".join(yt["tags"])) <= 500
    assert all("#" not in t for t in yt["tags"])
    with patch("social_pilot.seo.chat_json", side_effect=LLMError("down")):
        assert optimize("topic", ["youtube"], llm_settings(tmp_path))["youtube"]["source"] == "heuristic"
    with pytest.raises(SeoError):
        optimize("   ", ["youtube"], Settings(tmp_path))


def test_seo_apply_only_to_queued_jobs(tmp_path):
    cfg = Settings(tmp_path)
    q = Queue(cfg.home)
    poll(Mail(pack({**JOB, "title": "مختار يدوياً"})), q, cfg)
    meta = {"title": "عنوان محسّن", "caption": "وصف محسّن", "tags": ["ai"]}
    assert apply_to_job(q, 1, meta)
    job = json.loads(q.status()["jobs"][0]["payload"]) if "payload" in q.status()["jobs"][0] else None
    with q.connect() as db:
        job = json.loads(db.execute("SELECT payload FROM jobs WHERE id=1").fetchone()["payload"])
    assert job["title"] == "مختار يدوياً"  # existing title kept
    assert job["caption"] == "وصف محسّن" and job["tags"] == ["ai"]
    assert q.claim(1)
    assert not apply_to_job(q, 1, meta)
