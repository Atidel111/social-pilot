# Platform provisioning

Social Pilot can prepare and track a brand presence on YouTube, Facebook Pages,
Instagram, Threads, TikTok, Pinterest, X, Mastodon and Bluesky from one set of
operator settings. It does **not** unattended-create accounts, and it never
collects platform passwords.

## Why Gmail alone is not enough

Registering a Gmail address in Social Pilot proves mailbox ownership for local
intake; it does not authorize creating accounts elsewhere. Most platforms
require the account owner at trust checkpoints and prohibit automated sign-up:

- a password entered by the owner through a secure flow,
- CAPTCHA or other bot checks,
- email/SMS verification codes or phone verification,
- date-of-birth entry on the platform itself,
- identity, tax and payment setup before monetization payouts.

Social Pilot therefore implements **maximum safe automation**: settings,
AI/deterministic brand and profile generation, handle candidates checked
against platform rules, a development checklist per platform, a 30-day
cross-posting calendar, an existing-account registry that refuses duplicates,
a resumable state machine with retry backoff, and a secret-free audit log.
The owner completes only the checkpoints above, on the platform's own pages.

There is no CAPTCHA bypass, fake engagement, credential stuffing, or automated
sign-up contrary to platform terms. If a platform soft-blocks sign-up (for
example TikTok code resend or X final-step errors), mark it `blocked`, record
the exact message, and retry after the scheduled backoff instead of hammering
the form.

## Settings

Open **Provisioning** in the local dashboard, or use the REST API / CLI.
Settings include the registered Gmail identity, brand name/hint, niche,
audience, languages, fixed persona (name, description, voice, catchphrase),
timezone, posting schedule, monetization goal, AI provider/model, and enabled
platforms.

Secrets are never stored in settings or SQLite:

- AI API keys stay in environment variables. Settings store only
  `ai.secret_ref`, the *name* of the variable (default
  `SOCIAL_PILOT_LLM_API_KEY`).
- Platform passwords and app passwords are never accepted by provisioning.
- Dates of birth are rejected and never persisted; enter them only on the
  platform's own sign-up page when it asks. A legacy `birthdate` value in old
  dashboard settings is scrubbed automatically.

## Workflow

1. Save operator settings.
2. **Generate profiles + 30-day calendar.** With
   `SOCIAL_PILOT_LLM_PROVIDER=openai-compatible`, the configured AI provider
   proposes pillars, keywords, bios and captions; every field is re-validated
   and clipped locally. Without a provider, a deterministic fallback generates
   the same structure offline. Handle availability is always
   `unverified_confirm_on_platform` until checked on the platform.
3. For each platform, first check whether an account already exists for the
   Gmail address. If it does, **Record existing account** and reuse/convert
   it; Social Pilot refuses to record a second, different handle afterwards.
4. Open the official sign-up/setup link, complete owner-only checkpoints, then
   record the created handle/URL and work through the development checklist
   (picture, banner, bio/link/category, boards/playlists/highlights, pinned
   introduction, cross-links, monetization review). Each task is marked
   `api`, `guided`, or `human`.
5. Track status per platform: `not_started`, `checking_existing`,
   `needs_human_verification`, `creating`, `profile_setup`, `ready`,
   `blocked`, `failed`. Illegal transitions are rejected; blocked/failed
   platforms get exponential retry backoff.

## CLI

```bash
social-pilot provision settings
social-pilot provision set-settings settings.json
social-pilot provision generate
social-pilot provision list
social-pilot provision calendar
social-pilot provision mark-existing pinterest stoneandsignaldocs --url https://www.pinterest.com/stoneandsignaldocs/
social-pilot provision record instagram stoneandsignaldocs --url https://www.instagram.com/stoneandsignaldocs/
social-pilot provision retry tiktok
```

## REST API

All routes require the signed-in dashboard owner session.

```http
GET  /api/v1/platform-settings
PUT  /api/v1/platform-settings
GET  /api/v1/provisioning
GET  /api/v1/provisioning/{platform}
POST /api/v1/provisioning/generate
POST /api/v1/provisioning/{platform}/action
```

