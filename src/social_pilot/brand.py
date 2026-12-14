"""Brand kit generator: per-platform names, handles, bios, descriptions and SEO keywords.

Handles are generated deterministically from the niche and an optional brand hint,
then checked against each platform's documented character rules. Social Pilot cannot
check whether a handle is still available on the platform; the guided setup asks the
operator to confirm or adjust each one during account creation.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .niche import NicheProposal

PLATFORMS = ("youtube", "tiktok", "instagram", "facebook", "mastodon", "bluesky")

_HANDLE_RULES = {
    # (min, max, allowed pattern); based on each platform's public handle/username rules
    "youtube": (3, 30, re.compile(r"[a-z0-9._-]+")),
    "tiktok": (2, 24, re.compile(r"[a-z0-9._]+")),
    "instagram": (1, 30, re.compile(r"[a-z0-9._]+")),
    "mastodon": (1, 30, re.compile(r"[a-z0-9._-]+")),
    "bluesky": (1, 253, re.compile(r"[a-z0-9.-]+")),
}
_FACEBOOK_NAME = (5, 75)

_BIO_TEMPLATES = {
    "educational": (
        "نتعلم {niche_ar} خطوة بخطوة · فيديو جديد كل أسبوع",
        "Learning {niche_en} step by step · new video every week",
    ),
    "reviews": (
        "مراجعات صادقة في {niche_ar} · بلا إعلانات مخفية",
        "Honest {niche_en} reviews · no hidden ads",
    ),
    "entertainment": (
        "{niche_ar} بطريقة ممتعة · تابعنا للمزيد",
        "{niche_en} the fun way · follow for more",
    ),
}

_DESCRIPTION = (
    "{niche_ar} بالعربية بأسلوب بسيط وعملي. نغطي: {pillars_ar}.\n"
    "Simple, practical {niche_en}. We cover: {pillars_en}.\n"
    "New videos every week. فيديو جديد كل أسبوع."
)


@dataclass(frozen=True)
class PlatformKit:
    display_name: str
    handle: str
    bio_ar: str
    bio_en: str
    description: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class BrandKit:
    niche_key: str
    created: str
    platforms: dict[str, PlatformKit]
    audience_en: str = ""
    audience_ar: str = ""


def _slug(text: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "", text.casefold())
    return out or "creator"


def handle_candidates(niche: NicheProposal, brand_hint: str = "") -> list[str]:
    """Ordered deterministic handle candidates from the hint, niche and keywords."""
    bases: list[str] = []
    if brand_hint.strip():
        bases.append(_slug(brand_hint))
    kw = _slug(niche.keywords_en[0]) if niche.keywords_en else ""
    key = _slug(niche.niche_key.replace("-", ""))
    bases += [kw + "ar", key + "ar", kw, key, _slug(niche.niche_en)]
    seen, out = set(), []
    for base in bases:
        for cand in (base, base + "hq", base + "daily"):
            if cand and cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


def _valid_handle(platform: str, handle: str) -> bool:
    lo, hi, pattern = _HANDLE_RULES[platform]
    return lo <= len(handle) <= hi and bool(pattern.fullmatch(handle))


def _pick_handle(platform: str, candidates: list[str]) -> str:
    for cand in candidates:
        if _valid_handle(platform, cand):
            return cand
    lo, hi, _ = _HANDLE_RULES[platform]
    fallback = (candidates[0][:hi] if candidates else "creator")[:hi]
    return fallback if len(fallback) >= lo else (fallback + "channel")[:hi]


def _display_name(platform: str, niche: NicheProposal, brand_hint: str) -> str:
    base = brand_hint.strip() or niche.niche_ar
    if platform == "facebook":
        name = f"{base} | {niche.niche_en}"[:_FACEBOOK_NAME[1]]
        return name if len(name) >= _FACEBOOK_NAME[0] else f"{name} Page"
    return base[:50]


def build_brand_kit(niche: NicheProposal, brand_hint: str = "", style: str = "educational") -> BrandKit:
    candidates = handle_candidates(niche, brand_hint)
    bio_ar_t, bio_en_t = _BIO_TEMPLATES.get(style, _BIO_TEMPLATES["educational"])
    pillars_ar = "، ".join(niche.pillars)
    description = _DESCRIPTION.format(
        niche_ar=niche.niche_ar, niche_en=niche.niche_en,
        pillars_ar=pillars_ar, pillars_en=", ".join(niche.pillars),
    )
    keywords = tuple(dict.fromkeys([*niche.keywords_ar, *niche.keywords_en]))[:15]
    platforms = {}
    for platform in PLATFORMS:
        platforms[platform] = PlatformKit(
            display_name=_display_name(platform, niche, brand_hint),
            handle="" if platform == "facebook" else _pick_handle(platform, candidates),
            bio_ar=bio_ar_t.format(niche_ar=niche.niche_ar, niche_en=niche.niche_en)[:160],
            bio_en=bio_en_t.format(niche_ar=niche.niche_ar, niche_en=niche.niche_en)[:160],
            description=description,
            keywords=keywords,
        )
    return BrandKit(niche.niche_key, datetime.now(timezone.utc).isoformat(timespec="seconds"), platforms,
                    niche.audience_en, niche.audience_ar)


def kit_dict(kit: BrandKit) -> dict:
    return {
        "niche_key": kit.niche_key, "created": kit.created,
        "audience": {"en": kit.audience_en, "ar": kit.audience_ar},
        "platforms": {name: vars(kit.platforms[name]) | {"keywords": list(kit.platforms[name].keywords)}
                      for name in PLATFORMS},
    }


def kit_markdown(kit: BrandKit) -> str:
    lines = [f"# Brand kit / الهوية — {kit.niche_key} ({kit.created})", ""]
    lines += [f"- Intended audience / الجمهور المستهدف: {kit.audience_en} / {kit.audience_ar}", ""]
    for name in PLATFORMS:
        p = kit.platforms[name]
        lines += [f"## {name}", f"- Display name / الاسم: {p.display_name}"]
        if p.handle:
            lines.append(f"- Handle / المعرّف: @{p.handle} (confirm availability on the platform)")
        lines += [f"- Bio AR: {p.bio_ar}", f"- Bio EN: {p.bio_en}", "- Description / الوصف:", p.description,
                  f"- Keywords / الكلمات المفتاحية: {', '.join(p.keywords)}", ""]
    return "\n".join(lines)


def write_brand_kit(kit: BrandKit, folder: Path) -> tuple[Path, Path]:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    data_path = folder / "brand-kit.json"
    md_path = folder / "brand-kit.md"
    data_path.write_text(json.dumps(kit_dict(kit), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(kit_markdown(kit), encoding="utf-8")
    return data_path, md_path
