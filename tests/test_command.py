"""The ``/hae`` command uses Hermes' verified plugin API.

The command is the operator-facing surface for the plugin: ``status`` renders the
documented status payload, ``probe`` runs exactly one bounded classification.
Everything the command returns must stay free of prompt text (privacy contract).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from conftest import import_plugin

init_module = import_plugin("__init__")
command = import_plugin("command")
middleware = import_plugin("middleware")


class RecordingCtx:
    """Fake ``PluginContext`` recording every registration the plugin asks for."""

    def __init__(self):
        self.middleware = []
        self.hooks = []
        self.commands = []

    def register_middleware(self, kind, callback):
        self.middleware.append((kind, callback))
        return object()

    def register_hook(self, name, callback):
        self.hooks.append((name, callback))
        return object()

    def register_command(self, name, handler, description="", args_hint="", argument_mode=None):
        self.commands.append({
            "name": name,
            "handler": handler,
            "description": description,
            "args_hint": args_hint,
        })
        return object()

    def get_config(self, key, default=None):
        return default


def registered():
    ctx = RecordingCtx()
    init_module.register(ctx)
    return ctx


def use_settings(monkeypatch, settings):
    monkeypatch.setattr(
        middleware, "_settings_provider", lambda key, default=None: settings.get(key, default))


def test_register_registers_hae_command():
    ctx = registered()
    assert [c["name"] for c in ctx.commands] == ["hae"]
    assert callable(ctx.commands[0]["handler"])
    assert ctx.commands[0]["description"].strip()


def test_register_registers_nothing_beyond_the_declared_surface():
    """Opt-in plugin: register() attaches exactly the documented registrations.

    Session lifecycle hooks retain turn status between turns and clear it at
    conversation boundaries. The subagent hooks only record which session is a
    child and the goal its parent wrote, and are inert until subagent_mode is enabled.
    """
    ctx = registered()
    assert [k for k, _ in ctx.middleware] == ["llm_request"]
    assert [k for k, _ in ctx.hooks] == [
        "on_session_end", "on_session_finalize", "on_session_reset",
        "subagent_start", "subagent_stop", "post_api_request", "api_request_error"]
    assert [c["name"] for c in ctx.commands] == ["hae"]


def test_registered_handler_is_the_command_module_entry_point():
    ctx = registered()
    assert ctx.commands[0]["handler"] is command.handle


def test_history_uses_the_host_profile_data_directory(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(middleware, "set_history_path_provider", captured.append)
    ctx = RecordingCtx()
    ctx.state = SimpleNamespace(data_dir=tmp_path)
    init_module.register(ctx)
    assert len(captured) == 1
    assert captured[0]() == tmp_path / "effort-history.sqlite3"


def test_bare_command_shows_history_and_unknown_arguments_return_usage():
    assert "recent changes" in command.handle("").lower()
    assert "recent changes" in command.handle("   ").lower()
    assert "usage" in command.handle("banana").lower()


def test_status_renders_the_configured_mode(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"mode": "auto"}.get(key, default))
    out = command.handle("status")
    assert "mode" in out.lower()
    assert "auto" in out.lower().split("mode", 1)[1]
    assert out != command.handle("")  # not just the usage banner


def test_status_json_returns_the_documented_payload():
    payload = json.loads(command.handle("status json"))
    assert payload["schema"] == "hermes-adaptive-effort.status.v2"
    assert payload["plugin"] == "hermes-adaptive-effort"
    assert payload["mode"] in ("auto", "once", "always", "off")
    for key in ("settings", "credential", "counts", "sessions", "last"):
        assert key in payload
    assert payload["settings"]["effort_models"] == []


def test_status_reports_selected_scorer_and_active_endpoint(monkeypatch):
    configured = {
        "scorer_provider": "openrouter",
        "scorer_model": "openai/gpt-4o-mini",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    payload = json.loads(command.handle("status json"))
    assert payload["settings"]["scorer_provider"] == "openrouter"
    assert payload["settings"]["scorer_model_effective"] == "openai/gpt-4o-mini"
    assert payload["settings"]["endpoint_effective"] == \
        "https://openrouter.ai/api/alpha/decisions"


def test_openai_decisions_status_reports_default_model_fixed_endpoint_and_credential(monkeypatch):
    configured = {"scorer_provider": "openai_decision"}
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    monkeypatch.setattr(middleware._scorers.openai_decision_client, "_default_key_reader",
                        lambda: "")

    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    endpoint = "https://api.openai.com/v1/decisions"
    assert payload["settings"]["scorer_provider"] == "openai_decision"
    assert payload["settings"]["scorer_model_effective"] == "gpt-6-luna"
    assert payload["settings"]["endpoint_effective"] == endpoint
    assert payload["credential_required"] is True
    assert payload["credential"] is False
    assert f"Endpoint: {endpoint}" in rendered
    assert "configured: https://api.typesafe.ai" not in rendered


def test_openai_decisions_status_shows_the_configured_endpoint_without_query_values(monkeypatch):
    configured = {
        "scorer_provider": "openai_decision",
        "openai_decision_endpoint":
            "https://gate.internal.test/v1/provider/openai/decisions?token=secret-gate-value",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    monkeypatch.setattr(middleware._scorers.openai_decision_client, "_default_key_reader",
                        lambda: "")

    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    endpoint = "https://gate.internal.test/v1/provider/openai/decisions?token=%5Bredacted%5D"
    assert payload["settings"]["openai_decision_endpoint"] == endpoint
    assert payload["settings"]["endpoint_effective"] == endpoint
    assert f"Endpoint: {endpoint}" in rendered
    assert "secret-gate-value" not in json.dumps(payload) and "secret-gate-value" not in rendered


def test_opencode_go_status_reports_default_model_fixed_endpoint_and_credential(monkeypatch):
    configured = {"scorer_provider": "opencode_go"}
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))
    monkeypatch.setattr(middleware._scorers.opencode_go_client, "_default_key_reader",
                        lambda: "")

    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    endpoint = "https://opencode.ai/inference/go/systemone/v1/systemone"
    assert payload["settings"]["scorer_provider"] == "opencode_go"
    assert payload["settings"]["scorer_model_effective"] == "jev-1.14"
    assert payload["settings"]["endpoint_effective"] == endpoint
    assert payload["credential_required"] is True
    assert payload["credential"] is False
    assert f"Endpoint: {endpoint}" in rendered
    assert "configured: https://api.typesafe.ai" not in rendered


def test_ollama_status_reports_the_local_chat_endpoint_not_the_jev_base(monkeypatch):
    configured = {"scorer_provider": "ollama", "ollama_model": "llama3.2:3b"}
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))

    payload = json.loads(command.handle("status json"))
    rendered = command.handle("status full")
    endpoint = "http://localhost:11434/v1/chat/completions"
    assert payload["settings"]["scorer_provider"] == "ollama"
    assert payload["settings"]["scorer_model_effective"] == "llama3.2:3b"
    assert payload["settings"]["endpoint_effective"] == endpoint
    assert payload["credential_required"] is False
    assert payload["credential"] is True
    assert f"Endpoint: {endpoint} (configured: http://localhost:11434)" in rendered
    assert "configured: https://api.typesafe.ai" not in rendered


def test_custom_scorer_status_redacts_endpoint_query_values(monkeypatch):
    configured = {
        "scorer_provider": "custom",
        "scorer_model": "local-rubric-4b",
        "custom_endpoint": "http://127.0.0.1:8080/v1/systemone?token=secret-custom-value&route=chosen-route",
        "custom_api_format": "systemone",
        "custom_auth": "none",
    }
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: configured.get(key, default))

    payload = json.loads(command.handle("status json"))
    rendered = json.dumps(payload)

    assert payload["settings"]["scorer_provider"] == "custom"
    assert payload["settings"]["scorer_model_effective"] == "local-rubric-4b"
    assert payload["settings"]["custom_endpoint"] == (
        "http://127.0.0.1:8080/v1/systemone?token=%5Bredacted%5D&route=%5Bredacted%5D")
    assert payload["credential_required"] is False
    assert "secret-custom-value" not in rendered and "chosen-route" not in rendered


def test_cloudflare_status_and_probe_show_only_safe_provider_details(monkeypatch):
    account_id = "0123456789abcdef0123456789abcdef"
    configured = {
        "scorer_provider": "cloudflare", "cloudflare_account_id": account_id}
    use_settings(monkeypatch, configured)
    monkeypatch.setattr(middleware, "_classifier_factory",
                        lambda **_kwargs: type("Scorer", (), {
                            "classify_detail": lambda _self, text: (1.0, None)})())
    payload = json.loads(command.handle("status json"))
    endpoint = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/cloudflare/clef"
    assert payload["settings"]["scorer_model_effective"] == "@cf/cloudflare/clef"
    assert payload["settings"]["endpoint_effective"] == endpoint
    assert payload["cloudflare_account_ready"] is True
    result = json.loads(command.handle("probe operator typed text"))
    assert result["score"] == 1.0
    assert "operator typed text" not in json.dumps(result)
    assert middleware.session_state() == {}


@pytest.mark.parametrize("api_mode", [
    "chat_completions", "codex_responses", "anthropic_messages", None,
])
def test_status_shows_route_without_public_cache_modes(monkeypatch, api_mode):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"mode": "auto"}.get(key, default))
    # No effort field: even unsupported requests must report the actual route.
    middleware.on_llm_request(
        request={"messages": [{"role": "user", "content": "hey"}]},
        session_id="MAIN", turn_id="turn", provider="example", model="model", api_mode=api_mode)
    payload = json.loads(command.handle("status json"))
    assert payload["last"]["api_mode"] == api_mode
    assert "cache_safety" not in payload
    assert "cache safety" not in command.handle("status")


def test_status_json_reports_last_score_target_timing_and_failure(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"mode": "auto"}.get(key, default))
    middleware.reset_state()
    middleware._remember("s1", {
        "state": "decided", "label": "high", "target": "high", "score": 1.9,
        "mode": "auto", "requests": 3, "probes": 1, "elapsed_ms": 412.5,
        "failure": None, "updated_at": 1000.0,
    }, 64)
    payload = json.loads(command.handle("status json"))
    [entry] = payload["sessions"]
    assert entry["session_id"] == "s1"
    assert entry["state"] == "decided"
    assert entry["score"] == 1.9
    assert entry["target"] == "high"
    assert entry["elapsed_ms"] == 412.5
    assert entry["requests"] == 3
    assert entry["probes"] == 1
    assert payload["last"]["session_id"] == "s1"
    assert payload["last"]["score"] == 1.9
    middleware.reset_state()


def test_status_json_exposes_exact_conversation_identity_for_turn_entries(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"mode": "auto"}.get(key, default))
    middleware.reset_state()
    middleware.on_llm_request(
        request={"messages": [{"role": "user", "content": "hello"}]},
        session_id="room/a", turn_id="turn-1", provider="example", model="model",
    )
    middleware.on_llm_request(
        request={"messages": [{"role": "user", "content": "hello"}]},
        session_id="room/another", turn_id="turn-1", provider="example", model="model",
    )

    payload = json.loads(command.handle("status json"))
    by_decision = {entry["session_id"]: entry for entry in payload["sessions"]}
    assert by_decision["room/a/turn-1"]["conversation_id"] == "room/a"
    assert by_decision["room/another/turn-1"]["conversation_id"] == "room/another"
    middleware.reset_state()


def test_effort_changes_line_names_an_operator_forced_route():
    """``operator`` is an additive reason code: the route is dynamic because it was listed."""
    line = command._effort_changes_line(dict(state="decided", dynamic=True,
                                             dynamic_reason="operator"))
    assert line == "Effort changes: every turn — dynamic (operator-listed)"
    assert command._effort_changes_line(
        dict(state="decided", dynamic=False, dynamic_reason="trial_disabled")
    ) == "Effort changes: once, then kept — not dynamic (trial off)"


def test_status_json_reports_failure_reason_for_a_failed_session():
    middleware.reset_state()
    middleware._remember("s2", {
        "state": "failed", "label": None, "target": None, "score": None,
        "mode": "auto", "requests": 1, "probes": 1, "elapsed_ms": 12.0,
        "failure": "classifier_timeout", "updated_at": 1001.0,
    }, 64)
    payload = json.loads(command.handle("status json"))
    [entry] = payload["sessions"]
    assert entry["state"] == "failed"
    assert entry["failure"] == "classifier_timeout"
    middleware.reset_state()


def test_status_output_never_contains_prompt_text(monkeypatch):
    guidance = "PRIVATE_CLASSIFIER_GUIDANCE_MARKER"
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {
                            "mode": "auto", "classification_instructions": guidance,
                        }.get(key, default))
    marker = "UNIQUE_STATUS_PROMPT_MARKER"
    middleware.reset_state()
    middleware._remember("s1", {"state": "decided", "label": "high", "target": "high",
                                "prompt": marker}, 64)
    rendered = command.handle("status") + command.handle("status json")
    assert marker not in rendered
    assert guidance not in rendered
    payload = json.loads(command.handle("status json"))
    assert payload["settings"]["classification_instructions_configured"] is True
    middleware.reset_state()


def test_probe_without_text_is_usage_and_runs_no_classification(monkeypatch, no_network):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"mode": "auto"}.get(key, default))
    calls = []
    monkeypatch.setattr(middleware, "_classifier_factory",
                        lambda **kw: type("C", (), {"classify": lambda self, p: calls.append(p) or 1.0})())
    assert "usage" in command.handle("probe").lower()
    assert calls == []


def test_probe_reports_score_and_label(monkeypatch, no_network):
    use_settings(monkeypatch, {"mode": "auto"})
    monkeypatch.setattr(middleware, "_classifier_factory",
                        lambda **kw: type("C", (), {"classify": lambda self, p: 1.9})())
    payload = json.loads(command.handle("probe how do I rotate a k3s token"))
    assert payload["score"] == 1.9
    assert payload["label"] == "high"
    assert payload["failure"] is None
    assert payload["elapsed_ms"] >= 0


def test_openai_decisions_probe_sends_only_typed_text_and_hides_it_from_output(
        monkeypatch, no_network):
    configured = {
        "mode": "auto",
        "scorer_provider": "openai_decision",
        "classification_instructions": "PRIVATE_GUIDANCE_MARKER",
    }
    use_settings(monkeypatch, configured)
    monkeypatch.setattr(middleware._scorers.openai_decision_client, "_default_key_reader",
                        lambda: "test-openai-key")
    requests = []

    def transport(request, _timeout):
        requests.append(request)
        return {"answers": [{"name": "effort", "type": "score", "score": 1.0}]}

    monkeypatch.setattr(middleware._scorers.openai_decision_client, "_default_transport", transport)
    text = "PRIVATE_OPERATOR_PROBE_TEXT"
    rendered = command.handle(f"probe {text}")
    payload = json.loads(rendered)
    body = json.loads(requests[0].data.decode("utf-8"))

    assert payload["score"] == 1.0
    assert body["input"] == text
    assert "PRIVATE_GUIDANCE_MARKER" in body["questions"][0]["instructions"]
    assert text not in rendered and "PRIVATE_GUIDANCE_MARKER" not in rendered
    assert middleware.session_state() == {}


def test_probe_is_bounded_and_writes_no_session_state(monkeypatch, no_network):
    use_settings(monkeypatch, {"mode": "auto"})
    monkeypatch.setattr(middleware, "_classifier_factory",
                        lambda **kw: type("C", (), {"classify": lambda self, p: 1.0})())
    command.handle("probe anything at all")
    assert middleware.session_state() == {}


def test_probe_failure_is_reported_as_a_reason(monkeypatch, no_network):
    use_settings(monkeypatch, {"mode": "auto"})
    monkeypatch.setattr(middleware, "_classifier_factory",
                        lambda **kw: type("C", (), {"classify": lambda self, p: 1 / 0})())
    payload = json.loads(command.handle("probe something"))
    assert payload["failure"] == "classifier_error"
    assert payload["score"] is None


def test_settings_expose_the_effective_endpoint(monkeypatch):
    """A base URL in the config must be visible as such, not silently posted to."""
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {
                            "endpoint": "https://api.typesafe.ai/v1",
                            "jev_model": "jev-fast",
                        }.get(key, default))
    settings = middleware._settings()
    assert settings["endpoint"] == "https://api.typesafe.ai/v1"
    assert settings["endpoint_effective"] == "https://api.typesafe.ai/v1/systemone"
    assert settings["jev_model"] == "jev-fast"
    assert settings["scorer_model_effective"] == "jev-fast"


def test_status_points_at_the_effective_endpoint_and_shows_the_raw_setting(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"endpoint": "https://api.typesafe.ai/v1"}.get(key, default))
    out = command.handle("status full")
    assert "https://api.typesafe.ai/v1/systemone" in out
    assert "configured: https://api.typesafe.ai/v1" in out


def test_status_on_the_canonical_endpoint_does_not_add_a_configured_note(monkeypatch):
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {
                            "endpoint": "https://api.typesafe.ai/v1/systemone"}.get(key, default))
    out = command.handle("status full")
    assert "https://api.typesafe.ai/v1/systemone" in out
    assert "configured" not in out


def test_status_full_reports_the_debug_switch(monkeypatch):
    out = command.handle("status full")
    assert "Desktop popup=on · debug=off" in out
    monkeypatch.setattr(middleware, "_settings_provider",
                        lambda key, default=None: {"debug": True}.get(key, default))
    out = command.handle("status full")
    assert "Desktop popup=on · debug=on" in out
