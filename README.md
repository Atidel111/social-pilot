# Social Pilot

A unified, self-hosted social publishing application for YouTube, Facebook Pages, TikTok, Mastodon and Bluesky.

Social Pilot combines:

- Gmail intake with strict JSON/CSV job manifests
- A durable SQLite queue with explicit review states
- A bilingual loopback-only Flask dashboard
- Browser publishing through the vendored Social Publish MCP engine
- Mastodon video publishing through its documented REST API
- Bluesky video posts through official AT Protocol XRPC endpoints
- Local REST API endpoints for status, jobs, platform configuration and validation
- Brand, niche, SEO and YouTube channel setup workflows

## Start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
social-pilot web
```

Open `http://127.0.0.1:7860`.

Live publishing is disabled unless `SOCIAL_PILOT_LIVE=1`, `SOCIAL_PILOT_LIVE_AFTER` is set, and the exact platform targets are pinned. Browser publishing still depends on the platform sessions and Chrome extension prepared by the application. Mastodon requires an HTTPS instance, a scoped access token and the account ID. Bluesky requires the service origin, handle/email, an app password and the account DID; the connector verifies the account before publishing.

## REST API

All API routes are local and require the dashboard owner session:

- `GET /api/v1/status`
- `GET /api/v1/jobs`
- `GET /api/v1/platforms`
- `POST /api/v1/validate`
- `POST /api/v1/jobs/{id}/dismiss`

`POST /api/v1/validate` accepts `{"jobs":[...]}` and performs the same job validation used by the publishing engine.

Mastodon publishing uses the instance API, not browser selectors. Create a token on your chosen instance with `read:accounts`, `write:media` and `write:statuses`; keep it in `SOCIAL_PILOT_MASTODON_ACCESS_TOKEN`, never in a manifest. Posts are pinned to the configured account and ambiguous writes go to review without automatic retry.

Bluesky publishing uses the official `app.bsky.video.uploadVideo`, `app.bsky.video.getJobStatus` and `com.atproto.repo.createRecord` XRPC methods. Create an app password in Bluesky settings and configure it locally; scheduled Bluesky posts are rejected because this connector does not claim native scheduling support.

## License

MIT. The publishing engine and Chrome integration remain attributed to the upstream MIT project.
