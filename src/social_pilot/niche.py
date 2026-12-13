"""Niche and audience selection.

Default mode is a deterministic rule-based scorer over a built-in catalog: no
network, no model, same answers give the same proposal. If the operator sets an
OpenAI-compatible provider in the environment, the advisor asks it instead and
falls back to the scorer when the provider cannot produce a usable answer.
The proposal's `source` field always says which one answered.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .config import Settings
from .llm import LLMError, chat_json, llm_configured

WORD = re.compile(r"[a-z0-9]+|[؀-ۿ]+")


@dataclass(frozen=True)
class NicheAnswers:
    interests: str
    languages: tuple[str, ...] = ("ar",)
    region: str = ""
    style: str = "educational"  # educational | entertainment | reviews
    hours_per_week: int = 5


@dataclass(frozen=True)
class NicheProposal:
    niche_key: str
    niche_en: str
    niche_ar: str
    audience_en: str
    audience_ar: str
    pillars: tuple[str, ...]
    keywords_en: tuple[str, ...]
    keywords_ar: tuple[str, ...]
    rationale: tuple[str, ...]
    source: str  # "heuristic" or "llm"
    llm_error: str = ""


@dataclass(frozen=True)
class _Niche:
    key: str
    name_en: str
    name_ar: str
    signals: tuple[str, ...]
    styles: tuple[str, ...]
    arabic_focus: bool
    audience_en: str
    audience_ar: str
    pillars: tuple[str, ...]
    keywords_en: tuple[str, ...]
    keywords_ar: tuple[str, ...]


CATALOG: tuple[_Niche, ...] = (
    _Niche(
        "ai-tools-ar", "AI tools tutorials in Arabic", "شروحات أدوات الذكاء الاصطناعي",
        ("ai", "chatgpt", "automation", "tools", "ذكاء", "اصطناعي", "أدوات", "تقنية", "تكنولوجيا"),
        ("educational", "reviews"), True,
        "Arabic speakers 18-35 who want practical AI tools for study and work",
        "عرب من 18 إلى 35 سنة يريدون أدوات ذكاء اصطناعي عملية للدراسة والعمل",
        ("tool walkthroughs", "use-case demos", "tool comparisons"),
        ("ai tools", "chatgpt tutorial", "ai for beginners", "ai tools arabic", "best ai apps"),
        ("أدوات ذكاء اصطناعي", "شرح شات جي بي تي", "تطبيقات ذكاء اصطناعي", "الذكاء الاصطناعي بالعربية", "أفضل أدوات ai"),
    ),
    _Niche(
        "tech-explainers-ar", "Tech explainers in Arabic", "شروحات تقنية مبسطة بالعربية",
        ("tech", "technology", "apps", "gadgets", "phones", "تقنية", "تكنولوجيا", "تطبيقات", "هواتف", "شروحات"),
        ("educational", "reviews"), True,
        "Arabic speakers 16-34 curious about everyday technology",
        "عرب من 16 إلى 34 سنة مهتمون بالتكنولوجيا اليومية",
        ("app reviews", "how-to guides", "news explained simply"),
        ("tech explained", "app review", "tech tips", "smartphone tips", "tech arabic"),
        ("شروحات تقنية", "تطبيقات مفيدة", "نصائح تقنية", "مراجعة تطبيقات", "تكنولوجيا بالعربية"),
    ),
    _Niche(
        "programming-basics", "Programming basics", "أساسيات البرمجة",
        ("code", "coding", "programming", "python", "developer", "برمجة", "بايثون", "مبرمج", "تعلم البرمجة"),
        ("educational",), False,
        "Beginners 16-30 learning their first programming language",
        "مبتدئون من 16 إلى 30 سنة يتعلمون أول لغة برمجة",
        ("beginner tutorials", "small projects", "mistakes to avoid"),
        ("learn programming", "python for beginners", "coding tutorial", "programming basics", "learn to code"),
        ("تعلم البرمجة", "بايثون للمبتدئين", "دروس برمجة", "أساسيات البرمجة", "تعلم بايثون"),
    ),
    _Niche(
        "productivity", "Productivity and digital organization", "الإنتاجية والتنظيم الرقمي",
        ("productivity", "notion", "organization", "study", "habits", "إنتاجية", "تنظيم", "دراسة", "عادات", "ملاحظات"),
        ("educational", "reviews"), False,
        "Students and young professionals 18-30 organizing their work and study",
        "طلاب وموظفون شباب من 18 إلى 30 سنة ينظمون عملهم ودراستهم",
        ("system setups", "app workflows", "weekly routines"),
        ("productivity tips", "notion tutorial", "study system", "digital organization", "productivity apps"),
        ("نصائح إنتاجية", "شرح نوشن", "نظام دراسة", "تنظيم الوقت", "تطبيقات إنتاجية"),
    ),
    _Niche(
        "personal-finance-ar", "Personal finance basics in Arabic", "أساسيات المال الشخصي بالعربية",
        ("money", "finance", "saving", "investing", "budget", "crypto", "مال", "ادخار", "استثمار", "ميزانية"),
        ("educational",), True,
        "Arabic speakers 20-40 building their first saving and investing habits",
        "عرب من 20 إلى 40 سنة يبنون عاداتهم الأولى في الادخار والاستثمار",
        ("budgeting basics", "saving challenges", "investing explained simply"),
        ("personal finance", "budgeting tips", "investing for beginners", "save money", "finance arabic"),
        ("مال شخصي", "نصائح ادخار", "استثمار للمبتدئين", "ميزانية شهرية", "تعلم الاستثمار"),
    ),
    _Niche(
        "gaming", "Gaming highlights and guides", "ألعاب الفيديو: لقطات وأدلة",
        ("gaming", "games", "gameplay", "esports", "ألعاب", "قيمنق", "جيمنج", "لعب"),
        ("entertainment", "reviews"), False,
        "Gamers 13-28 looking for highlights, guides and honest reviews",
        "لاعبون من 13 إلى 28 سنة يبحثون عن لقطات وأدلة ومراجعات صادقة",
        ("game highlights", "beginner guides", "honest reviews"),
        ("gaming highlights", "game guide", "game review", "gameplay", "gaming clips"),
        ("لقطات ألعاب", "دليل لعبة", "مراجعة ألعاب", "جيمبلاي", "ألعاب فيديو"),
    ),
    _Niche(
        "quick-cooking", "Quick and budget cooking", "طبخ سريع واقتصادي",
        ("food", "cooking", "recipes", "kitchen", "طبخ", "وصفات", "مطبخ", "أكل", "اكل"),
        ("educational", "entertainment"), False,
        "Busy people 18-40 who want fast, cheap, tasty meals",
        "مشغولون من 18 إلى 40 سنة يريدون وجبات سريعة ورخيصة ولذيذة",
        ("15-minute recipes", "budget meals", "kitchen basics"),
        ("quick recipes", "budget meals", "easy cooking", "15 minute meals", "cooking basics"),
        ("وصفات سريعة", "طبخ اقتصادي", "أكلات سهلة", "وصفات 15 دقيقة", "أساسيات المطبخ"),
    ),
    _Niche(
        "home-fitness", "Home fitness without equipment", "لياقة منزلية بدون معدات",
        ("fitness", "workout", "health", "gym", "sport", "رياضة", "لياقة", "تمارين", "صحة"),
        ("educational", "entertainment"), False,
        "Beginners 18-40 training at home with no equipment",
        "مبتدئون من 18 إلى 40 سنة يتمرنون في البيت بدون معدات",
        ("follow-along workouts", "form fixes", "habit building"),
        ("home workout", "no equipment workout", "fitness for beginners", "daily exercise", "workout at home"),
        ("تمارين منزلية", "رياضة بدون معدات", "لياقة للمبتدئين", "تمارين يومية", "رياضة في البيت"),
    ),
)

_LLM_SYSTEM = (
    "You are a content strategist for short-form video creators. "
    "Answer with exactly one JSON object using these keys: "
    "niche_en (string), niche_ar (string), audience_en (string), audience_ar (string), "
    "pillars (array of 3 strings), keywords_en (array of 5 strings), keywords_ar (array of 5 strings), "
    "rationale (array of up to 3 short strings). "
    "keywords must be lowercase search phrases, no '#', no '<' or '>'."
)


def _tokens(text: str) -> set[str]:
    return set(WORD.findall(text.casefold()))


def _score(niche: _Niche, answers: NicheAnswers, tokens: set[str]) -> tuple[int, list[str]]:
    score = 0
    reasons = []
    hits = [s for s in niche.signals if s.casefold() in tokens or s.casefold() in answers.interests.casefold()]
    if hits:
        score += 2 * len(hits)
        reasons.append(f"interests match: {', '.join(sorted(set(hits))[:4])}")
    if answers.style in niche.styles:
        score += 2
        reasons.append(f"style '{answers.style}' fits this niche")
    if "ar" in answers.languages and niche.arabic_focus:
        score += 2
        reasons.append("Arabic content in this niche has high demand and low supply")
    if answers.hours_per_week < 5 and niche.key in {"quick-cooking", "gaming"}:
        score += 1
        reasons.append("works with a small weekly time budget")
    return score, reasons


def heuristic_pick(answers: NicheAnswers) -> NicheProposal:
    tokens = _tokens(answers.interests)
    scored = sorted(CATALOG, key=lambda n: _score(n, answers, tokens)[0], reverse=True)
    best = scored[0]
    score, reasons = _score(best, answers, tokens)
    if not any(r.startswith("interests match") for r in reasons):
        reasons = ["no strong interest match; general tech explainers are the safest start for an Arabic tech brand"]
        best = CATALOG[1] if "ar" in answers.languages else CATALOG[2]
        reasons += [r for r in _score(best, answers, tokens)[1] if not r.startswith("interests match")]
    return catalog_proposal(best.key, tuple(reasons))


def catalog_proposal(key: str, reasons: tuple[str, ...] = ()) -> NicheProposal:
    """Reuse the advisor's bilingual brand inputs when the operator picks a catalog niche."""
    best = next((item for item in CATALOG if item.key == key), None)
    if best is None:
        raise ValueError("Unknown niche")
    return NicheProposal(
        best.key, best.name_en, best.name_ar, best.audience_en, best.audience_ar,
        best.pillars, best.keywords_en, best.keywords_ar, reasons, "heuristic" if reasons else "catalog",
    )


