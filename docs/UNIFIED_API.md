# Unified Local API

The Social Pilot API is a loopback-only control surface. It uses the same signed-in owner session as the dashboard.

## Status

```http
GET /api/v1/status
```

Returns live mode, pinned targets and queue data.

## Jobs

```http
GET /api/v1/jobs
POST /api/v1/jobs/42/dismiss
GET /api/v1/accounts
```

Dismissal is allowed only for `running` or `review` jobs. Dismissed jobs are not retried.

## Platforms

```http
GET /api/v1/platforms
```

## Validate

```http
POST /api/v1/validate
Content-Type: application/json

{"jobs":[{"video":"example.mp4","platform":"youtube","title":"Title","caption":"Caption","options":{"visibility":"public"}}]}
```

The response contains `valid` and a list of `problems`.

## Gmail mailbox

All Gmail endpoints require the signed-in dashboard owner session and a valid local Gmail app password for IMAP over TLS. Search uses Gmail query syntax, is limited to 50 results per page, and defaults to `in:inbox newer_than:30d` when `q` is omitted or empty. Message responses include bounded headers, plain-text body and attachment metadata; attachment bytes and HTML bodies are never returned. Gmail Cloud API enablement and OAuth credentials are not required.

```http
GET /api/v1/gmail/status
GET /api/v1/gmail/labels
GET /api/v1/gmail/messages?q=in%3Ainbox&limit=20&page_token=...
GET /api/v1/gmail/messages/{message_id}
```

`limit` must be between 1 and 50. Supply the returned `next_page_token` as `page_token` for the next page. App passwords are never included in responses. The Gmail page and these endpoints only perform reads; the existing optional receipt workflow sends mail over SMTP when `SOCIAL_PILOT_REPLY=1`.

## Selecting a registered account in a job

Register a platform account in the dashboard and use its generated ID in the manifest:

```json
{"video":"clip.mp4","platform":"youtube","account":"a1b2c3d4e5f6","title":"A title","caption":"Description","options":{"visibility":"public"}}
```

The account ID is a local registry key, not a platform password or token. The matching account must already be signed in to the publishing Chrome profile, or be the identity for the locally configured Mastodon/Bluesky API credentials. The worker pins the target when the job enters the queue and waits if the signed-in identity does not match.

Mastodon jobs use `"platform":"mastodon"` with a local video path and caption. Configure the instance origin, scoped access token and numeric account ID through the three `SOCIAL_PILOT_MASTODON_*` environment variables. Mastodon publishing uses the instance API; it does not simulate browser activity or bypass instance policies.

Bluesky jobs use `"platform":"bluesky"` with an MP4 video, caption and optional tags (up to 8). Configure the service origin, identifier, app password and pinned DID through `SOCIAL_PILOT_BLUESKY_*`. Scheduled posts are rejected; the connector waits for Bluesky's video processing job before creating the post record.

## Intelligence analysis

```http
POST /api/v1/intelligence/analyze
GET /api/v1/intelligence/history
POST /api/v1/intelligence/buttons
```

The analysis endpoint accepts a bounded page snapshot (`url`, `title`, `readyState`, `body`, `controls`) and returns the detected state, confidence and safe recommended actions. The optional configured LLM may enrich classification but cannot submit credentials, click controls or authorize retries after uncertain writes.

## Platform provisioning

```http
GET  /api/v1/platform-settings
PUT  /api/v1/platform-settings
GET  /api/v1/provisioning
GET  /api/v1/provisioning/{platform}
POST /api/v1/provisioning/generate
POST /api/v1/provisioning/{platform}/action
POST /api/v1/provisioning/{platform}/code
GET  /api/v1/provisioning/export
POST /api/v1/provisioning/import
POST /api/v1/provisioning/bulk-start
GET  /api/v1/automation/plan
GET  /api/v1/automation/status
POST /api/v1/automation/wizard
POST /api/v1/automation/start
POST /api/v1/automation/resume
POST /api/v1/automation/retry-due
```

Settings carry the registered Gmail identity, brand, niche, languages, persona,
timezone, schedule, monetization goal, AI provider/model and enabled platforms.
Passwords, API keys and dates of birth are rejected; `ai.secret_ref` names an
environment variable only. Actions are `transition`, `mark_existing`,
`record_identity`, `confirm_human`, `retry`, `task`, and the browser-assisted
runner actions `run_start`, `run_advance`, `run_pause`, `run_confirm` and
`run_retry` (with `driver: manual|extension`). Provisioning reads include the
latest run, its steps and current checkpoint. The `code` endpoint requires
`{"confirm": true}` and returns a recent Gmail verification code from the
platform's official sender domains once; it is never stored or logged. `GET /api/v1/provisioning` also returns group membership, a status summary with upcoming retries, and registry completeness problems. Export/import move secret-free provisioning state (secrets in an import are rejected); bulk-start starts/resumes runs for all enabled platforms, each still pausing at owner checkpoints. See
[Platform provisioning](PLATFORM_PROVISIONING.md).

Automation API: `wizard` takes one JSON entry `{settings, preset, vault,
start, confirm_autofill}` (preset `video|community|monetization|all`; vault
saved encrypted only, PAN/CVV rejected), validates everything and returns
readiness + plan; `start` runs all enabled platforms sequentially pausing
only at owner checkpoints; `resume` confirms one checkpoint and continues;
`retry-due` retries due blocked platforms respecting backoff, max attempts
and quiet hours; `status` returns % ready, checkpoint queue, estimated
human actions and notifications. Gmail code auto-fetch+fill happens only
with explicit `automation.gmail_code_opt_in` (official senders/domains,
never stored).

Vault API: `GET|PUT /api/v1/vault`, `POST /api/v1/vault/{unlock,lock,reveal,regenerate,fill,payment-checkpoint}`; reveal/regenerate/fill require `{"confirm": true}`; PAN/CVV input is rejected; card metadata is brand/last4/expiry only.
