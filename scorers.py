"""Explicit provider selection for effort-scoring adapters.

The request-routing middleware depends only on this small registry; it never
falls back to a different scorer when the selected provider fails.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional, Tuple

# jev, cloudflare, nace and ollama stay eager: middleware reads their constants and validators
# when it builds its defaults and on every settings read. The other adapters load on first use
# (PEP 562 ``__getattr__`` below), so a profile that never selects them never imports them.
from . import cloudflare_client, jev_client, nace_client, ollama_client, scorer_http

_LAZY_ADAPTERS = frozenset({"custom_client", "openai_decision_client", "openrouter_client",
                            "opencode_go_client"})


def __getattr__(name: str) -> Any:
    if name in _LAZY_ADAPTERS:
        module = importlib.import_module(f".{name}", __package__)
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


JEV = "jev"
OPENROUTER = "openrouter"
CLOUDFLARE = "cloudflare"
CUSTOM = "custom"
OPENAI_DECISION = "openai_decision"
# Mirrors openai_decision_client.DEFAULT_ENDPOINT so settings defaults avoid the lazy import.
OPENAI_DECISION_DEFAULT_ENDPOINT = "https://api.openai.com/v1/decisions"
OPENCODE_GO = "opencode_go"
NACE = "nace"
OLLAMA = "ollama"
PROVIDERS = (JEV, OPENROUTER, CLOUDFLARE, CUSTOM, OPENAI_DECISION, OPENCODE_GO, NACE, OLLAMA)

# Default scoring deadline (seconds) used when the operator leaves ``timeout_s`` at 0.
# Not measured on this plugin's traffic: the Jev/Clef figures come from claude-router's
# synthetic probe. Custom endpoints often front a local model that must load into memory
# on its first call; a longer cold start still fails open on that call.
PROVIDER_TIMEOUT_S = {
    JEV: 2.0,
    OPENROUTER: 3.0,
    CLOUDFLARE: 3.0,
    OPENAI_DECISION: 3.0,
    OPENCODE_GO: 3.0,
    NACE: 3.0,
    CUSTOM: 10.0,
    # A local model may have to load into memory on the first call; a longer cold start still
    # fails open on that call.
    OLLAMA: 10.0,
}


def default_timeout_s(provider: Any) -> float:
    """Provider default deadline; unknown providers use the shared adapter fallback."""
    key = str(provider or JEV).strip().lower()
    return float(PROVIDER_TIMEOUT_S.get(key, jev_client.DEFAULT_TIMEOUT_S))


def build_client(settings: Dict[str, Any]) -> Tuple[Optional[Any], Optional[str]]:
    """Build only the explicitly configured adapter; errors are fail-open codes."""
    provider = str(settings.get("scorer_provider") or JEV).strip().lower()
    if provider not in PROVIDERS:
        return None, "unsupported_provider"
    gateway = str(settings.get("scorer_gateway_endpoint") or "").strip()
    if gateway:
        gateway, gateway_failure = scorer_http.validate_endpoint(gateway)
        if gateway_failure:
            return None, gateway_failure
    if provider == JEV:
        try:
            return jev_client.JevClient(
                timeout=settings["timeout_s"],
                endpoint=settings["endpoint"],
                gateway_endpoint=gateway,
                model=settings.get("jev_model", jev_client.JEV_MODEL),
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == OPENROUTER:
        model = str(settings.get("scorer_model") or "").strip()
        if not model:
            return None, "model_missing"
        try:
            openrouter_client = __getattr__("openrouter_client")
            return openrouter_client.OpenRouterClient(
                model=model,
                endpoint=gateway or openrouter_client.DEFAULT_ENDPOINT,
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == OPENAI_DECISION:
        try:
            openai_decision_client = __getattr__("openai_decision_client")
            raw_endpoint = settings.get("openai_decision_endpoint")
            if gateway:
                endpoint = gateway
            elif raw_endpoint is None or raw_endpoint == "":
                endpoint = openai_decision_client.DEFAULT_ENDPOINT
            else:
                endpoint = str(raw_endpoint)
            endpoint, failure = scorer_http.validate_endpoint(endpoint)
            if failure:
                return None, "endpoint_invalid"
            return openai_decision_client.OpenAIDecisionClient(
                model=settings.get("scorer_model") or openai_decision_client.DEFAULT_MODEL,
                endpoint=endpoint,
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == OPENCODE_GO:
        try:
            opencode_go_client = __getattr__("opencode_go_client")
            return opencode_go_client.OpenCodeGoClient(
                model=settings.get("scorer_model") or opencode_go_client.DEFAULT_MODEL,
                endpoint=gateway or opencode_go_client.DEFAULT_ENDPOINT,
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == NACE:
        try:
            return nace_client.NaceClient(
                endpoint=nace_client.configured_base_url(),
                gateway_endpoint=gateway,
                model=settings.get("nace_model") or nace_client.MODEL,
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == OLLAMA:
        model = str(settings.get("ollama_model") or "").strip()
        if not model:
            return None, "model_missing"
        endpoint = str(settings.get("ollama_endpoint") or "").strip()
        if not gateway and not ollama_client.valid_endpoint(endpoint):
            return None, "endpoint_invalid"
        try:
            return ollama_client.OllamaClient(
                endpoint=endpoint,
                gateway_endpoint=gateway,
                model=model,
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == CLOUDFLARE:
        account_id = str(settings.get("cloudflare_account_id") or "").strip()
        if not cloudflare_client.valid_account_id(account_id):
            return None, "account_missing" if not account_id else "account_invalid"
        try:
            return cloudflare_client.CloudflareClient(
                account_id=account_id,
                gateway_endpoint=gateway,
                model_selector=settings.get(
                    "cloudflare_model", cloudflare_client.DEFAULT_MODEL_SELECTOR),
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    if provider == CUSTOM:
        model = str(settings.get("scorer_model") or "").strip()
        if not model:
            return None, "model_missing"
        try:
            custom_client = __getattr__("custom_client")
            return custom_client.CustomClient(
                endpoint=gateway or settings.get("custom_endpoint", ""),
                model=model,
                api_format=settings.get("custom_api_format", "systemone"),
                auth=settings.get("custom_auth", "none"),
                timeout=settings["timeout_s"],
                max_prompt_chars=settings["prompt_chars"],
                classification_instructions=settings.get("classification_instructions", ""),
            ), None
        except Exception:
            return None, "classifier_error"
    return None, "unsupported_provider"


def credential_present(provider: Any = JEV, custom_auth: Any = "none") -> bool:
    """Check the selected adapter's credential without exposing the secret."""
    selected = str(provider or JEV).strip().lower()
    if selected == JEV:
        return jev_client.credential_present()
    if selected == OPENROUTER:
        return __getattr__("openrouter_client").credential_present()
    if selected == OPENAI_DECISION:
        return __getattr__("openai_decision_client").credential_present()
    if selected == OPENCODE_GO:
        return __getattr__("opencode_go_client").credential_present()
    if selected == CLOUDFLARE:
        return cloudflare_client.credential_present()
    if selected == NACE:
        return nace_client.credential_present()
    if selected == OLLAMA:
        # No credential at all: the chat surface is unauthenticated by default.
        return ollama_client.credential_present()
    if selected == CUSTOM and str(custom_auth or "none").strip().lower() == "bearer":
        return __getattr__("custom_client").credential_present()
    return False


