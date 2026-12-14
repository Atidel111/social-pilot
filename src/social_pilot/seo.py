"""SEO optimizer: titles, descriptions, tags and hashtags per platform.

Deterministic by default: the primary keyword goes first, platform length limits
are enforced at word boundaries, and tag budgets come from the publishing
engine's own limits. With an OpenAI-compatible provider configured the drafts
come from the model instead and are clamped to the same limits; `source` says
which one produced the output. Optimization improves search metadata; it does
not guarantee ranking.
"""
from __future__ import annotations

import json
import re

from .config import Settings
from .llm import LLMError, chat_json, llm_configured
from .niche import NicheProposal
from .queue import Queue

# Kept in sync with social_publish_mcp.runner.LIMITS; validated there again before publish.
TITLE_LIMIT = {"youtube": 100}
CAPTION_LIMIT = {"youtube": 5000, "tiktok": 4000, "facebook": 2200, "mastodon": 500, "bluesky": 300}
TAGS_TOTAL_LIMIT = 500  # YouTube, counting commas
MAX_TAGS = 15
MAX_HASHTAGS = {"tiktok": 5, "facebook": 3, "youtube": 3, "mastodon": 5, "bluesky": 8}

_BAD = re.compile(r"[<>#]")


class SeoError(ValueError):
    pass


def _clean(text: str) -> str:
    return _BAD.sub("", str(text)).strip()


def _clip(text: str, limit: int) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" .،-")
    return cut or text[:limit]


def _hashtags(keywords: list[str], count: int) -> list[str]:
    tags = []
    for kw in keywords:
        tag = "#" + re.sub(r"\s+", "", _clean(kw))
        if len(tag) > 1 and tag not in tags:
            tags.append(tag)
        if len(tags) == count:
            break
    return tags


def _fit_tags(tags: list[str], total_limit: int = TAGS_TOTAL_LIMIT, max_tags: int = MAX_TAGS) -> list[str]:
    out, total = [], 0
    for tag in (_clean(t)[:50] for t in tags):
        if not tag or tag in out:
            continue
        extra = len(tag) + (1 if out else 0)
        if len(out) == max_tags or total + extra > total_limit:
            break
        out.append(tag)
        total += extra
    return out


def _keywords(niche: NicheProposal | None, extra: list[str]) -> list[str]:
    out = list(extra)
    if niche is not None:
        out += [*niche.keywords_ar, *niche.keywords_en]
    return [k for k in (_clean(k)[:60] for k in out) if k]


def _deterministic(topic: str, keywords: list[str], platform: str) -> dict:
    topic = _clean(topic)
    if not topic:
        raise SeoError("Topic must not be empty")
    primary = keywords[0] if keywords else topic
    title = _clip(f"{topic} | {primary}" if primary.casefold() not in topic.casefold() else topic,
                  TITLE_LIMIT["youtube"])
    description = _clip(
        f"{topic}\n\nفي هذا الفيديو: {primary}.\n"
        f"Keywords: {', '.join(keywords[:8])}" if keywords else topic,
        CAPTION_LIMIT[platform],
    )
    result = {
        "title": title if platform == "youtube" else "",
        "caption": description,
        "hashtags": _hashtags(keywords, MAX_HASHTAGS[platform]),
    }
    if platform == "youtube":
        result["tags"] = _fit_tags([topic, *keywords])
    return result


_LLM_SYSTEM = (
    "You write search metadata for short-form videos. Answer with exactly one JSON object: "
    "title (string, <= 100 chars, primary keyword first, no '<' or '>'), "
    "caption (string, platform-appropriate, no '<' or '>'), "
    "tags (array of <= 15 short strings for YouTube), hashtags (array of <= 5 strings starting with '#'). "
    "Write in the same language(s) as the topic and keywords. Do not promise rankings."
)


def _llm_draft(topic: str, keywords: list[str], platform: str, cfg: Settings) -> dict:
    user = json.dumps({"topic": topic, "keywords": keywords, "platform": platform}, ensure_ascii=False)
    data = chat_json(cfg, _LLM_SYSTEM, user)
    return {
        "title": str(data.get("title", "")),
        "caption": str(data.get("caption", "")),
        "tags": [str(x) for x in data.get("tags", []) if isinstance(x, (str, int))],
        "hashtags": [str(x) for x in data.get("hashtags", []) if isinstance(x, str)],
    }


def optimize(topic: str, platforms: list[str], cfg: Settings,
             niche: NicheProposal | None = None, extra_keywords: list[str] | None = None) -> dict:
    """Per-platform metadata for one video topic. Never raises on LLM failure."""
    keywords = _keywords(niche, extra_keywords or [])
    out = {}
    for platform in platforms:
        if platform not in CAPTION_LIMIT:
            raise SeoError(f"Unsupported platform: {platform}")
        source = "heuristic"
        try:
            if llm_configured(cfg):
                draft = _llm_draft(topic, keywords, platform, cfg)
                result = {
                    "title": _clip(draft["title"], TITLE_LIMIT["youtube"]) if platform == "youtube" else "",
                    "caption": _clip(draft["caption"], CAPTION_LIMIT[platform]),
                    "hashtags": _fit_tags(draft["hashtags"], max_tags=MAX_HASHTAGS[platform])[:MAX_HASHTAGS[platform]],
                }
                if platform == "youtube":
                    result["tags"] = _fit_tags(draft["tags"])
                if not result["caption"]:
                    raise LLMError("Provider returned an empty caption")
                source = "llm"
            else:
                result = _deterministic(topic, keywords, platform)
        except LLMError:
            result = _deterministic(topic, keywords, platform)
        out[platform] = {**result, "source": source}
    return out


def apply_to_job(q: Queue, job_id: int, metadata: dict) -> bool:
    """Fill empty title/tags on a queued YouTube job, or replace its caption.

    Queued jobs only: a job already claimed, validated or published is never
    edited. Existing titles are kept; the operator chose them in the manifest.
    """
    with q.connect() as db:
        row = db.execute("SELECT id,payload FROM jobs WHERE id=? AND state='queued'", (job_id,)).fetchone()
        if row is None:
            return False
        job = json.loads(row["payload"])
        if job["platform"] == "youtube":
            if not job.get("title", "").strip() and metadata.get("title"):
                job["title"] = metadata["title"]
            if not job.get("tags") and metadata.get("tags"):
                job["tags"] = metadata["tags"]
        if metadata.get("caption"):
            job["caption"] = metadata["caption"]
        db.execute("UPDATE jobs SET payload=? WHERE id=? AND state='queued'",
                   (json.dumps(job, ensure_ascii=False), job_id))
        return True
