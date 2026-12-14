import json
import socket
import urllib.error
from unittest.mock import patch

import pytest

from social_pilot.cli import main
from social_pilot.config import Settings


class Response:
    status = 200

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit):
        return self.body


def _run(monkeypatch, cfg, *args):
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda _cls: cfg))
    return main(["doctor", *args])


def _response(content="ok"):
    return Response(json.dumps({"choices": [{"message": {"content": content}}]}).encode())


def test_unconfigured_provider_exits_with_configuration_action(tmp_path, monkeypatch, capsys):
    with patch("social_pilot.llm.urllib.request.urlopen") as urlopen:
        exit_code = _run(monkeypatch, Settings(tmp_path))

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "SOCIAL_PILOT_LLM_PROVIDER=openai-compatible" in output
    assert "SOCIAL_PILOT_LLM_API_KEY" in output
    urlopen.assert_not_called()


def test_reachable_provider_accepts_plain_text_and_reports_latency(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="secret-key")
    with patch("social_pilot.llm.urllib.request.urlopen", return_value=_response("plain reply")):
        exit_code = _run(monkeypatch, cfg)

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "reachable=yes" in output
    assert "model=gpt-4o-mini" in output
    assert "latency_ms=" in output


def test_connection_error_recommends_base_url(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="secret-key")
    error = urllib.error.URLError(socket.gaierror("name resolution failed"))
    with patch("social_pilot.llm.urllib.request.urlopen", side_effect=error):
        exit_code = _run(monkeypatch, cfg)

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "SOCIAL_PILOT_LLM_BASE_URL" in output
    assert "name resolution failed" not in output


@pytest.mark.parametrize(
    ("status", "action"),
    [(401, "SOCIAL_PILOT_LLM_API_KEY"), (403, "SOCIAL_PILOT_LLM_API_KEY"), (404, "SOCIAL_PILOT_LLM_MODEL"),
     (422, "SOCIAL_PILOT_LLM_MODEL")],
)
def test_http_errors_recommend_the_related_setting(tmp_path, monkeypatch, capsys, status, action):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="never-print-this")
    error = urllib.error.HTTPError("https://api.example.test/v1/chat/completions", status, "failure", None, None)
    with patch("social_pilot.llm.urllib.request.urlopen", side_effect=error):
        exit_code = _run(monkeypatch, cfg)

    output = capsys.readouterr().out
    assert exit_code == 1
    assert action in output
    assert "never-print-this" not in output


def test_timeout_recommends_timeout_setting(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="secret-key")
    with patch("social_pilot.llm.urllib.request.urlopen", side_effect=TimeoutError):
        exit_code = _run(monkeypatch, cfg)

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "SOCIAL_PILOT_LLM_TIMEOUT" in output


@pytest.mark.parametrize("body", [b"not-json", b'{"choices": []}'])
def test_malformed_provider_answer_recommends_compatibility(body, tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="secret-key")
    with patch("social_pilot.llm.urllib.request.urlopen", return_value=Response(body)):
        exit_code = _run(monkeypatch, cfg)

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "provider is not fully OpenAI-compatible" in output