def _llm_pick(answers: NicheAnswers, cfg: Settings) -> NicheProposal:
    user = json.dumps({
        "interests": answers.interests, "languages": list(answers.languages),
        "region": answers.region, "style": answers.style, "hours_per_week": answers.hours_per_week,
    }, ensure_ascii=False)
    data = chat_json(cfg, _LLM_SYSTEM, user)
    try:
        pillars = tuple(str(x) for x in data["pillars"][:3])
        kw_en = tuple(_clean_kw(x) for x in data["keywords_en"][:5])
        kw_ar = tuple(_clean_kw(x) for x in data["keywords_ar"][:5])
        rationale = tuple(str(x)[:200] for x in data["rationale"][:3])
        name_en, name_ar = str(data["niche_en"])[:80], str(data["niche_ar"])[:80]
        aud_en, aud_ar = str(data["audience_en"])[:200], str(data["audience_ar"])[:200]
    except (KeyError, TypeError) as exc:
        raise LLMError("Provider answer missed required fields") from exc
    if not name_en.strip() or not pillars or len(kw_en) < 3 or not all(kw_en) or not all(kw_ar):
        raise LLMError("Provider answer was incomplete")
    return NicheProposal(
        "custom", name_en, name_ar, aud_en, aud_ar,
        pillars, kw_en, kw_ar, rationale, "llm",
    )


