import subprocess
from unittest.mock import Mock, call

import pytest

from social_pilot.config import Settings
from social_pilot.vpn import VPNError, ensure_vpn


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
