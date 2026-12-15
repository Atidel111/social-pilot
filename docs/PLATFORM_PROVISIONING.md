# Platform provisioning

Social Pilot can prepare and track a brand presence on 28 platforms (see the
catalogue at the end) from one set of operator settings. It does **not** unattended-create accounts, and it never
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

## Platform catalogue (28 platforms)

Every platform below is wired through settings, profile generation,
development checklist, browser-assisted runner, dashboard, API and CLI.
`entity` is what actually gets created (a Page/channel/server/publication
is not a second personal account). Monetization is always eligibility,
review, country and owner identity/tax/payment dependent — never promised.

| Platform | Group | Entity | Official sign-up | Owner checkpoints | Monetization |
|---|---|---|---|---|---|
| `youtube` YouTube | video | channel | https://www.youtube.com/create_channel | confirm, phone, identity | Partner Program thresholds + review, then owner AdSense identity/tax/payment. |
| `tiktok` TikTok | video | profile | https://www.tiktok.com/signup | dob, password, email_code, captcha | Creator Rewards only in eligible countries with follower/view thresholds. |
| `rumble` Rumble | video | channel | https://rumble.com/register.php | password, captcha, email_code, identity | Ad/licensing revenue after channel verification; identity, tax and payment setup by the owner; approval and rates are Rumble's decision. |
| `dailymotion` Dailymotion | video | channel | https://www.dailymotion.com/register | password, captcha, email_code | Partner monetization is eligibility/review based; owner completes identity, tax and payment details. |
| `vimeo` Vimeo | video | channel | https://vimeo.com/join | password, email_code | No general ad share; money comes from paid plans, rentals/OTT or client work. A paid plan purchase is always the owner's decision. |
| `twitch` Twitch | live | channel | https://www.twitch.tv/signup | dob, password, captcha, email_code, phone | Affiliate/Partner programs have follower/viewer/stream thresholds, then owner identity, tax and payment setup. |
| `kick` Kick | live | channel | https://kick.com/signup | password, captcha, email_code | Partner/affiliate revenue is eligibility based and paid only after owner identity, tax and payment setup. |
| `facebook` Facebook Page | social | page | https://www.facebook.com/pages/create | confirm, identity | Content Monetization is invite/eligibility based; owner identity/tax/payment. |
| `instagram` Instagram | social | profile | https://www.instagram.com/accounts/emailsignup/ | password, captcha, email_code | Gifts/subscriptions/badges are follower and country eligibility based. |
| `threads` Threads | social | profile | https://www.threads.com/ | confirm | No open direct payout program; funnel/community value. |
| `pinterest` Pinterest | social | business_profile | https://www.pinterest.com/business/create/ | dob, password | No general ad share; affiliate/brand traffic value. |
| `x` X | social | profile | https://x.com/i/flow/signup | password, captcha, phone | Ad revenue sharing needs Premium, verified followers and impression thresholds. |
| `snapchat` Snapchat | social | public_profile | https://accounts.snapchat.com/accounts/signup | dob, password, captcha, phone, sms_code | Spotlight/Public Profile monetization is eligibility/invite based with owner identity, tax and payment setup. |
| `tumblr` Tumblr | social | blog | https://www.tumblr.com/register | dob, password, captcha, email_code | Tips/Post+ style features are eligibility and country dependent; treat Tumblr mainly as discovery/community. |
| `mastodon` Mastodon | social | profile | https://joinmastodon.org/servers | confirm, password, email_code | No platform payout; donations/funnel value. |
| `bluesky` Bluesky | social | profile | https://bsky.app/ | password, email_code | No platform payout; funnel/community value. |
| `reddit` Reddit | community | profile | https://www.reddit.com/register/ | password, captcha, email_code | Contributor Program needs eligibility (country, karma, awards) and owner identity/payment setup; most communities forbid self-promo spam. |
| `telegram` Telegram Channel | community | channel | https://telegram.org/ | phone, sms_code, confirm | Channel ad revenue sharing needs a large subscriber base and an eligible country, paid via Telegram's system; not guaranteed. |
| `discord` Discord Server | community | server | https://discord.com/register | dob, password, captcha, email_code, confirm | Server Subscriptions need eligibility, an eligible country and owner identity/payment setup; most servers earn nothing directly. |
| `medium` Medium | publishing | publication | https://medium.com/m/signin | confirm, email_code | Partner Program needs an eligible country, membership rules and owner tax/payment setup; earnings depend on member reading time. |
| `substack` Substack | publishing | publication | https://substack.com/signup | email_code, confirm | Paid subscriptions via Stripe (eligible country, owner identity/tax/bank); Substack takes a revenue share. |
| `soundcloud` SoundCloud | audio | profile | https://soundcloud.com/signup | password, captcha, email_code | Premier monetization is eligibility based (original audio, rights, owner payment setup); upload only audio you own or licensed. |
| `spotify_podcasters` Spotify for Podcasters | audio | podcast_show | https://podcasters.spotify.com/ | confirm, email_code | Ads/subscriptions for shows are eligibility and country dependent; owner completes identity, tax and payment setup. |
| `patreon` Patreon | monetization | creator_page | https://www.patreon.com/signup | password, email_code | Memberships minus Patreon/payment fees; payout needs owner identity, tax forms and bank/payment details. |
| `kofi` Ko-fi | monetization | creator_page | https://ko-fi.com/account/register | password, email_code | Tips/memberships/shop via the owner's Stripe or PayPal; fees and country availability apply. |
| `linkedin` LinkedIn Page | business | page | https://www.linkedin.com/company/setup/new/ | confirm, captcha | No general creator ad share; value is leads, newsletter reach and sponsored work. Page ads are paid by the owner, never auto-bought. |
| `linktree` Linktree | business | link_page | https://linktr.ee/register | password, captcha, email_code | Commerce/affiliate features are eligibility based; mainly a hub linking every other profile. |
| `google_business` Google Business Profile | business | business_profile | https://business.google.com/create | confirm, phone, identity | No direct payout; value is local search/Maps discovery for a real business or service area. |

