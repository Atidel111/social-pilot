# Social Pilot architecture

## 0.2 growth layer

```text
onboard -> Gmail IMAP app password (YouTube OAuth optional)
  -> niche advisor (heuristic catalog | operator-configured OpenAI-compatible provider)
  -> brand kit (deterministic names/handles/bios/keywords per platform -> brand/brand-kit.{md,json})
  -> guided setup checklist (SQLite setup_steps; manual account creation stays manual)
seo "topic" -> per-platform metadata clamped to the engine's limits -> optional apply to a queued job
```

- The niche advisor (`niche.py`) scores a built-in bilingual catalog from the operator's answers. With `SOCIAL_PILOT_LLM_PROVIDER=openai-compatible`, a minimal urllib client (`llm.py`) asks the configured endpoint for one JSON object instead; any failure falls back to the scorer, and `source`/`llm_error` on the proposal record which answered. Provider answers are validated and clipped before use.
- The brand kit (`brand.py`) is deterministic: handle candidates come from the brand hint and niche keywords and are checked against each platform's documented character rules. Availability on the platform cannot be checked offline; the setup checklist asks the operator to confirm each handle during account creation.
- The setup checklist (`setup_guide.py`) stores bilingual per-platform steps in the `setup_steps` table, including `pin:` steps that point at the exact `.env` value each platform needs for live publishing. Account creation itself is deliberately not automated: platforms require human verification and ban automated sign-ups.
- The SEO optimizer (`seo.py`) puts the primary keyword first, clips titles and captions to the publishing engine's own limits (`LIMITS` in `social_publish_mcp.runner`), fits YouTube tags into the 500-character budget and caps hashtags per platform. `--apply` edits only jobs still in `queued` state and never replaces an existing title. Optimization improves search metadata; it does not guarantee ranking.
- The operator profile (`profile` table) stores the niche proposal, the onboarding answers and the onboarding timestamp. All growth data stays under the data directory.

## 0.1 queue and intake

```text
Gmail IMAP SSL (sent, self-addressed commands only)
  -> bounded attachment reader -> strict CSV/JSON -> pinned Social Publish MCP validation
  -> SQLite intake + one row per target -> serial worker -> local Chrome extension -> platform
```

Mastodon jobs use the configured instance's documented REST API directly, with an operator-provided token scoped
to account verification, media upload and status creation. The instance origin and account ID are pinned in local
configuration; tokens are never accepted in manifests or returned by the dashboard API. Ambiguous writes enter
`review` and are never retried automatically. No selectors, scraped site scripts or human-behavior emulation are used
for this connector.