def credential_required(provider: Any = JEV, custom_auth: Any = "none") -> bool:
    """Whether this scorer's configured transport needs an API credential."""
    selected = str(provider or JEV).strip().lower()
    if selected == CUSTOM:
        return str(custom_auth or "none").strip().lower() == "bearer"
    return selected in (JEV, OPENROUTER, CLOUDFLARE, OPENAI_DECISION, OPENCODE_GO, NACE)


def endpoint_for(provider: Any, jev_endpoint: Any, cloudflare_account_id: Any = "",
                 cloudflare_model: Any = cloudflare_client.DEFAULT_MODEL_SELECTOR,
                 custom_endpoint: Any = "", ollama_endpoint: Any = "",
                 openai_decision_endpoint: Any = "",
                 gateway_endpoint: Any = "") -> Tuple[str, str]:
    """Return the raw and effective endpoint for the selected scorer."""
    gateway = str(gateway_endpoint or "").strip()
    if gateway:
        # The provider-scoped gateway override is a complete route, used verbatim.
        return gateway, gateway
    selected = str(provider or JEV).strip().lower()
    if selected == OPENROUTER:
        endpoint = __getattr__("openrouter_client").DEFAULT_ENDPOINT
        return endpoint, endpoint
    if selected == OPENAI_DECISION:
        endpoint = (str(openai_decision_endpoint or "").strip()
                    or __getattr__("openai_decision_client").DEFAULT_ENDPOINT)
        return endpoint, endpoint
    if selected == OPENCODE_GO:
        endpoint = __getattr__("opencode_go_client").DEFAULT_ENDPOINT
        return endpoint, endpoint
    if selected == NACE:
        raw = nace_client.configured_base_url()
        return raw, nace_client.normalize_endpoint(raw)
    if selected == OLLAMA:
        raw = str(ollama_endpoint or "").strip()
        return raw, ollama_client.chat_url(raw)
    if selected == CLOUDFLARE:
        endpoint = cloudflare_client.endpoint_for(cloudflare_account_id, cloudflare_model)
        return endpoint, endpoint
    if selected == CUSTOM:
        endpoint = str(custom_endpoint or "").strip()
        return endpoint, endpoint
    raw = str(jev_endpoint or jev_client.DEFAULT_ENDPOINT)
    return raw, jev_client.normalize_endpoint(raw)


def model_for(provider: Any, configured_model: Any,
              cloudflare_model: Any = cloudflare_client.DEFAULT_MODEL_SELECTOR,
              jev_model: Any = jev_client.JEV_MODEL,
              nace_model: Any = nace_client.MODEL,
              ollama_model: Any = "") -> str:
    """Return the model reported in status for the selected scorer."""
    selected = str(provider or JEV).strip().lower()
    if selected == JEV:
        return str(jev_model or jev_client.JEV_MODEL).strip() or jev_client.JEV_MODEL
    if selected == CLOUDFLARE:
        return cloudflare_client.model_path_for(cloudflare_model)
    if selected == NACE:
        return str(nace_model or nace_client.MODEL).strip() or nace_client.MODEL
    if selected == OLLAMA:
        return str(ollama_model or "").strip()
    if selected == OPENAI_DECISION:
        default_model = __getattr__("openai_decision_client").DEFAULT_MODEL
        return str(configured_model or default_model).strip() or default_model
    if selected == OPENCODE_GO:
        default_model = __getattr__("opencode_go_client").DEFAULT_MODEL
        return str(configured_model or default_model).strip() or default_model
    return str(configured_model or "").strip()


def safe_endpoint_display(value: Any) -> str:
    """Return the URL suitable for status output without query parameter values."""
    return __getattr__("custom_client").safe_endpoint_display(value)
