# Social Pilot

A unified, self-hosted social publishing application for YouTube, Facebook Pages, TikTok, Mastodon and Bluesky.

Social Pilot combines:

- Gmail IMAP intake with strict JSON/CSV job manifests; no Google Cloud project or Gmail API required
- A durable SQLite queue with explicit review states
- A bilingual loopback-only Flask dashboard
- Gmail mailbox search and text-only inspection over encrypted IMAP
- Browser publishing through the vendored Social Publish MCP engine
- Mastodon video publishing through its documented REST API
- Bluesky video posts through official AT Protocol XRPC endpoints
- Bounded adaptive waits, visible-control discovery and page-state failure analysis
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

Gmail connects directly over IMAP SSL using an app password entered locally; no Google Cloud project or Gmail API setup is required. See the [dashboard guide](docs/DASHBOARD.md) for account requirements. The optional YouTube channel-branding workflow remains a separate YouTube Data API integration.

Optional: install and register the free Cloudflare WARP client, then set `SOCIAL_PILOT_VPN=warp` to have Social Pilot connect and monitor it automatically. This uses the device-wide WARP tunnel (not app-only routing), does not rotate IPs, and is not an anonymity guarantee. See the [VPN setup notes](docs/DASHBOARD.md#optional-vpn).

Live publishing is disabled unless `SOCIAL_PILOT_LIVE=1`, `SOCIAL_PILOT_LIVE_AFTER` is set, and the exact platform targets are pinned. Browser publishing still depends on the platform sessions and Chrome extension prepared by the application. Mastodon requires an HTTPS instance, a scoped access token and the account ID. Bluesky requires the service origin, handle/email, an app password and the account DID; the connector verifies the account before publishing.

## REST API

All API routes are local and require the dashboard owner session:

- `GET /api/v1/status`
- `GET /api/v1/jobs`
- `GET /api/v1/platforms`
- `GET /api/v1/accounts`
- `GET /api/v1/gmail/status`, `/labels`, `/messages`, `/messages/{id}`
- `POST /api/v1/validate`
- `POST /api/v1/jobs/{id}/dismiss`

`POST /api/v1/validate` accepts `{"jobs":[...]}` and performs the same job validation used by the publishing engine.

The dashboard's **Social accounts** section stores account labels and destination IDs locally (not passwords). Use the generated account ID in a job's `"account"` field to select a registered destination, for example `"account":"a1b2c3d4e5f6"`. The worker confirms the currently signed-in or API-authenticated account matches before posting. Browser-connected platforms need the matching account signed into the publishing Chrome profile; Mastodon and Bluesky also need their single currently configured API credential to match the selected identity.

Mastodon publishing uses the instance API, not browser selectors. Create a token on your chosen instance with `read:accounts`, `write:media` and `write:statuses`; keep it in `SOCIAL_PILOT_MASTODON_ACCESS_TOKEN`, never in a manifest. Posts are pinned to the configured account and ambiguous writes go to review without automatic retry.

Bluesky publishing uses the official `app.bsky.video.uploadVideo`, `app.bsky.video.getJobStatus` and `com.atproto.repo.createRecord` XRPC methods. Create an app password in Bluesky settings and configure it locally; scheduled Bluesky posts are rejected because this connector does not claim native scheduling support.

## LLM health check

Run `social-pilot doctor` before using the niche advisor or SEO drafts. It sends one short chat completion and never prints the API key:

```text
$ social-pilot doctor
LLM probe: reachable=yes host=api.openai.com model=gpt-4o-mini latency_ms=184
LLM probe: reachable=no host=api.openai.com model=gpt-4o-mini latency_ms=51 next_action=check SOCIAL_PILOT_LLM_API_KEY
```

### فحص اتصال مزوّد الذكاء الاصطناعي

شغّل `social-pilot doctor` قبل استخدام مستشار المجال أو مسودات تحسين محركات البحث. يرسل الأمر طلبًا قصيرًا واحدًا للتحقق من الاتصال، ولا يعرض مفتاح API:

```text
$ social-pilot doctor
LLM probe: reachable=yes host=api.openai.com model=gpt-4o-mini latency_ms=184
LLM probe: reachable=no host=api.openai.com model=gpt-4o-mini latency_ms=51 next_action=check SOCIAL_PILOT_LLM_API_KEY
```

## License

MIT. The publishing engine and Chrome integration remain attributed to the upstream MIT project.