Gmail code fetching works only where the platform emails codes from official sender domains; Telegram (phone/app) and Mastodon (instance) codes are read by the owner. Discord invite URLs, Spotify show URLs and Google Business Maps URLs are recorded manually because they contain platform IDs, not handles.

Dashboard improvements: search/filter by text, group and status; status summary with upcoming retry times; bulk-start runs for all enabled platforms (each run still pauses at its own checkpoints); secret-free JSON export/import of provisioning state. CLI: `provision platforms [--check]`, `provision summary`, `provision export`, `provision import <file>`, `provision bulk-start`. API: `GET /api/v1/provisioning/export`, `POST /api/v1/provisioning/import`, `POST /api/v1/provisioning/bulk-start`.

## Encrypted owner vault (phone, address, passwords, card metadata)

Set `SOCIAL_PILOT_VAULT_PASSPHRASE` (12+ characters) in the environment; it is
never stored, logged or exported. The vault profile — phone (E.164), full
address, password choice, and payment metadata — is encrypted at rest with
AES-256-GCM (key via PBKDF2-HMAC-SHA256, 600k iterations); SQLite holds
ciphertext only and export/import never include vault data.

Password choice: `generate` creates a unique strong password per platform
(user-chosen length 12-64 and symbol policy; regeneration invalidates the old
one), or `user` stores your own password encrypted only. Auto-fill (extension
driver) fills password/phone/address **only on the platform's official signup
domain and only after explicit operator confirm** for that fill; values are
transient and never audited/logged. The manual driver uses copy-on-confirm
with auto-hide. CAPTCHA, SMS codes and identity checks remain human
checkpoints. Reveal/fill are rate-limited; the dashboard shows masked status
only; lock clears the in-memory key; a wrong passphrase fails closed.

