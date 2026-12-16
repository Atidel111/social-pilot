"""Legitimate trend + analytics feedback loop for unattended content planning.

Signals and performance rows are imported from operator-owned exports or
official APIs (JSON/CSV-shaped dicts). This module never scrapes platforms,
solves CAPTCHAs, stores credentials, or fabricates engagement. It scores
topics, learns which pillars/formats/hours actually performed, and emits a
staggered cross-platform draft queue that existing publishing gates can use.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .queue import Queue

SECRET_KEYS = {"password", "token", "api_key", "secret", "cookie", "authorization", "cvv"}
PLATFORMS = {
    "youtube", "tiktok", "instagram", "facebook", "threads", "x", "pinterest",
    "reddit", "medium", "substack", "tumblr", "linkedin", "mastodon", "bluesky",
    "dailymotion", "rumble", "patreon", "kofi", "telegram", "discord",
}
FORMATS = {
    "youtube": "short", "tiktok": "short_video", "instagram": "reel",
    "facebook": "reel", "threads": "thread", "x": "post", "pinterest": "pin",
    "reddit": "post", "medium": "article", "substack": "newsletter",
    "tumblr": "post", "linkedin": "post", "mastodon": "post", "bluesky": "post",
    "dailymotion": "video", "rumble": "video", "patreon": "member_post",
    "kofi": "support_post", "telegram": "channel_post", "discord": "announcement",
}
HOOKS_EN = (
    "This {topic} detail changes the whole story",
    "Why does {topic} still puzzle experts?",
    "The hidden clue inside {topic}",
    "What most people miss about {topic}",
)
HOOKS_AR = (
    "تفصيل في {topic} يغيّر القصة كاملة",
    "لماذا ما زال {topic} يحيّر الخبراء؟",
    "الدليل الخفي داخل {topic}",
    "ما يفوته معظم الناس عن {topic}",
)


class GrowthError(ValueError):
    pass


def _clean(value: object, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _num(value: object, *, lo: float = 0, hi: float = 100) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise GrowthError("numeric field required") from exc
    if not math.isfinite(number):
        raise GrowthError("numeric field must be finite")
    return max(lo, min(hi, number))


def _reject_secrets(row: dict) -> None:
    for key in row:
        if str(key).casefold() in SECRET_KEYS or any(s in str(key).casefold() for s in SECRET_KEYS):
            raise GrowthError(f"secret field rejected: {key}")


def _fingerprint(*parts: object) -> str:
    raw = "|".join(_clean(p, 500).casefold() for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _parse_dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = _clean(value, 80)
    if not text:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise GrowthError(f"invalid datetime: {text}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def score_signal(row: dict, *, now: datetime | None = None) -> float:
    """0-100: momentum + relevance + freshness - competition."""
    now = now or datetime.now(timezone.utc)
    momentum = _num(row.get("momentum", 50))
    relevance = _num(row.get("relevance", 50))
    competition = _num(row.get("competition", 50))
    age_hours = max(0.0, (now - _parse_dt(row.get("observed_at"))).total_seconds() / 3600)
    freshness = 100 * math.exp(-age_hours / 72)  # 3-day half-life-ish decay
    score = 0.38 * momentum + 0.34 * relevance + 0.18 * freshness + 0.10 * (100 - competition)
    return round(max(0.0, min(100.0, score)), 2)


class GrowthEngine:
    def __init__(self, queue: Queue):
        self.q = queue

    def ingest_trends(self, rows: list[dict], *, now: datetime | None = None) -> dict:
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
            raise GrowthError("trends must be a list of 1-500 rows")
        inserted = updated = 0
        with self.q.connect() as db:
            for row in rows:
                if not isinstance(row, dict):
                    raise GrowthError("trend row must be an object")
                _reject_secrets(row)
                topic = _clean(row.get("topic"), 180)
                if len(topic) < 3:
                    raise GrowthError("trend topic is required")
                source = _clean(row.get("source") or "operator", 80)
                pillar = _clean(row.get("pillar") or "general", 80)
                keywords = [_clean(k, 60) for k in row.get("keywords", []) if _clean(k, 60)][:12] \
                    if isinstance(row.get("keywords", []), list) else []
                observed = _parse_dt(row.get("observed_at"))
                score = score_signal(row, now=now)
                fp = _fingerprint(source, topic)
                exists = db.execute(
                    "SELECT 1 FROM trend_signals WHERE fingerprint=?", (fp,)).fetchone()
                db.execute(
                    """INSERT INTO trend_signals(fingerprint,topic,source,pillar,keywords,
                       momentum,relevance,competition,score,observed_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(fingerprint) DO UPDATE SET pillar=excluded.pillar,
                       keywords=excluded.keywords,momentum=excluded.momentum,
                       relevance=excluded.relevance,competition=excluded.competition,
                       score=excluded.score,observed_at=excluded.observed_at,
                       updated_at=CURRENT_TIMESTAMP""",
                    (fp, topic, source, pillar, json.dumps(keywords, ensure_ascii=False),
                     _num(row.get("momentum", 50)), _num(row.get("relevance", 50)),
                     _num(row.get("competition", 50)), score, observed.isoformat()))
                updated += bool(exists)
                inserted += not exists
        return {"inserted": inserted, "updated": updated, "top": self.top_trends(5)}

    def top_trends(self, limit: int = 20) -> list[dict]:
        with self.q.connect() as db:
            rows = db.execute(
                "SELECT * FROM trend_signals ORDER BY score DESC,observed_at DESC LIMIT ?",
                (max(1, min(limit, 100)),)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["keywords"] = json.loads(item["keywords"] or "[]")
            out.append(item)
        return out

    def ingest_analytics(self, rows: list[dict]) -> dict:
        if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
            raise GrowthError("analytics must be a list of 1-1000 rows")
        inserted = 0
        with self.q.connect() as db:
            for row in rows:
                if not isinstance(row, dict):
                    raise GrowthError("analytics row must be an object")
                _reject_secrets(row)
                platform = _clean(row.get("platform"), 40).casefold()
                if platform not in PLATFORMS:
                    raise GrowthError(f"unsupported platform: {platform}")
                views = _num(row.get("views", 0), hi=10**12)
                engagements = _num(row.get("engagements", 0), hi=10**12)
                watch = _num(row.get("watch_minutes", 0), hi=10**12)
                followers = _num(row.get("followers_gained", 0), hi=10**9)
                ctr = _num(row.get("ctr", 0))
                retention = _num(row.get("retention", 0))
                # Log-scaled reward prevents one viral outlier owning the plan.
                reward = round(
                    math.log1p(views) * 8 + math.log1p(engagements) * 10
                    + math.log1p(watch) * 6 + math.log1p(followers) * 12
                    + ctr * 0.5 + retention * 0.5, 2)
                published = _parse_dt(row.get("published_at"))
                fp = _fingerprint(platform, row.get("post_url") or row.get("title"),
                                  published.isoformat())
                cur = db.execute(
                    """INSERT OR IGNORE INTO performance_events
                       (fingerprint,platform,pillar,format,hour,views,engagements,
                        watch_minutes,followers_gained,ctr,retention,reward,published_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (fp, platform, _clean(row.get("pillar") or "general", 80),
                     _clean(row.get("format") or FORMATS[platform], 60), published.hour,
                     views, engagements, watch, followers, ctr, retention, reward,
                     published.isoformat()))
                inserted += bool(cur.rowcount)
        return {"inserted": inserted, "weights": self.weights()}

    def weights(self) -> dict:
        def grouped(column: str) -> dict[str, float]:
            with self.q.connect() as db:
                rows = db.execute(
                    f"SELECT {column} AS k, AVG(reward) AS r, COUNT(*) AS n "
                    f"FROM performance_events GROUP BY {column}").fetchall()
            if not rows:
                return {}
            peak = max(float(r["r"]) for r in rows) or 1
            # Shrink small samples toward neutral 0.5.
            return {str(r["k"]): round((float(r["r"]) / peak) * (r["n"] / (r["n"] + 3))
                                       + 0.5 * (3 / (r["n"] + 3)), 3) for r in rows}
        return {"platform": grouped("platform"), "pillar": grouped("pillar"),
                "format": grouped("format"), "hour": grouped("hour")}

    def plan_queue(self, *, brand: str, platforms: list[str], pillars: list[str],
                   timezone_name: str = "Africa/Tunis", start: date | None = None,
                   days: int = 7, per_day: int = 3, base_hour: int = 18) -> dict:
        platforms = [p.casefold() for p in platforms if p.casefold() in PLATFORMS]
        pillars = [_clean(p, 80) for p in pillars if _clean(p, 80)] or ["general"]
        if not platforms or not 1 <= days <= 31 or not 1 <= per_day <= 8:
            raise GrowthError("platforms, days 1-31 and per_day 1-8 required")
        tz = ZoneInfo(timezone_name)
        start = start or (datetime.now(tz).date() + timedelta(days=1))
        trends = self.top_trends(50)
        weights = self.weights()
        # Rank platforms/pillars by learned performance, stable for ties.
        platforms.sort(key=lambda p: -weights["platform"].get(p, 0.5))
        best_hour = base_hour
        if weights["hour"]:
            best_hour = int(max(weights["hour"], key=lambda h: weights["hour"][h]))
        created = skipped = 0
        items = []
        with self.q.connect() as db:
            for offset in range(days):
                for slot in range(per_day):
                    idx = offset * per_day + slot
                    platform = platforms[idx % len(platforms)]
                    trend = trends[idx % len(trends)] if trends and idx % 3 != 2 else None
                    pillar = trend["pillar"] if trend else pillars[idx % len(pillars)]
                    topic = trend["topic"] if trend else pillar
                    keywords = trend["keywords"] if trend else [pillar, brand]
                    hook_en = HOOKS_EN[idx % len(HOOKS_EN)].format(topic=topic)
                    hook_ar = HOOKS_AR[idx % len(HOOKS_AR)].format(topic=topic)
                    hashtags = []
                    for kw in [*keywords, pillar, brand]:
                        tag = "#" + re.sub(r"[^\w\u0600-\u06FF]", "", kw, flags=re.UNICODE)
                        if len(tag) > 1 and tag not in hashtags:
                            hashtags.append(tag)
                    day = start + timedelta(days=offset)
                    # Stagger platforms; never blast every account at once.
                    moment = datetime.combine(
                        day, time(best_hour, (slot * 17 + idx % 5 * 3) % 60), tzinfo=tz)
                    caption_en = f"{hook_en}. Follow {brand} for the full story. What should we explore next?"
                    caption_ar = f"{hook_ar}. تابع {brand} للقصة الكاملة. ما الموضوع التالي؟"
                    score = round((trend["score"] if trend else 45)
                                  * (0.7 + 0.6 * weights["pillar"].get(pillar, 0.5)), 2)
                    fp = _fingerprint(day.isoformat(), platform, topic, slot)
                    cur = db.execute(
                        """INSERT OR IGNORE INTO content_queue
                           (fingerprint,platform,format,pillar,topic,title,caption_en,
                            caption_ar,hashtags,scheduled_at,timezone,score,status)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'draft')""",
                        (fp, platform, FORMATS[platform], pillar, topic, hook_en[:100],
                         caption_en[:1000], caption_ar[:1000],
                         json.dumps(hashtags[:8], ensure_ascii=False),
                         moment.isoformat(), timezone_name, score))
                    created += bool(cur.rowcount)
                    skipped += not cur.rowcount
                    items.append({"platform": platform, "topic": topic, "pillar": pillar,
                                  "scheduled_at": moment.isoformat(), "score": score,
                                  "title": hook_en[:100]})
        return {"created": created, "skipped_duplicates": skipped,
                "best_hour": best_hour, "weights": weights, "items": items}

    def queue(self, *, status: str = "draft", limit: int = 100) -> list[dict]:
        with self.q.connect() as db:
            rows = db.execute(
                "SELECT * FROM content_queue WHERE status=? ORDER BY scheduled_at,id LIMIT ?",
                (status, max(1, min(limit, 500)))).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["hashtags"] = json.loads(item["hashtags"] or "[]")
            out.append(item)
        return out

    def due(self, *, now: datetime | None = None, limit: int = 20) -> list[dict]:
        now = now or datetime.now(timezone.utc)
        return [item for item in self.queue(limit=500)
                if _parse_dt(item["scheduled_at"]) <= now][:limit]

    def mark(self, item_id: int, status: str) -> bool:
        if status not in {"draft", "ready", "published", "skipped"}:
            raise GrowthError("invalid queue status")
        with self.q.connect() as db:
            return bool(db.execute(
                "UPDATE content_queue SET status=? WHERE id=?", (status, item_id)).rowcount)