def test_base_url_probe_is_reported_separately_and_uses_probe_credentials(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="configured-secret")
    monkeypatch.setenv("ROUTER_KEY", "alternate-secret")
    responses = [_response(), _response()]
    with patch("social_pilot.llm.urllib.request.urlopen", side_effect=responses) as urlopen:
        exit_code = _run(
            monkeypatch,
            cfg,
            "--base-url",
            "https://router.example.test/v1",
            "--model",
            "router-model",
            "--api-key-env",
            "ROUTER_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "host=api.openai.com" in output
    assert "host=router.example.test model=router-model" in output
    assert output.count("LLM probe:") == 2
    assert "configured-secret" not in output
    assert "alternate-secret" not in output
    requests = [call.args[0] for call in urlopen.call_args_list]
    assert requests[1].get_header("Authorization") == "Bearer alternate-secret"
    assert json.loads(requests[1].data)["model"] == "router-model"


def test_remote_http_probe_is_rejected_without_sending_the_key(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path)
    monkeypatch.setenv("PROBE_KEY", "never-send-over-http")
    with patch("social_pilot.llm.urllib.request.urlopen") as urlopen:
        exit_code = _run(
            monkeypatch, cfg, "--base-url", "http://router.example.test/v1", "--model", "router-model",
            "--api-key-env", "PROBE_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "SOCIAL_PILOT_LLM_BASE_URL" in output
    assert "never-send-over-http" not in output
    urlopen.assert_not_called()


def test_localhost_http_probe_is_allowed(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path)
    monkeypatch.setenv("LOCAL_KEY", "localhost-key")
    with patch("social_pilot.llm.urllib.request.urlopen", return_value=_response()) as urlopen:
        exit_code = _run(
            monkeypatch,
            cfg,
            "--base-url",
            "http://localhost:11434/v1",
            "--model",
            "local-model",
            "--api-key-env",
            "LOCAL_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "reachable=yes host=localhost model=local-model" in output
    req, = urlopen.call_args.args
    assert req.get_header("Authorization") == "Bearer localhost-key"


def test_missing_alternate_key_is_not_probed_or_replaced_with_primary_key(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="primary-secret")
    monkeypatch.delenv("ALT_KEY", raising=False)
    with patch("social_pilot.llm.urllib.request.urlopen", return_value=_response()) as urlopen:
        exit_code = _run(
            monkeypatch,
            cfg,
            "--base-url",
            "https://router.example.test/v1",
            "--model",
            "router-model",
            "--api-key-env",
            "ALT_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "probed=no reachable=no host=router.example.test" in output
    assert "next_action=set ALT_KEY" in output
    assert "primary-secret" not in output
    assert urlopen.call_count == 1
    primary_request, = urlopen.call_args.args
    assert primary_request.full_url == "https://api.openai.com/v1/chat/completions"
    assert primary_request.get_header("Authorization") == "Bearer primary-secret"


def test_missing_probe_key_sends_no_request_when_no_provider_is_configured(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path)
    monkeypatch.delenv("ALT_KEY", raising=False)
    with patch("social_pilot.llm.urllib.request.urlopen") as urlopen:
        exit_code = _run(
            monkeypatch,
            cfg,
            "--base-url",
            "https://router.example.test/v1",
            "--model",
            "router-model",
            "--api-key-env",
            "ALT_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "probed=no reachable=no host=router.example.test" in output
    assert "next_action=set ALT_KEY" in output
    urlopen.assert_not_called()


def test_each_alternate_endpoint_receives_only_its_own_key(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path, llm_provider="openai-compatible", llm_api_key="primary-secret")
    monkeypatch.setenv("ROUTER_ONE_KEY", "router-one-secret")
    monkeypatch.setenv("ROUTER_TWO_KEY", "router-two-secret")
    responses = [_response(), _response(), _response()]
    with patch("social_pilot.llm.urllib.request.urlopen", side_effect=responses) as urlopen:
        exit_code = _run(
            monkeypatch,
            cfg,
            "--base-url",
            "https://router-one.example.test/v1",
            "--model",
            "router-one-model",
            "--api-key-env",
            "ROUTER_ONE_KEY",
            "--base-url",
            "https://router-two.example.test/v1",
            "--model",
            "router-two-model",
            "--api-key-env",
            "ROUTER_TWO_KEY",
        )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "router-one.example.test" in output
    assert "router-two.example.test" in output
    requests = [call.args[0] for call in urlopen.call_args_list]
    assert [request.get_header("Authorization") for request in requests] == [
        "Bearer primary-secret",
        "Bearer router-one-secret",
        "Bearer router-two-secret",
    ]
    assert [request.full_url for request in requests] == [
        "https://api.openai.com/v1/chat/completions",
        "https://router-one.example.test/v1/chat/completions",
        "https://router-two.example.test/v1/chat/completions",
    ]


def test_alternate_endpoint_requires_own_model_and_key_env(tmp_path, monkeypatch, capsys):
    cfg = Settings(tmp_path)
    with patch("social_pilot.llm.urllib.request.urlopen") as urlopen:
        with pytest.raises(SystemExit) as exc:
            _run(monkeypatch, cfg, "--base-url", "https://router.example.test/v1", "--model", "router-model")

    assert exc.value.code == 2
    assert "each --base-url requires one --model and one --api-key-env" in capsys.readouterr().err
    urlopen.assert_not_called()
