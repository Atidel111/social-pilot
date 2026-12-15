"""Single-owner, loopback-only dashboard. Never expose the port to a network."""
from __future__ import annotations

import hashlib
import hmac
import imaplib
import json
import re
import secrets
import sqlite3
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from threading import Event, Thread

from filelock import FileLock, Timeout
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from social_publish_mcp.models import PostJob
from social_publish_mcp.runner import duplicate_problems, job_from_dict, parse_time, validate

from . import __version__
from .automation import AutomationEngine, preset_platforms, validate_wizard
from .bluesky import validate_job as validate_bluesky_job
from .branding import MAX_BANNER_BYTES, generate_assets
from .config import Settings
from .gmail_imap import MESSAGE_ID, GmailSource, save_credentials
from .intelligence import analyze_page, rank_controls
from .mastodon import validate_job as validate_mastodon_job
from .niche import CATALOG, NicheAnswers, catalog_proposal, choose_niche
from .onboarding import load_niche, onboard
from .provisioning import (
    CAPABILITIES,
    GROUP_LABELS,
    PLATFORM_GROUPS,
    PLATFORMS,
    STATUSES,
    ProvisioningError,
    ProvisioningStore,
    validate_settings,
)
from .provisioning_runner import (
    ProvisioningRunner,
    fetch_verification_code,
    make_driver,
    validate_registry,
)
from .queue import Queue
from .setup_guide import STEPS, checklist, set_step
from .vault import OwnerVault, reject_card_secrets
from .vpn import VPNError, ensure_vpn, monitor_vpn
from .youtube_setup import CHANNEL_ID, setup, setup_status

PREVIEW_ID = re.compile(r"[a-f0-9]{64}")
FILES = {
    "kit": ("brand/brand-kit.md", "text/markdown"),
    "logo": ("brand/assets/logo.png", "image/png"),
    "banner": ("brand/assets/banner.png", "image/png"),
}
DEFAULTS = {"niche": "", "audience": "", "interests": "", "language": "ar", "style": "educational", "hours": 5,
            "name": "", "location": "", "brand": ""}


def read_json(q: Queue, key: str, fallback: dict) -> dict:
    raw = q.get_profile(key)
    return json.loads(raw) if raw else fallback


def write_json(q: Queue, key: str, value: dict) -> None:
    q.set_profile(key, json.dumps(value, ensure_ascii=False))


def build_workspace(q: Queue, cfg: Settings) -> dict:
    form = read_json(q, "web_inputs", DEFAULTS)
    if not (form["niche"] or form["interests"]):
        raise ValueError("Save a niche or interests first")
    answers = NicheAnswers(form["interests"], ("ar", "en") if form["language"] == "both" else (form["language"],),
                           form["location"], form["style"], form["hours"])
    proposal = catalog_proposal(form["niche"]) if form["niche"] else choose_niche(answers, cfg)
    if form["audience"]:
        proposal = replace(proposal, audience_en=form["audience"], audience_ar=form["audience"])
    # The separate brand field is the public-facing name; legal name and birthdate stay private.
    onboard(q, cfg, answers, form["brand"], proposal=proposal)
    write_json(q, "web_run", {"state": "artwork"})
    manifest = generate_assets(cfg)
    return {"state": "ready", "artwork": manifest["provider"]}


def channel_preview(q: Queue, cfg: Settings) -> dict:
    # The UI renders only the reviewed fields. Don't expose local paths or provider responses in HTML.
    data = setup(q, cfg)
    banner = (data.get("banner") or {}).get("asset") or {}
    return {key: data[key] for key in ("state", "channel_id", "current_name", "pin_required", "changes",
                                       "preview_id", "note", "channels", "create_guide", "studio_manual") if key in data} | {
        "banner_sha": banner.get("sha256"), "banner_bytes": banner.get("bytes"),
    }


