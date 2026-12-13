"""Onboarding: Gmail sign-in, niche selection, brand kit and guided setup in one flow."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from .brand import BrandKit, build_brand_kit, write_brand_kit
from .config import Settings
from .niche import NicheAnswers, NicheProposal, choose_niche, proposal_dict, proposal_from_dict
from .queue import Queue
from .setup_guide import ensure_steps, summary


@dataclass(frozen=True)
class OnboardingResult:
    owner: str
    proposal: NicheProposal
    kit_paths: tuple[str, str]
    setup_progress: dict[str, str]


def save_niche(q: Queue, proposal: NicheProposal) -> None:
    q.set_profile("niche", json.dumps(proposal_dict(proposal), ensure_ascii=False))
    q.set_profile("onboarded_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))


def load_niche(q: Queue) -> NicheProposal | None:
    raw = q.get_profile("niche")
    if raw is None:
        return None
    try:
        return proposal_from_dict(json.loads(raw))
    except (ValueError, KeyError, TypeError):
        return None


def onboard(q: Queue, cfg: Settings, answers: NicheAnswers, brand_hint: str = "", *,
            proposal: NicheProposal | None = None) -> OnboardingResult:
    """Niche selection + brand kit + fresh setup checklist. Gmail auth is the CLI's step."""
    proposal = proposal if proposal is not None else choose_niche(answers, cfg)
    save_niche(q, proposal)
    q.set_profile("answers", json.dumps({
        "interests": answers.interests, "languages": list(answers.languages),
        "region": answers.region, "style": answers.style, "hours_per_week": answers.hours_per_week,
        "brand_hint": brand_hint,
    }, ensure_ascii=False))
    kit = build_brand_kit(proposal, brand_hint, style=answers.style)
    data_path, md_path = write_brand_kit(kit, cfg.home / "brand")
    ensure_steps(q)
    return OnboardingResult(cfg.owner, proposal, (str(data_path), str(md_path)), summary(q))


def rebuild_brand_kit(q: Queue, cfg: Settings, brand_hint: str = "") -> BrandKit | None:
    proposal = load_niche(q)
    if proposal is None:
        return None
    answers_raw = q.get_profile("answers")
    style = "educational"
    if answers_raw:
        try:
            style = str(json.loads(answers_raw).get("style", "educational"))
        except ValueError:
            pass
    kit = build_brand_kit(proposal, brand_hint, style=style)
    write_brand_kit(kit, cfg.home / "brand")
    return kit