Action bodies: `{"action":"transition","status":"blocked","blocker_detail":"..."}`,
`{"action":"mark_existing","handle":"...","profile_url":"https://..."}`,
`{"action":"record_identity",...}`, `{"action":"confirm_human"}`,
`{"action":"retry"}`, `{"action":"task","task_key":"boards","done":true}`.

## Monetization honesty

Provisioning prepares profiles; it does not guarantee ranking, followers,
watch time, monetization approval, or revenue. Eligibility, review, identity,
tax, payment thresholds and country availability are decided by each platform
and completed by the owner. Keep titles/thumbnails honest, disclose
AI/altered content where required, and use only original or licensed media.

## Automatic provisioning runner (browser-assisted)

This mirrors how the reference brand accounts were actually created: the
runner opens the official sign-up page, prefills the non-secret brand fields
(name, handle candidate, bio, link, registered Gmail), pauses while the
owner enters the password / solves CAPTCHA / enters the email or SMS code /
enters date of birth / completes phone or identity checks, optionally fetches
the emailed code from the registered Gmail, then verifies the profile and
moves to profile setup. Fully unattended creation is blocked by the
platforms themselves and their terms; the checkpoints above are the only
human moments.

Per platform the ordered steps are: `check_existing` → `open_signup` →
`prefill` → owner checkpoints (platform-specific) → `verify_profile` →
`profile_setup`. Run/step state persists in SQLite (`provisioning_runs`,
`provisioning_run_steps`) with a secret-free audit log. If an account already
exists for the Gmail/handle, creation steps are skipped and the existing
account is recorded — never duplicated. If a platform soft-blocks sign-up
(generic error, code-resend refusal), the run stops, records the exact
message, and schedules a retry with exponential backoff.

### Drivers

- `manual` (default): no browser control. The dashboard/CLI shows the
  official URL and the exact values to paste; you confirm each checkpoint.
- `extension`: drives your own Chrome through the existing Social Publish
  MCP extension bridge. It opens the official page in a visible tab,
  prefills only non-secret text fields (password/date/code/phone fields are
  never touched), detects existing-account/CAPTCHA/soft-block page states,
  and leaves the tab open for you. If the extension is not connected, the
  step blocks with setup instructions instead of failing the account.
  Select it per run (`--driver extension`) or with
  `SOCIAL_PILOT_PROVISION_DRIVER=extension`.

### Gmail verification codes

`provision code <platform> --confirm` (or
`POST /api/v1/provisioning/{platform}/code` with `{"confirm": true}`) searches
only the last day of inbox mail from that platform's official sender domains
(e.g. `account.tiktok.com`, `mail.instagram.com`), ignores every other
sender, requires the message to be at most 30 minutes old, and returns the
code once for immediate entry. The code is never logged, audited or stored.
Mastodon codes are instance-dependent and are read by the operator in Gmail.

### CLI

```bash
social-pilot provision run-start instagram --driver extension
social-pilot provision run-advance instagram --driver extension
social-pilot provision run-status instagram
social-pilot provision code instagram --confirm
social-pilot provision run-confirm instagram --handle stoneandsignaldocs \
  --url https://www.instagram.com/stoneandsignaldocs/
social-pilot provision run-pause instagram
social-pilot provision run-retry x --force
```

### REST API additions

```http
POST /api/v1/provisioning/{platform}/action
  {"action":"run_start","driver":"extension"}
  {"action":"run_advance","driver":"extension"}
  {"action":"run_pause"}
  {"action":"run_confirm","handle":"...","profile_url":"https://...","existing":false}
  {"action":"run_retry","force":false,"driver":"manual"}
POST /api/v1/provisioning/{platform}/code   {"confirm": true}
```

`GET /api/v1/provisioning` and `GET /api/v1/provisioning/{platform}` include
the latest run with its steps, current checkpoint and instructions.
