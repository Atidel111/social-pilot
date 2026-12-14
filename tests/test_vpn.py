import base64
import os
import subprocess
from unittest.mock import Mock, call

import pytest

from social_pilot.config import Settings
from social_pilot.vpn import (
    VPNError,
    _safe_vpngate_config,
    _vpngate_config,
    ensure_vpn,
)


def test_vpn_disabled_does_not_run_external_client(tmp_path, monkeypatch):
    run = Mock()
    monkeypatch.setattr("social_pilot.vpn.subprocess.run", run)
    ensure_vpn(Settings(tmp_path))
    run.assert_not_called()


def test_warp_connects_automatically_when_disconnected(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="warp")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value="/usr/bin/warp-cli"))
    statuses = iter(["Status update: Disconnected", "Status update: Connected"])
    run = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, next(statuses), ""),
        subprocess.CompletedProcess([], 0, "", ""),
        subprocess.CompletedProcess([], 0, next(statuses), ""),
    ])
    monkeypatch.setattr("social_pilot.vpn.subprocess.run", run)
    monkeypatch.setattr("social_pilot.vpn.time.sleep", Mock())

    ensure_vpn(cfg)

    assert run.call_args_list == [
        call(["/usr/bin/warp-cli", "status"], capture_output=True, text=True, timeout=10, check=False),
        call(["/usr/bin/warp-cli", "connect"], capture_output=True, text=True, timeout=10, check=False),
        call(["/usr/bin/warp-cli", "status"], capture_output=True, text=True, timeout=10, check=False),
    ]


def test_warp_does_not_reconnect_when_already_connected(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="warp")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value="warp-cli"))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "Connected", ""))
    monkeypatch.setattr("social_pilot.vpn.subprocess.run", run)

    ensure_vpn(cfg)

    run.assert_called_once()


@pytest.mark.parametrize("output", ["Disconnected", "Connecting", "Not connected"])
def test_warp_nonconnected_status_is_not_accepted(output):
    from social_pilot.vpn import _warp_connected

    assert not _warp_connected(output)


def test_warp_requirement_fails_closed_when_client_is_missing(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="warp")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value=None))

    with pytest.raises(VPNError, match="Install and register"):
        ensure_vpn(cfg)


def test_warp_timeout_stops_application_start(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="warp")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value="warp-cli"))
    run = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, "Disconnected", ""),
        subprocess.CompletedProcess([], 0, "", ""),
        subprocess.CompletedProcess([], 0, "Connecting", ""),
    ])
    monkeypatch.setattr("social_pilot.vpn.subprocess.run", run)
    monkeypatch.setattr("social_pilot.vpn.time.monotonic", Mock(return_value=100))
    monkeypatch.setattr("social_pilot.vpn.time.sleep", Mock())

    with pytest.raises(VPNError, match="did not connect"):
        ensure_vpn(cfg, wait_seconds=0)


def test_warp_never_uses_a_shell(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="warp")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value="warp-cli"))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "Connected", ""))
    monkeypatch.setattr("social_pilot.vpn.subprocess.run", run)

    ensure_vpn(cfg)

    assert "shell" not in run.call_args.kwargs


def test_dashboard_connects_vpn_before_listening(tmp_path, monkeypatch):
    from social_pilot import web

    cfg = Settings(tmp_path, owner="owner@example.com", vpn_provider="warp")
    ensure = Mock()
    serve = Mock()
    monkeypatch.setattr(web, "ensure_vpn", ensure)
    monkeypatch.setattr("waitress.serve", serve)

    class NoopThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(web, "Thread", NoopThread)

    assert web.serve_dashboard(cfg, 7860) == 0
    ensure.assert_called_once_with(cfg)
    serve.assert_called_once()


def test_vpngate_config_rejects_executable_directives():
    bad = b"<ca>\nCA DATA\n</ca>\nremote vpn.example 443\nscript-security 2\nup /tmp/payload\n"
    with pytest.raises(VPNError, match="executable|credential"):
        _safe_vpngate_config(bad)


def test_vpngate_config_is_bounded_and_requires_ca_and_remote():
    with pytest.raises(VPNError, match="CA|remote"):
        _safe_vpngate_config(b"remote vpn.example 443\n")
    safe = _safe_vpngate_config(b"<ca>\nCA DATA\n</ca>\nremote vpn.example 443\n")
    assert b"redirect-gateway def1" in safe
    assert b"nobind" in safe


def test_vpngate_config_download_selects_first_valid_server(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="vpngate")
    encoded = base64.b64encode(
        b"<ca>\nCA DATA\n</ca>\nremote vpn.example 443\nproto udp\n"
    ).decode("ascii")
    monkeypatch.setattr(
        "social_pilot.vpn._vpngate_servers",
        Mock(return_value=[{"ping": 10, "speed": 100, "row": {
            "HostName": "vpn.example",
            "IP": "192.0.2.1",
            "OpenVPN_ConfigData_Base64": encoded,
        }}]),
    )

    path = _vpngate_config(cfg)

    assert path == tmp_path / "vpn" / "vpngate.ovpn"
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert b"remote vpn.example 443" in path.read_bytes()


def test_vpngate_start_requires_openvpn(tmp_path, monkeypatch):
    cfg = Settings(tmp_path, vpn_provider="vpngate")
    monkeypatch.setattr("social_pilot.vpn.shutil.which", Mock(return_value=None))

    with pytest.raises(VPNError, match="OpenVPN"):
        ensure_vpn(cfg)
