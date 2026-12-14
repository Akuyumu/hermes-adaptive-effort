"""Provider-scoped gateway endpoint override (scorer_gateway_endpoint)."""

from __future__ import annotations

import json

import pytest

from conftest import import_plugin

jev_client = import_plugin("jev_client")
openai_decision_client = import_plugin("openai_decision_client")
opencode_go_client = import_plugin("opencode_go_client")
openrouter_client = import_plugin("openrouter_client")
cloudflare_client = import_plugin("cloudflare_client")
nace_client = import_plugin("nace_client")
ollama_client = import_plugin("ollama_client")
scorers = import_plugin("scorers")
middleware = import_plugin("middleware")
command = import_plugin("command")

GATEWAY = "https://gateway.example.test/v1"
ACCOUNT_ID = "0123456789abcdef0123456789abcdef"
CREDENTIALED = {"jev", "openai_decision", "opencode_go", "openrouter", "cloudflare", "nace"}
PROVIDERS = {
    "jev": {},
    "openai_decision": {},
    "opencode_go": {},
    "openrouter": {"scorer_model": "typesafe/jev-1.13"},
    "cloudflare": {"cloudflare_account_id": ACCOUNT_ID},
    "nace": {},
    "ollama": {"ollama_model": "llama3.2:3b"},
    "custom": {"scorer_model": "local-model",
               "custom_endpoint": "https://legacy.example.test/v1/systemone"},
}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.closed = False

    def read(self):
        return json.dumps(self.payload).encode()

    def close(self):
        self.closed = True


class FakeTransport:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request, timeout))
        return FakeResponse(self.payload)


def _response_for(provider):
    if provider == "openai_decision":
        return {"answers": [{"name": "effort", "type": "score", "score": 1.0}]}
    if provider == "cloudflare":
        return {"success": True, "errors": [],
                "result": {"answers": {"effort": {"score": 1.0}}}}
    if provider == "ollama":
        return {"choices": [{"logprobs": {"content": [
            {"top_logprobs": [{"token": "1", "logprob": -0.1}]}]}}]}
    return {"answers": {"effort": {"type": "score", "score": 1.0}}}


def _configured(provider, **extra):
    values = middleware._settings()
    values.update({"scorer_provider": provider, "timeout_s": 2.5, "prompt_chars": 100})
    values.update(PROVIDERS[provider])
    values.update(extra)
    return values


def _post(provider, gateway, **extra):
    configured = _configured(provider, scorer_gateway_endpoint=gateway, **extra)
    client, failure = scorers.build_client(configured)
    assert failure is None, (provider, failure)
    if provider in CREDENTIALED:
        client.api_key = "test-provider-key"
    transport = FakeTransport(_response_for(provider))
    client._transport = transport
    result, classify_failure = client.classify_detail("task text")
    assert classify_failure is None, (provider, classify_failure)
    assert result == pytest.approx(1.0)
    request, timeout = transport.calls[0]
    return request, timeout, client


def test_gateway_setting_defaults_to_empty_and_middleware_reads_it():
    assert middleware.DEFAULTS["scorer_gateway_endpoint"] == ""
    assert middleware._settings()["scorer_gateway_endpoint"] == ""


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_empty_gateway_setting_keeps_todays_default_request(provider, monkeypatch):
    monkeypatch.delenv("NACE_BASE_URL", raising=False)
    request, timeout, _client = _post(provider, "")
    expected = {
        "jev": jev_client.DEFAULT_ENDPOINT,
        "openai_decision": openai_decision_client.DEFAULT_ENDPOINT,
        "opencode_go": opencode_go_client.DEFAULT_ENDPOINT,
        "openrouter": openrouter_client.DEFAULT_ENDPOINT,
        "cloudflare": cloudflare_client.endpoint_for(ACCOUNT_ID),
        "nace": nace_client.DEFAULT_ENDPOINT,
        "ollama": ollama_client.chat_url(ollama_client.DEFAULT_ENDPOINT),
        "custom": "https://legacy.example.test/v1/systemone",
    }[provider]
    assert request.full_url == expected
    assert timeout == pytest.approx(2.5)


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_gateway_endpoint_is_used_verbatim_with_unchanged_request(provider, monkeypatch):
    monkeypatch.delenv("NACE_BASE_URL", raising=False)
    baseline_request, baseline_timeout, _baseline_client = _post(provider, "")
    gateway_request, gateway_timeout, client = _post(provider, GATEWAY)
    assert gateway_request.full_url == GATEWAY
    assert client.endpoint == GATEWAY
    assert gateway_request.data == baseline_request.data
    assert dict(gateway_request.header_items()) == dict(baseline_request.header_items())
    assert gateway_timeout == pytest.approx(baseline_timeout) == pytest.approx(2.5)
    assert gateway_request.get_method() == baseline_request.get_method() == "POST"


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_endpoint_for_reports_gateway_verbatim(provider):
    assert scorers.endpoint_for(
        provider, "https://api.typesafe.ai/v1",
        cloudflare_account_id=ACCOUNT_ID,
        gateway_endpoint="https://gateway.example.test/v1") == (
        "https://gateway.example.test/v1", "https://gateway.example.test/v1")


