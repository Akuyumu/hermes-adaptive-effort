"""Provider selection is explicit and never silently crosses providers."""

from __future__ import annotations

from conftest import import_plugin

jev_client = import_plugin("jev_client")
openrouter_client = import_plugin("openrouter_client")
cloudflare_client = import_plugin("cloudflare_client")
custom_client = import_plugin("custom_client")
openai_decision_client = import_plugin("openai_decision_client")
opencode_go_client = import_plugin("opencode_go_client")
nace_client = import_plugin("nace_client")
ollama_client = import_plugin("ollama_client")
scorers = import_plugin("scorers")
middleware = import_plugin("middleware")


def settings(**extra):
    values = middleware._settings()
    values.update(extra)
    return values


def test_jev_remains_the_default_scorer():
    client, failure = scorers.build_client(middleware._settings())
    assert failure is None
    assert isinstance(client, jev_client.JevClient)


def test_jev_uses_the_configured_model_and_reports_it():
    client, failure = scorers.build_client(settings(jev_model="jev-fast"))
    assert failure is None
    assert isinstance(client, jev_client.JevClient)
    assert client.model == "jev-fast"
    assert scorers.model_for("jev", "ignored", jev_model="jev-fast") == "jev-fast"


def test_openrouter_requires_and_uses_the_configured_model():
    client, failure = scorers.build_client(settings(
        scorer_provider="openrouter", scorer_model="openai/gpt-4o-mini"))
    assert failure is None
    assert isinstance(client, openrouter_client.OpenRouterClient)
    assert client.model == "openai/gpt-4o-mini"


def test_openrouter_missing_model_fails_open_without_jev_fallback():
    client, failure = scorers.build_client(settings(scorer_provider="openrouter", scorer_model=""))
    assert client is None
    assert failure == "model_missing"


def test_openai_decisions_defaults_model_and_uses_fixed_endpoint():
    client, failure = scorers.build_client(settings(scorer_provider="openai_decision"))
    assert failure is None
    assert isinstance(client, openai_decision_client.OpenAIDecisionClient)
    assert client.model == "gpt-6-luna"
    assert scorers.model_for("openai_decision", "") == "gpt-6-luna"
    assert scorers.endpoint_for("openai_decision", "ignored") == (
        "https://api.openai.com/v1/decisions", "https://api.openai.com/v1/decisions")
    assert scorers.credential_required("openai_decision") is True


def test_openai_decisions_uses_an_explicit_model_and_shared_guidance():
    guidance = "Prefer high when the task spans independent systems."
    client, failure = scorers.build_client(settings(
        scorer_provider="openai_decision", scorer_model="configured-model",
        classification_instructions=guidance))
    assert failure is None
    assert client.model == "configured-model"
    assert client.classification_instructions == guidance


def test_openai_decisions_default_endpoint_matches_the_client_default():
    assert scorers.OPENAI_DECISION_DEFAULT_ENDPOINT == openai_decision_client.DEFAULT_ENDPOINT
    assert middleware.DEFAULTS["openai_decision_endpoint"] == openai_decision_client.DEFAULT_ENDPOINT


def test_openai_decisions_uses_the_configured_endpoint():
    gateway = "https://gate.internal.test/v1/provider/openai/decisions"
    client, failure = scorers.build_client(settings(
        scorer_provider="openai_decision", openai_decision_endpoint=gateway))
    assert failure is None
    assert client.endpoint == gateway
    assert scorers.endpoint_for(
        "openai_decision", "ignored", openai_decision_endpoint=gateway) == (gateway, gateway)


def test_openai_decisions_invalid_endpoint_fails_open():
    for endpoint in ("ftp://gate.internal.test/decisions", "https:///decisions",
                     "https://user:pass@gate.internal.test/decisions",
                     "https://gate.internal.test/decisions#frag", "not a url"):
        assert scorers.build_client(settings(
            scorer_provider="openai_decision", openai_decision_endpoint=endpoint)) == (
            None, "endpoint_invalid"), endpoint


def test_opencode_go_uses_fixed_endpoint_and_defaults_the_decision_model():
    client, failure = scorers.build_client(settings(scorer_provider="opencode_go"))
    assert failure is None
    assert isinstance(client, opencode_go_client.OpenCodeGoClient)
    assert client.model == "jev-1.14"
    endpoint = scorers.endpoint_for("opencode_go", "ignored")
    assert endpoint == (opencode_go_client.DEFAULT_ENDPOINT,
                        opencode_go_client.DEFAULT_ENDPOINT)
    assert scorers.model_for("opencode_go", "") == "jev-1.14"
    assert scorers.credential_required("opencode_go") is True
    assert "opencode_go" in scorers.PROVIDERS


