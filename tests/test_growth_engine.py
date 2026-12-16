from datetime import date, datetime, timezone

import pytest

from social_pilot.growth_engine import GrowthEngine, GrowthError, score_signal
from social_pilot.queue import Queue

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def engine(tmp_path):
    return GrowthEngine(Queue(tmp_path))


def test_trend_scoring_fresh_relevant_low_competition_wins(tmp_path):
    fresh = {"topic": "Derinkuyu ventilation", "momentum": 90, "relevance": 95,
             "competition": 20, "observed_at": NOW.isoformat()}
    stale = {**fresh, "topic": "Old topic", "observed_at": "2026-11-01T12:00:00+00:00"}
    assert score_signal(fresh, now=NOW) > score_signal(stale, now=NOW)
    result = engine(tmp_path).ingest_trends([
        {**fresh, "source": "operator", "pillar": "underground cities",
         "keywords": ["Derinkuyu", "ancient engineering"]},
        {**stale, "source": "operator", "pillar": "general"},
    ], now=NOW)
    assert result["inserted"] == 2
    assert result["top"][0]["topic"] == "Derinkuyu ventilation"


def test_trend_ingest_is_idempotent_and_rejects_secrets(tmp_path):
    eng = engine(tmp_path)
    row = {"topic": "Roman aqueducts", "source": "export", "momentum": 70,
           "relevance": 80, "competition": 40, "observed_at": NOW.isoformat()}
    assert eng.ingest_trends([row], now=NOW)["inserted"] == 1
    assert eng.ingest_trends([{**row, "momentum": 99}], now=NOW)["updated"] == 1
    assert len(eng.top_trends()) == 1
    with pytest.raises(GrowthError, match="secret"):
        eng.ingest_trends([{**row, "api_key": "x"}])


def test_analytics_weights_learn_platform_pillar_and_hour(tmp_path):
    eng = engine(tmp_path)
    rows = []
    for i in range(6):
        rows.append({"platform": "youtube", "pillar": "underground cities",
                     "format": "short", "title": f"hit {i}", "views": 10000,
                     "engagements": 800, "watch_minutes": 3000,
                     "followers_gained": 50, "ctr": 9, "retention": 75,
                     "published_at": f"2026-12-{10+i:02d}T18:30:00+01:00"})
        rows.append({"platform": "x", "pillar": "general", "format": "post",
                     "title": f"miss {i}", "views": 20, "engagements": 1,
                     "published_at": f"2026-12-{10+i:02d}T09:00:00+01:00"})
    result = eng.ingest_analytics(rows)
    assert result["inserted"] == 12
    assert eng.ingest_analytics(rows)["inserted"] == 0  # dedupe
    weights = result["weights"]
    assert weights["platform"]["youtube"] > weights["platform"]["x"]
    assert weights["pillar"]["underground cities"] > weights["pillar"]["general"]
    assert weights["hour"]["18"] > weights["hour"]["9"]


def test_plan_queue_staggers_cross_posts_and_is_idempotent(tmp_path):
    eng = engine(tmp_path)
    eng.ingest_trends([{"topic": "Derinkuyu ventilation shaft", "source": "operator",
                        "pillar": "underground cities", "keywords": ["Derinkuyu"],
                        "momentum": 95, "relevance": 98, "competition": 25,
                        "observed_at": NOW.isoformat()}], now=NOW)
    eng.ingest_analytics([{"platform": "youtube", "pillar": "underground cities",
                           "title": "hit", "views": 5000, "engagements": 400,
                           "published_at": "2026-12-15T18:30:00+01:00"}] * 1)
    plan = eng.plan_queue(
        brand="STONE & SIGNAL", platforms=["youtube", "tiktok", "instagram", "x"],
        pillars=["underground cities", "ancient engineering"],
        start=date(2026, 12, 17), days=7, per_day=3)
    assert plan["created"] == 21 and plan["best_hour"] == 18
    queue = eng.queue()
    assert len(queue) == 21
    assert len({item["scheduled_at"] for item in queue}) == 21  # staggered
    assert all(item["caption_ar"] and item["hashtags"] for item in queue)
    again = eng.plan_queue(
        brand="STONE & SIGNAL", platforms=["youtube", "tiktok", "instagram", "x"],
        pillars=["underground cities", "ancient engineering"],
        start=date(2026, 12, 17), days=7, per_day=3)
    assert again["created"] == 0 and again["skipped_duplicates"] == 21
    assert eng.mark(queue[0]["id"], "ready")
    assert eng.due(now=datetime(2027, 1, 1, tzinfo=timezone.utc))
