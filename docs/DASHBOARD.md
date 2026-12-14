# Social Pilot dashboard (0.6)

[العربية](DASHBOARD.ar.md) · [CLI and worker](../README.md)

## 1. Connect Gmail

The dashboard runs on the same machine as Social Pilot. It has one configured Gmail owner and uses the same private data directory, Gmail token and SQLite queue as the CLI. Do **not** expose its port to the internet, a LAN or a reverse proxy.

1. In [Google Cloud](https://console.cloud.google.com/), enable the Gmail API, set up the OAuth consent screen, and add your Gmail address as a test user if the app is in Testing. Set that same address as `SOCIAL_PILOT_GMAIL_ACCOUNT` in `.env`. Keep `SOCIAL_PILOT_LIVE=0` to test without publishing.
2. Follow [Google's web OAuth instructions](https://developers.google.com/identity/protocols/oauth2/web-server) to create a **Web application** OAuth client with the exact authorized redirect URI `http://127.0.0.1:7860/google/callback`. Save its downloaded JSON as `web-credentials.json` inside `SOCIAL_PILOT_HOME` (default: `~/.social-pilot`). The existing desktop `credentials.json` is still used by the CLI's `auth` command; it is not the dashboard OAuth client. Do not commit either file.
3. Load your settings and start the dashboard, then open `http://127.0.0.1:7860` on that machine. Select **Continue with Google**, choose the configured account, and approve the requested permissions. With `--port`, change the registered callback and the address you open to match.

```sh
uv sync --locked
set -a; . ./.env; set +a  # Linux/macOS; use $env: variables in PowerShell
uv run social-pilot web
```

![English sign-in: the local landing page shows the Continue with Google button and one-owner notice.](screens/sign-in-en.png)

### Gmail mailbox

The **Gmail API** page searches the configured mailbox using the official Google API. It defaults to Inbox messages from the last 30 days; Gmail search operators are supported. It displays bounded headers, snippets, plain-text bodies and attachment metadata only; it does not render HTML email or download attachments. The matching owner account is checked before access, and the dashboard requests offline OAuth access so Google can refresh the local token. The page itself only reads; when `SOCIAL_PILOT_REPLY=1`, OAuth also includes `gmail.send` for the existing receipt feature. The local REST API offers `GET /api/v1/gmail/status`, `/labels`, `/messages?q=...&limit=...&page_token=...`, and `/messages/{id}`. All routes require the dashboard owner session and remain loopback-only.

## 2. Save settings, then press Start

Open **Settings**. Pick a catalog niche or ask for a recommendation based on interests. The catalog or advisor supplies an audience unless you enter one. Set the content language and style. The separate **Public brand name** is used in the brand kit; use a name you want viewers to see if you later publish it. Personal name and birth date are optional and never sent to providers or put in the kit. Region and interests can be sent to the advisor only when you enable an external text provider and request a recommendation. A configured image provider receives the public-facing brand name and branding prompt. Defaults generate everything locally after authentication.

![Arabic settings: the right-to-left form shows niche, audience, region, optional private profile fields and the separate public brand name.](screens/settings-ar.png)

**Start** builds a kit, creates logo and banner files, and prepares the checklist. The page shows progress and links to the generated files. Default artwork is a local placeholder, clearly labeled. Tick the actions you finish. Existing checkmarks are retained on later runs; review them if you change brands or channels. TikTok, Instagram and Facebook have manual setup checklists. No new Facebook automation, account creation or verification was added in this release.

![English dashboard: Start, download links, the selected niche and the YouTube section.](screens/dashboard-en.png)

[Mobile Arabic dashboard (390 px)](screens/dashboard-mobile-ar.png)

![Setup checklist: one checked YouTube step and separate collapsed progress for the other platforms.](screens/checklist-en.png)

## 3. YouTube and publishing status

For supported YouTube branding, enable YouTube Data API v3, set `SOCIAL_PILOT_YOUTUBE_SETUP=1`, and sign in again to grant the additional scope. Create your own channel before applying changes, and set `SOCIAL_PILOT_YOUTUBE_CHANNEL_ID` to the exact channel ID in `.env`. Reload your settings, restart the dashboard, and select **Check channel / refresh preview** for an existing kit or **Start** for a new one. An exact, already approved plan can run unattended with `SOCIAL_PILOT_ZERO_TOUCH=1` and `SOCIAL_PILOT_YOUTUBE_APPROVED_PREVIEW_ID`. A new plan does not approve itself. Without a pre-approved plan, review the exact current/proposed description, keywords and banner, then select **Approve and apply this preview** for that exact channel. Changed content or channels make a preview stale and require a fresh review. Name, handle and avatar stay in YouTube Studio.

If an update was not confirmed, check YouTube Studio. This release does not include a dashboard control to clear an uncertain write. It never retries it automatically. Do not rerun Start to recover an uncertain write.

![YouTube preview: current and proposed text, the proposed banner and its checksum, and an approval button.](screens/youtube-preview-en.png)

**Queue and reports** shows the latest local publishing jobs, saved results and Gmail intake reports. It does not start the worker or enable publishing. Run `uv run social-pilot run` separately with the same data directory to poll Gmail and handle jobs. It defaults to offline validation; existing live publishing still needs the original explicit configuration, account checks and connected Chrome extension. The screenshots use sample data and a mocked YouTube API. No real Gmail or YouTube account was used for release testing.

![Queue and reports: example queued and validated-only jobs with a separate Gmail intake receipt.](screens/queue-en.png)