def test_opencode_go_uses_an_explicit_model_and_shared_guidance():
    guidance = "Prefer high when the task spans independent systems."
    client, failure = scorers.build_client(settings(
        scorer_provider="opencode_go", scorer_model="gpt-6-luna-decision",
        classification_instructions=guidance))
    assert failure is None
    assert client.model == "gpt-6-luna-decision"
    assert client.classification_instructions == guidance
    assert scorers.model_for("opencode_go", "gpt-6-luna-decision") == "gpt-6-luna-decision"


def test_opencode_go_credential_presence_uses_its_own_reader_only(monkeypatch):
    monkeypatch.setattr(opencode_go_client, "_default_key_reader", lambda: "")
    monkeypatch.setattr(jev_client, "_default_key_reader", lambda: "jev-key")
    assert scorers.credential_present("opencode_go") is False
    monkeypatch.setattr(opencode_go_client, "_default_key_reader", lambda: "go-key")
    assert scorers.credential_present("opencode_go") is True


def test_cloudflare_uses_fixed_model_and_requires_a_valid_account():
    configured = settings(scorer_provider="cloudflare",
                          cloudflare_account_id="0123456789abcdef0123456789abcdef")
    client, failure = scorers.build_client(configured)
    assert failure is None
    assert isinstance(client, cloudflare_client.CloudflareClient)
    assert scorers.model_for("cloudflare", "ignored") == cloudflare_client.MODEL
    assert client.endpoint.endswith("/0123456789abcdef0123456789abcdef/ai/run/@cf/cloudflare/clef")
    assert scorers.build_client(settings(scorer_provider="cloudflare")) == (None, "account_missing")
    assert scorers.build_client(settings(scorer_provider="cloudflare",
        cloudflare_account_id="bad/path")) == (None, "account_invalid")


def test_custom_provider_uses_configured_endpoint_model_format_and_auth():
    configured = settings(
        scorer_provider="custom",
        scorer_model="local-rubric-4b",
        custom_endpoint="http://127.0.0.1:8080/v1/systemone",
        custom_api_format="systemone",
        custom_auth="none",
    )

    client, failure = scorers.build_client(configured)

    assert failure is None
    assert isinstance(client, custom_client.CustomClient)
    assert client.endpoint == configured["custom_endpoint"]
    assert client.model == "local-rubric-4b"
    assert client.api_format == "systemone"
    assert client.auth == "none"
    assert scorers.model_for("custom", configured["scorer_model"]) == "local-rubric-4b"
    assert scorers.endpoint_for(
        "custom", "ignored", custom_endpoint=configured["custom_endpoint"]
    ) == (configured["custom_endpoint"], configured["custom_endpoint"])
    assert scorers.credential_required("custom", "none") is False


def test_nace_defaults_to_pinned_drex_and_reports_endpoint_and_model(monkeypatch):
    monkeypatch.delenv("NACE_BASE_URL", raising=False)
    client, failure = scorers.build_client(settings(scorer_provider="nace"))
    assert failure is None
    assert isinstance(client, nace_client.NaceClient)
    assert client.model == "drex-v2.0"
    assert client.endpoint == "https://console.nace.ai/v1/systemone"
    assert scorers.model_for("nace", "ignored") == "drex-v2.0"
    assert scorers.model_for("nace", "ignored", nace_model="drex-latest") == "drex-latest"
    assert scorers.endpoint_for("nace", "jev-endpoint") == (
        "https://console.nace.ai", "https://console.nace.ai/v1/systemone")
    assert scorers.credential_required("nace") is True
    assert "nace" in scorers.PROVIDERS

    client, _ = scorers.build_client(settings(scorer_provider="nace", nace_model="drex-latest"))
    assert client.model == "drex-latest"
    monkeypatch.setenv("NACE_BASE_URL", "http://127.0.0.1:9000/v1")
    client, _ = scorers.build_client(settings(scorer_provider="nace"))
    assert client.endpoint == "http://127.0.0.1:9000/v1/systemone"


def test_nace_credential_presence_uses_the_nace_reader_only(monkeypatch):
    monkeypatch.setattr(nace_client, "_default_key_reader", lambda: "")
    monkeypatch.setattr(jev_client, "_default_key_reader", lambda: "jev-key")
    assert scorers.credential_present("nace") is False
    monkeypatch.setattr(nace_client, "_default_key_reader", lambda: "nace-key")
    assert scorers.credential_present("nace") is True