def _clean_kw(value: object) -> str:
    return re.sub(r"[#<>]", "", str(value)).strip().lower()[:60]


def choose_niche(answers: NicheAnswers, cfg: Settings) -> NicheProposal:
    """LLM when configured, deterministic scorer otherwise; never silent about which."""
    if not llm_configured(cfg):
        return heuristic_pick(answers)
    try:
        return _llm_pick(answers, cfg)
    except LLMError as exc:
        fallback = heuristic_pick(answers)
        return NicheProposal(**{**fallback.__dict__, "llm_error": str(exc)[:150]})


def proposal_dict(p: NicheProposal) -> dict:
    return {
        "niche_key": p.niche_key, "niche_en": p.niche_en, "niche_ar": p.niche_ar,
        "audience_en": p.audience_en, "audience_ar": p.audience_ar,
        "pillars": list(p.pillars), "keywords_en": list(p.keywords_en), "keywords_ar": list(p.keywords_ar),
        "rationale": list(p.rationale), "source": p.source, "llm_error": p.llm_error,
    }


def proposal_from_dict(data: dict) -> NicheProposal:
    return NicheProposal(
        str(data["niche_key"]), str(data["niche_en"]), str(data["niche_ar"]),
        str(data["audience_en"]), str(data["audience_ar"]),
        tuple(data["pillars"]), tuple(data["keywords_en"]), tuple(data["keywords_ar"]),
        tuple(data["rationale"]), str(data["source"]), str(data.get("llm_error", "")),
    )
