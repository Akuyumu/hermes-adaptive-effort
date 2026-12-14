"""Bounded Cloudflare Workers AI Clef / Clef Flash / Clef Omni scoring adapter."""

from __future__ import annotations

import logging
import math
import re
import time
import urllib.request
from typing import Any, Callable, Optional, Sequence

from . import rubric
from . import scorer_http
from .jev_client import DEFAULT_MAX_PROMPT_CHARS, DEFAULT_TIMEOUT_S, truncate_prompt

logger = logging.getLogger(__name__)
QUESTIONS = rubric.QUESTIONS

API_ROOT = "https://api.cloudflare.com/client/v4/accounts"
MODEL_PATHS = {
    "clef": "@cf/cloudflare/clef",
    "clef-flash": "@cf/cloudflare/clef-flash",
    "clef-omni": "@cf/cloudflare/clef-omni",
}
DEFAULT_MODEL_SELECTOR = "clef"
MODEL = MODEL_PATHS[DEFAULT_MODEL_SELECTOR]
MODEL_SELECTOR = DEFAULT_MODEL_SELECTOR
SENTINEL_ENV = "CLOUDFLARE_AUTH_TOKEN"
_ACCOUNT_ID = re.compile(r"^[0-9a-fA-F]{32}$")


def valid_account_id(account_id: Any) -> bool:
    return isinstance(account_id, str) and bool(_ACCOUNT_ID.fullmatch(account_id.strip()))


def normalize_model_selector(selector: Any) -> str:
    """Return a supported model selector; invalid values use the legacy default."""
    selected = str(selector or DEFAULT_MODEL_SELECTOR).strip().lower()
    return selected if selected in MODEL_PATHS else DEFAULT_MODEL_SELECTOR


def model_path_for(selector: Any = DEFAULT_MODEL_SELECTOR) -> str:
    return MODEL_PATHS[normalize_model_selector(selector)]


def endpoint_for(account_id: Any, model_selector: Any = DEFAULT_MODEL_SELECTOR) -> str:
    """Return the fixed account-scoped route, or a safe placeholder if invalid."""
    model_path = model_path_for(model_selector)
    if not valid_account_id(account_id):
        return API_ROOT + "/{account_id}/ai/run/" + model_path
    return f"{API_ROOT}/{account_id.strip()}/ai/run/{model_path}"


def _default_key_reader() -> str:
    return scorer_http.read_secret(SENTINEL_ENV)


def _default_transport(request: urllib.request.Request, timeout: float):
    return scorer_http.default_transport(request, timeout)


class CloudflareClient:
    """Ask the selected Clef model for one score using the shared effort rubric."""

    def __init__(self, *, account_id: str, gateway_endpoint: str = "",
                 api_key: str = "", timeout: float = DEFAULT_TIMEOUT_S,
                 max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
                 classification_instructions: str = "",
                 model_selector: str = DEFAULT_MODEL_SELECTOR,
                 transport: Optional[Callable[..., Any]] = None,
                 key_reader: Optional[Callable[[], str]] = None):
        self.account_id = str(account_id or "").strip()
        self.api_key = (api_key or "").strip()
        self.timeout = float(timeout) if timeout else DEFAULT_TIMEOUT_S
        self.max_prompt_chars = int(max_prompt_chars or DEFAULT_MAX_PROMPT_CHARS)
        self.classification_instructions = rubric.normalize_classification_instructions(
            classification_instructions)
        self.model_selector = normalize_model_selector(model_selector)
        # A generic gateway URL is a complete route: use it verbatim, never append a path.
        self.endpoint = (str(gateway_endpoint or "").strip()
                         or endpoint_for(self.account_id, self.model_selector))
        self._transport = transport
        self._key_reader = key_reader

    def _key(self) -> str:
        if self.api_key:
            return self.api_key
        if self._key_reader is not None:
            try:
                return str(self._key_reader() or "").strip()
            except Exception:
                return ""
        return scorer_http.resolve_key("cloudflare", _default_key_reader)

    def classify(self, prompt: Optional[str]) -> Optional[float]:
        return self.classify_detail(prompt)[0]

    def classify_detail(self, prompt: Optional[str],
                        choices: Optional[Sequence[str]] = None, *,
                        continuation: bool = False) -> "tuple[Any, Optional[str]]":
        if not isinstance(prompt, str) or not prompt.strip():
            return None, "invalid_prompt"
        if not valid_account_id(self.account_id):
            return None, "account_missing" if not self.account_id else "account_invalid"
        key = self._key()
        if not key:
            logger.debug("hermes-adaptive-effort: no %s credential; skipping classification",
                         SENTINEL_ENV)
            return None, "credential_missing"

        body = {
            "model": self.model_selector,
            "state": {"prompt": truncate_prompt(prompt, self.max_prompt_chars)},
            "questions": (rubric.continuation_questions() if continuation else
                          rubric.questions_for(self.classification_instructions, choices)),
        }
        request = scorer_http.build_request(
            self.endpoint, body, key=key, user_agent=scorer_http.USER_AGENT)
        started = time.monotonic()
        payload, failure = scorer_http.send(request, self._transport or _default_transport,
                                            self.timeout)
        if failure:
            return None, failure
        data, failure = scorer_http.read_json(payload)
        if failure:
            return None, failure
        if continuation:
            # Same REST wrapper as every Clef answer: only a successful envelope is read.
            if (not isinstance(data, dict) or data.get("success") is not True
                    or data.get("errors")):
                return None, "malformed_response"
            return rubric.systemone_noul(data.get("result"))
        levels = rubric.normalize_effort_choices(choices)
        if levels:
            try:
                result = data.get("result", {}) if isinstance(data, dict) else {}
                answer = result.get("answers", {}).get("effort", {})
                choice = answer.get("choice")
                selected = (choice if isinstance(data, dict) and data.get("success") is True
                            and not data.get("errors") and isinstance(answer, dict)
                            and answer.get("type") == "choice" and choice in levels else None)
            except (AttributeError, TypeError):
                selected = None
            logger.debug("hermes-adaptive-effort: Cloudflare classified in %.0fms (valid=%s)",
                         (time.monotonic() - started) * 1000, selected is not None)
            return (selected, None) if selected is not None else (None, "malformed_response")
        score = _extract_score(data)
        logger.debug("hermes-adaptive-effort: Cloudflare classified in %.0fms (valid=%s)",
                     (time.monotonic() - started) * 1000, score is not None)
        return (score, None) if score is not None else (None, "malformed_response")

    def classify_continuation(self, prompt: Optional[str]):
        """``(probability, failure)`` of one separate yes/no continuation question."""
        return self.classify_detail(prompt, continuation=True)

    def classify_effort_detail(self, prompt: Optional[str], choices: Sequence[str]):
        """Return one route-authorized named choice from Cloudflare Clef."""
        return self.classify_detail(prompt, choices=choices)


def _extract_score(payload: Any) -> Optional[float]:
    """Parse only a successful REST wrapper and a finite score in the shared 0..2 range."""
    try:
        if (not isinstance(payload, dict) or payload.get("success") is not True
                or payload.get("errors")):
            return None
        raw = payload["result"]["answers"]["effort"]["score"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        score = float(raw)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return score if math.isfinite(score) and 0.0 <= score <= 2.0 else None


def credential_present(key_reader: Optional[Callable[[], str]] = None) -> bool:
    try:
        return bool(str((key_reader or _default_key_reader)() or "").strip())
    except Exception:
        return False
