# Changelog

## Unreleased

- Added growth engine (`social-pilot growth ingest-trends|ingest-analytics|plan|queue|due|weights`):
  trend-signal scoring (momentum/relevance/freshness/competition, idempotent
  import, secret fields rejected), analytics feedback with log-scaled reward
  and small-sample shrinkage learning platform/pillar/format/hour weights, and
  a staggered EN/AR cross-post draft queue mixing top trends with evergreen
  pillars at the best learned hour. Draft-only: existing publishing gates still
  decide what goes live. No scraping, CAPTCHA bypass or fake engagement.

- Added one-click automation driven by the entered Gmail + settings:
  onboarding wizard (single settings/vault entry, goal presets
  video/community/monetization/all, readiness checklist without secret
  values), sequential run-all across enabled platforms auto-advancing
  non-human steps and pausing only at owner checkpoints, auto-resume on
  checkpoint confirmation, continue-past-blocked with exponential-backoff
  retry scheduler (max attempts + quiet hours in the settings timezone),
  progress dashboard (% ready, checkpoint queue, estimated human actions,
  notifications), and API/CLI equivalents
  (`provision wizard|automation-plan|automation-start|automation-status|
  automation-resume|automation-retry-due`). Gmail verification-code
  auto-fetch+fill is explicit opt-in (`automation.gmail_code_opt_in`,
  official sender domains only, recent, transient, official-domain fill,
  never stored/logged); vault password/phone auto-fill requires the
  operator setting or per-run confirm; official-API profile setup stays
  behind existing live gates with read-back verification. No CAPTCHA
  solving/bypass, fake/duplicate accounts, plaintext secrets or full
  card/CVV.


- Added encrypted owner vault for provisioning: phone (E.164), full address, per-platform generated strong passwords (length/symbol policy) or user-chosen password, and bank-card metadata only (brand/last4/expiry/cardholder — full card number and CVV are never stored or filled and PAN/CVV-like input is rejected). AES-256-GCM at rest, key from `SOCIAL_PILOT_VAULT_PASSPHRASE`; auto-fill only on official signup domains after explicit confirm; dashboard/API/CLI setup, status, unlock/lock, reveal, regenerate and fill.

## Unreleased

- Expanded provisioning from 9 to 28 platforms: Rumble, Dailymotion, Vimeo, Twitch,
  Kick, LinkedIn Page, Reddit, Snapchat, Telegram Channel, Discord Server, Tumblr,
  Medium, Substack, SoundCloud, Spotify for Podcasters, Patreon, Ko-fi, Linktree and
  Google Business Profile — each with handle/bio/display limits, entity type
  (page/channel/server/publication/show), official sign-up URL, owner checkpoints,
  Gmail code sender domains where applicable, development checklist, monetization
  eligibility notes and EN/AR catalogue docs. Added dashboard search/filter/grouping,
  status summary with upcoming retries, bulk run start, secret-free export/import,
  `provision platforms|summary|export|import|bulk-start` CLI, matching API endpoints,
  and registry-completeness validation with tests. Runner remains browser-assisted
  with owner checkpoints; no CAPTCHA bypass, duplicates or plaintext passwords.

- Added browser-assisted provisioning runner: per-platform ordered steps
  (check existing, open official sign-up, prefill non-secret brand fields,
  owner checkpoints, verify profile, profile setup) persisted in SQLite,
  manual and Chrome-extension drivers, Gmail verification-code helper
  (official sender domains only, operator-confirmed, never stored),
  dashboard/API/CLI run controls, soft-block stop with retry backoff, and
  EN/AR docs. No CAPTCHA bypass or unattended sign-up.

- Added settings-driven platform provisioning for YouTube, Facebook Pages, Instagram, Threads,
  TikTok, Pinterest, X, Mastodon and Bluesky: operator settings, AI/deterministic profile and
  30-day calendar generation, capability matrix, resumable state machine with retry backoff,
  existing-account/no-duplicate guard, development checklists, dashboard board, REST API and
  `social-pilot provision` CLI. Account creation stays guided with owner-only verification
  checkpoints; passwords, API keys and dates of birth are never persisted (legacy dashboard
  birthdate values are scrubbed).

