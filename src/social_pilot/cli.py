"""Operator CLI. No web listener; run one local worker under a supervisor."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os

from filelock import FileLock, Timeout
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from social_publish_mcp.server import Service

from .config import Settings
from .gmail_client import GmailSource, authorize
from .queue import Queue
from .worker import BrowserPublisher, drain, poll

LOG = logging.getLogger(__name__)


def poll_gmail(q: Queue, cfg: Settings) -> int:
    with GmailSource(cfg) as source:
        return poll(source, q, cfg)


async def operate(command: str, q: Queue, cfg: Settings) -> int:
    service = Service() if cfg.live else None
    if service is not None:
        await service.start()
    publisher = BrowserPublisher(service) if service is not None else None
    try:
        if command == "publish":
            print(f"Jobs handled: {await drain(q, cfg, publisher)}")
            return 0
        while True:
            try:
                n = await asyncio.to_thread(poll_gmail, q, cfg)
                if n:
                    LOG.info("Queued from %s new Gmail command(s)", n)
            except HttpError as exc:
                code = exc.resp.status
                if code in {401, 403, 429}:
                    LOG.error("Gmail returned HTTP %s; worker stopped. Check consent or quota before restarting.", code)
                    return 1
                LOG.warning("Gmail poll failed (HTTP %s); queued jobs remain local", code)
            except OSError as exc:
                LOG.warning("Gmail poll failed (%s); queued jobs remain local", type(exc).__name__)
            await drain(q, cfg, publisher)
            await asyncio.sleep(cfg.poll_seconds)
    finally:
        if service is not None:
            await service.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="social-pilot")
    subs = parser.add_subparsers(required=True, dest="command")
    for name in ("auth", "poll", "publish", "run", "status"):
        subs.add_parser(name)
    dismiss = subs.add_parser("dismiss", help="Resolve a stopped or uncertain job without retrying it")
    dismiss.add_argument("id", type=int)
    dismiss.add_argument("--checked-platform", required=True, action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if os.name == "posix":
        os.umask(0o077)
    try:
        cfg = Settings.from_env()
        q = Queue(cfg.home)
        if args.command == "status":
            # json's default escaping also prevents control characters from acting on the terminal.
            print(json.dumps(q.status(), indent=2))
            return 0
        with FileLock(cfg.home / "operator.lock", timeout=0):
            if args.command == "auth":
                authorize(cfg)
                print("Gmail authorization saved locally.")
            elif args.command == "poll":
                print(f"Accepted Gmail commands: {poll_gmail(q, cfg)}")
            elif args.command == "dismiss":
                if not q.dismiss(args.id):
                    parser.error("Only running or review jobs can be dismissed")
                print("Dismissed without retry.")
            else:
                return asyncio.run(operate(args.command, q, cfg))
    except Timeout:
        LOG.error("Another worker is active. Stop it before running this command.")
        return 1
    except RefreshError:
        LOG.error("Gmail authorization expired or was revoked. Run social-pilot auth again.")
        return 1
    except FileNotFoundError:
        LOG.error("Required file not found. Check the credentials and token paths in the setup guide.")
        return 1
    except HttpError as exc:
        LOG.error("Gmail operation failed (HTTP %s)", exc.resp.status)
        return 1
    except ValueError as exc:
        LOG.error("Invalid configuration or credentials (%s). Check the setup guide.", type(exc).__name__)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
