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
