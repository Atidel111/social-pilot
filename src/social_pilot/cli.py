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

from .automation import AutomationEngine, validate_wizard
from .bluesky import BlueskyPublisher
from .branding import BrandingError, generate_assets
from .config import Settings
from .doctor import run_doctor
from .gmail_imap import GmailSource
from .gmail_imap import authorize as authorize_gmail
from .growth_engine import GrowthEngine, GrowthError
from .mastodon import MastodonPublisher
from .niche import NicheAnswers, choose_niche, proposal_dict
from .onboarding import load_niche, onboard, rebuild_brand_kit, save_niche
from .provisioning import (
    CAPABILITIES,
    PLATFORM_GROUPS,
    PLATFORMS,
    ProvisioningError,
    ProvisioningStore,
)
from .provisioning_runner import (
    ProvisioningRunner,
    fetch_verification_code,
    make_driver,
    validate_registry,
)
from .queue import Queue
from .seo import apply_to_job, optimize
from .setup_guide import checklist, mark_done, reset_platform
from .vault import OwnerVault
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
    growth_cmd = subs.add_parser(
        "growth", help="Trend scoring, analytics feedback and cross-post queue")
    growth_subs = growth_cmd.add_subparsers(required=True, dest="growth_command")
    for name in ("ingest-trends", "ingest-analytics"):
        cmd = growth_subs.add_parser(name, help=f"{name} from a JSON list file")
        cmd.add_argument("path")
    plan_cmd = growth_subs.add_parser("plan", help="Plan a staggered draft content queue")
    plan_cmd.add_argument("--brand", required=True)
    plan_cmd.add_argument("--platforms", required=True, help="Comma-separated platforms")
    plan_cmd.add_argument("--pillars", required=True, help="Comma-separated pillars")
    plan_cmd.add_argument("--timezone", default="Africa/Tunis")
    plan_cmd.add_argument("--days", type=int, default=7)
    plan_cmd.add_argument("--per-day", type=int, default=3)
    growth_subs.add_parser("queue", help="Show draft content queue as JSON")
    growth_subs.add_parser("due", help="Show due draft items as JSON")
    growth_subs.add_parser("weights", help="Show learned analytics weights as JSON")
    provision_cmd = subs.add_parser(
        "provision", help="Settings-driven account provisioning board (guided, human checkpoints)")
    provision_subs = provision_cmd.add_subparsers(required=True, dest="provision_command")
    provision_subs.add_parser("list", help="Show provisioning status for enabled platforms")
    provision_subs.add_parser("settings", help="Show stored operator settings as JSON (no secrets)")
    set_cmd = provision_subs.add_parser("set-settings", help="Save operator settings from a JSON file")
    set_cmd.add_argument("path", help="JSON file; passwords/API keys/dates of birth are rejected")
    provision_subs.add_parser("generate", help="Generate profiles and the 30-day calendar")
    provision_subs.add_parser("calendar", help="Show the generated 30-day calendar as JSON")
    platforms_cmd = provision_subs.add_parser(
        "platforms", help="List every provisioning platform by group")
    platforms_cmd.add_argument("--check", action="store_true",
                               help="Fail if any platform is missing registry wiring")
    provision_subs.add_parser("summary", help="Status counts, groups and upcoming retries")
    provision_subs.add_parser("export", help="Print secret-free provisioning state as JSON")
    import_cmd = provision_subs.add_parser(
        "import", help="Import a provisioning export JSON file (secrets rejected)")
    import_cmd.add_argument("path")
    bulk_cmd = provision_subs.add_parser(
        "bulk-start", help="Start/resume runs for all enabled platforms (checkpoints still pause)")
    bulk_cmd.add_argument("--driver", choices=["manual", "extension"], default="manual")
    for name, help_text in (("mark-existing", "Record an existing account (never duplicate it)"),
                            ("record", "Record a newly created account")):
        cmd = provision_subs.add_parser(name, help=help_text)
        cmd.add_argument("platform", choices=PLATFORMS)
        cmd.add_argument("handle")
        cmd.add_argument("--url", default="")
    retry_cmd = provision_subs.add_parser("retry", help="Retry a blocked/failed platform after backoff")
    retry_cmd.add_argument("platform", choices=PLATFORMS)
    retry_cmd.add_argument("--force", action="store_true", help="Ignore the scheduled backoff")
    for name, help_text in (
            ("run-start", "Start/resume browser-assisted provisioning for a platform"),
            ("run-advance", "Execute the next provisioning step (pauses at human checkpoints)"),
            ("run-pause", "Pause the active provisioning run"),
            ("run-status", "Show the latest provisioning run and current step")):
        cmd = provision_subs.add_parser(name, help=help_text)
        cmd.add_argument("platform", choices=PLATFORMS)
        if name in {"run-start", "run-advance"}:
            cmd.add_argument("--driver", choices=["manual", "extension"], default="manual",
                             help="manual = operator browser; extension = Chrome extension driver")
    confirm_cmd = provision_subs.add_parser(
        "run-confirm", help="Confirm a human checkpoint is done in the browser")
    confirm_cmd.add_argument("platform", choices=PLATFORMS)
    confirm_cmd.add_argument("--handle", default="")
    confirm_cmd.add_argument("--url", default="")
    confirm_cmd.add_argument("--existing", action="store_true", help="Record as existing account")
    run_retry_cmd = provision_subs.add_parser("run-retry", help="Retry a blocked/failed run")
    run_retry_cmd.add_argument("platform", choices=PLATFORMS)
    run_retry_cmd.add_argument("--force", action="store_true")
    run_retry_cmd.add_argument("--driver", choices=["manual", "extension"], default="manual")
    code_cmd = provision_subs.add_parser(
        "code", help="Fetch a recent Gmail verification code (official senders only, never stored)")
    code_cmd.add_argument("platform", choices=PLATFORMS)
    code_cmd.add_argument("--confirm", action="store_true",
                          help="Required: confirm you want the code fetched and shown once")


    wizard_cmd = provision_subs.add_parser(
        "wizard", help="One-click onboarding from JSON {settings,preset,vault,start}")
    wizard_cmd.add_argument("path")
    provision_subs.add_parser("automation-plan",
                              help="One-click plan + readiness checklist (no secrets)")
    auto_start = provision_subs.add_parser(
        "automation-start", help="Run all enabled platforms (pauses at owner checkpoints)")
    auto_start.add_argument("--confirm-autofill", action="store_true",
                            help="Confirm vault password/phone auto-fill on official domains")
    provision_subs.add_parser("automation-status",
                              help="Progress %%, checkpoint queue, human-action estimate")
    auto_resume = provision_subs.add_parser(
        "automation-resume", help="Confirm a checkpoint and auto-continue all platforms")
    auto_resume.add_argument("platform", choices=PLATFORMS)
    auto_resume.add_argument("--handle", default="")
    auto_resume.add_argument("--url", default="")
    auto_resume.add_argument("--existing", action="store_true")
    provision_subs.add_parser("automation-retry-due",
                              help="Retry due blocked platforms (backoff/quiet-hours aware)")
    provision_subs.add_parser("vault-status", help="Encrypted owner vault status (masked)")
    vault_set = provision_subs.add_parser(
        "vault-set", help="Save phone/address/password-policy/card-metadata from JSON (encrypted; PAN/CVV rejected)")
    vault_set.add_argument("path")
    provision_subs.add_parser("vault-unlock", help="Verify SOCIAL_PILOT_VAULT_PASSPHRASE unlocks the vault")
    provision_subs.add_parser("vault-lock", help="Lock the vault (clears in-memory key in the dashboard process)")
    for name, help_text in (("vault-reveal", "Reveal a platform password once (confirm required)"),
                            ("vault-regenerate", "Regenerate a platform password (confirm required)"),
                            ("vault-fill", "Auto-fill vault values on the official domain (confirm required)")):
        cmd = provision_subs.add_parser(name, help=help_text)
        cmd.add_argument("platform", choices=PLATFORMS)
        cmd.add_argument("--confirm", action="store_true", help="Required operator confirmation")
        if name == "vault-fill":
            cmd.add_argument("--driver", choices=["manual", "extension"], default="manual")
            cmd.add_argument("--url", default="", help="Defaults to the official signup URL")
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
        if args.command == "provision":
            store = ProvisioningStore(q)
            try:
                if args.provision_command == "set-settings":
                    with open(args.path, encoding="utf-8") as source:
                        settings = store.save_settings(json.load(source), owner=cfg.owner)
                    print(json.dumps(settings, ensure_ascii=False, indent=2))
                elif args.provision_command == "settings":
                    print(json.dumps(store.load_settings(cfg.owner), ensure_ascii=False, indent=2))
                elif args.provision_command == "generate":
                    settings = store.load_settings(cfg.owner)
                    result = store.generate(settings, cfg)
                    print(json.dumps({"source": result["profile"]["source"],
                                      "calendar_days": len(result["calendar"]),
                                      "platforms": sorted(result["profile"]["platforms"])},
                                     ensure_ascii=False, indent=2))
                elif args.provision_command == "calendar":
                    settings = store.load_settings(cfg.owner)
                    print(json.dumps(store.board(settings)["calendar"], ensure_ascii=False, indent=2))
                elif args.provision_command == "platforms":
                    problems = validate_registry()
                    for group, members in PLATFORM_GROUPS.items():
                        print(f"[{group}]")
                        for platform in members:
                            cap = CAPABILITIES[platform]
                            print(f"  {platform}: {cap['label']} ({cap['entity']}) "
                                  f"{cap['signup_url']}")
                    print(f"total: {len(PLATFORMS)} platforms")
                    if problems:
                        parser.error("registry problems: " + "; ".join(problems))
                    if args.check:
                        print("registry check: ok")
                elif args.provision_command == "summary":
                    settings = store.load_settings(cfg.owner)
                    store.ensure_platforms(settings)
                    print(json.dumps(store.summary(), ensure_ascii=False, indent=2))
                elif args.provision_command == "export":
                    print(json.dumps(store.export_state(cfg.owner),
                                     ensure_ascii=False, indent=2))
                elif args.provision_command == "import":
                    with open(args.path, encoding="utf-8") as source:
                        result = store.import_state(json.load(source), owner=cfg.owner)
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                elif args.provision_command == "bulk-start":
                    settings = store.load_settings(cfg.owner)
                    result = ProvisioningRunner(q, store).bulk_start(
                        settings, driver=args.driver)
                    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
                elif args.provision_command in {"mark-existing", "record"}:
                    store.ensure_platforms(store.load_settings(cfg.owner))
                    result = store.record_identity(
                        args.platform, args.handle, args.url,
                        existing=args.provision_command == "mark-existing")
                    print(json.dumps({k: result[k] for k in
                                      ("platform", "status", "handle", "profile_url", "existing_account")},
                                     ensure_ascii=False, indent=2))
                elif args.provision_command.startswith("run-") or args.provision_command == "code":
                    settings = store.load_settings(cfg.owner)
                    store.ensure_platforms(settings)
                    runner = ProvisioningRunner(q, store)
                    if args.provision_command == "code":
                        if not args.confirm:
                            parser.error("code requires --confirm (operator confirmation)")
                        with GmailSource(cfg) as source:
                            found = fetch_verification_code(
                                source, args.platform, operator_confirmed=True)
                        print(json.dumps(
                            {"code": found.code, "sender": found.sender,
                             "received_at": found.received_at, "expires_at": found.expires_at}
                            if found else {"code": None}, ensure_ascii=False, indent=2))
                    elif args.provision_command == "run-start":
                        run = runner.start(args.platform, settings, driver=args.driver)
                        print(json.dumps(run, ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "run-advance":
                        run = runner.advance(args.platform, settings,
                                             driver=make_driver(args.driver))
                        print(json.dumps(run, ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "run-pause":
                        print(json.dumps(runner.pause(args.platform),
                                         ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "run-confirm":
                        run = runner.confirm_checkpoint(args.platform, settings,
                                                        handle=args.handle, profile_url=args.url,
                                                        existing=args.existing)
                        print(json.dumps(run, ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "run-retry":
                        run = runner.retry(args.platform, settings, force=args.force,
                                           driver=args.driver)
                        print(json.dumps(run, ensure_ascii=False, indent=2, default=str))
                    else:
                        print(json.dumps(runner.latest_run(args.platform),
                                         ensure_ascii=False, indent=2, default=str))

                elif args.provision_command in {"wizard", "automation-plan",
                                                "automation-start", "automation-status",
                                                "automation-resume", "automation-retry-due"}:
                    engine = AutomationEngine(q, store, ProvisioningRunner(q, store),
                                              OwnerVault(q), cfg)
                    if args.provision_command == "wizard":
                        with open(args.path, encoding="utf-8") as source:
                            payload = json.load(source)
                        wizard = validate_wizard(payload, owner=cfg.owner)
                        settings = store.save_settings(wizard["settings"], owner=cfg.owner)
                        if wizard["vault_profile"] is not None:
                            OwnerVault(q).save_profile(wizard["vault_profile"])
                        result = {"preset": wizard["preset"],
                                  "readiness": engine.readiness(settings),
                                  "plan": engine.plan(settings)}
                        if isinstance(payload, dict) and payload.get("start") is True:
                            gmail_source = None
                            if settings["automation"]["gmail_code_opt_in"]:
                                gmail_source = GmailSource(cfg)
                                gmail_source.__enter__()
                            try:
                                result["run_all"] = engine.run_all(
                                    settings, gmail_source=gmail_source,
                                    confirm_autofill=payload.get("confirm_autofill") is True)
                            finally:
                                if gmail_source is not None:
                                    gmail_source.__exit__(None, None, None)
                        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "automation-plan":
                        settings = store.load_settings(cfg.owner)
                        print(json.dumps({"plan": engine.plan(settings),
                                          "readiness": engine.readiness(settings)},
                                         ensure_ascii=False, indent=2, default=str))
                    elif args.provision_command == "automation-status":
                        print(json.dumps(engine.progress(), ensure_ascii=False,
                                         indent=2, default=str))
                    else:
                        settings = store.load_settings(cfg.owner)
                        gmail_source = None
                        if settings["automation"]["gmail_code_opt_in"]:
                            gmail_source = GmailSource(cfg)
                            gmail_source.__enter__()
                        try:
                            if args.provision_command == "automation-start":
                                result = engine.run_all(
                                    settings, gmail_source=gmail_source,
                                    confirm_autofill=args.confirm_autofill)
                            elif args.provision_command == "automation-retry-due":
                                result = engine.retry_due(settings,
                                                          gmail_source=gmail_source)
                            else:
                                result = engine.resume(
                                    args.platform, settings, handle=args.handle,
                                    profile_url=args.url, existing=args.existing,
                                    gmail_source=gmail_source)
                        finally:
                            if gmail_source is not None:
                                gmail_source.__exit__(None, None, None)
                        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
                elif args.provision_command.startswith("vault-"):
                    vault = OwnerVault(q)
                    if args.provision_command == "vault-status":
                        print(json.dumps(vault.status(), ensure_ascii=False, indent=2))
                    elif args.provision_command == "vault-set":
                        with open(args.path, encoding="utf-8") as source:
                            result = vault.save_profile(json.load(source))
                        print(json.dumps(result, ensure_ascii=False, indent=2))
                    elif args.provision_command == "vault-unlock":
                        print(json.dumps(vault.unlock(), ensure_ascii=False, indent=2))
                    elif args.provision_command == "vault-lock":
                        print(json.dumps(vault.lock(), ensure_ascii=False, indent=2))
                    elif args.provision_command == "vault-reveal":
                        if not args.confirm:
                            parser.error("vault-reveal requires --confirm")
                        print(json.dumps(vault.reveal(args.platform, confirm=True),
                                         ensure_ascii=False, indent=2))
                    elif args.provision_command == "vault-regenerate":
                        if not args.confirm:
                            parser.error("vault-regenerate requires --confirm")
                        vault.password_for(args.platform, regenerate=True)
                        print(json.dumps({"platform": args.platform, "regenerated": True}, indent=2))
                    elif args.provision_command == "vault-fill":
                        if not args.confirm:
                            parser.error("vault-fill requires --confirm")
                        url = args.url or CAPABILITIES[args.platform]["signup_url"]
                        values = vault.fill_values(args.platform, url, confirm=True)
                        if args.driver == "extension":
                            from .provisioning_runner import ExtensionDriver
                            result = ExtensionDriver().fill_secrets(args.platform, url, values)
                        else:
                            result = {"outcome": "manual_copy", "url": url, "values": values,
                                      "auto_hide_seconds": 30}
                        print(json.dumps(result, ensure_ascii=False, indent=2))
                elif args.provision_command == "retry":
                    store.ensure_platforms(store.load_settings(cfg.owner))
                    result = store.retry(args.platform, force=args.force)
                    print(f"{result['platform']}: {result['status']}")
                else:
                    settings = store.load_settings(cfg.owner)
                    for account in store.board(settings)["platforms"]:
                        done = sum(1 for task in account["tasks"] if task["status"] == "done")
                        print(f"{account['platform']}: {account['status']} "
                              f"handle=@{account['handle'] or '-'} tasks={done}/{len(account['tasks'])}"
                              + (f" blocker={account['blocker_detail']}" if account["blocker_detail"] else ""))
            except (ProvisioningError, ValueError, OSError) as exc:
                parser.error(str(exc))
            return 0
        if args.command == "growth":
            engine = GrowthEngine(q)
            try:
                if args.growth_command in {"ingest-trends", "ingest-analytics"}:
                    with open(args.path, encoding="utf-8") as source:
                        rows = json.load(source)
                    if isinstance(rows, dict):
                        rows = rows.get("rows", [])
                    result = (engine.ingest_trends(rows) if args.growth_command == "ingest-trends"
                              else engine.ingest_analytics(rows))
                elif args.growth_command == "plan":
                    result = engine.plan_queue(
                        brand=args.brand,
                        platforms=[p.strip() for p in args.platforms.split(",") if p.strip()],
                        pillars=[p.strip() for p in args.pillars.split(",") if p.strip()],
                        timezone_name=args.timezone, days=args.days, per_day=args.per_day)
                elif args.growth_command == "queue":
                    result = engine.queue()
                elif args.growth_command == "due":
                    result = engine.due()
                else:
                    result = engine.weights()
            except (GrowthError, ValueError, OSError) as exc:
                parser.error(str(exc))
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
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
