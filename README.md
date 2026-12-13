# Social Pilot

[العربية](README.ar.md) · [Architecture](docs/ARCHITECTURE.md)

Turn an email you send to yourself into a validated social-video queue. Social Pilot runs on a machine you control. It uses the official Gmail API for intake and reuses [Social Publish MCP](https://github.com/Atidel111/social-publish-mcp) for validation and optional YouTube, Facebook and TikTok publishing. No third-party Gmail gateway or public listener is needed. Google still hosts your Gmail, and the social platforms still require an authenticated Chrome session.

Version 0.2 adds the growth layer: one onboarding command signs in with Gmail, proposes a niche and audience, generates a per-platform brand kit, and walks you through creating each account once. An SEO optimizer drafts search metadata for every video.

**Limits.** Create channels and accounts on their platforms. Social Pilot does not automate signup, verification or renaming. It can apply a YouTube description, keywords and banner image to an existing channel through the official API; the profile picture and channel name still change in YouTube Studio. The niche advisor and SEO drafts are deterministic rules by default, or your own LLM provider when configured; the output always says which. Nothing here can guarantee search rankings.

## Web dashboard (0.6)

Run `uv run social-pilot web` and open `http://127.0.0.1:7860` on the same machine. Sign in with the configured Gmail owner, choose a niche and audience, then select **Start** to build the brand kit, artwork and setup checklist. The dashboard also displays the worker queue and receipts. See the [dashboard setup guide and screenshots](docs/DASHBOARD.md) for Google OAuth, optional YouTube approval, and setup limits.

## Onboarding and growth (0.2)

1. Finish the Gmail credential steps in *Start in validation mode* below, then run:

   ```sh
   uv run social-pilot onboard --interests "AI tools and tech explainers" --languages ar --region MENA --brand-hint Atidel
   ```

   This authorizes Gmail (once), proposes a niche with its rationale, writes `brand/brand-kit.md` and `brand-kit.json` under the data folder, and initializes the setup checklist. `--skip-auth` reuses an existing authorization.
2. Run `uv run social-pilot setup list` and work through the bilingual per-platform steps once: create each channel or page with the names, handles and bios from your brand kit, then copy the verified IDs into `.env`. Mark progress with `uv run social-pilot setup done youtube 1`.
3. Draft search metadata for each video before mailing your batch: `uv run social-pilot seo "best 5 AI tools for students" --platforms youtube,tiktok`. Add `--apply JOB_ID` to fill an already-queued job's empty title and tags and replace its caption; only queued jobs can be edited.
4. `uv run social-pilot niche` shows the stored proposal; `niche --interests "..." --save` replaces it; `brandkit` regenerates the kit.

The niche advisor and SEO optimizer use the built-in rule-based catalog unless you set `SOCIAL_PILOT_LLM_PROVIDER=openai-compatible` with your own API key (see `.env.example`). On any provider failure the deterministic rules take over, and the result's `source` field says which answered.

## YouTube channel setup (0.3)

1. Run `onboard` to make the brand kit. Use YouTube's [channel creation guide](https://support.google.com/youtube/answer/1646861) with the same Google account. Pick the name and handle from the kit if available. If you already have the intended channel, use [YouTube Studio to change its name or handle](https://support.google.com/youtube/answer/2657964) if you want. Google does not expose channel creation or title changes through the [channel API](https://developers.google.com/youtube/v3/docs/channels/update).
2. [Enable YouTube Data API v3](https://developers.google.com/youtube/v3/quickstart/python) in the same Google Cloud project as Gmail. In `.env`, set `SOCIAL_PILOT_YOUTUBE_SETUP=1`, reload the file, and run `uv run social-pilot auth` to grant the additional YouTube scope. This reuses Google sign-in, and consent stays on your machine. If Google asks you to pick a YouTube identity, choose the intended channel. `SOCIAL_PILOT_LIVE` can stay `0`.
3. Run `uv run social-pilot youtube-setup`. This reads channels returned by the signed-in Google identity and shows the current and proposed description and keywords. `manual_create` means no linked channel was found; create it in YouTube and, if needed, run `auth` again. If several are listed, select the intended one. Set `SOCIAL_PILOT_YOUTUBE_CHANNEL_ID` in `.env` to its exact channel ID, reload the file, then preview again. A missing pin or a pin unsupported by your sign-in blocks writes.
4. If the preview is right, run `uv run social-pilot youtube-setup --apply PREVIEW_ID`, using the exact `preview_id` shown. The command does not create or rename a channel, change its handle, post a video, or go through Chrome. It replaces the two previewed values and reads them back. YouTube defaults an unset channel language to English on this type of update; the preview warns if no language is set. Use Studio if you want a different language before applying.
5. `uv run social-pilot youtube-setup --status` shows the most recent checks and write result from SQLite, without calling Google. If it says `review_required`, check YouTube Studio before deciding to run a fresh preview and apply. Do not reuse an old preview after editing the channel or regenerating the kit.

The feature is opt-in and independent of publishing. TikTok, Instagram and Facebook setup remains guided. This feature is covered by mocked API tests; it has not been run against a real channel in release testing.

## Channel artwork (0.4)

1. Run `uv run social-pilot brandassets` after `onboard`. It writes `logo.png` (800x800) and `banner.png` (2560x1440) plus an editable SVG source of each under `brand/assets/`, with a manifest in `assets.json`. By default these are clean, deterministic placeholders built locally from the brand name; they are correctly sized and safe to upload, but plain.
2. For generated art instead, set `SOCIAL_PILOT_IMAGE_PROVIDER=openai-compatible` with your LLM endpoint and key (see `.env.example`; the image call reuses `SOCIAL_PILOT_LLM_*`). A provider failure stops with an error and writes nothing, so a placeholder is never mistaken for generated art. You can also replace the files with your own artwork.
3. Run `uv run social-pilot youtube-setup` again: the preview now includes the banner file and its checksum. `--apply` uploads `banner.png` with the official `channelBanners.insert`, sets it in the same verified update as the description and keywords, records each step in SQLite, and ticks the matching checklist steps (step 4 for metadata, step 5 for the banner). A new preview always offers the banner again, because YouTube returns no image hash to compare against the local file.
4. The profile picture cannot be set through the YouTube API, so upload `logo.png` yourself in [YouTube Studio](https://support.google.com/youtube/answer/2657964). The same is true of the channel name and handle.

## Apply an approved YouTube plan unattended (0.5)

The default `youtube-setup` behavior is unchanged: preview only unless you give `--apply PREVIEW_ID`. The unattended option is for a local job that must not wait for input. It does not authorize new drafts automatically.

1. Complete Google OAuth once, set `SOCIAL_PILOT_YOUTUBE_CHANNEL_ID` to your exact channel ID, and prepare the brand kit and any banner you want to publish. Run `uv run social-pilot youtube-setup` and review the target, description, keywords and banner. Approve these exact values by setting `SOCIAL_PILOT_YOUTUBE_APPROVED_PREVIEW_ID` to the displayed `preview_id` and enabling `SOCIAL_PILOT_ZERO_TOUCH=1`. Keep these settings local and reload them before running the job.
2. Run `uv run social-pilot youtube-setup --unattended`. This command uses the official YouTube Data API with no prompts and does not start Chrome. It stops without an update if the plan, banner bytes, account, channel or prior branding differ. It uploads only the approved banner, if any, and checks what YouTube confirms.
3. Check `uv run social-pilot youtube-setup --status` after any failed or interrupted write. The same unattended plan is not retried after a possible write, and a confirmed plan is not reapplied. Inspect Studio before approving a fresh plan. Disable unattended application by setting `SOCIAL_PILOT_ZERO_TOUCH=0`.

Channel creation, verification, name, handle and avatar stay in YouTube. For the name and handle, open **YouTube Studio > Customization > Profile**, edit **Name** and **Handle**, then choose **Publish**. For the avatar, under **Picture**, choose **Upload** or **Change**, select `brand/assets/logo.png`, adjust the crop, then choose **Done** and **Publish**. Mark the corresponding checklist steps (2 and 7) after finishing. The [YouTube Terms of Service](https://www.youtube.com/t/terms) restrict automated access outside their listed exceptions. Do not use unapproved Studio scripts with your account.

## Start in validation mode

1. Install Git, Python 3.10 or newer, and [uv](https://docs.astral.sh/uv/getting-started/installation/). From this checkout, run `uv sync --locked`.
2. Follow [Google's Gmail Python quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python) to enable Gmail API in your own project, set up OAuth consent, and create a **Desktop app** OAuth client. If your consent app is in Testing mode, add your Gmail account as a test user. Download the credentials JSON to `~/.social-pilot/credentials.json` (create the folder first). Don't upload this file or the token to GitHub. Never paste either into an email. Google may expire refresh tokens for external apps left in Testing mode, so reconnect if needed.
3. Copy `.env.example` to `.env`. Replace the sample Gmail address with the exact primary address you will authorize. On Linux/macOS, run `set -a; . ./.env; set +a`. On Windows PowerShell, set the same values with `$env:SOCIAL_PILOT_GMAIL_ACCOUNT = 'you@gmail.com'`, etc. The program does not load `.env` itself.
4. Run `uv run social-pilot auth` on the machine where you can complete the consent screen in your local browser. Check the listed Gmail account and scope before accepting. The authorization is saved locally in `gmail-token.json` under the same data folder. If changing scopes or accounts, rerun `auth`. Don't run as root.
5. Compose a **new email to yourself** (no CC/BCC), subject `[pilot] first test`. Attach `examples/jobs.json` **or** `examples/jobs.csv`, keeping its filename, and a short video named `demo.mp4`. Send it, then run:

   ```sh
   uv run social-pilot poll
   uv run social-pilot publish
   uv run social-pilot status
   ```

   Expect `accepted` for the batch and `validated` for the job. No browser, upload, or post is attempted in this mode. Each Gmail message ID is handled once, including rejected submissions; send a **new** email after fixing one.

## Send a batch

- Email body and links are ignored. Attach exactly one `jobs.json` or `jobs.csv` and the videos by filename. No folders, Drive links, external URLs, or sender-specified accounts. Use simple ASCII filenames ending in `.mp4` or `.mov`. Maximum 20 MiB decoded attachments per email, up to 9 videos and 12 jobs. MIME/container checks don't replace decoding a video; the target may still reject the encoding.
- Fields: `platform`, `video`, and `caption`; `title` is required on YouTube. Optional: `tags`, `schedule_at`, and `options`. For YouTube or TikTok, set `options.visibility` explicitly. YouTube accepts `public`, `unlisted`, `private`; TikTok accepts `everyone`, `friends`, `only_me`. Facebook uses the configured Business Suite asset and its audience. For CSV, use `|` between tags and a quoted JSON object for options. The names and types of other supported options are in [Architecture](docs/ARCHITECTURE.md).
- Omit `schedule_at` to post when processed. Otherwise use ISO 8601 with an offset, e.g. `2030-03-12T17:00:00+01:00` (replace with your target date). Social Pilot submits a schedule to the platform rather than waiting until the scheduled minute. Leave enough lead time, including the polling interval and upload time. If the schedule has become invalid, it will not be changed to “post now”. TikTok may round to a five-minute slot.

## Enable live publishing when ready

1. On the **same** always-on machine, set up the pinned publishing engine's companion extension with `uv run social-publish-mcp setup --no-open`, then load the printed extension folder in Chrome with **Load unpacked**. Keep a dedicated Chrome profile, sign in to the intended accounts, and set `SOCIAL_PUBLISH_EXTENSION_IDS` to the installed extension ID from `chrome://extensions`. Leave the WebSocket bound to loopback. Do not expose it to your network.
2. Use `uv run social-publish-mcp --check` to confirm the account-check command and the selected accounts. Set the platform pins in `.env` for only the accounts you use. For Facebook, the worker requires the legacy account check to report the exact `asset_id=…`; if Business Suite only reports a display name, the job waits instead of guessing. TikTok has no stable account ID in this adapter: it requires an exact reported account name and a dedicated, single-account Chrome profile. If the name is unavailable, the job waits. Don't switch accounts while the worker runs.
3. Reload the env with `SOCIAL_PILOT_LIVE=1` and `SOCIAL_PILOT_LIVE_AFTER` set to your cutover time in ISO 8601 with an offset. Send a **new** manifest after that time. Validation-only jobs stay validation-only even after the switch. If this is the first run, use validation mode first to consume existing candidates. To receive self-addressed bilingual intake receipts, set `SOCIAL_PILOT_REPLY=1` and rerun `auth` for the optional Gmail send scope. No third-party addresses receive mail.
4. Run `uv run social-pilot run` in a local supervisor using the same OS account as Chrome. The default poll interval is one hour. Start with a private or otherwise low-risk test on the target first. Keep Chrome and the machine on. There is no unattended login recovery or remote access server.

Use `uv run social-pilot status` for job results, rejection reasons and run states. A job in `running` after a crash, or `review`, pauses the queue: check the platform itself first. When you've checked it, stop the worker and run `uv run social-pilot dismiss JOB_ID --checked-platform`. That command does not repost anything. If you verified no post landed, send a fresh command. Uploaded media and local history persist under your data directory; clean up old media only after jobs finish. Protect or encrypt local backups, and don't copy the credentials into a repository.

## Development

`uv sync --locked --extra dev` · `uv run --locked ruff check .` · `uv run --locked pytest -q`

Tests do not access a real Gmail account, Chrome profile or social account. MIT licensed; the underlying [original publication engine](https://github.com/h4775346/social-publish-mcp) and [reviewed fork](https://github.com/Atidel111/social-publish-mcp) retain their attribution and license.