def test_unknown_provider_fails_open_without_jev_fallback():
    client, failure = scorers.build_client(settings(scorer_provider="another-provider"))
    assert client is None
    assert failure == "unsupported_provider"


def test_classifier_guidance_is_shared_by_every_provider():
    guidance = "Prefer high when several independent constraints interact."
    common = {"classification_instructions": guidance}
    configurations = (
        settings(**common),
        settings(**common, scorer_provider="openrouter", scorer_model="openai/gpt-4o-mini"),
        settings(**common, scorer_provider="cloudflare",
                 cloudflare_account_id="0123456789abcdef0123456789abcdef"),
        settings(**common, scorer_provider="custom", scorer_model="local-model",
                 custom_endpoint="http://127.0.0.1:8080/v1/systemone"),
        settings(**common, scorer_provider="openai_decision"),
        settings(**common, scorer_provider="opencode_go"),
        settings(**common, scorer_provider="nace"),
    )

    for configured in configurations:
        client, failure = scorers.build_client(configured)
        assert failure is None
        assert client.classification_instructions == guidance


def test_status_endpoint_and_model_follow_selected_scorer():
    jev_raw, jev_effective = scorers.endpoint_for("jev", "https://api.typesafe.ai/v1")
    assert jev_raw == "https://api.typesafe.ai/v1"
    assert jev_effective == "https://api.typesafe.ai/v1/systemone"
    endpoint, effective = scorers.endpoint_for("openrouter", "ignored")
    assert endpoint == effective == openrouter_client.DEFAULT_ENDPOINT
    assert scorers.model_for("jev", "ignored") == jev_client.JEV_MODEL
    assert scorers.model_for("openrouter", "openai/gpt-4o-mini") == "openai/gpt-4o-mini"
    assert scorers.model_for("openai_decision", "") == "gpt-6-luna"
    assert scorers.endpoint_for("openai_decision", "ignored")[1] == \
        openai_decision_client.DEFAULT_ENDPOINT
    assert scorers.model_for("opencode_go", "") == opencode_go_client.DEFAULT_MODEL
    assert scorers.endpoint_for("opencode_go", "ignored")[1] == \
        opencode_go_client.DEFAULT_ENDPOINT
    account_id = "0123456789abcdef0123456789abcdef"
    endpoint, effective = scorers.endpoint_for("cloudflare", "jev-endpoint", account_id)
    assert endpoint == effective == cloudflare_client.endpoint_for(account_id)


def test_importing_scorers_does_not_import_unselected_adapters():
    import subprocess
    import sys
    from conftest import PLUGIN_DIR
    code = (
        "import importlib, sys, types\n"
        "pkg = types.ModuleType('hpae'); pkg.__path__ = [sys.argv[1]]; sys.modules['hpae'] = pkg\n"
        "s = importlib.import_module('hpae.scorers')\n"
        "names = lambda: sorted(m for m in sys.modules\n"
        "                       if m.startswith('hpae.') and m.endswith('_client'))\n"
        "print(','.join(names()))\n"
        "client, failure = s.build_client({'scorer_provider': 'openai_decision', 'timeout_s': 1,\n"
        "                                  'prompt_chars': 100})\n"
        "assert failure is None, failure\n"
        "print(','.join(names()))\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code, str(PLUGIN_DIR)],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    before, after = out
    for lazy in ("custom_client", "openai_decision_client", "openrouter_client",
                 "opencode_go_client"):
        assert lazy not in before
    assert "openai_decision_client" in after
    assert "custom_client" not in after and "openrouter_client" not in after
    assert "opencode_go_client" not in after


def test_build_client_returns_the_right_client_for_every_provider():
    expected = {
        "jev": jev_client.JevClient,
        "openrouter": openrouter_client.OpenRouterClient,
        "cloudflare": cloudflare_client.CloudflareClient,
        "custom": custom_client.CustomClient,
        "openai_decision": openai_decision_client.OpenAIDecisionClient,
        "opencode_go": opencode_go_client.OpenCodeGoClient,
        "nace": nace_client.NaceClient,
        "ollama": ollama_client.OllamaClient,
    }
    assert set(expected) == set(scorers.PROVIDERS)
    for provider, cls in expected.items():
        client, failure = scorers.build_client(settings(
            scorer_provider=provider, scorer_model="m/x", ollama_model="m/x",
            cloudflare_account_id="0" * 32, custom_endpoint="https://example.test/v1/systemone"))
        assert failure is None, (provider, failure)
        assert isinstance(client, cls), provider
    assert scorers.build_client(settings(scorer_provider="nope")) == (None, "unsupported_provider")
