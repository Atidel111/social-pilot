# Social Pilot dashboard (0.6)

[العربية](DASHBOARD.ar.md) · [CLI and worker](../README.md)

## 1. Connect Gmail without Google Cloud

The dashboard runs on the same machine as Social Pilot. It has one configured Gmail owner and uses the same private data directory, local IMAP credential and SQLite queue as the CLI. Do **not** expose its port to the internet, a LAN or a reverse proxy.

1. Set `SOCIAL_PILOT_GMAIL_ACCOUNT` to the Gmail address in `.env`. Create a Google **app password** in your account security settings (2-Step Verification must be enabled). Do not use your regular Google password. Gmail IMAP must be available for the account.
2. Load settings and start the dashboard, then open `http://127.0.0.1:7860` on that machine. Enter the app password in the local sign-in form. Social Pilot validates it directly against `imap.gmail.com:993` and stores it in the private data directory. No Google Cloud project, Gmail API enablement, OAuth client, or redirect URI is involved.

```sh
uv sync --locked
set -a; . ./.env; set +a  # Linux/macOS; use $env: variables in PowerShell
uv run social-pilot web
```

### Gmail mailbox

The **Gmail IMAP** page searches the configured mailbox using Gmail's IMAP `X-GM-RAW` search extension. It defaults to Inbox messages from the last 30 days and displays bounded headers, plain-text bodies, and attachment metadata; it never renders HTML email or persists or returns attachment bytes during mailbox inspection. `SOCIAL_PILOT_REPLY=1` enables receipts through Gmail SMTP over TLS using the same app password. The local REST API offers `GET /api/v1/gmail/status`, `/labels`, `/messages?q=...&limit=...&page_token=...`, and `/messages/{id}`. All routes require the dashboard owner session and remain loopback-only.

The optional **YouTube channel branding** workflow is separate and still uses YouTube Data API OAuth. If you enable it, enable YouTube Data API v3 and save a Desktop OAuth client as `youtube-credentials.json` in `SOCIAL_PILOT_HOME`, then run `social-pilot auth`; Gmail intake, mailbox browsing and receipts do not use Google Cloud APIs.

### Optional VPN

Social Pilot can automatically connect and monitor the free Cloudflare WARP client while its dashboard or worker is running. [Install WARP](https://developers.cloudflare.com/warp-client/get-started/linux/) and complete its one-time registration first, then set `SOCIAL_PILOT_VPN=warp` in `.env`. On app startup it runs `warp-cli status`, connects if needed, and fails closed if WARP cannot be verified; the dashboard monitor checks every 30 seconds and attempts reconnection. Set `SOCIAL_PILOT_VPN=none` to disable the integration.

WARP changes networking for the **whole device**, not just Social Pilot. The CLI must be available as `warp-cli` and its WARP service must be active. This does not rotate exit IPs or promise anonymity, and availability/terms of the provider can change. Social Pilot does not install WARP, register an account, change firewall rules, or disconnect the tunnel on exit.

### Public VPN Gate

Set `SOCIAL_PILOT_VPN=vpngate` to use the public VPN Gate directory at app startup. Social Pilot requires the `openvpn` executable, downloads an OpenVPN configuration from `https://www.vpngate.net/api/iphone/`, rejects executable or credential directives, selects a low-ping low-load server, and starts the tunnel with root privileges. It refreshes the cached server configuration every 30 minutes and checks the active OpenVPN process and tun interface before servicing requests or publishing.

VPN Gate servers are operated by volunteers and are not guaranteed private or trustworthy. Treat all traffic as exposed to the operator and do not use it for sensitive credentials or bypassing access controls or sanctions. It may be blocked, change IP/availability, leak if routes/DNS fail, and require elevated privileges. Social Pilot does not guarantee anonymity or encryption end to end beyond the VPN tunnel. For sensitive use, prefer a commercial VPN or a VPN you operate yourself.

## 2. Save settings, then press Start

Open **Settings**. Pick a catalog niche or ask for a recommendation based on interests. The catalog or advisor supplies an audience unless you enter one. Set the content language and style. The separate **Public brand name** is used in the brand kit; use a name you want viewers to see if you later publish it. Personal name and birth date are optional and never sent to providers or put in the kit. Region and interests can be sent to the advisor only when you enable an external text provider and request a recommendation. A configured image provider receives the public-facing brand name and branding prompt. Defaults generate everything locally after authentication.

![Arabic settings: the right-to-left form shows niche, audience, region, optional private profile fields and the separate public brand name.](screens/settings-ar.png)

**Start** builds a kit, creates logo and banner files, and prepares the checklist. The page shows progress and links to the generated files. Default artwork is a local placeholder, clearly labeled. Tick the actions you finish. Existing checkmarks are retained on later runs; review them if you change brands or channels. TikTok, Instagram and Facebook have manual setup checklists. No new Facebook automation, account creation or verification was added in this release.

![English dashboard: Start, download links, the selected niche and the YouTube section.](screens/dashboard-en.png)

[Mobile Arabic dashboard (390 px)](screens/dashboard-mobile-ar.png)

![Setup checklist: one checked YouTube step and separate collapsed progress for the other platforms.](screens/checklist-en.png)

## 3. YouTube and publishing status

For supported YouTube branding, enable YouTube Data API v3, set `SOCIAL_PILOT_YOUTUBE_SETUP=1`, create a **Desktop app** OAuth client and save it as `youtube-credentials.json` in `SOCIAL_PILOT_HOME`, then run `social-pilot auth` for the separate YouTube consent. This optional YouTube API setup is the only workflow in this app that needs a Google Cloud project. Create your own channel before applying changes, and set `SOCIAL_PILOT_YOUTUBE_CHANNEL_ID` to the exact channel ID in `.env`. Reload your settings, restart the dashboard, and select **Check channel / refresh preview** for an existing kit or **Start** for a new one. An exact, already approved plan can run unattended with `SOCIAL_PILOT_ZERO_TOUCH=1` and `SOCIAL_PILOT_YOUTUBE_APPROVED_PREVIEW_ID`. A new plan does not approve itself. Without a pre-approved plan, review the exact current/proposed description, keywords and banner, then select **Approve and apply this preview** for that exact channel. Changed content or channels make a preview stale and require a fresh review. Name, handle and avatar stay in YouTube Studio.

If an update was not confirmed, check YouTube Studio. This release does not include a dashboard control to clear an uncertain write. It never retries it automatically. Do not rerun Start to recover an uncertain write.

![YouTube preview: current and proposed text, the proposed banner and its checksum, and an approval button.](screens/youtube-preview-en.png)

**Queue and reports** shows the latest local publishing jobs, saved results and Gmail intake reports. It does not start the worker or enable publishing. Run `uv run social-pilot run` separately with the same data directory to poll Gmail and handle jobs. It defaults to offline validation; existing live publishing still needs the original explicit configuration, account checks and connected Chrome extension. The screenshots use sample data and a mocked YouTube API. No real Gmail or YouTube account was used for release testing.

![Queue and reports: example queued and validated-only jobs with a separate Gmail intake receipt.](screens/queue-en.png)