Bluesky video jobs use official AT Protocol XRPC methods: create a session with an app password, upload MP4 to the
video service, wait for the processing job, then create an `app.bsky.feed.post` record on the pinned DID. App
passwords are configuration-only and are not written into queue rows or API responses. The service does not claim
scheduled-post support. The implementation follows Bluesky's
[video upload](https://github.com/bluesky-social/atproto/blob/main/packages/api/lexicons/app/bsky/video/uploadVideo.json),
[processing status](https://github.com/bluesky-social/atproto/blob/main/packages/api/lexicons/app/bsky/video/getJobStatus.json)
and [video embed](https://github.com/bluesky-social/atproto/blob/main/packages/api/lexicons/app/bsky/embed/video.json)
lexicons.

## Gmail transport

Gmail intake and the mailbox dashboard use Python's standard-library IMAP client
over TLS to `imap.gmail.com:993`. Gmail's `X-GM-RAW` extension provides the same
search operators as the mailbox UI. A Google app password is saved locally with
owner-only file permissions; it is never sent anywhere except Google's IMAP
server. Optional receipts use SMTP over TLS to `smtp.gmail.com:465`. This avoids
Gmail API scopes, Google Cloud project setup, OAuth client files and third-party
MCP services. App passwords require Google 2-Step Verification and may be
unavailable for some managed or Advanced Protection accounts.

## Optional VPN

When `SOCIAL_PILOT_VPN=warp`, the CLI and dashboard use the installed
Cloudflare WARP CLI to connect at startup and verify status before Gmail polling
and publishing. The dashboard rechecks every 30 seconds and asks WARP to
reconnect if necessary. This is the provider's free tier, but requires the
operator to install/register the official client. It changes the entire host's
network route, has no IP rotation, and is not an anonymity guarantee. VPN is
disabled by default; Social Pilot does not install software or alter firewall
rules.

When `SOCIAL_PILOT_VPN=vpngate`, Social Pilot downloads the public server
directory, validates and ranks OpenVPN configurations, rejects executable or
credential directives, stores the chosen config privately, and starts
`openvpn --daemon` with a private pid/log. It refreshes the server list every
30 minutes and requires an active tun interface plus its recorded process.
VPN Gate is volunteer-operated and is neither an anonymity guarantee nor a
commercial-trust replacement. The operator must install OpenVPN and accept
that public servers can observe traffic.

## Trust and failure handling

- IMAP authenticates the exact primary Gmail account in the operator configuration. Search is restricted to `SENT`, then exact From/To and subject are independently checked before any attachment download. No commands are accepted from the incoming inbox. An authorized or compromised mailbox can still submit commands, so use a dedicated account where appropriate.
- No URLs, local paths, arbitrary options, email-body instructions, commands, forwarded email parts, or third-party addresses are followed. Bank on the integrity of the dedicated OS account and media folder; don't run the worker on a hostile multi-user host or expose the Chrome debug transport. Authorization and status exports remain local.
- Optional manifest options: YouTube `visibility` (text), `made_for_kids` (boolean), `altered_content` (boolean); TikTok `visibility` (text), `ai_generated` (boolean), `allow_comments` (boolean); Facebook `allow_remix` (boolean). Mastodon posts use a caption and optional schedule; Bluesky posts require MP4 and do not support scheduling. Destinations come from env, not the manifest. Jobs are revalidated before dispatch.
- Intake and job rows commit in one transaction. A processed Gmail ID is not re-enqueued. A new Gmail message is a new submission, so sending the same file in a fresh message can intentionally post again. Receipts are best effort and are not sent twice after an uncertain send. A worker lock and atomic queue claim guard concurrent execution.
- Preview never uploads. Live jobs record the configured destination and don't shift to another target if config changes. Jobs wait for a matching session; once a write attempt starts, uncertainty pauses the queue. A crash leaves the row `running`; a failed/ambiguous result becomes `review`. No automatic retry across the publish boundary. The platform remains the final source of truth for whether a tracked post is visible or scheduled.

## Limits

One Gmail account and a local CLI worker/dashboard. No inbound webhook, large-file link intake, account onboarding, or credential recovery. Live intake requires a cutover timestamp. Gmail messages at or before it are ignored; start in validation mode and send new commands for live publishing. Local disk retention is operator-managed. Browser drivers depend on the social UIs and authenticated sessions; mock tests don't establish current live behavior or platform permission to publish. Confirm platform terms before enabling a live job.

## Channel artwork (0.4)

`brandassets` builds the channel logo and banner from the brand kit. With the default
`SOCIAL_PILOT_IMAGE_PROVIDER=none`, `branding.py` renders deterministic placeholders with
the standard library only: a PNG writer over zlib, a small built-in 5x7 bitmap font for the
brand monogram, and an editable SVG source saved next to each PNG. With
`openai-compatible`, one `images/generations` call per asset goes to the configured LLM
endpoint (reusing its key and timeout); a non-PNG or unreachable answer raises and nothing
is written. `youtube-setup --apply` uploads `brand/assets/banner.png` via
`channelBanners.insert`, sets the returned URL on `brandingSettings.image.bannerExternalUrl`
in the same carried-through update as the metadata, and re-reads the channel to confirm
both. Per-step results land in the profile record, and the setup checklist marks its
metadata and artwork steps done. YouTube exposes no profile-picture upload or channel
rename through the Data API; those steps stay guided in Studio, and the preview says so.

## YouTube setup (0.3)

`youtube-setup` is a local operator command, independent of the queue and Chrome.
YouTube OAuth is off by default. When enabled, the command uses a separate
YouTube-only OAuth token, then queries `channels.list(mine=True)` for an exact channel ID.
It binds approval to the account, selected channel, current branding and proposed
values; it never auto-selects a target for a write. `channels.update` replaces
the branding part, so the code carries through known settings and stops on
unknown settings. The only proposed edits are description and keywords. It
records an uncertainty marker before writing and uses a fresh read to confirm
the result. No background retries or browser-based account creation are added.

## Unattended official API setup (0.5)

The operator reviews the ordinary preview and pins its ID in the local environment.
Only the explicit `youtube-setup --unattended` command with zero-touch enabled can use
that approval. The fingerprint binds the Gmail owner, exact YouTube channel, current
branding, requested description/keywords and optional banner SHA-256. The uploader
uses the same verified bytes in memory to avoid a file change after the hash check.
The shared setup lock serializes CLI and dashboard attempts. SQLite records the approved plan as
uncertain before calling the API, records confirmation after read-back, and blocks
replays of that plan. Normal preview and interactive apply remain separate.

[The developer policies](https://developers.google.com/youtube/terms/developer-policies)
require clear, prior express consent for writes. The [YouTube Terms of Service](https://www.youtube.com/t/terms)
restrict automated access. Community GitHub tools inspected cover video upload and draft UI,
not a supported Studio channel-profile workflow; none was copied or made a dependency.
Name, handle and avatar changes use the bilingual manual checklist and are not sent to the bridge.

## Local dashboard (0.6)

Flask renders server-side pages and Waitress listens on the literal IPv4 loopback
address. The exact host and port, CSRF tokens, local app-password validation over
IMAP TLS, owner matching, and no-store responses are enforced. The local
server is not a multi-user service. A session holds no Gmail or YouTube token.
Both clients read the locally stored IMAP app password. The optional YouTube
branding workflow uses its own separate OAuth credential; Gmail does not need
Google Cloud or a Gmail API client. The data directory is pinned to the
dashboard owner once initialized.

The Gmail page and `/api/v1/gmail/*` routes use IMAP over TLS. Mailbox search is
bounded and paginated; message summaries expose
only bounded headers, a snippet, plain text, and attachment metadata. They never
render HTML or download attachments. These dashboard features are read-only;
optional receipt sending uses SMTP over TLS and the same app password.

The worker has its own lock so it can poll and publish while setup runs. A setup
lock shared with the CLI prevents overlapping auth, setup and YouTube writes. A
single background setup thread runs the existing advisor, kit, artwork and
YouTube modules, storing progress in SQLite. A restart reports an interrupted
run without replaying it. Generated assets are downloadable after success; the
inline banner shown for approval is served only if its digest still matches the
preview. The application uses the existing unattended YouTube guard for both
operator-side preapproval and one-time dashboard approval of an exact preview.

## Local social-account registry

The dashboard `accounts` table stores only an opaque local account key, platform,
operator label and exact destination identity. It never accepts platform passwords
or API tokens. A manifest may select a registered account by its local key; intake
resolves and pins that target into the queue row and injects only the platform ID
where required (YouTube channel / Facebook asset). Before a live job, the worker
verifies that the active browser session or configured API credential matches the
pinned target. Removing an account does not retarget an already queued job; a job
whose registry target was removed waits unless that target is still pinned by the
operator configuration.

## Platform provisioning

`provisioning.py` adds operator settings (validated, secret-free; AI keys are
environment-variable references and dates of birth are rejected), a capability
matrix for 28 platforms grouped as video/live/social/community/publishing/
audio/monetization/business (each entry records the entity actually created —
profile, Page, channel, server, publication, show or business profile — plus
monetization eligibility notes), and SQLite tables `provisioning_accounts`,
`provisioning_tasks`, `provisioning_audit` and `content_calendar`. Each platform
moves through `not_started -> checking_existing ->
needs_human_verification/creating -> profile_setup -> ready`, with `blocked` /
`failed` carrying the exact blocker and exponential retry backoff. Existing
accounts are recorded once and a second different handle is refused. Profile
generation uses the configured OpenAI-compatible LLM client with local
validation/clipping and a deterministic offline fallback; handle availability
is never claimed without checking the platform. Account creation remains
guided: the owner completes password, CAPTCHA, code, phone, identity, tax and
payment checkpoints on official platform pages. No CAPTCHA bypass, fake
engagement or automated sign-up is implemented.

`provisioning_runner.py` adds the browser-assisted runner: ordered steps
(check existing, open official sign-up, prefill non-secret fields, owner
checkpoints, verify profile, profile setup) persisted in
`provisioning_runs`/`provisioning_run_steps`, a driver protocol with a
`ManualDriver` and an `ExtensionDriver` over the existing Chrome-extension
CDP bridge (visible tab, non-secret prefill only, page-state detection for
existing/CAPTCHA/soft-block, tab left open for the owner), and a Gmail
verification-code helper restricted to recent mail from official sender
domains, operator-confirmed and transient. Soft blocks stop the run with the
exact message and exponential retry backoff; existing accounts skip creation
steps and are never duplicated.

Registry completeness is enforced by `validate_registry()` (every platform must
have handle/bio/display limits, capability metadata, checklist tasks, a calendar
format, sender domains, a profile-URL template and runner checkpoints) and by
tests that also require each platform in the EN/AR provisioning docs. The store
adds a status/group/retry summary and secret-free export/import; the runner adds
bulk start across enabled platforms without weakening per-run checkpoints.

Owner vault (`vault.py`): AES-256-GCM encrypted phone/address/password-choice/card-metadata; key from `SOCIAL_PILOT_VAULT_PASSPHRASE` env only; ciphertext-only SQLite; official-domain + confirm-guarded auto-fill; PAN/CVV rejected everywhere.

One-click automation (`automation.py`): onboarding wizard (single Gmail/
settings/vault entry, goal presets video/community/monetization/all,
readiness checklist without secret values), sequential run-all over the
runner that auto-advances non-human steps, pauses only at owner
checkpoints, auto-resumes on confirm, continues past blocked platforms,
and retries due blocks with backoff/max-attempts/quiet-hours from settings
timezone. Gmail verification-code auto-fetch+fill is explicit opt-in
(official sender domains, recent, transient, official-domain fill, never
stored/logged); vault password/phone auto-fill likewise requires the
operator setting or per-run confirm. Official-API profile setup
(Mastodon/Bluesky/YouTube) stays behind existing live gates with read-back
verification; guided tasks are never auto-completed unverified. Progress
(% ready, checkpoint queue, human-action estimate, notifications) is
exposed in dashboard, API and CLI. No CAPTCHA solving/bypass.
