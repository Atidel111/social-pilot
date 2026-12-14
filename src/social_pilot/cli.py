"""Operator CLI. No web listener; run one local worker under a supervisor."""
from __future__ import annotations

import argparse
import asyncio
import imaplib
import json
import logging
import os

from filelock import FileLock, Timeout
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from social_publish_mcp.server import Service

from .bluesky import BlueskyPublisher
from .branding import BrandingError, generate_assets
from .config import Settings
from .doctor import run_doctor
from .gmail_imap import GmailSource
from .gmail_imap import authorize as authorize_gmail
from .mastodon import MastodonPublisher
from .niche import NicheAnswers, choose_niche, proposal_dict
from .onboarding import load_niche, onboard, rebuild_brand_kit, save_niche
from .queue import Queue
from .seo import apply_to_job, optimize
from .setup_guide import checklist, mark_done, reset_platform
from .vpn import VPNError, ensure_vpn
from .worker import BrowserPublisher, UnifiedPublisher, drain, poll
from .youtube_oauth import authorize as authorize_youtube
from .youtube_setup import SetupError, setup, setup_status

LOG = logging.getLogger(__name__)


def authorize_accounts(cfg: Settings) -> None:
    authorize_gmail(cfg)
    if cfg.youtube_setup:
        authorize_youtube(cfg)


def poll_gmail(q: Queue, cfg: Settings) -> int:
    with GmailSource(cfg) as source:
        return poll(source, q, cfg)


async def operate(command: str, q: Queue, cfg: Settings) -> int:
    service = Service() if cfg.live else None
    if service is not None:
        await service.start()
    browser = BrowserPublisher(service) if service is not None else None
    publisher = UnifiedPublisher(browser, MastodonPublisher(cfg), BlueskyPublisher(cfg)) if cfg.live else None
    try:
        if command == "publish":
            ensure_vpn(cfg)
            print(f"Jobs handled: {await drain(q, cfg, publisher)}")
            return 0
        while True:
            try:
                ensure_vpn(cfg)
                n = await asyncio.to_thread(poll_gmail, q, cfg)
                if n:
                    LOG.info("Queued from %s new Gmail command(s)", n)
            except HttpError as exc:
                code = exc.resp.status
                if code in {401, 403, 429}:
                    LOG.error("API returned HTTP %s; worker stopped. Check credentials or quota before restarting.", code)
                    return 1
                LOG.warning("API poll failed (HTTP %s); queued jobs remain local", code)
            except OSError as exc:
                LOG.warning("Gmail poll failed (%s); queued jobs remain local", type(exc).__name__)
            except imaplib.IMAP4.error:
                LOG.error("Gmail IMAP authentication or mailbox request failed; worker stopped.")
                return 1
            ensure_vpn(cfg)
            await drain(q, cfg, publisher)
            await asyncio.sleep(cfg.poll_seconds)
    finally:
        if service is not None:
            await service.stop()


