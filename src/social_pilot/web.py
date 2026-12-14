"""Single-owner, loopback-only dashboard. Never expose the port to a network."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from dataclasses import replace
from datetime import date, timedelta
from io import BytesIO
from threading import Thread
from time import time

from filelock import FileLock, Timeout
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from google_auth_oauthlib.flow import Flow
from googleapiclient.errors import HttpError

from social_publish_mcp.models import PostJob
from social_publish_mcp.runner import duplicate_problems, job_from_dict, parse_time, validate

from . import __version__
from .bluesky import validate_job as validate_bluesky_job
from .branding import MAX_BANNER_BYTES, generate_assets
from .config import Settings
from .gmail_client import MESSAGE_ID, GmailSource, requested_scopes, save_authorization, scopes
from .intelligence import analyze_page, rank_controls
from .mastodon import validate_job as validate_mastodon_job
from .niche import CATALOG, NicheAnswers, catalog_proposal, choose_niche
from .onboarding import load_niche, onboard
from .queue import Queue
from .setup_guide import STEPS, checklist, set_step
from .youtube_setup import CHANNEL_ID, setup, setup_status

PREVIEW_ID = re.compile(r"[a-f0-9]{64}")
FILES = {
    "kit": ("brand/brand-kit.md", "text/markdown"),
    "logo": ("brand/assets/logo.png", "image/png"),
    "banner": ("brand/assets/banner.png", "image/png"),
}
DEFAULTS = {"niche": "", "audience": "", "interests": "", "language": "ar", "style": "educational", "hours": 5,
            "name": "", "location": "", "birthdate": "", "brand": ""}


def read_json(q: Queue, key: str, fallback: dict) -> dict:
    raw = q.get_profile(key)
    return json.loads(raw) if raw else fallback


def write_json(q: Queue, key: str, value: dict) -> None:
    q.set_profile(key, json.dumps(value, ensure_ascii=False))


def auth_flow(cfg: Settings, callback: str, *, state: str | None = None, verifier: str | None = None):
    path = cfg.home / "web-credentials.json"
    with path.open(encoding="utf-8") as source:
        data = json.load(source)
    if "web" not in data:
        raise ValueError("Use a Google OAuth Web application client for the dashboard")
    # Never allow a client file to route consent or tokens to a different host.
    data["web"]["auth_uri"] = "https://accounts.google.com/o/oauth2/v2/auth"
    data["web"]["token_uri"] = "https://oauth2.googleapis.com/token"
    flow = Flow.from_client_config(data, requested_scopes(cfg), state=state, code_verifier=verifier,
                                   autogenerate_code_verifier=verifier is None)
    flow.redirect_uri = callback
    return flow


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
    callback = origin + "/google/callback"
    app = Flask(__name__)
    app.config.update(SECRET_KEY=secret or secrets.token_hex(32), TRUSTED_HOSTS=["127.0.0.1"],
                      SESSION_COOKIE_NAME=f"social_pilot_{port}", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
                      MAX_CONTENT_LENGTH=16384, MAX_FORM_MEMORY_SIZE=16384)

    def lock() -> FileLock:
        return FileLock(cfg.home / "setup.lock", timeout=0, thread_local=False)

    @app.before_request
    def guard():
        if request.host != f"127.0.0.1:{port}":
            abort(400)
        if request.method == "POST" and not request.path.startswith("/api/"):
            if request.headers.get("Origin", origin) != origin:
                abort(403)
            expected = session.get("csrf", "")
            supplied = request.form.get("csrf", "")
            if not expected or not supplied.isascii() or not hmac.compare_digest(expected, supplied):
                abort(403)
        if request.endpoint not in {"home", "locale", "connect", "google_callback", "static"}:
            if session.get("owner") != cfg.owner:
                return redirect(url_for("home"))
        return None

    @app.after_request
    def headers(response):
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "same-origin",
                                 "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                                            "frame-ancestors 'none'; form-action 'self' https://accounts.google.com"})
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
        return render_template("login.html", credentials=(cfg.home / "web-credentials.json").is_file())

    @app.post("/language")
    def locale():
        session["lang"] = "ar" if request.form.get("lang") == "ar" else "en"
        if session.get("owner") == cfg.owner and request.form.get("page") == "settings":
            return redirect(url_for("settings"))
        return redirect(url_for("home"))

    @app.post("/connect")
    def connect():
        try:
            flow = auth_flow(cfg, callback)
            url, state = flow.authorization_url(
                prompt="consent select_account",
                login_hint=cfg.owner,
                access_type="offline",
                include_granted_scopes="true",
            )
            session["oauth"] = {"state": state, "verifier": flow.code_verifier, "until": int(time()) + 300}
            return redirect(url)
        except Exception as exc:
            app.logger.warning("Google sign-in could not start (%s)", type(exc).__name__)
            flash("oauth_error")
            return redirect(url_for("home"))

    @app.get("/google/callback")
    def google_callback():
        pending = session.pop("oauth", None)
        state, code = request.args.get("state", ""), request.args.get("code", "")
        if (not pending or pending["until"] < time() or not state.isascii()
                or not hmac.compare_digest(state, pending["state"]) or not code or request.args.get("error")):
            flash("oauth_error")
            return redirect(url_for("home"))
        try:
            with lock():
                flow = auth_flow(cfg, callback, state=state, verifier=pending["verifier"])
                flow.fetch_token(code=code, timeout=25)
                save_authorization(cfg, flow.credentials)
        except Exception as exc:
            # OAuth errors can include codes, token data or account identifiers, so only log the class.
            app.logger.warning("Google sign-in could not finish (%s)", type(exc).__name__)
            flash("oauth_error")
            return redirect(url_for("home"))
        return signed_in()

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
        if isinstance(exc, ValueError):
            return str(exc), 400
        if isinstance(exc, HttpError):
            app.logger.warning("Gmail API request failed (HTTP %s)", exc.resp.status)
            if exc.resp.status == 404:
                return "Gmail message or resource was not found.", 404
            if exc.resp.status in {401, 403}:
                return "Google rejected this request; reconnect and review the granted Gmail permissions.", exc.resp.status
            return f"Gmail API returned HTTP {exc.resp.status}", 502
        app.logger.warning("Gmail API request failed (%s)", type(exc).__name__)
        return "Gmail API request failed; check the local connection and try again.", 502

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
                               result=result, message=message, error=error, scopes=scopes(cfg))

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        current = read_json(q, "web_inputs", DEFAULTS)
        if request.method == "POST":
            limits = {"niche": 50, "audience": 160, "interests": 250, "language": 5, "style": 20, "hours": 3,
                      "name": 80, "location": 80, "birthdate": 10, "brand": 50}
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
                dob = values["birthdate"]
                if dob and (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", dob)
                            or not date(1900, 1, 1) <= date.fromisoformat(dob) <= date.today()):
                    raise ValueError
                values["hours"] = hours
                with lock():
                    prior = read_json(q, "web_inputs", DEFAULTS)
                    write_json(q, "web_inputs", values)
                    if any(values[k] != prior[k] for k in values if k not in {"name", "birthdate"}):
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
        return jsonify({"connected": True, **status, "scopes": scopes(cfg), "api_read_only": True})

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

    app = create_app(cfg, port)
    print(f"Open http://127.0.0.1:{port} on this machine.", flush=True)
    serve(app, host="127.0.0.1", port=port, threads=6, ident="Social Pilot", max_request_body_size=16384)
    return 0