def test_gateway_query_is_sent_verbatim(monkeypatch):
    monkeypatch.delenv("NACE_BASE_URL", raising=False)
    gateway = "https://gateway.example.test/v1?tenant=acme&route=chosen"
    for provider in ("jev", "opencode_go", "custom"):
        request, _timeout, _client = _post(provider, gateway)
        assert request.full_url == gateway


def test_opencode_go_gateway_keeps_named_user_agent_and_no_session_header():
    request, _timeout, _client = _post("opencode_go", GATEWAY)
    headers = {name.lower(): value for name, value in request.header_items()}
    assert headers["user-agent"].startswith("hermes-adaptive-effort/")
    assert "x-opencode-session" not in headers
    assert headers["authorization"] == "Bearer test-provider-key"


def test_custom_provider_uses_gateway_even_without_custom_endpoint():
    request, _timeout, _client = _post("custom", GATEWAY, custom_endpoint="")
    assert request.full_url == GATEWAY


INVALID_GATEWAYS = (
    "ftp://gateway.example.test/v1",
    "https:///v1",
    "https://user:pass@gateway.example.test/v1",
    "https://gateway.example.test/v1#frag",
    "not a url",
    "https://gate way.example.test/v1",
)


@pytest.mark.parametrize("gateway", INVALID_GATEWAYS)
def test_invalid_gateway_fails_open_with_endpoint_invalid(gateway):
    for provider in sorted(PROVIDERS):
        configured = _configured(provider, scorer_gateway_endpoint=gateway)
        assert scorers.build_client(configured) == (None, "endpoint_invalid"), (
            provider, gateway)


