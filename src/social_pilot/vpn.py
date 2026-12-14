"""Optional single-provider VPN startup and health checks."""
from __future__ import annotations

import base64
import binascii
import csv
import logging
import os
import re
import shutil
import signal
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from glob import glob
from pathlib import Path

from .config import Settings

LOG = logging.getLogger(__name__)
VPN_CHECK_INTERVAL = 30
VPN_CONNECT_TIMEOUT = 30
VPN_GATE_API = "https://www.vpngate.net/api/iphone/"
VPN_GATE_REFRESH_SECONDS = 30 * 60
VPN_GATE_MAX_CONFIG_BYTES = 512 * 1024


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


def _safe_vpngate_config(raw: bytes) -> bytes:
    if len(raw) > VPN_GATE_MAX_CONFIG_BYTES:
        raise VPNError("VPN Gate returned an oversized OpenVPN configuration.")
    text = raw.decode("utf-8", errors="strict")
    forbidden = re.compile(
        r"^\s*(?:"
        r"auth-user-pass|up|down|route-up|route-pre-down|tls-verify|client-cert-not-required|"
        r"plugin|system|script-security|setenv|chroot|execve|user|group"
        r")\b",
        re.IGNORECASE | re.MULTILINE,
    )
    if forbidden.search(text):
        raise VPNError("VPN Gate configuration contains executable or credential directives.")
    if not re.search(r"^\s*<ca>\s*$", text, re.IGNORECASE | re.MULTILINE):
        raise VPNError("VPN Gate configuration is missing the required CA certificate.")
    if not re.search(r"^\s*remote\s+\S+", text, re.IGNORECASE | re.MULTILINE):
        raise VPNError("VPN Gate configuration is missing a remote server.")
    text = text.rstrip() + "\nredirect-gateway def1\nnobind\n"
    return text.encode("utf-8")


def _vpngate_servers() -> list[dict[str, str]]:
    try:
        context = ssl.create_default_context()
        request = urllib.request.Request(VPN_GATE_API, headers={"User-Agent": "Social-Pilot/1.0"})
        with urllib.request.urlopen(request, timeout=20, context=context) as response:
            payload = response.read(VPN_GATE_MAX_CONFIG_BYTES * 3)
    except (OSError, urllib.error.URLError, ssl.SSLError) as exc:
        raise VPNError("Could not download the public VPN Gate server list.") from exc

    text = payload.decode("utf-8", errors="replace")
    start = text.find("*vpn_servers*")
    end = text.find("*end*", start)
    if start < 0 or end < 0:
        raise VPNError("VPN Gate returned an invalid server list.")
    section = text[start:end]
    lines = section.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("HostName,") or "OpenVPN_ConfigData_Base64" in line:
            reader = csv.DictReader(lines[index:], delimiter=",")
            servers = []
            for row in reader:
                if not row or not row.get("OpenVPN_ConfigData_Base64"):
                    continue
                try:
                    ping = int(row.get("Ping") or 999999)
                    speed = int(row.get("Speed") or 0)
                    sessions = int(row.get("VPN Sessions") or 999999)
                except (TypeError, ValueError):
                    continue
                if ping >= 500 or sessions >= 100:
                    continue
                servers.append({"ping": ping, "speed": speed, "row": row})
            servers.sort(key=lambda item: (item["ping"], -item["speed"], item["row"].get("HostName", "")))
            return servers
    raise VPNError("VPN Gate server list did not contain OpenVPN configurations.")


def _vpngate_config(cfg: Settings) -> Path:
    folder = cfg.home / "vpn"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_path = folder / "vpngate.ovpn"
    now = time.time()
    if config_path.is_file() and now - config_path.stat().st_mtime < VPN_GATE_REFRESH_SECONDS:
        return config_path

    last_error = None
    for server in _vpngate_servers():
        try:
            decoded = base64.b64decode(server["row"]["OpenVPN_ConfigData_Base64"], validate=True)
            safe = _safe_vpngate_config(decoded)
            temp = folder / ".vpngate.ovpn.tmp"
            temp.write_bytes(safe)
            temp.chmod(0o600)
            os.replace(temp, config_path)
            LOG.info("Selected public VPN Gate server %s (ping %sms).",
                     server["row"].get("HostName") or server["row"].get("IP"), server["ping"])
            return config_path
        except (binascii.Error, VPNError, OSError) as exc:
            last_error = exc
    raise VPNError("No usable VPN Gate OpenVPN configuration was found.") from last_error


def _vpngate_pid(cfg: Settings) -> int | None:
    pid_path = cfg.home / "vpn" / "vpngate.pid"
    try:
        pid = int(pid_path.read_text(encoding="ascii").strip())
    except (FileNotFoundError, ValueError, OSError):
        return None
    if pid <= 1:
        return None
    try:
        Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except (FileNotFoundError, PermissionError, OSError):
        return None
    return pid


def _vpngate_tunnel_exists() -> bool:
    return bool(glob("/sys/class/net/tun*") or glob("/sys/class/net/nordlynx"))


def _vpngate_connected(cfg: Settings) -> bool:
    return _vpngate_pid(cfg) is not None and _vpngate_tunnel_exists()


def _start_vpngate(cfg: Settings, wait_seconds: int) -> None:
    binary = shutil.which("openvpn")
    if not binary:
        raise VPNError("Install the OpenVPN client, or set SOCIAL_PILOT_VPN=warp/none.")
    folder = cfg.home / "vpn"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_path = _vpngate_config(cfg)
    pid_path = folder / "vpngate.pid"
    log_path = folder / "vpngate.log"
    stale_pid = _vpngate_pid(cfg)
    if stale_pid is not None:
        try:
            os.kill(stale_pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    if not os.access(binary, os.X_OK):
        raise VPNError("The OpenVPN client is not executable.")
    try:
        subprocess.Popen(
            [
                binary,
                "--config", str(config_path),
                "--daemon", "social-pilot-vpngate",
                "--writepid", str(pid_path),
                "--log", str(log_path),
                "--auth-nocache",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise VPNError("Could not start the VPN Gate OpenVPN client.") from exc

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if _vpngate_connected(cfg):
            LOG.info("VPN Gate OpenVPN tunnel is connected.")
            return
        time.sleep(1)
    raise VPNError("VPN Gate did not create an active tunnel before the timeout.")


def ensure_vpn(cfg: Settings, *, wait_seconds: int = VPN_CONNECT_TIMEOUT) -> None:
    if cfg.vpn_provider == "none":
        return
    if cfg.vpn_provider == "vpngate":
        if _vpngate_connected(cfg):
            return
        _start_vpngate(cfg, wait_seconds)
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