def _answers_from_args(args) -> NicheAnswers:
    languages = tuple(x.strip().lower() for x in args.languages.split(",") if x.strip()) or ("ar",)
    return NicheAnswers(
        interests=args.interests, languages=languages, region=args.region.strip(),
        style=args.style, hours_per_week=args.hours,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="social-pilot")
    subs = parser.add_subparsers(required=True, dest="command")
    for name in ("auth", "poll", "publish", "run", "status"):
        subs.add_parser(name)
    doctor = subs.add_parser("doctor", help="Check configured or alternate LLM endpoints")
    doctor.add_argument(
        "--base-url", action="append", default=[], metavar="URL",
        help="Probe an additional endpoint; pair with one --model and --api-key-env",
    )
    doctor.add_argument("--model", action="append", default=[], metavar="NAME", help="Model for each --base-url probe")
    doctor.add_argument(
        "--api-key-env", action="append", default=[], metavar="NAME",
        help="Environment variable holding each alternate probe's API key",
    )
    web = subs.add_parser("web", help="Open the private, local web dashboard")
    web.add_argument("--port", type=int, default=7860)
    dismiss = subs.add_parser("dismiss", help="Resolve a stopped or uncertain job without retrying it")
    dismiss.add_argument("id", type=int)
    dismiss.add_argument("--checked-platform", required=True, action="store_true")
    onboard_cmd = subs.add_parser(
        "onboard", help="Gmail sign-in, niche selection, brand kit and guided account setup")
    onboard_cmd.add_argument("--interests", required=True, help="Your interests, free text (Arabic or English)")
    onboard_cmd.add_argument("--languages", default="ar", help="Comma-separated content languages, e.g. ar,en")
    onboard_cmd.add_argument("--region", default="", help="Target region, e.g. MENA")
    onboard_cmd.add_argument("--style", default="educational", choices=["educational", "entertainment", "reviews"])
    onboard_cmd.add_argument("--hours", type=int, default=5, help="Hours per week you can spend")
    onboard_cmd.add_argument("--brand-hint", default="", help="Optional name/word the brand should build on")
    onboard_cmd.add_argument("--skip-auth", action="store_true", help="Keep the existing Gmail IMAP connection")
    niche_cmd = subs.add_parser("niche", help="Show the stored or a fresh niche proposal as JSON")
    niche_cmd.add_argument("--interests", default="", help="Re-run selection with new interests instead")
    niche_cmd.add_argument("--languages", default="ar")
    niche_cmd.add_argument("--region", default="")
    niche_cmd.add_argument("--style", default="educational", choices=["educational", "entertainment", "reviews"])
    niche_cmd.add_argument("--hours", type=int, default=5)
    niche_cmd.add_argument("--save", action="store_true", help="Store a fresh proposal (replaces the stored one)")
    brand_cmd = subs.add_parser("brandkit", help="Regenerate the brand kit from the stored niche")
    brand_cmd.add_argument("--brand-hint", default="")
    setup_cmd = subs.add_parser("setup", help="Guided per-platform account setup checklist")
    setup_subs = setup_cmd.add_subparsers(required=True, dest="setup_command")
    setup_subs.add_parser("list")
    done_cmd = setup_subs.add_parser("done")
    done_cmd.add_argument("platform", choices=["youtube", "tiktok", "instagram", "facebook", "mastodon", "bluesky"])
    done_cmd.add_argument("step", type=int)
    reset_cmd = setup_subs.add_parser("reset")
    reset_cmd.add_argument("platform", choices=["youtube", "tiktok", "instagram", "facebook", "mastodon", "bluesky"])
    subs.add_parser("brandassets", help="Generate the channel logo and banner from the brand kit")
    youtube_cmd = subs.add_parser("youtube-setup", help="Preview or apply brand metadata on an owned YouTube channel")
    yt_action = youtube_cmd.add_mutually_exclusive_group()
    yt_action.add_argument("--apply", metavar="PREVIEW_ID", help="Apply the exact preview to the pinned channel")
    yt_action.add_argument("--unattended", action="store_true", help="Apply one exact pre-approved preview without prompts")
    yt_action.add_argument("--status", action="store_true", help="Show the last recorded setup result without network access")
    seo_cmd = subs.add_parser("seo", help="Draft search metadata for a video topic")
    seo_cmd.add_argument("topic")
    seo_cmd.add_argument("--platforms", default="youtube,tiktok,facebook,mastodon,bluesky",
                         help="Comma-separated: youtube,tiktok,facebook,mastodon,bluesky")
    seo_cmd.add_argument("--keywords", default="", help="Extra comma-separated keywords (primary first)")
    seo_cmd.add_argument("--apply", type=int, metavar="JOB_ID",
                         help="Fill empty title/tags and replace the caption on this queued job")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        if len(args.base_url) != len(args.model) or len(args.base_url) != len(args.api_key_env):
            parser.error("each --base-url requires one --model and one --api-key-env, in matching order")
        if any(not value.strip() for value in args.base_url + args.model + args.api_key_env):
            parser.error("--base-url, --model, and --api-key-env values must not be empty")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if os.name == "posix":
        os.umask(0o077)
    try:
        cfg = Settings.from_env()
        ensure_vpn(cfg)
        if args.command == "web":
            from .web import serve_dashboard

            return serve_dashboard(cfg, args.port)
        if args.command == "doctor":
            return run_doctor(cfg, args.base_url, args.model, args.api_key_env)
        q = Queue(cfg.home)
        if args.command == "status":
            # json's default escaping also prevents control characters from acting on the terminal.
            print(json.dumps(q.status(), indent=2))
            return 0
        if args.command == "niche":
            if args.interests:
                proposal = choose_niche(_answers_from_args(args), cfg)
                if args.save:
                    save_niche(q, proposal)
            else:
                proposal = load_niche(q)
                if proposal is None:
                    parser.error("No stored niche; run social-pilot onboard or niche --interests ...")
            print(json.dumps(proposal_dict(proposal), ensure_ascii=False, indent=2))
            return 0
        if args.command == "brandkit":
            with FileLock(cfg.home / "setup.lock", timeout=0):
                kit = rebuild_brand_kit(q, cfg, args.brand_hint)
            if kit is None:
                parser.error("No stored niche; run social-pilot onboard first")
            print(f"Brand kit written under {cfg.home / 'brand'}")
            return 0
        if args.command == "setup":
            if args.setup_command == "list":
                for row in checklist(q):
                    mark = "x" if row["done"] else " "
                    print(f"[{mark}] {row['platform']} {row['step_index']}. {row['title_ar']}\n    {row['title_en']}")
            elif args.setup_command == "done":
                if not mark_done(q, args.platform, args.step):
                    parser.error("Unknown step or already done")
                print("Marked done.")
            else:
                print(f"Reset {reset_platform(q, args.platform)} step(s).")
            return 0
        if args.command == "seo":
            platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
            keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
            result = optimize(args.topic, platforms, cfg, niche=load_niche(q), extra_keywords=keywords)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if args.apply is not None:
                per_job = result.get("youtube") or next(iter(result.values()))
                if not apply_to_job(q, args.apply, per_job):
                    parser.error("Job is not queued; only queued jobs can be edited")
                print(f"Applied to queued job {args.apply}.")
            return 0
        if args.command == "youtube-setup" and args.status:
            print(json.dumps(setup_status(q, cfg), indent=2))
            return 0
        lock = "setup.lock" if args.command in {"auth", "onboard", "brandassets", "youtube-setup"} else "operator.lock"
        with FileLock(cfg.home / lock, timeout=0):
            if args.command == "brandassets":
                manifest = generate_assets(cfg)
                print(json.dumps(manifest, ensure_ascii=False, indent=2))
                if manifest["provider"] == "none":
                    print("Local placeholders written. Set SOCIAL_PILOT_IMAGE_PROVIDER=openai-compatible "
                          "for generated art, or replace the files with your own.")
                return 0
            if args.command == "youtube-setup":
                outcome = setup(q, cfg, args.apply, unattended=args.unattended)
                print(json.dumps(outcome, ensure_ascii=False, indent=2))
                return int(args.unattended and outcome["state"] not in {"applied", "already_current", "already_applied"})
            if args.command == "onboard":
                if not args.skip_auth:
                    authorize_accounts(cfg)
                    print("Gmail IMAP credentials saved locally.")
                result = onboard(q, cfg, _answers_from_args(args), args.brand_hint)
                print(json.dumps(proposal_dict(result.proposal), ensure_ascii=False, indent=2))
                print(f"\nBrand kit: {result.kit_paths[1]}")
                print("Setup progress:", json.dumps(result.setup_progress))
                print("Next: social-pilot setup list")
                if cfg.youtube_setup:
                    print("YouTube / يوتيوب: social-pilot youtube-setup")
                return 0
            if args.command == "auth":
                authorize_accounts(cfg)
                print("Gmail IMAP credentials saved locally.")
            elif args.command == "poll":
                print(f"Accepted Gmail commands: {poll_gmail(q, cfg)}")
            elif args.command == "dismiss":
                if not q.dismiss(args.id):
                    parser.error("Only running or review jobs can be dismissed")
                print("Dismissed without retry.")
            else:
                return asyncio.run(operate(args.command, q, cfg))
    except (SetupError, BrandingError) as exc:
        LOG.error("%s", exc)
        return 1
    except VPNError as exc:
        LOG.error("%s", exc)
        return 1
    except Timeout:
        LOG.error("Another worker is active. Stop it before running this command.")
        return 1
    except RefreshError:
        LOG.error("Optional YouTube authorization expired or was revoked. Run social-pilot auth again.")
        return 1
    except FileNotFoundError:
        LOG.error("Required local credentials were not found. Check the setup guide.")
        return 1
    except imaplib.IMAP4.error:
        LOG.error("Gmail IMAP authentication or mailbox request failed. Check the app password and IMAP access.")
        return 1
    except OSError as exc:
        LOG.error("Local or network operation failed (%s). Check the connection and local data folder.", type(exc).__name__)
        return 1
    except HttpError as exc:
        LOG.error("Optional YouTube API operation failed (HTTP %s). Check YouTube consent and quota.", exc.resp.status)
        return 1
    except ValueError as exc:
        LOG.error("Invalid configuration or credentials (%s). Check the setup guide.", type(exc).__name__)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
