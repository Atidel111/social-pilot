"""Optional single-provider VPN startup and health checks."""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time

from .config import Settings

LOG = logging.getLogger(__name__)
VPN_CHECK_INTERVAL = 30
VPN_CONNECT_TIMEOUT = 30


class VPNError(RuntimeError):
    """The configured VPN client could not be connected or verified."""


def _run_warp(binary: str, *args: str) -> str:
    try:
        result = subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VPNError("Cloudflare WARP command failed; check the WARP installation and service.") from exc
    if result.returncode:
        raise VPNError("Cloudflare WARP command failed; check that WARP is registered and its service is running.")
    return f"{result.stdout}\n{result.stderr}"


def _warp_connected(status: str) -> bool:
    normalized = status.casefold()
    return (
        "connected" in normalized
        and not re.search(r"\b(?:disconnected|not connected|connecting)\b", normalized)
    )


def ensure_vpn(cfg: Settings, *, wait_seconds: int = VPN_CONNECT_TIMEOUT) -> None:
    if cfg.vpn_provider == "none":
        return
    if cfg.vpn_provider != "warp":
        raise VPNError("Unsupported VPN provider.")
    binary = shutil.which("warp-cli")
    if not binary:
        raise VPNError("Install and register the Cloudflare WARP client, or set SOCIAL_PILOT_VPN=none.")

    if _warp_connected(_run_warp(binary, "status")):
        return
    _run_warp(binary, "connect")
    deadline = time.monotonic() + wait_seconds
    while True:
        if _warp_connected(_run_warp(binary, "status")):
            LOG.info("Cloudflare WARP is connected.")
            return
        if time.monotonic() >= deadline:
            raise VPNError("Cloudflare WARP did not connect before the timeout; no Social Pilot operation was started.")
        time.sleep(1)


def monitor_vpn(cfg: Settings, stop_event) -> None:
    while not stop_event.wait(VPN_CHECK_INTERVAL):
        try:
            ensure_vpn(cfg)
        except VPNError as exc:
            LOG.error("%s", exc)
