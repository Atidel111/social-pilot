# Social Pilot

A unified, self-hosted social publishing application for YouTube, Facebook Pages and TikTok.

Social Pilot combines:

- Gmail intake with strict JSON/CSV job manifests
- A durable SQLite queue with explicit review states
- A bilingual loopback-only Flask dashboard
- Browser publishing through the vendored Social Publish MCP engine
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

Live publishing is disabled unless `SOCIAL_PILOT_LIVE=1`, `SOCIAL_PILOT_LIVE_AFTER` is set, and the exact platform targets are pinned. Browser publishing still depends on the platform sessions and Chrome extension prepared by the application.

## REST API

All API routes are local and require the dashboard owner session:

- `GET /api/v1/status`
- `GET /api/v1/jobs`
- `GET /api/v1/platforms`
- `POST /api/v1/validate`
- `POST /api/v1/jobs/{id}/dismiss`

`POST /api/v1/validate` accepts `{"jobs":[...]}` and performs the same job validation used by the publishing engine.

## License

MIT. The publishing engine and Chrome integration remain attributed to the upstream MIT project.
