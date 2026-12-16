# Growth engine: trends, analytics feedback, cross-post queue

Maximum legitimate automation without pretending platforms allow unattended
account creation or engagement. No scraping, CAPTCHA bypass, fake engagement,
credential storage, or ranking guarantees.

## Import trend signals (operator export / official API / research notes)

```bash
social-pilot growth ingest-trends trends.json
```

```json
[{"topic":"Derinkuyu ventilation shaft","source":"operator-research",
  "pillar":"underground cities","keywords":["Derinkuyu","ancient engineering"],
  "momentum":95,"relevance":98,"competition":25,
  "observed_at":"2026-12-16T12:00:00+00:00"}]
```

Score = momentum + relevance + freshness decay − competition. Re-importing the
same source/topic updates it instead of duplicating.

## Import analytics (platform exports / official APIs)

```bash
social-pilot growth ingest-analytics analytics.json
social-pilot growth weights
```

Rows: `platform,pillar,format,title|post_url,views,engagements,watch_minutes,
followers_gained,ctr,retention,published_at`. Reward is log-scaled so one viral
outlier cannot own the plan; small samples shrink toward neutral. Learned
weights cover platform, pillar, format and publish hour.

## Plan the queue

```bash
social-pilot growth plan --brand "STONE & SIGNAL" \
  --platforms youtube,tiktok,instagram,facebook,threads,x,pinterest,reddit,medium,substack,tumblr,linkedin,mastodon,bluesky \
  --pillars "underground cities,ancient engineering,archaeology mysteries" \
  --timezone Africa/Tunis --days 7 --per-day 3
social-pilot growth queue
social-pilot growth due
```

The planner mixes top trend topics with evergreen pillars, writes EN/AR hooks
with a question CTA and hashtags, ranks platforms by learned performance,
uses the best learned hour, and staggers every post instead of blasting all
accounts at once. Planning is idempotent. Items stay `draft` until the existing
publishing gates/review promote them; this engine never publishes by itself.