def test_invalid_gateway_probe_fails_open_without_network(monkeypatch):
    configured = {
        "scorer_provider": "opencode_go",
        "scorer_gateway_endpoint": "ftp://gateway.example.test/v1?token=secret-probe-value",
        "mode": "auto",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    payload = json.loads(command.handle("probe private task text"))
    rendered = json.dumps(payload)
    assert payload["score"] is None
    assert payload["failure"] == "endpoint_invalid"
    assert "private task text" not in rendered
    assert "secret-probe-value" not in rendered


GATEWAY_SECRET = "https://gateway.example.test/v1?token=secret-gateway-value&route=chosen-route"
GATEWAY_REDACTED = (
    "https://gateway.example.test/v1?token=%5Bredacted%5D&route=%5Bredacted%5D")


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_status_redacts_gateway_query_values(provider, monkeypatch):
    configured = {
        "scorer_provider": provider,
        **PROVIDERS[provider],
        "scorer_gateway_endpoint": GATEWAY_SECRET,
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    settings = payload["settings"]
    assert settings["scorer_gateway_endpoint"] == GATEWAY_REDACTED
    assert settings["scorer_endpoint"] == GATEWAY_REDACTED
    assert settings["scorer_endpoint_effective"] == GATEWAY_REDACTED
    assert settings["endpoint_effective"] == GATEWAY_REDACTED
    assert f"Endpoint: {GATEWAY_REDACTED}" in rendered
    combined = json.dumps(payload) + "\n" + rendered
    assert "secret-gateway-value" not in combined
    assert "chosen-route" not in combined


@pytest.mark.parametrize("provider", ["jev", "opencode_go", "custom"])
def test_status_marks_invalid_gateway_without_leaking_value(provider, monkeypatch):
    configured = {
        "scorer_provider": provider,
        **PROVIDERS[provider],
        "scorer_gateway_endpoint": "ftp://gateway.example.test/v1?token=secret-invalid-value",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    settings = payload["settings"]
    assert settings["scorer_gateway_endpoint"] == "[invalid endpoint]"
    assert settings["scorer_endpoint_effective"] == "[invalid endpoint]"
    assert settings["endpoint_effective"] == "[invalid endpoint]"
    assert "Endpoint: [invalid endpoint]" in rendered
    combined = json.dumps(payload) + "\n" + rendered
    assert "secret-invalid-value" not in combined


def test_default_status_keeps_empty_gateway_and_provider_default(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"scorer_provider": "opencode_go"}.get(
                            key, default))
    payload = json.loads(command.handle("status json"))
    assert payload["settings"]["scorer_gateway_endpoint"] == ""
    assert payload["settings"]["endpoint_effective"] == opencode_go_client.DEFAULT_ENDPOINT


OPENAI_SPECIFIC_ENDPOINT = "https://openai-specific.example.test/v1/decisions"


def test_openai_decision_gateway_takes_precedence_over_specific_setting():
    request, _timeout, _client = _post(
        "openai_decision", "", openai_decision_endpoint=OPENAI_SPECIFIC_ENDPOINT)
    assert request.full_url == OPENAI_SPECIFIC_ENDPOINT
    request_gateway, _timeout, _client = _post(
        "openai_decision", GATEWAY, openai_decision_endpoint=OPENAI_SPECIFIC_ENDPOINT)
    assert request_gateway.full_url == GATEWAY
    # A valid generic gateway also wins over an invalid OpenAI-specific value.
    request_override, _timeout, _client = _post(
        "openai_decision", GATEWAY, openai_decision_endpoint="ftp://invalid.example.test")
    assert request_override.full_url == GATEWAY


def test_endpoint_for_openai_decision_prefers_gateway_then_specific_then_default():
    assert scorers.endpoint_for(
        "openai_decision", "ignored",
        openai_decision_endpoint=OPENAI_SPECIFIC_ENDPOINT) == (
        OPENAI_SPECIFIC_ENDPOINT, OPENAI_SPECIFIC_ENDPOINT)
    assert scorers.endpoint_for(
        "openai_decision", "ignored",
        openai_decision_endpoint=OPENAI_SPECIFIC_ENDPOINT,
        gateway_endpoint=GATEWAY) == (GATEWAY, GATEWAY)
    assert scorers.endpoint_for("openai_decision", "ignored") == (
        openai_decision_client.DEFAULT_ENDPOINT, openai_decision_client.DEFAULT_ENDPOINT)


def test_status_redacts_both_openai_specific_and_gateway_endpoints(monkeypatch):
    specific = "https://openai-specific.example.test/v1/decisions?key=secret-openai-value"
    configured = {
        "scorer_provider": "openai_decision",
        "openai_decision_endpoint": specific,
        "scorer_gateway_endpoint": GATEWAY_SECRET,
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    settings = payload["settings"]
    assert settings["openai_decision_endpoint"] == (
        "https://openai-specific.example.test/v1/decisions?key=%5Bredacted%5D")
    assert settings["scorer_gateway_endpoint"] == GATEWAY_REDACTED
    assert settings["endpoint_effective"] == GATEWAY_REDACTED
    assert f"Endpoint: {GATEWAY_REDACTED}" in rendered
    combined = json.dumps(payload) + "\n" + rendered
    assert "secret-openai-value" not in combined
    assert "secret-gateway-value" not in combined
    assert "chosen-route" not in combined


def test_valid_gateway_skips_ollama_provider_endpoint_validation():
    request, _timeout, client = _post("ollama", GATEWAY, ollama_endpoint="not a url")
    assert request.full_url == GATEWAY
    assert client.endpoint == GATEWAY
    assert scorers.build_client(_configured(
        "ollama", scorer_gateway_endpoint="", ollama_endpoint="not a url")) == (
        None, "endpoint_invalid")


def test_valid_gateway_skips_other_provider_endpoint_validation():
    request, _timeout, _client = _post(
        "custom", GATEWAY, custom_endpoint="ftp://invalid.example.test/v1")
    assert request.full_url == GATEWAY
    request_openai, _timeout, _client = _post(
        "openai_decision", GATEWAY, openai_decision_endpoint="   ")
    assert request_openai.full_url == GATEWAY


def test_status_masks_bare_query_tokens_without_equals(monkeypatch):
    for key, configured in (
        ("custom_endpoint", {
            "scorer_provider": "custom",
            "scorer_model": "local-rubric-4b",
            "custom_endpoint": "https://host.example.test/v1?sk-secretbarevalue",
            "custom_auth": "none",
        }),
        ("scorer_gateway_endpoint", {
            "scorer_provider": "jev",
            "scorer_gateway_endpoint": "https://host.example.test/v1?sk-secretbarevalue",
        }),
    ):
        monkeypatch.setattr(middleware, "_settings_provider",
                            lambda key, default=None, _c=configured: _c.get(key, default))
        payload = json.loads(command.handle("status json"))
        rendered = command.handle("status full")
        assert payload["settings"][key] == "https://host.example.test/v1?%5Bredacted%5D"
        assert payload["settings"]["endpoint_effective"] == (
            "https://host.example.test/v1?%5Bredacted%5D")
        combined = json.dumps(payload) + "\n" + rendered
        assert "sk-secretbarevalue" not in combined
        assert "Endpoint: https://host.example.test/v1?%5Bredacted%5D" in rendered


def test_openai_specific_whitespace_survives_middleware_settings(monkeypatch):
    configured = {
        "scorer_provider": "openai_decision",
        "openai_decision_endpoint": "   ",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    settings = middleware._settings()
    assert settings["openai_decision_endpoint"] == "   "
    assert scorers.build_client(settings) == (None, "endpoint_invalid")

    # Normal URLs with surrounding spaces are still trimmed as before.
    configured["openai_decision_endpoint"] = "  https://gate.example.test/v1/decisions  "
    assert middleware._settings()["openai_decision_endpoint"] == (
        "https://gate.example.test/v1/decisions")


def test_openai_specific_whitespace_does_not_fall_back_to_default():
    assert scorers.build_client(_configured(
        "openai_decision", scorer_gateway_endpoint="",
        openai_decision_endpoint="   ")) == (None, "endpoint_invalid")
    for empty in ("", None):
        client, failure = scorers.build_client(_configured(
            "openai_decision", scorer_gateway_endpoint="",
            openai_decision_endpoint=empty))
        assert failure is None
        assert client.endpoint == openai_decision_client.DEFAULT_ENDPOINT