- Replaced Gmail API/OAuth access with direct Gmail IMAP over TLS and SMTP receipts using a locally stored app password; Gmail no longer requires Google Cloud configuration.
- Added local app-password sign-in, IMAP mailbox search, secure credential storage, and separate YouTube-only OAuth credentials.
- Added opt-in Cloudflare WARP connection and health monitoring for app runtime, with fail-closed startup and no IP rotation.
- Added opt-in VPN Gate OpenVPN support: refresh public server lists, reject unsafe config directives, select low-ping servers and monitor a tun interface.

## 0.10.0

- Added bounded page-state intelligence for login, processing, error and verification states.
- Added adaptive polling, ranked visible-control button discovery and safe wait policies.
- Expanded ranked button discovery across text, ARIA, title, placeholder, role and tag, with forbidden-label filtering and a read-only REST ranking endpoint.
- Added optional LLM-assisted analysis that falls back deterministically and never executes page actions or overrides write-safety rules.

## 0.9.0

- Added Bluesky video publishing over official AT Protocol XRPC APIs, with app-password authentication, pinned DID verification and server-side video-processing confirmation.
- Added Bluesky validation, local setup guidance, queue routing and metadata drafting. Scheduled posts are rejected rather than published early.

## 0.8.0

- Added opt-in Mastodon video publishing through the instance's documented REST API, with pinned account identity, scoped-token configuration and media-processing confirmation.
- Added Mastodon job validation and platform reporting. No UI scraping, human-behavior emulation or automatic retry after uncertain writes.

## 0.7.0

- Vendored the Social Publish MCP engine into Social Pilot and removed the pinned Git dependency.
- Added a local owner-session REST API for status, jobs, platform targets and manifest validation.
- Unified YouTube, Facebook and TikTok publishing algorithms with Gmail intake and the SQLite dashboard.

## 0.6.0

- Added `social-pilot web`, a bilingual single-owner dashboard bound to loopback, with Google OAuth, local SQLite settings, Start pipeline, artwork downloads and editable setup checkmarks.
- Dashboard displays the existing queue, results and receipts. Live publishing remains separate. YouTube either applies an exact pre-approved plan or presents a preview for approval. No new account or platform automation was added.
- Added screenshot-based English and Arabic setup guides and mock-backed route tests.

## 0.5.0

- Added opt-in `youtube-setup --unattended`: apply one explicitly pre-approved description, keyword and optional banner plan to the pinned channel using YouTube Data API, without prompts during the run. Rejected stale plans and uncertain attempts do not write or replay, respectively.
- Bilingual Studio guidance covers channel name, handle and avatar. Banner and avatar are separate checklist items, so an API banner upload cannot mark the avatar done. No Studio automation, channel creation or verification added.

## 0.4.0

- Added `brandassets`: channel logo (800x800) and banner (2560x1440) from the brand kit, written to `brand/assets/` with a manifest. Default is a deterministic local placeholder (stdlib PNG plus editable SVG, no new dependencies); `SOCIAL_PILOT_IMAGE_PROVIDER=openai-compatible` generates art through the configured LLM endpoint instead, and a provider failure writes nothing.
- `youtube-setup --apply` now uploads the banner through the official `channelBanners.insert` in the same verified update as the description and keywords. Each step (description, keywords, banner) is recorded in SQLite, and the guided checklist ticks itself: step 4 on metadata, step 5 on artwork. The profile picture and channel name stay in YouTube Studio, which the preview says explicitly.

## 0.3.0

- Added opt-in YouTube setup using Google OAuth and YouTube Data API v3. Preview and apply a brand kit's description and keywords to the pinned, OAuth-owned channel. SQLite records checks and confirmed or uncertain writes.
- Channel creation, naming and handles stay in YouTube, with official links and bilingual setup instructions. No signup, browser automation or new publishing destination was added.

## 0.1.0

- Self-hosted, OAuth-backed Gmail intake and strict JSON/CSV batches.
- Durable SQLite queue, offline-validation mode, pinned live targets and optional self-addressed receipts.
- Local CLI, bilingual setup, example manifests and no live account access in the test suite.