**Bank card:** the full card number (PAN) and CVV are **never stored or
filled anywhere** (PCI/security). The vault keeps only brand, last 4 digits,
expiry month/year and cardholder name, so you can recognize which card to use.
PAN/CVV-like input is rejected in the dashboard, API, CLI and import. At a
payment checkpoint you type the full card directly on the platform/payment
provider page.

Dashboard: Provisioning → Encrypted owner vault. API: `GET|PUT /api/v1/vault`,
`POST /api/v1/vault/{unlock,lock,reveal,regenerate,fill,payment-checkpoint}`
(reveal/regenerate/fill require `{"confirm": true}`). CLI:
`provision vault-status|vault-set <file>|vault-unlock|vault-lock|vault-reveal
<platform> --confirm|vault-regenerate <platform> --confirm|vault-fill
<platform> --confirm [--driver extension]`.

## One-click automation (Gmail + settings driven)

Everything is driven by what you enter once: registered Gmail, brand/niche/
audience/languages/persona/timezone/schedule, AI provider (key stays in an
environment variable; settings keep only its name), the encrypted vault
(phone/address/password policy), and a goal preset — `video`, `community`,
`monetization` or `all` (28 platforms). The onboarding wizard validates all
of it in one entry and shows a readiness checklist (Gmail identity, Gmail
IMAP reachability, AI key env present, vault unlocked, Chrome extension
connected) without exposing any secret value.

**Exact one-click flow**

1. Dashboard → Provisioning: save operator settings once, save/unlock the
   vault once, then in **One-click automation** choose the goal preset and
   driver and press *One-click: apply preset and run all* — or use the
   wizard API/CLI below with a single JSON payload.
2. Profiles and the 30-day calendar are generated if missing. Enabled
   platforms are then driven **sequentially**: check existing account (never
   duplicate), open the official sign-up, prefill non-secret brand fields,
   and auto-advance every non-human step.
3. The run pauses only at owner checkpoints: CAPTCHA, SMS/phone code, date
   of birth, identity/tax/payment, and password/email-code when the
   automations below are off. Confirming a checkpoint (dashboard checkpoint
   queue, API or CLI resume) auto-resumes that platform and continues with
   the rest.
4. A soft-blocked platform never stops the others: it is skipped, keeps its
   exact blocker, and `retry-due` retries it after exponential backoff,
   up to `automation.max_retry_attempts`, never during quiet hours
   (`automation.quiet_start`–`quiet_end` in your timezone).
5. Progress shows overall % ready, per-platform state, the next checkpoint
   queue (quick actions first), estimated remaining human actions and an
   automation notifications log.

**Opt-in automations (off by default)**

- `automation.gmail_code_opt_in`: when you explicitly enable it, email
  verification codes are fetched automatically **only** from the platform's
  official sender domains, only recent mail, filled transiently on the
  official domain via the extension driver, and never stored or logged.
  When off, the confirm-first code flow is unchanged. Recent official-sender
  Gmail notifications can also be classified (welcome/verify/blocked/
  security) without returning bodies or codes.
- `automation.autofill_owner_fields` (or per-run confirm): vault
  password/phone/address auto-fill on official signup domains during
  one-click runs. Without it, password/phone remain manual checkpoints.

Official-API profile setup (Mastodon/Bluesky/YouTube metadata) runs only
behind the existing live gates with pinned credentials and is verified by
read-back before any API task is marked done; guided development tasks are
never auto-completed unverified. Safety is unchanged: no CAPTCHA solving or
bypass, no fake/duplicate accounts, no plaintext secrets, no full card
number/CVV, stop on soft-block.

CLI: `provision wizard <file>` (JSON `{settings, preset, vault, start,
confirm_autofill}`), `provision automation-plan`, `provision
automation-start [--confirm-autofill]`, `provision automation-status`,
`provision automation-resume <platform> [--handle H --url U --existing]`,
`provision automation-retry-due`.

API: `GET /api/v1/automation/plan`, `GET /api/v1/automation/status`,
`POST /api/v1/automation/wizard`, `POST /api/v1/automation/start`,
`POST /api/v1/automation/resume`, `POST /api/v1/automation/retry-due`.