def create_app(cfg: Settings, port: int = 7860, *, secret: str | None = None) -> Flask:
    if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+", cfg.owner):
        raise ValueError("Set SOCIAL_PILOT_GMAIL_ACCOUNT to the exact owner address")
    if not 1024 <= port <= 65535:
        raise ValueError("Use a port between 1024 and 65535")
    q = Queue(cfg.home)
    with q.connect() as db:
        db.execute("INSERT OR IGNORE INTO profile(key,value) VALUES('web_owner',?)", (cfg.owner,))
        saved_owner = db.execute("SELECT value FROM profile WHERE key='web_owner'").fetchone()[0]
        if saved_owner != cfg.owner:
            raise ValueError("This data folder belongs to a different dashboard owner")
    origin = f"http://127.0.0.1:{port}"
    app = Flask(__name__)
    app.config.update(SECRET_KEY=secret or secrets.token_hex(32), TRUSTED_HOSTS=["127.0.0.1"],
                      SESSION_COOKIE_NAME=f"social_pilot_{port}", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
                      MAX_CONTENT_LENGTH=16384, MAX_FORM_MEMORY_SIZE=16384)

    def lock() -> FileLock:
        return FileLock(cfg.home / "setup.lock", timeout=0, thread_local=False)

    @app.before_request
    def guard():
        try:
            ensure_vpn(cfg)
        except VPNError:
            app.logger.warning("VPN check failed; request refused")
            abort(503, description="The required VPN is not connected.")
        if request.host != f"127.0.0.1:{port}":
            abort(400)
        if request.method == "POST" and not request.path.startswith("/api/"):
            if request.headers.get("Origin", origin) != origin:
                abort(403)
            expected = session.get("csrf", "")
            supplied = request.form.get("csrf", "")
            if not expected or not supplied.isascii() or not hmac.compare_digest(expected, supplied):
                abort(403)
        if request.endpoint not in {"home", "locale", "connect", "static"}:
            if session.get("owner") != cfg.owner:
                return redirect(url_for("home"))
        return None

    @app.after_request
    def headers(response):
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "same-origin",
                                 "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                                            "frame-ancestors 'none'; form-action 'self'"})
        return response

    @app.context_processor
    def common():
        lang = session.get("lang", "en")
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return {"lang": lang, "t": lambda en, ar: ar if lang == "ar" else en, "csrf": session["csrf"],
                "version": __version__, "signed_in": session.get("owner") == cfg.owner}

    def signed_in():
        lang = session.get("lang", "en")
        session.clear()
        session["lang"] = lang
        session["owner"] = cfg.owner
        session.permanent = True
        return redirect(url_for("dashboard"))

    @app.get("/")
    def home():
        if session.get("owner") == cfg.owner:
            return redirect(url_for("dashboard"))
        return render_template("login.html", owner=cfg.owner)

    @app.post("/language")
    def locale():
        session["lang"] = "ar" if request.form.get("lang") == "ar" else "en"
        if session.get("owner") == cfg.owner and request.form.get("page") in {"settings", "provisioning"}:
            return redirect(url_for(request.form["page"]))
        return redirect(url_for("home"))

    @app.post("/connect")
    def connect():
        try:
            save_credentials(cfg, request.form.get("app_password", ""))
            return signed_in()
        except Exception as exc:
            app.logger.warning("Gmail IMAP sign-in failed (%s)", type(exc).__name__)
            flash("imap_error")
            return redirect(url_for("home"))

    @app.post("/logout")
    def logout():
        lang = session.get("lang", "en")
        session.clear()
        session["lang"] = lang
        return redirect(url_for("home"))

    @app.get("/dashboard")
    def dashboard():
        run = read_json(q, "web_run", {})
        if run.get("state") in {"brand", "artwork", "channel"}:
            try:
                with lock():
                    run = read_json(q, "web_run", {})
                    if run.get("state") in {"brand", "artwork", "channel"}:
                        run = {"state": "interrupted"}
                        write_json(q, "web_run", run)
            except Timeout:
                pass
        saved_preview = read_json(q, "web_preview", {})
        choices = read_json(q, "web_inputs", DEFAULTS)
        yt = setup_status(q, cfg)
        if ((yt["last_write"] or {}).get("state") != "review_required"
                and saved_preview.get("state") == "preview" and not saved_preview.get("pin_required")
                and saved_preview.get("preview_id") and run.get("state") not in {"brand", "artwork", "channel"}):
            # Only a session that rendered this exact preview can submit the corresponding approval.
            session["shown_preview"] = saved_preview["preview_id"]
        else:
            session.pop("shown_preview", None)
        return render_template("dashboard.html", owner=cfg.owner, run=run, steps=checklist(q), platforms=STEPS,
                               status=q.status(job_labels=True), choices=choices, proposal=load_niche(q), yt=yt,
                               accounts=q.list_accounts(), intelligence=q.intelligence_history(12),
                               preview=saved_preview, yt_enabled=cfg.youtube_setup,
                               downloads={key for key, (path, _) in FILES.items() if (cfg.home / path).is_file()
                                          and (run.get("state") == "ready" or not run)})

    def gmail_page_error(exc: Exception) -> tuple[str, int]:
        if isinstance(exc, FileNotFoundError):
            return "gmail_not_connected", 409
        if isinstance(exc, KeyError):
            return "Gmail message was not found.", 404
        if isinstance(exc, ValueError):
            return str(exc), 400
        if isinstance(exc, (imaplib.IMAP4.error, OSError)):
            app.logger.warning("Gmail IMAP request failed (%s)", type(exc).__name__)
            return "Gmail IMAP login or mailbox request failed; verify IMAP access and the app password.", 502
        app.logger.warning("Gmail mailbox request failed (%s)", type(exc).__name__)
        return "Gmail mailbox request failed; check the local connection and try again.", 502

    @app.get("/gmail")
    def gmail_page():
        query = request.args.get("q", "in:inbox newer_than:30d")[:300]
        message_id = request.args.get("message", "")
        page_token = request.args.get("page_token") or None
        result = None
        message = None
        error = ""
        try:
            with GmailSource(cfg) as source:
                status = source.profile()
                if message_id:
                    message = source.message_summary(message_id)
                else:
                    result = source.search_messages(query, limit=25, page_token=page_token)
        except Exception as exc:
            error, _ = gmail_page_error(exc)
            status = {"email": cfg.owner, "messages_total": 0, "threads_total": 0}
        return render_template("gmail.html", page="gmail", status=status, query=query,
                               result=result, message=message, error=error)

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        current = read_json(q, "web_inputs", DEFAULTS)
        if request.method == "POST":
            limits = {"niche": 50, "audience": 160, "interests": 250, "language": 5, "style": 20, "hours": 3,
                      "name": 80, "location": 80, "brand": 50}
            values = {key: request.form.get(key, "").strip() for key in limits}
            try:
                if any(len(value) > limits[key] or any(ord(c) < 32 for c in value) for key, value in values.items()):
                    raise ValueError
                ok_niches = {n.key for n in CATALOG} | {""}
                if (values["niche"] not in ok_niches or not (values["niche"] or values["interests"])
                        or values["language"] not in {"ar", "en", "both"}
                        or values["style"] not in {"educational", "entertainment", "reviews"}):
                    raise ValueError
                hours = int(values["hours"])
                if not 1 <= hours <= 168:
                    raise ValueError
                values["hours"] = hours
                with lock():
                    prior = read_json(q, "web_inputs", DEFAULTS)
                    write_json(q, "web_inputs", values)
                    if any(values[k] != prior.get(k) for k in values if k != "name"):
                        write_json(q, "web_preview", {})
                        write_json(q, "web_run", {"state": "changed"})
                flash("saved")
                return redirect(url_for("dashboard"))
            except ValueError:
                flash("invalid")
            except Timeout:
                flash("busy")
            current = values
        return render_template("settings.html", page="settings", catalog=CATALOG, values=current)


    store = ProvisioningStore(q)
    runner = ProvisioningRunner(q, store)
    vault = OwnerVault(q)
    automation = AutomationEngine(q, store, runner, vault, cfg)

    def provisioning_settings_from_form() -> dict:
        form = request.form
        return {
            "gmail": cfg.owner,
            "brand_name": form.get("brand_name", ""), "brand_hint": form.get("brand_hint", ""),
            "niche": form.get("niche", ""), "audience": form.get("audience", ""),
            "languages": [x.strip() for x in form.get("languages", "en,ar").split(",") if x.strip()],
            "persona": {"name": form.get("persona_name", ""),
                        "description": form.get("persona_description", ""),
                        "voice": form.get("persona_voice", ""),
                        "catchphrase": form.get("persona_catchphrase", "")},
            "timezone": form.get("timezone", "Africa/Tunis"),
            "schedule": {"long_form_day": form.get("long_form_day", "fri"),
                         "long_form_time": form.get("long_form_time", "17:00"),
                         "short_days": form.getlist("short_days") or ["tue", "sat"],
                         "short_time": form.get("short_time", "18:30"),
                         "posts_per_week": int(form.get("posts_per_week", "5") or 5)},
            "monetization": {"goal": form.get("money_goal", ""),
                             "monthly_target": float(form.get("monthly_target", "0") or 0),
                             "currency": form.get("currency", "USD")},
            "ai": {"provider": form.get("ai_provider", "none"), "model": form.get("ai_model", ""),
                   "secret_ref": form.get("ai_secret_ref", "SOCIAL_PILOT_LLM_API_KEY"),
                   "base_url": form.get("ai_base_url", "https://api.openai.com/v1")},
            "enabled_platforms": form.getlist("enabled_platforms") or list(PLATFORMS),
            "automation": {"goal": form.get("automation_goal", "all"),
                           "driver": form.get("automation_driver", "manual"),
                           "gmail_code_opt_in": form.get("gmail_code_opt_in") == "1",
                           "autofill_owner_fields": form.get("autofill_owner_fields") == "1",
                           "max_retry_attempts": int(form.get("max_retry_attempts", "5") or 5),
                           "quiet_start": form.get("quiet_start", "23:00"),
                           "quiet_end": form.get("quiet_end", "07:00")},
        }

    def provisioning_action(platform: str, data: dict) -> dict:
        action = str(data.get("action", ""))
        if action == "transition":
            return store.transition(platform, str(data.get("status", "")),
                                    blocker_code=str(data.get("blocker_code", ""))[:80],
                                    blocker_detail=str(data.get("blocker_detail", ""))[:500])
        if action in {"mark_existing", "record_identity"}:
            return store.record_identity(platform, str(data.get("handle", "")),
                                         str(data.get("profile_url", "")),
                                         existing=action == "mark_existing")
        if action == "confirm_human":
            return store.confirm_human_step(platform, str(data.get("task_key", "human_verification")),
                                            next_status=str(data.get("next_status", "creating")))
        if action == "retry":
            return store.retry(platform, force=bool(data.get("force")))
        if action == "task":
            return store.set_task(platform, str(data.get("task_key", "")),
                                  bool(data.get("done")) and str(data.get("done")) != "0")
        settings = store.load_settings(cfg.owner)
        if action == "run_start":
            return {"run": runner.start(platform, settings,
                                        driver=str(data.get("driver", "manual")))}
        if action == "run_advance":
            driver_name = str(data.get("driver", "") or "")
            return {"run": runner.advance(platform, settings,
                                          driver=make_driver(driver_name) if driver_name else None)}
        if action == "run_pause":
            return {"run": runner.pause(platform)}
        if action == "run_confirm":
            return {"run": runner.confirm_checkpoint(
                platform, settings, handle=str(data.get("handle", "")),
                profile_url=str(data.get("profile_url", "")),
                existing=bool(data.get("existing")) and str(data.get("existing")) != "0")}
        if action == "run_retry":
            return {"run": runner.retry(platform, settings,
                                        force=bool(data.get("force")) and str(data.get("force")) != "0",
                                        driver=str(data.get("driver", "manual")))}
        raise ProvisioningError(f"unknown action: {action}")

    @app.get("/provisioning")
    def provisioning():
        settings = store.load_settings(cfg.owner)
        board = store.board(settings)
        query = request.args.get("q", "").strip().casefold()
        group = request.args.get("group", "")
        status = request.args.get("status", "")
        visible = [account for account in board["platforms"]
                   if (not group or account["capability"]["group"] == group)
                   and (not status or account["status"] == status)
                   and (not query or query in account["platform"]
                        or query in account["capability"]["label"].casefold()
                        or query in (account["handle"] or "").casefold())]
        return render_template("provisioning.html", page="provisioning", owner=cfg.owner,
                               settings=settings, board=board, platforms=PLATFORMS,
                               capabilities=CAPABILITIES, groups=PLATFORM_GROUPS,
                               group_labels=GROUP_LABELS, statuses=STATUSES,
                               visible=visible, filter_q=query, filter_group=group,
                               filter_status=status,
                               runs={p: runner.latest_run(p) for p in PLATFORMS}, vault=vault.status(),
                               automation_progress=automation.progress(settings),
                               automation_readiness=automation.readiness(settings))


    def vault_profile_from_form() -> dict:
        form = request.form
        reject_card_secrets(form.to_dict())
        return {
            "phone": form.get("phone", ""),
            "address": {"full_name": form.get("full_name", ""), "street": form.get("street", ""),
                        "city": form.get("city", ""), "region": form.get("region", ""),
                        "postal_code": form.get("postal_code", ""),
                        "country": form.get("country", "")},
            "password_policy": {"mode": form.get("password_mode", "generate"),
                                "length": form.get("password_length", "20"),
                                "symbols": form.get("password_symbols") == "1"},
            "user_password": form.get("user_password", ""),
            "payment": {"brand": form.get("card_brand", ""), "last4": form.get("card_last4", ""),
                        "exp_month": form.get("card_exp_month", ""),
                        "exp_year": form.get("card_exp_year", ""),
                        "cardholder_name": form.get("cardholder_name", ""),
                        "billing_same_as_address": True},
        }

    @app.post("/provisioning/vault")
    def provisioning_vault_save():
        try:
            with lock():
                vault.save_profile(vault_profile_from_form())
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning", _anchor="vault"))

    @app.post("/provisioning/vault/<action>")
    def provisioning_vault_action(action: str):
        try:
            with lock():
                if action == "unlock":
                    vault.unlock()
                elif action == "lock":
                    vault.lock()
                else:
                    abort(404)
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning", _anchor="vault"))


    @app.post("/provisioning/wizard")
    def provisioning_wizard():
        """One-click onboarding: preset + settings already entered + start."""
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                preset = request.form.get("preset", settings["automation"]["goal"])
                settings = {**settings, "enabled_platforms": preset_platforms(preset),
                            "automation": {**settings["automation"], "goal": preset,
                                           "driver": request.form.get("driver", "manual"),
                                           "gmail_code_opt_in":
                                               request.form.get("gmail_code_opt_in") == "1",
                                           "autofill_owner_fields":
                                               request.form.get("autofill_owner_fields") == "1"}}
                settings = store.save_settings(settings, owner=cfg.owner)
                gmail_source = None
                if settings["automation"]["gmail_code_opt_in"]:
                    gmail_source = GmailSource(cfg)
                    gmail_source.__enter__()
                try:
                    automation.run_all(settings, gmail_source=gmail_source,
                                       confirm_autofill=settings["automation"]
                                       ["autofill_owner_fields"])
                finally:
                    if gmail_source is not None:
                        gmail_source.__exit__(None, None, None)
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning", _anchor="automation"))

    @app.post("/provisioning/automation/<action>")
    def provisioning_automation(action: str):
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                gmail_source = None
                if settings["automation"]["gmail_code_opt_in"]:
                    gmail_source = GmailSource(cfg)
                    gmail_source.__enter__()
                try:
                    if action == "start":
                        automation.run_all(settings, gmail_source=gmail_source,
                                           confirm_autofill=request.form.get(
                                               "confirm_autofill") == "1")
                    elif action == "retry-due":
                        automation.retry_due(settings, gmail_source=gmail_source)
                    elif action == "resume":
                        platform = request.form.get("platform", "")
                        if platform not in PLATFORMS:
                            abort(404)
                        automation.resume(platform, settings,
                                          handle=request.form.get("handle", ""),
                                          profile_url=request.form.get("profile_url", ""),
                                          existing=request.form.get("existing") == "1",
                                          gmail_source=gmail_source)
                    else:
                        abort(404)
                finally:
                    if gmail_source is not None:
                        gmail_source.__exit__(None, None, None)
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning", _anchor="automation"))

    @app.post("/provisioning/bulk-start")
    def provisioning_bulk_start():
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                runner.bulk_start(settings, driver=request.form.get("driver", "manual"))
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning"))

    @app.get("/provisioning/export.json")
    def provisioning_export():
        payload = json.dumps(store.export_state(cfg.owner), ensure_ascii=False, indent=2)
        return send_file(BytesIO(payload.encode()), mimetype="application/json",
                         as_attachment=True, download_name="social-pilot-provisioning.json")

    @app.post("/provisioning/import")
    def provisioning_import():
        request.max_content_length = 2_000_000  # export JSON exceeds the small default cap
        try:
            with lock():
                store.import_state(json.loads(request.form.get("payload", "")), owner=cfg.owner)
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning"))

    @app.post("/provisioning/settings")
    def provisioning_save_settings():
        try:
            with lock():
                store.save_settings(provisioning_settings_from_form(), owner=cfg.owner)
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning"))

    @app.post("/provisioning/generate")
    def provisioning_generate():
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                store.generate(settings, cfg)
            flash("provisioning_generated")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning"))

    @app.post("/provisioning/<platform>/action")
    def provisioning_platform_action(platform: str):
        if platform not in PLATFORMS:
            abort(404)
        try:
            with lock():
                store.ensure_platforms(store.load_settings(cfg.owner))
                provisioning_action(platform, request.form.to_dict())
            flash("saved")
        except (ProvisioningError, ValueError):
            flash("provisioning_invalid")
        except Timeout:
            flash("busy")
        return redirect(url_for("provisioning", _anchor=f"platform-{platform}"))

    @app.route("/api/v1/platform-settings", methods=["GET", "PUT"])
    def api_platform_settings():
        if request.method == "GET":
            return jsonify({"settings": store.load_settings(cfg.owner)})
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON settings object required"}), 400
        try:
            with lock():
                settings = store.save_settings(body.get("settings", body), owner=cfg.owner)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"settings": settings})

    @app.get("/api/v1/provisioning")
    def api_provisioning():
        settings = store.load_settings(cfg.owner)
        return jsonify({"settings": settings, **store.board(settings),
                        "groups": {group: list(members)
                                   for group, members in PLATFORM_GROUPS.items()},
                        "registry_problems": validate_registry(),
                        "runs": {p: runner.latest_run(p) for p in PLATFORMS}})

    @app.get("/api/v1/provisioning/export")
    def api_provisioning_export():
        return jsonify(store.export_state(cfg.owner))

    @app.post("/api/v1/provisioning/import")
    def api_provisioning_import():
        request.max_content_length = 2_000_000  # export JSON exceeds the small default cap
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON provisioning export required"}), 400
        try:
            with lock():
                result = store.import_state(body, owner=cfg.owner)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.post("/api/v1/provisioning/bulk-start")
    def api_provisioning_bulk_start():
        body = request.get_json(silent=True) or {}
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                result = runner.bulk_start(settings,
                                           driver=str(body.get("driver", "manual")))
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.get("/api/v1/provisioning/<platform>")
    def api_provisioning_platform(platform: str):
        if platform not in PLATFORMS:
            return jsonify({"error": "unknown platform"}), 404
        store.ensure_platforms(store.load_settings(cfg.owner))
        try:
            return jsonify({"platform": store.get(platform), "run": runner.latest_run(platform)})
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 404

    @app.post("/api/v1/provisioning/generate")
    def api_provisioning_generate():
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                result = store.generate(settings, cfg)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.post("/api/v1/provisioning/<platform>/action")
    def api_provisioning_action(platform: str):
        if platform not in PLATFORMS:
            return jsonify({"error": "unknown platform"}), 404
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON action object required"}), 400
        try:
            with lock():
                store.ensure_platforms(store.load_settings(cfg.owner))
                result = provisioning_action(platform, body)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"platform": result})


    @app.route("/api/v1/vault", methods=["GET", "PUT"])
    def api_vault():
        if request.method == "GET":
            return jsonify({"vault": vault.status()})
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON vault profile required"}), 400
        try:
            reject_card_secrets(body)
            with lock():
                result = vault.save_profile(body.get("profile", body))
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"vault": result})

    @app.post("/api/v1/vault/<action>")
    def api_vault_action(action: str):
        body = request.get_json(silent=True) or {}
        try:
            reject_card_secrets(body)
            with lock():
                if action == "unlock":
                    result = vault.unlock()
                elif action == "lock":
                    result = vault.lock()
                elif action == "reveal":
                    platform = str(body.get("platform", ""))
                    if platform not in PLATFORMS:
                        return jsonify({"error": "unknown platform"}), 404
                    result = vault.reveal(platform, confirm=body.get("confirm") is True)
                elif action == "regenerate":
                    platform = str(body.get("platform", ""))
                    if platform not in PLATFORMS:
                        return jsonify({"error": "unknown platform"}), 404
                    if body.get("confirm") is not True:
                        return jsonify({"error": "operator confirmation required"}), 400
                    vault.password_for(platform, regenerate=True)
                    result = {"platform": platform, "regenerated": True}
                elif action == "fill":
                    platform = str(body.get("platform", ""))
                    if platform not in PLATFORMS:
                        return jsonify({"error": "unknown platform"}), 404
                    url = str(body.get("url") or CAPABILITIES[platform]["signup_url"])
                    values = vault.fill_values(platform, url,
                                               confirm=body.get("confirm") is True)
                    driver_name = str(body.get("driver", "manual"))
                    if driver_name == "extension":
                        from .provisioning_runner import ExtensionDriver
                        result = ExtensionDriver().fill_secrets(platform, url, values)
                    elif driver_name == "manual":
                        # Copy-on-confirm: values shown once to the signed-in owner.
                        result = {"outcome": "manual_copy", "url": url, "values": values,
                                  "auto_hide_seconds": 30}
                    else:
                        return jsonify({"error": "driver must be manual or extension"}), 400
                elif action == "payment-checkpoint":
                    result = vault.payment_checkpoint()
                else:
                    return jsonify({"error": "unknown vault action"}), 404
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"vault": result})


    @app.get("/api/v1/automation/plan")
    def api_automation_plan():
        settings = store.load_settings(cfg.owner)
        return jsonify({"plan": automation.plan(settings),
                        "readiness": automation.readiness(settings)})

    @app.get("/api/v1/automation/status")
    def api_automation_status():
        return jsonify({"progress": automation.progress()})

    @app.post("/api/v1/automation/wizard")
    def api_automation_wizard():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON wizard object required"}), 400
        try:
            reject_card_secrets(body)
            with lock():
                wizard = validate_wizard(body, owner=cfg.owner)
                settings = store.save_settings(wizard["settings"], owner=cfg.owner)
                if wizard["vault_profile"] is not None:
                    vault.save_profile(wizard["vault_profile"])
                result = {"preset": wizard["preset"], "settings": settings,
                          "readiness": automation.readiness(settings),
                          "plan": automation.plan(settings)}
                if body.get("start") is True:
                    gmail_source = None
                    if settings["automation"]["gmail_code_opt_in"]:
                        gmail_source = GmailSource(cfg)
                        gmail_source.__enter__()
                    try:
                        result["run_all"] = automation.run_all(
                            settings, gmail_source=gmail_source,
                            confirm_autofill=body.get("confirm_autofill") is True)
                    finally:
                        if gmail_source is not None:
                            gmail_source.__exit__(None, None, None)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.post("/api/v1/automation/<action>")
    def api_automation_action(action: str):
        body = request.get_json(silent=True) or {}
        try:
            with lock():
                settings = store.load_settings(cfg.owner)
                validate_settings(settings, owner=cfg.owner)
                gmail_source = None
                if settings["automation"]["gmail_code_opt_in"]:
                    gmail_source = GmailSource(cfg)
                    gmail_source.__enter__()
                try:
                    if action == "start":
                        result = automation.run_all(
                            settings, gmail_source=gmail_source,
                            confirm_autofill=body.get("confirm_autofill") is True)
                    elif action == "retry-due":
                        result = automation.retry_due(settings,
                                                      gmail_source=gmail_source)
                    elif action == "resume":
                        platform = str(body.get("platform", ""))
                        if platform not in PLATFORMS:
                            return jsonify({"error": "unknown platform"}), 404
                        result = automation.resume(
                            platform, settings, handle=str(body.get("handle", "")),
                            profile_url=str(body.get("profile_url", "")),
                            existing=body.get("existing") is True,
                            gmail_source=gmail_source)
                    else:
                        return jsonify({"error": "unknown automation action"}), 404
                finally:
                    if gmail_source is not None:
                        gmail_source.__exit__(None, None, None)
        except Timeout:
            return jsonify({"error": "setup is busy"}), 409
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    @app.post("/api/v1/provisioning/<platform>/code")
    def api_provisioning_code(platform: str):
        """One-time Gmail code fetch; requires explicit operator confirmation.

        The code is returned once to the signed-in owner and never stored,
        logged or audited.
        """
        if platform not in PLATFORMS:
            return jsonify({"error": "unknown platform"}), 404
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify({"error": "operator confirmation required: {\"confirm\": true}"}), 400
        try:
            with GmailSource(cfg) as source:
                found = fetch_verification_code(source, platform, operator_confirmed=True)
        except ProvisioningError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            message, status = gmail_page_error(exc)
            return jsonify({"error": message}), status
        if found is None:
            return jsonify({"code": None, "detail": "no recent code from official sender domains"})
        return jsonify({"code": found.code, "sender": found.sender,
                        "received_at": found.received_at, "expires_at": found.expires_at})

    @app.post("/accounts")
    def add_account():
        platform = request.form.get("platform", "")
        label = request.form.get("label", "").strip()
        target = request.form.get("target", "").strip()
        valid = {
            "youtube": bool(re.fullmatch(r"UC[A-Za-z0-9_-]{22}", target)),
            "facebook": bool(re.fullmatch(r"[0-9]{1,32}", target)),
            "tiktok": bool(2 <= len(target) <= 100 and not any(ord(ch) < 32 for ch in target)),
            "mastodon": bool(re.fullmatch(r"[0-9]{1,32}", target)),
            "bluesky": bool(re.fullmatch(r"did:(?:plc|web):[A-Za-z0-9._:%-]+", target)),
        }
        if (platform not in valid or not valid[platform] or not 1 <= len(label) <= 60
                or any(ord(ch) < 32 for ch in label)):
            flash("account_invalid")
            return redirect(url_for("dashboard", _anchor="accounts"))
        try:
            q.add_account(platform, label, target)
        except sqlite3.IntegrityError:
            flash("account_duplicate")
            return redirect(url_for("dashboard", _anchor="accounts"))
        flash("account_added")
        return redirect(url_for("dashboard", _anchor="accounts"))

    @app.post("/accounts/<account_id>/remove")
    def remove_account(account_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", account_id):
            abort(404)
        if not q.remove_account(account_id):
            abort(404)
        flash("account_removed")
        return redirect(url_for("dashboard", _anchor="accounts"))

    def run_pipeline(held: FileLock) -> None:
        result = {"state": "brand_error"}
        try:
            result = build_workspace(q, cfg)
            if cfg.youtube_setup:
                write_json(q, "web_run", result | {"state": "channel"})
                try:
                    yt = setup_status(q, cfg)["last_write"] or {}
                    if yt.get("state") == "review_required":
                        result["youtube"] = "review_required"
                    elif (cfg.zero_touch and CHANNEL_ID.fullmatch(cfg.youtube)
                          and PREVIEW_ID.fullmatch(cfg.youtube_approved_preview_id)):
                        result["youtube"] = setup(q, cfg, unattended=True)["state"]
                    else:
                        preview = channel_preview(q, cfg)
                        write_json(q, "web_preview", preview)
                        result["youtube"] = preview["state"]
                except Exception as exc:
                    app.logger.warning("YouTube setup stopped (%s)", type(exc).__name__)
                    result["youtube"] = "channel_error"
        except Exception as exc:
            app.logger.warning("Brand pipeline stopped (%s)", type(exc).__name__)
            if read_json(q, "web_run", {}).get("state") == "artwork":
                result["state"] = "artwork_error"
        finally:
            try:
                write_json(q, "web_run", result)
            finally:
                held.release(force=True)

    @app.post("/start")
    def start():
        held = lock()
        try:
            held.acquire()
        except Timeout:
            flash("busy")
            return redirect(url_for("dashboard"))
        try:
            values = read_json(q, "web_inputs", DEFAULTS)
            if not (values["niche"] or values["interests"]):
                flash("choose")
                held.release(force=True)
                return redirect(url_for("settings"))
            write_json(q, "web_preview", {})
            write_json(q, "web_run", {"state": "brand"})
            Thread(target=run_pipeline, args=(held,), daemon=True, name="social-pilot-setup").start()
        except BaseException:
            held.release(force=True)
            raise
        return redirect(url_for("dashboard"))

    @app.post("/youtube/preview")
    def refresh_preview():
        try:
            with lock():
                if not cfg.youtube_setup or read_json(q, "web_run", {}).get("state") != "ready":
                    abort(400)
                write_json(q, "web_preview", {})
                try:
                    write_json(q, "web_preview", channel_preview(q, cfg))
                except Exception as exc:
                    app.logger.warning("YouTube preview stopped (%s)", type(exc).__name__)
                    flash("channel_error")
        except Timeout:
            flash("busy")
        return redirect(url_for("dashboard"))

    @app.post("/youtube/approve")
    def approve():
        selected = request.form.get("preview", "")
        if (not cfg.youtube_setup or not PREVIEW_ID.fullmatch(selected)
                or selected != session.pop("shown_preview", None)):
            abort(400)
        try:
            with lock():
                preview = read_json(q, "web_preview", {})
                last = setup_status(q, cfg)["last_write"] or {}
                if (preview.get("preview_id") != selected or preview.get("channel_id") != cfg.youtube
                        or preview.get("pin_required") or last.get("state") == "review_required"):
                    flash("review_required")
                    return redirect(url_for("dashboard"))
                write_json(q, "web_preview", {})
                run = read_json(q, "web_run", {})
                try:
                    result = setup(q, replace(cfg, zero_touch=True, youtube_approved_preview_id=selected), unattended=True)
                    run["youtube"] = result["state"]
                except Exception as exc:
                    app.logger.warning("YouTube apply stopped (%s)", type(exc).__name__)
                    run["youtube"] = "channel_error"
                write_json(q, "web_run", run)
        except Timeout:
            flash("busy")
        return redirect(url_for("dashboard"))

    @app.post("/steps/<platform>/<int:index>")
    def toggle_step(platform: str, index: int):
        if platform not in STEPS or not 1 <= index <= len(STEPS[platform]):
            abort(404)
        try:
            with lock():
                set_step(q, platform, index, request.form.get("done") == "1")
        except Timeout:
            flash("busy")
        return redirect(url_for("dashboard", _anchor=f"check-{platform}"))

    @app.get("/api/v1/status")
    def api_status():
        return jsonify({
            "live": cfg.live,
            "owner": cfg.owner,
            "targets": {
                "youtube": cfg.youtube,
                "facebook": cfg.facebook,
                "tiktok": cfg.tiktok,
                "mastodon": cfg.mastodon_account_id,
                "bluesky": cfg.bluesky_did,
            },
            "queue": q.status(job_labels=True),
        })

    @app.get("/api/v1/jobs")
    def api_jobs():
        return jsonify(q.status(job_labels=True))

    @app.post("/api/v1/jobs/<int:job_id>/dismiss")
    def api_dismiss(job_id: int):
        if not q.dismiss(job_id):
            return jsonify({"error": "Only running or review jobs can be dismissed", "job_id": job_id}), 409
        return jsonify({"dismissed": True, "job_id": job_id})

    @app.post("/api/v1/validate")
    def api_validate():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("jobs"), list):
            return jsonify({"error": "JSON body must contain a jobs array"}), 400
        try:
            jobs = [
                PostJob(
                    platform=job["platform"],
                    video=job["video"],
                    caption=job.get("caption", ""),
                    title=job.get("title", ""),
                    tags=job.get("tags", []),
                    schedule_at=parse_time(job.get("schedule_at")),
                    options=job.get("options", {}),
                ) if isinstance(job, dict) and job.get("platform") in {"mastodon", "bluesky"} else job_from_dict(job)
                for job in body["jobs"]
            ]
        except (KeyError, TypeError, ValueError) as exc:
            return jsonify({"valid": False, "problems": [str(exc)]}), 400
        problems = [
            f"Job {i}: {problem}"
            for i, job in enumerate(jobs, 1)
            for problem in (
                (validate_mastodon_job if job.platform == "mastodon" else validate_bluesky_job)(
                    {"video": job.video, "caption": job.caption, "options": job.options,
                     "title": job.title, "tags": job.tags, "schedule_at": job.schedule_at}
                ) if job.platform in {"mastodon", "bluesky"} else validate(job)
            )
        ]
        problems += duplicate_problems(jobs)
        return jsonify({"valid": not problems, "problems": problems})

    @app.get("/api/v1/platforms")
    def api_platforms():
        registered = {platform for platform in (account["platform"] for account in q.list_accounts())}
        return jsonify({
            "platforms": [
                {"name": "youtube", "configured": bool(cfg.youtube or "youtube" in registered), "target": cfg.youtube},
                {"name": "facebook", "configured": bool(cfg.facebook or "facebook" in registered), "target": cfg.facebook},
                {"name": "tiktok", "configured": bool(cfg.tiktok or "tiktok" in registered), "target": cfg.tiktok},
                {"name": "mastodon", "configured": bool(cfg.mastodon_account_id or "mastodon" in registered),
                 "target": cfg.mastodon_account_id},
                {"name": "bluesky", "configured": bool(cfg.bluesky_did or "bluesky" in registered),
                 "target": cfg.bluesky_did},
            ]
        })

    @app.get("/api/v1/accounts")
    def api_accounts():
        return jsonify({"accounts": q.list_accounts()})

    @app.get("/api/v1/gmail/status")
    def api_gmail_status():
        try:
            with GmailSource(cfg) as source:
                status = source.profile()
        except Exception as exc:
            error, code = gmail_page_error(exc)
            return jsonify({"connected": False, "owner": cfg.owner, "error": error}), code
        return jsonify({"connected": True, **status, "transport": "imap_ssl", "api_read_only": True})

    @app.get("/api/v1/gmail/labels")
    def api_gmail_labels():
        try:
            with GmailSource(cfg) as source:
                return jsonify({"labels": source.labels()})
        except Exception as exc:
            error, code = gmail_page_error(exc)
            return jsonify({"error": error}), code

    @app.get("/api/v1/gmail/messages")
    def api_gmail_messages():
        query = request.args.get("q", "in:inbox newer_than:30d")
        try:
            limit = int(request.args.get("limit", "20"))
            page_token = request.args.get("page_token") or None
            with GmailSource(cfg) as source:
                result = source.search_messages(query, limit=limit, page_token=page_token)
        except Exception as exc:
            error, code = gmail_page_error(exc)
            return jsonify({"error": error}), code
        return jsonify(result)

    @app.get("/api/v1/gmail/messages/<message_id>")
    def api_gmail_message(message_id: str):
        if not MESSAGE_ID.fullmatch(message_id):
            return jsonify({"error": "Invalid Gmail message ID"}), 400
        try:
            with GmailSource(cfg) as source:
                message = source.message_summary(message_id)
        except Exception as exc:
            error, code = gmail_page_error(exc)
            return jsonify({"error": error}), code
        return jsonify(message)


    @app.post("/api/v1/intelligence/analyze")
    def api_intelligence_analyze():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON page snapshot required"}), 400
        snapshot = {
            "url": str(body.get("url", ""))[:500],
            "title": str(body.get("title", ""))[:300],
            "readyState": str(body.get("readyState", ""))[:100],
            "body": str(body.get("body", ""))[:12000],
            "controls": body.get("controls", [])[:100] if isinstance(body.get("controls", []), list) else [],
        }
        analysis = analyze_page(snapshot, cfg)
        q.record_intelligence("api_snapshot", analysis)
        return jsonify(analysis)

    @app.get("/api/v1/intelligence/history")
    def api_intelligence_history():
        return jsonify({"events": q.intelligence_history(20)})

    @app.post("/api/v1/intelligence/buttons")
    def api_intelligence_buttons():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "JSON control snapshot required"}), 400
        controls = body.get("controls", [])
        labels = body.get("labels", [])
        forbidden = body.get("forbidden", [])
        if not isinstance(controls, list) or not isinstance(labels, list) or not isinstance(forbidden, list):
            return jsonify({"error": "controls, labels and forbidden must be arrays"}), 400
        labels = [str(label)[:120] for label in labels if isinstance(label, str)]
        forbidden = [str(label)[:120] for label in forbidden if isinstance(label, str)]
        return jsonify({"ranked": rank_controls(controls[:300], labels, forbidden=forbidden)})

    @app.get("/downloads/<item>")
    def download(item: str):
        run = read_json(q, "web_run", {})
        if item not in FILES or run.get("state") not in {None, "ready"}:
            abort(404)
        path, mimetype = FILES[item]
        file = cfg.home / path
        if not file.is_file() or not file.resolve().is_relative_to(cfg.home.resolve()):
            abort(404)
        if item == "banner" and request.args.get("inline") == "1":
            with file.open("rb") as source:
                image = source.read(MAX_BANNER_BYTES + 1)
            if len(image) > MAX_BANNER_BYTES or hashlib.sha256(image).hexdigest() != request.args.get("sha"):
                abort(409)
            return send_file(BytesIO(image), mimetype=mimetype)
        return send_file(file, mimetype=mimetype, as_attachment=True)

    return app


def serve_dashboard(cfg: Settings, port: int) -> int:
    from waitress import serve

    ensure_vpn(cfg)
    app = create_app(cfg, port)
    if cfg.vpn_provider != "none":
        monitor = Thread(target=monitor_vpn, args=(cfg, Event()), name="social-pilot-vpn-monitor", daemon=True)
        monitor.start()
    print(f"Open http://127.0.0.1:{port} on this machine.", flush=True)
    serve(app, host="127.0.0.1", port=port, threads=6, ident="Social Pilot", max_request_body_size=16384)
    return 0
