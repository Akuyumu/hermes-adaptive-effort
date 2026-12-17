"""``llm_request`` middleware: classify per mode and rewrite only a verified field.

Contract (verified against ``hermes_cli/middleware.py`` and
``agent/turn_api_request.py``):

* Register with ``ctx.register_middleware("llm_request", callback)``.
* The callback receives keyword arguments: the ``request`` payload plus a context
  that carries ``session_id``, ``task_id``, ``turn_id``, ``api_request_id``,
  ``provider``, ``model``, ``api_mode`` and schema versions. Extra keys are
  tolerated — unknown kwargs are dropped.
* Return ``{"request": <full replacement>, "source": ..., "reason": ...}`` to
  change the request, or ``None`` to leave it byte-for-byte untouched.
* Exceptions escape as a failed middleware attempt; the request survives without
  a rewrite. This module therefore catches everything itself and fails open.
* Trace entries are recorded as ``middleware_trace`` on the request. Our reason
  strings carry effort values only — never prompt text.

Scope rules enforced here: exactly four canonical modes (``auto``, ``once``,
``always``, ``off``); off mode may retain bounded route metadata but never scores
or changes a request; persistent decisions are per session and exact route;
per-turn decisions are reused throughout a tool loop; fields are added only on
explicitly eligible routes; the value is clamped to the route vocabulary; no
prompt text is stored.
"""

from __future__ import annotations

import contextvars
import logging
import hashlib
import json
import os
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import cache_safety as _cache_safety
from . import cache_stats as _cache_stats
from . import effort as _effort
from . import goal_loop as _goal_loop
from . import history_store as _history_store
from . import jev_client as _jev_client
from . import model_profiles as _model_profiles
from . import route_trial as _route_trial
from . import rubric as _rubric
from . import scorer_http as _scorer_http
from . import scorers as _scorers
from . import tool_errors as _tool_errors

logger = logging.getLogger(__name__)

PLUGIN_ID = "hermes-adaptive-effort"
VALID_MODES: Tuple[str, ...] = ("auto", "once", "always", "off")
# Cosmetic only: the middleware never reads it, the Desktop repaints the chip from
# the status payload. Kept here so the config form and the defaults share one source.
CHIP_DISPLAY_MODES: Tuple[str, ...] = ("transition", "effort")
DEFAULTS: Dict[str, Any] = {
    "mode": "off",
    "subagent_mode": "off",
    "timeout_s": 0.0,
    "max_turns": 64,
    "scorer_pause_failures": 3,
    "scorer_pause_s": 60.0,
    "prompt_chars": _jev_client.DEFAULT_MAX_PROMPT_CHARS,
    "effort_models": "",
    "endpoint": _jev_client.DEFAULT_ENDPOINT,
    "scorer_provider": _scorers.JEV,
    "jev_model": _jev_client.JEV_MODEL,
    "scorer_model": "",
    "custom_endpoint": "",
    "openai_decision_endpoint": _scorers.OPENAI_DECISION_DEFAULT_ENDPOINT,
    "scorer_gateway_endpoint": "",
    "custom_api_format": "systemone",
    "custom_auth": "none",
    "cloudflare_account_id": "",
    "cloudflare_model": _scorers.cloudflare_client.DEFAULT_MODEL_SELECTOR,
    "nace_model": _scorers.nace_client.MODEL,
    "ollama_endpoint": _scorers.ollama_client.DEFAULT_ENDPOINT,
    "ollama_model": "",
    "classification_instructions": "",
    "use_target_model_context": False,
    "dialogue_context_messages": 4,
    "continuation_downgrade_votes": 2,
    "effort_floor": "",
    "effort_ceiling": "",
    "allow_none": False,
    "adaptive_effort_routes": "",
    "tool_error_escalation": True,
    "goal_continuation_escalation": False,
    "respect_manual_effort": True,
    "dynamic_trial": True,
    "show_tui_status": True,
    "show_desktop_popup": True,
    "chip_display": "transition",
    "debug": False,
}

# Injected by register(ctx); None until a PluginContext exists (and in tests).
_settings_provider: Optional[Callable[[str, Any], Any]] = None
# The ``ctx.get_config`` the provider above was taken from, so ``_settings`` may read the whole
# settings table in one pass instead of once per key. Any other provider (a test fake) is still
# asked key by key.
_settings_ctx_reader: Optional[Callable[[str, Any], Any]] = None
# Injected by tests so classification never reaches the network.
_classifier_factory: Optional[Callable[..., Any]] = None
# Config source seam. ``None`` in production: the plugin reads the operator's
# live profile. Tests inject a hermetic reader so a unit run never depends on
# (and never reads) whatever mode the live profile happens to carry.
_config_reader: Optional[Callable[[], Dict[str, Any]]] = None
# Mode chosen at runtime through ``/hae auto|once|always|off``.
# Process-local by design: the plugin never writes the operator's config file,
# and the command's reply says so. ``None`` means "use the configured mode".
_MODE_OVERRIDE: Optional[str] = None

_lock = threading.Lock()
#: Per-request scratch for the thread running ``on_llm_request``: the route's dynamic status
#: (stamped onto the decision entries it touches) and whether this request is a trial request.
_TLS = threading.local()
_SESSIONS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
# Persistent decisions are keyed by session plus normalized provider, exact model,
# and API mode. Kept separately so each registry has its own max_turns bound.
_PINNED: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
# Claude per-message effort continuity stores only effort labels and private
# hashes/ordinals for user-message positions; never message text.
_CLAUDE_HISTORY: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
# Continuation hysteresis (issue #32): per session + provider + exact model + API route, the
# last applied label and the current lower-vote streak. Effort labels and a counter only.
_CONTINUITY: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
# Recent effort rewrites are kept in memory for the Desktop event poller. The
# private decision key deduplicates repeated tool-loop rewrites without ever
# leaving this module.
# Manual-effort stand-down (``respect_manual_effort``). ``_EFFORT_WATCH`` holds, per parent
# conversation, the current route plus the last incoming and last applied effort VALUE;
# ``_STOOD_DOWN`` holds conversations whose effort the user changed by hand. Values only,
# both bounded by ``max_turns``; never persisted.
_EFFORT_WATCH: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_STOOD_DOWN: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

_CHANGE_HISTORY_LIMIT = 64
_CHANGE_STREAM_ID = uuid.uuid4().hex
_CHANGE_SEQUENCE = 0
_EFFORT_CHANGES: "deque[Dict[str, Any]]" = deque(maxlen=_CHANGE_HISTORY_LIMIT)
_DESKTOP_EVENT_REVISION = 0
_CLI_STATUS_HANDLE: Any = None
_CLI_STATUS_TEXT = "N/A"
#: Sessions with a classification running right now — at most one probe per
#: session, claimed atomically so two concurrent requests cannot both call the scorer.
_IN_FLIGHT: set = set()
# Persistent route claims coordinate `once`/fallback decisions across turns.
# They stay separate from the public per-turn in-flight snapshot.
_ROUTE_IN_FLIGHT: set = set()
#: child_session_id -> the goal its parent wrote. Populated by the verified
#: ``subagent_start`` hook, which hands over the text verbatim, so the classifier
#: never parses the child's prompt. A child is its own agent with its own
#: session_id, which is the only reliable way to tell a child's requests apart.
_CHILD_GOALS: "OrderedDict[str, str]" = OrderedDict()
#: Scorer circuit breaker: provider id -> {"failures": int, "paused_until": float | None}.
#: Holds counters and a deadline only; never prompts, keys or session ids. Guarded by ``_lock``.
_SCORER_BREAKER: Dict[str, Dict[str, Any]] = {}
#: Clock seam for the breaker (monotonic seconds); tests replace it.
_monotonic: Callable[[], float] = time.monotonic
#: Failure codes that mean a scorer call was launched and did not produce a usable answer.
#: Configuration problems (missing key/model/...) are never counted: retrying them is free
#: and the operator fixes them, not time.
_BREAKER_COUNTED_FAILURES = frozenset({
    "timeout", "transport_error", "http_error", "malformed_response", "unexpected_error",
})

#: Scorer latency histogram: provider id -> bucket counts (one per ``_LATENCY_BUCKETS_MS`` bound,
#: plus a trailing overflow bucket). Counts only; never prompts, session ids, keys, models or
#: routes. Entries of other providers are kept. Guarded by ``_lock``.
_SCORER_LATENCY: Dict[str, List[int]] = {}
#: Upper bounds in ms; a value equal to a bound belongs to that bucket.
_LATENCY_BUCKETS_MS = (100, 200, 350, 500, 750, 1000, 1500, 2000, 3000, 5000, 10000)

#: Label distribution: (provider, exact model, api_mode) -> {raw scorer label: count}. Counts only;
#: never prompts, session ids or timestamps. Insertion-ordered, capped at ``_LABEL_ROUTE_CAP``
#: routes (oldest-inserted evicted, counted in ``_LABEL_EVICTED``). Guarded by ``_lock``.
_LABEL_COUNTS: Dict[Tuple[str, str, str], Dict[str, int]] = {}
_LABEL_EVICTED = 0
_LABEL_ROUTE_CAP = 32
#: Informational dominance flag: one label at >= 90 % of >= 30 scorer answers. Fixed constants.
_LABEL_DOMINANCE_SHARE = 0.9
_LABEL_DOMINANCE_MIN = 30


# ── session state ───────────────────────────────────────────────────────────

def reset_state() -> None:
    """Drop every in-memory session decision (tests / plugin reload).

    Also drops a runtime mode override: a reset means "back to the configured
    mode", so no test can leak a mode into the next one.
    """
    global _MODE_OVERRIDE, _CHANGE_SEQUENCE, _CHANGE_STREAM_ID, _CLI_STATUS_HANDLE
    global _DESKTOP_EVENT_REVISION
    global _CLI_STATUS_TEXT, _LABEL_EVICTED
    with _lock:
        _SESSIONS.clear()
        _PINNED.clear()
        _CLAUDE_HISTORY.clear()
        _CONTINUITY.clear()
        _IN_FLIGHT.clear()
        _ROUTE_IN_FLIGHT.clear()
        _CHILD_GOALS.clear()
        _EFFORT_WATCH.clear()
        _STOOD_DOWN.clear()
        _SCORER_BREAKER.clear()
        _SCORER_LATENCY.clear()
        _LABEL_COUNTS.clear()
        _LABEL_EVICTED = 0
        _EFFORT_CHANGES.clear()
        _CHANGE_SEQUENCE = 0
        _CHANGE_STREAM_ID = uuid.uuid4().hex
        _DESKTOP_EVENT_REVISION = 0
        _CLI_STATUS_HANDLE = None
        _CLI_STATUS_TEXT = "N/A"
        _MODE_OVERRIDE = None
    _route_trial.reset()
    _cache_stats.reset_state()
    _history_store.invalidate_caches()
    _scorer_http.clear_key_cache()
    _effort.clear_caches()
    _tool_errors.clear_memo()


# ── runtime mode override (``/hae auto|once|always|off``) ────────────────────

def set_mode_override(mode: Any) -> Optional[str]:
    """Accept a runtime mode for FUTURE requests; ``None`` when it is not a mode.

    The value is kept for this process only. Writing it to the operator's config
    would make a chat command mutate a configuration file the operator owns —
    that decision belongs to the operator, so the command explains the scope
    instead of persisting behind their back.
    """
    value = str(mode or "").strip().lower()
    if value not in VALID_MODES:
        return None
    global _MODE_OVERRIDE
    with _lock:
        _MODE_OVERRIDE = value
    return value


def clear_mode_override() -> None:
    """Forget the runtime override; the configured mode applies again."""
    global _MODE_OVERRIDE
    with _lock:
        _MODE_OVERRIDE = None


def mode_override() -> Optional[str]:
    """The runtime override in force, or ``None`` when the config decides."""
    with _lock:
        return _MODE_OVERRIDE


def _decision_key(session_id: str, turn_id: Any) -> str:
    """Memo key for one turn of one session.

    ``turn_id`` is minted fresh per user message (``agent/turn_context.py``,
    ``_bind_turn_identity``) and is constant for every API request of that turn,
    so keying on it re-classifies each user message while a tool loop inside one
    turn still reuses a single decision — and therefore a single scorer call.
    """
    turn = str(turn_id or "").strip()
    return f"{session_id}/{turn}" if turn else str(session_id)


def _route_identity(provider: Any, model: Any, api_mode: Any) -> Tuple[str, str, str]:
    """Stable identity for one routed model, including aliases of known providers."""
    provider_name = str(provider or "").strip().lower()
    for canonical, aliases in (
        ("opencode-go", {"opencode-go", "opencode_go", "go", "opencode-go-sub"}),
        ("opencode-zen", {"opencode", "opencode-zen", "opencode_zen", "zen"}),
    ):
        if provider_name in aliases:
            provider_name = canonical
            break
    return (provider_name, str(model or "").strip(),
            str(api_mode or "").strip().lower())


def _pin_key(session_id: str, route: Tuple[str, str, str]) -> str:
    """Collision-safe key for a session-and-route decision."""
    import json
    return f"{session_id}/@route/{json.dumps(route, separators=(',', ':'))}"


def _session_of(key: str) -> str:
    """The session a decision key belongs to (used by per-session cleanup)."""
    return key.split("/", 1)[0]


def session_state() -> Dict[str, Dict[str, Any]]:
    """Snapshot of stored decisions: effort metadata only, never prompt text."""
    with _lock:
        return {k: dict(v) for k, v in (*_SESSIONS.items(), *_PINNED.items())}


def effort_change_state() -> Dict[str, Any]:
    """A bounded, prompt-free snapshot for CLI/desktop effort indicators."""
    with _lock:
        events = [
            {key: event[key] for key in ("id", "from", "to", "at")}
            for event in _EFFORT_CHANGES
        ]
        return {
            "stream_id": _CHANGE_STREAM_ID,
            "events": events,
            "latest": dict(events[-1]) if events else None,
        }


def _cache_verdict(provider: Any, model: Any, api_mode: Any,
                   details: Optional[Dict[str, Any]] = None) -> str:
    """Report whether this request transport keeps effort out of the cached prompt."""
    api = str(api_mode or "").strip().lower()
    behavior = details.get("cache_behavior") if isinstance(details, dict) else None
    if behavior in ("per_message", "route_pinned"):
        return "compatible"
    if behavior in ("top_level_cache_may_reset", "invalidated"):
        return "sensitive"
    if api in _cache_safety.CACHE_UNSAFE_API_MODES:
        return "sensitive"
    if _cache_safety.effort_is_cache_safe(provider, model, api_mode):
        return "compatible"
    return "not_verified"


def _history_identity(session_id: Any) -> Tuple[Optional[str], Tuple[str, ...]]:
    scope, aliases = _history_store.current_identity()
    sid = str(session_id or "").strip()
    if scope and aliases:
        return scope, tuple(dict.fromkeys((*aliases, sid)))
    return (sid or None), ((sid,) if sid else ())


def conversation_mode_override(identities: Any) -> Optional[str]:
    """Return one conversation's stored mode override, or None (fail-open)."""
    try:
        return _history_store.read_mode_override(identities)
    except Exception:
        logger.debug("hermes-adaptive-effort: mode override unavailable", exc_info=True)
        return None


def set_conversation_mode(conversation_id: Any, mode: Any) -> Optional[str]:
    """Set (or with None/"default" clear) one conversation's mode; never touches the default."""
    cid = str(conversation_id or "").strip()
    if not cid:
        raise ValueError("conversation_missing")
    if mode is None:
        value = None
    else:
        value = str(mode).strip().lower()
        if value == "default":
            value = None
        elif value not in VALID_MODES:
            raise ValueError("unknown mode")
    if not _history_store.write_mode_override(cid, value):
        raise RuntimeError("store_unavailable")
    clear_manual_effort((cid,))
    return value


def clear_manual_effort(conversation_ids: Any) -> None:
    """Re-enable a conversation that stood down because the user set the effort by hand."""
    with _lock:
        for cid in conversation_ids or ():
            session = str(cid or "").strip()
            _STOOD_DOWN.pop(session, None)
            _EFFORT_WATCH.pop(session, None)


def manual_effort_standing_down(session_id: Any) -> bool:
    """Is this conversation currently stood down on a manual effort change?"""
    with _lock:
        return str(session_id or "") in _STOOD_DOWN


def _manual_effort_gate(session_id: str, route: Tuple[str, str, str], slot: Any,
                        max_turns: Any) -> bool:
    """Record the incoming effort and say whether the user changed it by hand.

    The first request of a conversation, and the first on a new route, only record: a
    route change is never a manual change. Once detected the conversation stays stood
    down until ``clear_manual_effort`` (an explicit conversation mode choice) or a reset.
    """
    limit = max(1, int(max_turns))
    with _lock:
        if session_id in _STOOD_DOWN:
            _STOOD_DOWN.move_to_end(session_id)
            return True
        if slot is None:
            return False
        incoming = slot[2]
        watch = _EFFORT_WATCH.get(session_id)
        if watch is None or watch.get("route") != route:
            _EFFORT_WATCH[session_id] = {"route": route, "seen": incoming, "applied": None}
        elif _effort.is_manual_change(incoming, watch.get("seen"), watch.get("applied")):
            _EFFORT_WATCH.pop(session_id, None)
            _STOOD_DOWN[session_id] = {"value": incoming}
            while len(_STOOD_DOWN) > limit:
                _STOOD_DOWN.popitem(last=False)
            return True
        else:
            watch["seen"] = incoming
        _EFFORT_WATCH.move_to_end(session_id)
        while len(_EFFORT_WATCH) > limit:
            _EFFORT_WATCH.popitem(last=False)
    return False


def _stand_down(session_id: str, settings: Dict[str, Any], mode: str, provider: Any,
                model: Any, api_mode: Any, turn_id: Any) -> None:
    """Show a manual-effort stand-down like an ``off`` turn, flagged ``manual_effort``."""
    key = _decision_key(session_id, turn_id)
    with _lock:
        prior = _SESSIONS.get(key)
        preserve_decision = bool(prior and prior.get("label"))
    entry = _touch(key, settings, mode, provider, model, api_mode, conversation_id=session_id)
    with _lock:
        if not preserve_decision:
            entry.update(provider=provider, model=model, api_mode=api_mode)
            entry.update(state="off", score=None, label=None, target=None, failure=None)
        entry["manual_effort"] = True
    shown = dict(entry)
    shown.update(state="off", score=None, label=None, target=None, failure=None)
    _publish_desktop_decision(session_id, provider, model, api_mode, shown)


def _note_applied_effort(session_id: str, target: Any) -> None:
    """Remember the value the plugin just wrote, so an echo of it is not a manual change."""
    with _lock:
        watch = _EFFORT_WATCH.get(session_id)
        if watch is not None:
            watch["applied"] = target


def set_history_path_provider(provider: Optional[Callable[[], Any]]) -> None:
    """Bind the journal to the host's profile-owned plugin data directory."""
    _history_store.configure_path_provider(provider)


def set_cli_status_handle(handle: Any) -> None:
    """Attach the optional host-provided CLI status item update handle."""
    global _CLI_STATUS_HANDLE
    _CLI_STATUS_HANDLE = handle
    _sync_cli_status()


def _record_effort_change(decision_key: str, before: Any, after: Any,
                           session_id: Any = None, provider: Any = None,
                           model: Any = None, api_mode: Any = None,
                           details: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Record one distinct rewrite per decision and value pair; return its public event."""
    global _CHANGE_SEQUENCE
    old_value, new_value = str(before), str(after)
    with _lock:
        for event in reversed(_EFFORT_CHANGES):
            if (event.get("_decision_key") == decision_key
                    and event.get("from") == old_value
                    and event.get("to") == new_value):
                return None
        _CHANGE_SEQUENCE += 1
        event = {
            "id": _CHANGE_SEQUENCE,
            "from": old_value,
            "to": new_value,
            "at": time.time(),
            "_decision_key": decision_key,
        }
        _EFFORT_CHANGES.append(event)
    scope, aliases = _history_identity(session_id)
    if scope:
        _history_store.record_change(
            scope, aliases, decision_key, old_value, new_value,
            provider, model, api_mode,
            _cache_verdict(provider, model, api_mode, details=details),
            details=details, at=event["at"],
        )
    return {key: event[key] for key in ("id", "from", "to", "at")}


def _existing_effort_change(decision_key: str, before: Any,
                            after: Any) -> Optional[Dict[str, Any]]:
    """Find the stable applied marker for an already-recorded tool-loop rewrite."""
    old_value, new_value = str(before), str(after)
    with _lock:
        for event in reversed(_EFFORT_CHANGES):
            if (event.get("_decision_key") == decision_key
                    and event.get("from") == old_value
                    and event.get("to") == new_value):
                return {key: event[key] for key in ("id", "from", "to", "at")}
    return None


def _publish_desktop_decision(session_id: str, provider: Any = None,
                              model: Any = None, api_mode: Any = None,
                              entry: Optional[Dict[str, Any]] = None,
                              applied: Optional[Dict[str, Any]] = None,
                              clear: bool = False) -> None:
    """Broadcast a bounded, prompt-free snapshot through Hermes' public event API.

    The import is intentionally lazy: the plugin still loads in CLI/test hosts that
    do not provide the Desktop event bridge. Event failures never affect middleware.
    """
    global _DESKTOP_EVENT_REVISION
    conversation_id = str(session_id or "")
    if not conversation_id:
        return
    try:
        # Reuse the status surface's explicit field allowlist; never serialize the
        # mutable internal decision record or request kwargs wholesale.
        if entry is None or clear:
            status = None
        else:
            from .command import _ENTRY_FIELDS
            status = {field: entry.get(field) for field in _ENTRY_FIELDS}

        if status is not None:
            scope, aliases = _history_identity(conversation_id)
            if scope:
                history_snapshot = dict(status)
                history_snapshot["cache_verdict"] = _cache_verdict(
                    provider, model, api_mode, details=history_snapshot)
                _history_store.record_snapshot(
                    scope, aliases, history_snapshot,
                    at=float(status.get("updated_at") or time.time()),
                )

        def route_value(value: Any) -> str:
            return value if isinstance(value, str) else ""

        with _lock:
            _DESKTOP_EVENT_REVISION += 1
            payload = {
                "schema": "hermes-adaptive-effort.desktop-status.v2",
                "stream_id": _CHANGE_STREAM_ID,
                "revision": _DESKTOP_EVENT_REVISION,
                "conversation_id": conversation_id,
                # Compatibility alias: this has always carried agent.session_id
                # (the stored id), never the Desktop gateway's temporary sid.
                "runtime_session_id": conversation_id,
                "status": status,
                "route": {
                    "provider": route_value(provider),
                    "model": route_value(model),
                    "api_mode": route_value(api_mode),
                },
                "selector_sync_supported": (
                    os.environ.get("HERMES_COMPUTE_HOST_CHILD") != "1"
                    and not (entry and entry.get("cache_behavior") == "per_message")),
                "applied": (dict(applied) if applied is not None else None),
            }
            if clear:
                payload["clear"] = True
        from hermes_cli.plugin_events import broadcast_plugin_event
        broadcast_plugin_event(PLUGIN_ID, "decision.updated", payload)
    except Exception:
        # The event bridge is a best-effort Desktop surface. Never fail a request
        # or prevent a genuine session boundary when it is unavailable.
        logger.debug("hermes-adaptive-effort: Desktop decision event failed", exc_info=True)


def _sync_cli_status(settings: Optional[Dict[str, Any]] = None) -> None:
    """Render the current status text only when its TUI display is enabled."""
    try:
        handle = _CLI_STATUS_HANDLE
        update = getattr(handle, "update", None)
        if not callable(update):
            return
        current = settings if settings is not None else _settings()
        update(_CLI_STATUS_TEXT if current["show_tui_status"] else "")
    except Exception:
        logger.debug("hermes-adaptive-effort: CLI status item update failed", exc_info=True)


def _transition_text(previous: Any, decided: Any) -> str:
    """``low -> high`` label for the terminal item; the internal ``absent`` reads ``default``.

    ASCII arrow on purpose: a Windows console status bar renders ``→`` as a replacement box
    (see the ``N/A`` placeholder note in ``__init__``). Desktop renders ``→`` itself."""
    def shown(value: Any) -> str:
        text = str(value) if value else "default"
        return "default" if text == "absent" else text
    return f"{shown(previous)} -> {shown(decided)}"


def _update_cli_status(value: str, settings: Optional[Dict[str, Any]] = None) -> None:
    global _CLI_STATUS_TEXT
    _CLI_STATUS_TEXT = value
    _sync_cli_status(settings)


def _notify_cli(text: str) -> None:
    try:
        notify = getattr(_CLI_STATUS_HANDLE, "notify", None)
        if callable(notify):
            notify(text)
    except Exception:
        logger.debug("hermes-adaptive-effort: CLI notice failed", exc_info=True)


def child_goals() -> Dict[str, str]:
    """Snapshot of the child registry: session id -> the goal its parent wrote."""
    with _lock:
        return dict(_CHILD_GOALS)


def in_flight() -> Tuple[str, ...]:
    """Session ids whose probe is running right now (sorted snapshot)."""
    with _lock:
        return tuple(sorted(_IN_FLIGHT))


def _claim(session_id: str) -> bool:
    """Atomically take the single probe slot for *session_id*.

    ``True`` when this caller owns the probe, ``False`` when another caller is
    already probing the same session — the loser fails open instead of making a
    second scorer call.
    """
    with _lock:
        if session_id in _IN_FLIGHT:
            return False
        _IN_FLIGHT.add(session_id)
        return True


def _release(session_id: str) -> None:
    """Give the probe slot back (idempotent; always called from ``finally``)."""
    with _lock:
        _IN_FLIGHT.discard(session_id)


def _claim_scoring(turn_key: str, route_key: str, persistent_scope: bool,
                   serialize_route: bool = False) -> bool:
    """Atomically claim the turn and, when applicable, the retained route."""
    with _lock:
        if turn_key in _IN_FLIGHT:
            return False
        route_claim = persistent_scope or serialize_route
        if route_claim and route_key in _ROUTE_IN_FLIGHT:
            return False
        _IN_FLIGHT.add(turn_key)
        if route_claim:
            _ROUTE_IN_FLIGHT.add(route_key)
        return True


def _release_scoring(turn_key: str, route_key: str, persistent_scope: bool,
                     serialize_route: bool = False) -> None:
    with _lock:
        _IN_FLIGHT.discard(turn_key)
        if persistent_scope or serialize_route:
            _ROUTE_IN_FLIGHT.discard(route_key)


def _remember(session_id: str, entry: Dict[str, Any], max_sessions: int) -> None:
    with _lock:
        _SESSIONS[session_id] = entry
        _SESSIONS.move_to_end(session_id)
        while len(_SESSIONS) > max(1, int(max_sessions)):
            _SESSIONS.popitem(last=False)


def _stamp_dynamic(entry: Dict[str, Any]) -> None:
    """Copy the current request's route dynamic status onto a decision entry."""
    info = getattr(_TLS, "dynamic", None)
    if info:
        entry.update(info)


def _touch(key: str, settings: Dict[str, Any], mode: str,
           provider: Any = None, model: Any = None, api_mode: Any = None,
           conversation_id: Optional[str] = None) -> Dict[str, Any]:
    """One turn's record: created once, then counted and stamped here.

    Every request that reaches the decision path is counted (``requests``), while
    ``probes`` only ever grows inside the claim — that difference is exactly what
    ``/hae status`` reports as "one scorer call per turn".
    """
    with _lock:
        entry = _SESSIONS.get(key)
        if entry is None:
            entry = {
                "state": "new", "label": None, "target": None, "score": None,
                "decision_type": None, "choices": [], "cache_behavior": None,
                "continuation": None, "held": False,
                "escalated": False, "escalation_reason": None, "manual_effort": False,
                "dynamic": None, "dynamic_reason": None, "trial_progress": None,
                "mode": mode, "provider": provider, "model": model,
                "scope": "turn",
                "scorer_provider": settings.get("scorer_provider", _scorers.JEV),
                "scorer_model": settings.get("scorer_model_effective", ""),
                "conversation_id": conversation_id,
                "requests": 0, "probes": 0, "elapsed_ms": 0.0,
                "failure": None, "updated_at": 0.0,
            }
            _SESSIONS[key] = entry
        if conversation_id is not None:
            entry["conversation_id"] = conversation_id
        entry["requests"] = int(entry.get("requests") or 0) + 1
        entry["mode"] = mode
        entry["api_mode"] = api_mode
        entry["updated_at"] = time.time()
        _stamp_dynamic(entry)
        _SESSIONS.move_to_end(key)
        while len(_SESSIONS) > max(1, int(settings["max_turns"])):
            _SESSIONS.popitem(last=False)
    return entry


def _touch_pin(key: str, settings: Dict[str, Any], mode: str,
               provider: Any, model: Any, api_mode: Any,
               conversation_id: str) -> Dict[str, Any]:
    """Create/update one bounded persistent route decision."""
    with _lock:
        entry = _PINNED.get(key)
        if entry is None:
            entry = {
                "state": "new", "label": None, "target": None, "score": None,
                "decision_type": None, "choices": [], "cache_behavior": None,
                "continuation": None, "held": False,
                "escalated": False, "escalation_reason": None,
                "dynamic": None, "dynamic_reason": None, "trial_progress": None,
                "mode": mode, "provider": provider, "model": model,
                "scope": "session_route",
                "api_mode": api_mode,
                "scorer_provider": settings.get("scorer_provider", _scorers.JEV),
                "scorer_model": settings.get("scorer_model_effective", ""),
                "conversation_id": conversation_id,
                "requests": 0, "probes": 0, "elapsed_ms": 0.0,
                "failure": None, "updated_at": 0.0,
            }
            _PINNED[key] = entry
        entry["requests"] = int(entry.get("requests") or 0) + 1
        entry["mode"] = mode
        entry["provider"] = provider
        entry["model"] = model
        entry["api_mode"] = api_mode
        entry["updated_at"] = time.time()
        _stamp_dynamic(entry)
        _PINNED.move_to_end(key)
        while len(_PINNED) > max(1, int(settings["max_turns"])):
            _PINNED.popitem(last=False)
    return entry


def _clear_session_state(session_id: Optional[str], *, clear_history: bool = False) -> None:
    """Drop one conversation's in-memory decisions and child registration."""
    if not session_id:
        return
    session = str(session_id)
    with _lock:
        # Prefer the stored conversation id: session ids may themselves contain
        # slashes, so splitting a composite decision key is not unambiguous.
        turn_keys = [
            key for key, entry in _SESSIONS.items()
            if str(entry.get("conversation_id") or _session_of(key)) == session
        ]
        route_keys = [
            key for key, entry in _PINNED.items()
            if str(entry.get("conversation_id") or _session_of(key)) == session
        ]
        route_keys.extend(
            _pin_key(session, _route_identity(entry.get("provider"), entry.get("model"),
                                             entry.get("api_mode")))
            for key, entry in _SESSIONS.items()
            if key in turn_keys
        )
        # Every turn of that session, plus the bare key used when no turn id was
        # available: ending a session must not leave decisions behind.
        for key in turn_keys:
            _SESSIONS.pop(key, None)
            _IN_FLIGHT.discard(key)
        for key in route_keys:
            _PINNED.pop(key, None)
            _ROUTE_IN_FLIGHT.discard(key)
        for key in list(_CLAUDE_HISTORY):
            if _CLAUDE_HISTORY[key].get("session_id") == session:
                _CLAUDE_HISTORY.pop(key, None)
        for key in list(_CONTINUITY):
            if _CONTINUITY[key].get("session_id") == session:
                _CONTINUITY.pop(key, None)
        _IN_FLIGHT.discard(session)
        _CHILD_GOALS.pop(session, None)
        _EFFORT_WATCH.pop(session, None)
        _STOOD_DOWN.pop(session, None)
    _route_trial.clear_session(session)
    _publish_desktop_decision(session, clear=True)
    if clear_history:
        _history_store.clear_conversation((session,))


def on_session_end(session_id: Optional[str] = None, **kwargs: Any) -> None:
    """Handle Hermes' per-turn completion hook without erasing conversation status.

    Hermes supplies ``turn_id`` after each completed ``run_conversation`` call. Keep
    the bounded decision entries so status surfaces can still report this
    conversation's latest effort. Older/session-wide calls without a turn id retain
    their cleanup behavior; actual session boundaries use the hooks below.
    """
    turn_id = kwargs.get("turn_id")
    if turn_id is not None and str(turn_id).strip():
        return
    _clear_session_state(session_id)


def on_session_finalize(session_id: Optional[str] = None, **kwargs: Any) -> None:
    """Clear state when Hermes closes a conversation at a real session boundary."""
    _clear_session_state(session_id)


def on_session_reset(session_id: Optional[str] = None,
                     old_session_id: Optional[str] = None,
                     **kwargs: Any) -> None:
    """Clear the conversation replaced by a Hermes reset/session rotation."""
    _clear_session_state(old_session_id or session_id, clear_history=True)


# ── subagent registry ────────────────────────────────────────────────────────

def on_subagent_start(parent_session_id: Optional[str] = None,
                      child_session_id: Optional[str] = None,
                      child_goal: Optional[str] = None,
                      **kwargs: Any) -> None:
    """Remember the parent-written goal in this plugin instance."""
    if not child_session_id or not isinstance(child_goal, str):
        return
    goal = child_goal.strip()
    if not goal:
        return
    with _lock:
        _CHILD_GOALS[str(child_session_id)] = goal
        _CHILD_GOALS.move_to_end(str(child_session_id))
        cap = _child_cap()
        while len(_CHILD_GOALS) > cap:
            _CHILD_GOALS.popitem(last=False)


def on_subagent_stop(parent_session_id: Optional[str] = None,
                     child_session_id: Optional[str] = None,
                     **kwargs: Any) -> None:
    """Verified hook: drop the child's registration once it is done."""
    if not child_session_id:
        return
    with _lock:
        _CHILD_GOALS.pop(str(child_session_id), None)


def _child_cap() -> int:
    """Bounded registry size. Reuses the decision bound; never a second setting."""
    try:
        return max(1, int(_read_setting("max_turns", DEFAULTS["max_turns"])))
    except Exception:
        return int(DEFAULTS["max_turns"])


def _child_goal(session_id: str) -> Optional[str]:
    """Return the locally registered goal for this exact session, if available."""
    with _lock:
        return _CHILD_GOALS.get(session_id)


def _is_delegated_child() -> bool:
    try:
        from agent.delegation_context import is_delegated_child_context
    except ImportError:
        return False  # Older hosts only identify children through lifecycle hooks.
    return is_delegated_child_context()


# ── settings ────────────────────────────────────────────────────────────────

def _live_config() -> Dict[str, Any]:
    """The operator's profile config, or ``{}`` when it cannot be read.

    ``_config_reader`` is the seam a test run injects so it never reads the live
    profile: a live profile must not affect the default-mode assertions once the
    Hermes core is importable. In
    production the reader is ``None`` and the real config is read per call.
    """
    reader = _config_reader
    if reader is not None:
        try:
            return reader() or {}
        except Exception:
            return {}
    try:
        from hermes_cli.config import load_config_readonly
        return load_config_readonly() or {}
    except Exception:
        return {}


def _read_setting(key: str, default: Any = None) -> Any:
    """``plugins.entries.hermes-adaptive-effort.settings.<key>``, via ctx when present."""
    provider = _settings_provider
    if provider is not None:
        try:
            value = provider(key, default)
            return default if value in (None, "") else value
        except Exception:
            return default
    entry = ((_live_config().get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {}
    value = (entry.get("settings") or {}).get(key)
    return default if value in (None, "") else value


def _read_setting_if_present(key: str) -> Tuple[bool, Any]:
    """Read a setting while distinguishing an explicit empty value from absence."""
    provider = _settings_provider
    if provider is not None:
        missing = object()
        try:
            value = provider(key, missing)
        except Exception:
            return False, None
        return (False, None) if value is missing else (True, value)
    entry = ((_live_config().get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {}
    settings = entry.get("settings") or {}
    if not isinstance(settings, dict) or key not in settings:
        return False, None
    return True, settings[key]


def _settings_reader() -> Callable[[str, Any], Any]:
    """A ``read(key, default)`` that costs one config lookup for the whole ``_settings`` call.

    The config is still read on every call (an edit is picked up at once; nothing is cached
    between calls). A provider that is not the context facade keeps its per-key contract.
    """
    provider = _settings_provider
    if provider is not None and not (
            _settings_ctx_reader is not None and provider == _settings_ctx_reader):
        return _read_setting
    entry = ((_live_config().get("plugins") or {}).get("entries") or {}).get(PLUGIN_ID) or {}
    settings = entry.get("settings")
    legacy = entry.get("config") if provider is not None else None  # ctx.get_config fallback

    def read(key: str, default: Any = None) -> Any:
        if isinstance(settings, dict) and key in settings:
            value = settings[key]
        elif isinstance(legacy, dict) and key in legacy:
            value = legacy[key]
        else:
            return default
        return default if value in (None, "") else value

    return read


def _canonical_mode(raw: Any) -> str:
    value = str(raw or "").strip().lower()
    return value if value in VALID_MODES else "off"


def _settings() -> Dict[str, Any]:
    read_setting = _settings_reader()  # one config read for every key below
    mode = _canonical_mode(read_setting("mode", DEFAULTS["mode"]))
    mode_source = "config"
    override = mode_override()
    if override is not None:
        # A runtime choice outranks the file: /hae just told the operator it
        # applies to future requests, so it must.
        mode, mode_source = override, "override"
    # Independent gate: children are routed only when BOTH the session mode and
    # this one allow it, so opting into session routing never silently starts
    # rewriting subagent effort.
    subagent_mode = _canonical_mode(
        read_setting("subagent_mode", DEFAULTS["subagent_mode"]))

    def _num(key: str, fallback: float) -> float:
        try:
            value = float(read_setting(key, fallback))
            return value if value > 0 else float(fallback)
        except Exception:
            return float(fallback)

    def _int(key: str, fallback: int) -> int:
        try:
            value = int(float(read_setting(key, fallback)))
            return value if value > 0 else int(fallback)
        except Exception:
            return int(fallback)

    def _nonneg_int(key: str, fallback: int) -> int:
        # 0 is meaningful here (disables the breaker); negative or invalid -> default.
        try:
            value = int(float(read_setting(key, fallback)))
            return value if value >= 0 else int(fallback)
        except Exception:
            return int(fallback)

    def _chip_display(key: str, fallback: str) -> str:
        """`transition` or `effort`; anything else is the default (categorical, not free text)."""
        value = str(read_setting(key, fallback) or "").strip().lower()
        return value if value in CHIP_DISPLAY_MODES else fallback

    def _bool(key: str, fallback: bool) -> bool:
        value = read_setting(key, fallback)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "yes", "on", "1"}:
                return True
            if normalized in {"false", "no", "off", "0", ""}:
                return False
        return fallback

    effort_models = read_setting("effort_models", DEFAULTS["effort_models"])

    scorer_provider = str(read_setting(
        "scorer_provider", DEFAULTS["scorer_provider"]) or _scorers.JEV).strip().lower()
    # 0, negative or invalid -> the selected provider's default deadline.
    try:
        timeout_configured = float(read_setting("timeout_s", DEFAULTS["timeout_s"]))
        if not timeout_configured > 0 or timeout_configured == float("inf"):
            timeout_configured = 0.0
    except Exception:
        timeout_configured = 0.0
    timeout_effective = (timeout_configured if timeout_configured > 0
                         else _scorers.default_timeout_s(scorer_provider))
    raw_openai_decision_endpoint = read_setting(
        "openai_decision_endpoint", DEFAULTS["openai_decision_endpoint"])
    if raw_openai_decision_endpoint is None or raw_openai_decision_endpoint == "":
        openai_decision_endpoint = DEFAULTS["openai_decision_endpoint"]
    else:
        raw_endpoint_text = str(raw_openai_decision_endpoint)
        # Keep whitespace-only values intact so build_client fails open with
        # endpoint_invalid instead of silently substituting the default URL.
        openai_decision_endpoint = raw_endpoint_text.strip() or raw_endpoint_text

    settings = {
        "mode": mode,
        "mode_source": mode_source,
        "subagent_mode": subagent_mode,
        "timeout_s": timeout_effective,
        "timeout_s_configured": timeout_configured,
        "timeout_source": "configured" if timeout_configured > 0 else "provider_default",
        "max_turns": _int("max_turns", DEFAULTS["max_turns"]),
        "scorer_pause_failures": _nonneg_int(
            "scorer_pause_failures", DEFAULTS["scorer_pause_failures"]),
        "scorer_pause_s": _num("scorer_pause_s", DEFAULTS["scorer_pause_s"]),
        "prompt_chars": _int("prompt_chars", DEFAULTS["prompt_chars"]),
        "effort_models": _normalize_forced_models(effort_models),
        "endpoint": str(read_setting("endpoint", DEFAULTS["endpoint"])),
        # The URL the client will actually POST to: the setting above may name the
        # API base instead of the scoring route, and a mismatch is invisible until
        # every classification fails open. Reported so `status` shows the truth.
        "scorer_provider": scorer_provider,
        "jev_model": str(read_setting(
            "jev_model", DEFAULTS["jev_model"]) or DEFAULTS["jev_model"]).strip()
        or DEFAULTS["jev_model"],
        "scorer_model": str(read_setting(
            "scorer_model", DEFAULTS["scorer_model"]) or "").strip(),
        "custom_endpoint": str(read_setting(
            "custom_endpoint", DEFAULTS["custom_endpoint"]) or "").strip(),
        "openai_decision_endpoint": openai_decision_endpoint,
        "scorer_gateway_endpoint": str(read_setting(
            "scorer_gateway_endpoint", DEFAULTS["scorer_gateway_endpoint"]) or "").strip(),
        "custom_api_format": str(read_setting(
            "custom_api_format", DEFAULTS["custom_api_format"]) or "systemone").strip().lower(),
        "custom_auth": str(read_setting(
            "custom_auth", DEFAULTS["custom_auth"]) or "none").strip().lower(),
        "cloudflare_account_id": str(read_setting(
            "cloudflare_account_id", DEFAULTS["cloudflare_account_id"]) or "").strip(),
        "cloudflare_model": _scorers.cloudflare_client.normalize_model_selector(
            read_setting("cloudflare_model", DEFAULTS["cloudflare_model"])),
        "nace_model": str(read_setting(
            "nace_model", DEFAULTS["nace_model"]) or DEFAULTS["nace_model"]).strip()
        or DEFAULTS["nace_model"],
        "ollama_endpoint": str(read_setting(
            "ollama_endpoint", DEFAULTS["ollama_endpoint"])
            or DEFAULTS["ollama_endpoint"]).strip() or DEFAULTS["ollama_endpoint"],
        "ollama_model": str(read_setting(
            "ollama_model", DEFAULTS["ollama_model"]) or "").strip(),
        "classification_instructions": _rubric.normalize_classification_instructions(
            read_setting("classification_instructions", DEFAULTS["classification_instructions"])),
        "use_target_model_context": _bool(
            "use_target_model_context", DEFAULTS["use_target_model_context"]),
        "dialogue_context_messages": _dialogue_message_count(
            read_setting("dialogue_context_messages", DEFAULTS["dialogue_context_messages"])),
        "continuation_downgrade_votes": _downgrade_votes(
            read_setting("continuation_downgrade_votes",
                          DEFAULTS["continuation_downgrade_votes"])),
        "allow_none": _bool("allow_none", DEFAULTS["allow_none"]),
        "adaptive_effort_routes": _adaptive_effort_routes(
            read_setting("adaptive_effort_routes", DEFAULTS["adaptive_effort_routes"])),
        "tool_error_escalation": _bool(
            "tool_error_escalation", DEFAULTS["tool_error_escalation"]),
        "goal_continuation_escalation": _bool(
            "goal_continuation_escalation", DEFAULTS["goal_continuation_escalation"]),
        "respect_manual_effort": _bool(
            "respect_manual_effort", DEFAULTS["respect_manual_effort"]),
        "dynamic_trial": _bool("dynamic_trial", DEFAULTS["dynamic_trial"]),
        "show_tui_status": _bool("show_tui_status", DEFAULTS["show_tui_status"]),
        "show_desktop_popup": _bool(
            "show_desktop_popup", DEFAULTS["show_desktop_popup"]),
        "chip_display": _chip_display("chip_display", DEFAULTS["chip_display"]),
        "debug": _bool("debug", DEFAULTS["debug"]),
    }
    settings["effort_floor"], settings["effort_ceiling"] = _effort.normalize_bounds(
        read_setting("effort_floor", DEFAULTS["effort_floor"]),
        read_setting("effort_ceiling", DEFAULTS["effort_ceiling"]))
    settings["scorer_model_effective"] = _scorers.model_for(
        settings["scorer_provider"], settings["scorer_model"], settings["cloudflare_model"],
        settings["jev_model"], settings["nace_model"], settings["ollama_model"])
    (settings["scorer_endpoint"], settings["scorer_endpoint_effective"]) = \
        _scorers.endpoint_for(settings["scorer_provider"], settings["endpoint"],
                              settings["cloudflare_account_id"], settings["cloudflare_model"],
                              settings["custom_endpoint"], settings["ollama_endpoint"],
                              settings["openai_decision_endpoint"],
                              settings["scorer_gateway_endpoint"])
    settings["cloudflare_account_ready"] = _scorers.cloudflare_client.valid_account_id(
        settings["cloudflare_account_id"])
    # This compatibility key has always meant "where the active scorer posts";
    # preserve that meaning even when OpenRouter is selected.
    settings["endpoint_effective"] = settings["scorer_endpoint_effective"]
    return settings


def _normalize_forced_models(raw: Any) -> Tuple[str, ...]:
    """Parse exact operator-declared model IDs; malformed setting types are ignored."""
    if not isinstance(raw, str):
        return ()
    models = set()
    for line in raw.replace("\r", "\n").split("\n"):
        for item in line.split(","):
            model = item.strip().lower().rsplit("/", 1)[-1]
            if model:
                models.add(model)
    return tuple(sorted(models))


#: ``dynamic_reason`` for a route the operator forced dynamic through
#: ``adaptive_effort_routes``. Additive value on the existing field (status v2).
OPERATOR = "operator"


def _adaptive_effort_routes(raw: Any) -> Tuple[Tuple[str, str], ...]:
    """Parse ``adaptive_effort_routes`` into exact ``(provider, model)`` pairs.

    Comma-separated, trimmed, case-insensitive, no wildcard. An entry without a
    ``provider/model`` shape is ignored: a malformed setting never fails a request, and an
    entry that names no registered route has no effect (eligibility is checked at use).
    """
    if isinstance(raw, (tuple, list)):
        pairs = set()
        for entry in raw:
            if isinstance(entry, (tuple, list)) and len(entry) == 2:
                provider = str(entry[0] or "").strip().lower()
                model = str(entry[1] or "").strip().lower()
                if provider and model:
                    pairs.add((provider, model))
        return tuple(sorted(pairs))
    if not isinstance(raw, str):
        return ()
    pairs = set()
    for item in raw.split(","):
        provider, separator, model = item.strip().lower().partition("/")
        provider, model = provider.strip(), model.strip()
        if separator and provider and model:
            pairs.add((provider, model))
    return tuple(sorted(pairs))


def _operator_dynamic_route(settings: Dict[str, Any], provider: Any, model: Any, api_mode: Any,
                            base_url: Any, route_choices: Any) -> bool:
    """True when ``adaptive_effort_routes`` names this exact route and it is eligible.

    The list changes *dynamic status* only: the route must still have a cache-safe API mode
    (which excludes ``anthropic_messages``), carry a registered vocabulary (so a trial-only or
    unknown route cannot be forced), and keep its own writable field — this never authorizes an
    injection, adds a level, or touches a disabled control.
    """
    try:
        entries = _adaptive_effort_routes(settings.get("adaptive_effort_routes"))
        if not entries:
            return False
        provider_name, model_id, api = _route_identity(provider, model, api_mode)
        model_key = model_id.lower()
        bare_model = model_key.rsplit("/", 1)[-1]
        if not any(entry_provider == provider_name and entry_model in (model_key, bare_model)
                   for entry_provider, entry_model in entries):
            return False
        if not _cache_safety.effort_is_cache_safe(provider_name, model_id, api):
            return False
        choices = (route_choices if route_choices is not None
                   else _effort.route_choice_levels(provider, model, api_mode, base_url))
        return bool(choices)
    except Exception:
        logger.debug("hermes-adaptive-effort: adaptive effort routes ignored", exc_info=True)
        return False


def _classifies(client: Any) -> bool:
    """True when *client* exposes the classification surface we drive."""
    return (callable(getattr(client, "classify", None))
            or callable(getattr(client, "classify_detail", None))
            or callable(getattr(client, "classify_effort_detail", None)))


def _call_factory(factory: Any, timeout: Any) -> Any:
    """``factory(timeout=…)`` with a plain ``factory()`` fallback.

    Every useful factory accepts the configured timeout; a bare class handed
    where an instance was meant rejects keyword arguments outright, so that call
    is retried once without them. Both paths fail open and never raise.
    """
    try:
        return factory(timeout=timeout)
    except TypeError:
        try:
            return factory()
        except Exception:
            logger.debug("hermes-adaptive-effort: classifier factory raised; failing open",
                         exc_info=True)
            return None
    except Exception:
        logger.debug("hermes-adaptive-effort: classifier factory raised; failing open", exc_info=True)
        return None


def _build_client(factory: Any, settings: Dict[str, Any]) -> Any:
    """Resolve *factory* to something that can classify, or ``None``.

    Accepted shapes: a function/class returning a client, an instance whose
    ``__call__`` returns one, and a factory that returns *another* factory (a
    bare class, which must be instantiated before it classifies). At most three
    layers are unwrapped; anything else fails open.
    """
    candidate: Any = factory
    for _ in range(3):
        if not callable(candidate):
            return None
        built = _call_factory(candidate, settings["timeout_s"])
        if built is None:
            return None
        if _classifies(built) or not callable(built):
            return built
        candidate = built
    return None


def _classify(prompt: str, settings: Dict[str, Any],
              choices: Optional[Tuple[str, ...]] = None) -> "Tuple[Any, Optional[str]]":
    """Return one legacy score or one strict named route choice plus failure.

    ``failure`` is ``None`` when a score came back, otherwise a reason code from
    the documented table in :mod:`jev_client` plus ``classifier_error`` (the
    injected client raised, was unavailable, or answered nothing at all). Every
    path fails open — this function never raises.
    """
    factory = _classifier_factory
    if factory is None:
        client, build_failure = _scorers.build_client(settings)
        if client is None:
            return None, build_failure or "classifier_error"
    else:
        client = _build_client(factory, settings)
        if client is None:
            return None, "classifier_error"
    detail: Any = getattr(client, "classify_effort_detail", None) if choices else None
    try:
        if choices:
            if not callable(detail):
                return None, "unsupported_provider"
            result, failure = detail(prompt, choices)
            if result is None:
                return None, failure or "classifier_error"
            if not isinstance(result, str) or result not in choices:
                return None, "malformed_response"
            return result, None
        detail = getattr(client, "classify_detail", None)
        if callable(detail):
            score, failure = detail(prompt)
        else:
            score, failure = client.classify(prompt), None
    except Exception:
        logger.debug("hermes-adaptive-effort: classifier raised; failing open", exc_info=True)
        return None, "classifier_error"
    if score is None:
        return None, failure or "classifier_error"
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None, "malformed_response"
    return score, None


# ── scorer circuit breaker ──────────────────────────────────────────────────

def _breaker_entry(provider: str) -> Dict[str, Any]:
    """Entry for *provider*; entries of any other provider are dropped (caller holds ``_lock``)."""
    for other in [key for key in _SCORER_BREAKER if key != provider]:
        del _SCORER_BREAKER[other]
    return _SCORER_BREAKER.setdefault(provider, {"failures": 0, "paused_until": None})


def _scorer_paused_remaining(settings: Dict[str, Any]) -> float:
    """Seconds left on the selected scorer's pause; 0.0 when it may be called."""
    try:
        if int(settings.get("scorer_pause_failures") or 0) <= 0:
            return 0.0
        provider = str(settings.get("scorer_provider") or _scorers.JEV)
        with _lock:
            entry = _breaker_entry(provider)
            until = entry.get("paused_until")
            if until is None:
                return 0.0
            return max(0.0, float(until) - float(_monotonic()))
    except Exception:
        return 0.0


def _classify_timed(prompt: str, settings: Dict[str, Any], choices: Any) -> Tuple[Any, Any]:
    """``_classify`` timed for the latency histogram (the breaker is recorded by the caller)."""
    started = _monotonic()
    result, failure = _classify(prompt, settings, choices)
    _scorer_latency_record(
        settings, (failure or "classifier_error") if (failure or result is None) else None,
        (float(_monotonic()) - float(started)) * 1000.0)
    return result, failure


def _scorer_breaker_record(settings: Dict[str, Any], failure: Optional[str]) -> None:
    """Count a launched scorer call: a usable answer resets, a counted failure may open the pause.

    Once the failure count has reached the threshold, every further counted failure
    re-opens the pause at once (the post-cooldown trial failed). Never raises.
    """
    try:
        threshold = int(settings.get("scorer_pause_failures") or 0)
        if threshold <= 0:
            return
        provider = str(settings.get("scorer_provider") or _scorers.JEV)
        counted = failure in _BREAKER_COUNTED_FAILURES
        if failure is not None and not counted:
            return
        with _lock:
            entry = _breaker_entry(provider)
            if failure is None:
                entry["failures"] = 0
                entry["paused_until"] = None
                return
            entry["failures"] = int(entry.get("failures") or 0) + 1
            if entry["failures"] >= threshold:
                entry["paused_until"] = float(_monotonic()) + float(settings["scorer_pause_s"])
    except Exception:
        logger.debug("hermes-adaptive-effort: scorer breaker bookkeeping failed", exc_info=True)


def scorer_pause_state(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Prompt-free view of the breaker for the selected scorer (status payload)."""
    settings = settings if settings is not None else _settings()
    provider = str(settings.get("scorer_provider") or _scorers.JEV)
    remaining = _scorer_paused_remaining(settings)
    with _lock:
        entry = _SCORER_BREAKER.get(provider) or {}
        failures = int(entry.get("failures") or 0)
    return {
        "provider": provider,
        "failures": failures,
        "paused": remaining > 0,
        "remaining_s": int(round(remaining)) if remaining > 0 else 0,
    }


# ── scorer latency ──────────────────────────────────────────────────────────

def _scorer_latency_record(settings: Dict[str, Any], failure: Optional[str],
                           elapsed_ms: float) -> None:
    """Count one launched scorer call in its provider's histogram. Never raises.

    Successes and the launched failures the breaker counts are recorded; configuration
    failures and ``classifier_error`` never reached the network and would skew low.
    """
    try:
        if failure is not None and failure not in _BREAKER_COUNTED_FAILURES:
            return
        provider = str(settings.get("scorer_provider") or _scorers.JEV)
        index = len(_LATENCY_BUCKETS_MS)
        for position, bound in enumerate(_LATENCY_BUCKETS_MS):
            if elapsed_ms <= bound:
                index = position
                break
        with _lock:
            counts = _SCORER_LATENCY.setdefault(provider, [0] * (len(_LATENCY_BUCKETS_MS) + 1))
            counts[index] += 1
    except Exception:
        logger.debug("hermes-adaptive-effort: scorer latency bookkeeping failed", exc_info=True)


def scorer_latency_state(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Prompt-free p95 bound for the selected scorer (status payload).

    ``p95_le_ms`` is the smallest bucket bound whose cumulative count reaches 95 % of the
    samples; ``None`` with no samples or when the p95 falls in the overflow bucket
    (``p95_over_max``).
    """
    settings = settings if settings is not None else _settings()
    provider = str(settings.get("scorer_provider") or _scorers.JEV)
    with _lock:
        counts = list(_SCORER_LATENCY.get(provider) or [])
    total = sum(counts)
    p95: Optional[int] = None
    over = False
    if total:
        threshold = 0.95 * total
        cumulative = 0
        for position, count in enumerate(counts):
            cumulative += count
            if cumulative >= threshold:
                if position < len(_LATENCY_BUCKETS_MS):
                    p95 = _LATENCY_BUCKETS_MS[position]
                else:
                    over = True
                break
    return {"provider": provider, "count": total, "p95_le_ms": p95, "p95_over_max": over}


# ── label distribution ──────────────────────────────────────────────────────

def _label_distribution_record(provider: Any, model: Any, api_mode: Any, label: Any) -> None:
    """Count one fresh scorer answer under its route. Never raises.

    Called with the scorer's raw label, before hysteresis: a held label would otherwise
    manufacture the dominance this view exists to expose.
    """
    global _LABEL_EVICTED
    try:
        if not isinstance(label, str) or not label:
            return
        key = (str(provider or ""), str(model or ""), str(api_mode or ""))
        with _lock:
            counts = _LABEL_COUNTS.get(key)
            if counts is None:
                while len(_LABEL_COUNTS) >= _LABEL_ROUTE_CAP:
                    _LABEL_COUNTS.pop(next(iter(_LABEL_COUNTS)))
                    _LABEL_EVICTED += 1
                counts = _LABEL_COUNTS[key] = {}
            counts[label] = counts.get(label, 0) + 1
    except Exception:
        logger.debug("hermes-adaptive-effort: label distribution bookkeeping failed",
                     exc_info=True)


def label_distribution_state(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Prompt-free per-route counts of scorer labels (status payload).

    ``dominant`` is ``{"label", "share"}`` when one label holds at least 90 % of at least
    30 answers, else ``None``; informational only. Routes keep insertion order, newest last.
    """
    with _lock:
        snapshot = [(key, dict(counts)) for key, counts in _LABEL_COUNTS.items()]
        evicted = _LABEL_EVICTED
    routes = []
    for (provider, model, api_mode), counts in snapshot:
        total = sum(counts.values())
        dominant = None
        if total >= _LABEL_DOMINANCE_MIN:
            top = max(counts, key=lambda name: counts[name])
            share = counts[top] / total
            if share >= _LABEL_DOMINANCE_SHARE:
                dominant = {"label": top, "share": round(share, 2)}
        routes.append({"provider": provider, "model": model, "api_mode": api_mode,
                       "counts": counts, "total": total, "dominant": dominant})
    return {"routes": routes, "truncated": evicted}


def run_probe(prompt: str,
              settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Exactly one bounded classification for ``/hae probe``.

    Deliberately touches **no** session state and claims no in-flight slot: a
    probe is an operator's question about a text they typed themselves, not a
    request decision.
    """
    settings = settings if settings is not None else _settings()
    started = time.monotonic()
    if isinstance(prompt, str) and prompt.strip():
        score, failure = _classify(prompt, settings)
    else:
        score, failure = None, "invalid_prompt"
    label = _effort.score_to_label(score) if score is not None else None
    if score is None:
        failure = failure or "classifier_error"
    elif label is None:
        failure = "malformed_response"  # a score the rubric cannot express
    else:
        failure = None
    return {
        "score": score,
        "label": label,
        "failure": failure,
        "elapsed_ms": (time.monotonic() - started) * 1000.0,
    }


# ── request inspection ──────────────────────────────────────────────────────

# ── bounded dialogue context ────────────────────────────────────────────────

#: Hard ceiling of earlier messages and per-message length; fixed, not settings.
DIALOGUE_MAX_MESSAGES = 6
DIALOGUE_MESSAGE_CHARS = 1200
_DIALOGUE_ROLES = ("user", "assistant")
_DIALOGUE_TEXT_TYPES = ("text", "input_text", "output_text")


def _dialogue_message_count(value: Any) -> int:
    """Configured number of earlier messages: invalid or negative is 0, above 6 is 6."""
    if isinstance(value, bool):
        return 0
    try:
        count = int(float(value))
    except Exception:
        return 0
    return max(0, min(count, DIALOGUE_MAX_MESSAGES))


def _qualifying_text(item: Any) -> Optional[Tuple[str, str]]:
    """``(role, text)`` of a user/assistant message's text parts, else ``None``.

    System/developer messages, tool results, tool calls (a separate key or item) and every
    non-text part (images, thinking, tool_result blocks) are dropped here, once.
    """
    if not isinstance(item, dict) or item.get("role") not in _DIALOGUE_ROLES:
        return None
    if item.get("type") not in (None, "message"):
        return None
    content = item.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(
            block["text"] for block in content
            if isinstance(block, dict) and block.get("type") in _DIALOGUE_TEXT_TYPES
            and isinstance(block.get("text"), str))
    else:
        return None
    return (item["role"], text) if text.strip() else None


def _dialogue_context(request: Any, count: int) -> "List[Tuple[str, str]]":
    """The last *count* user/assistant texts before the latest user message, oldest first.

    Reads the same two carriers as :func:`_latest_user_prompt` (``messages`` first, then a
    preflighted Responses ``input``). The latest user message is the task being classified and
    is never repeated here. Each text is cut to :data:`DIALOGUE_MESSAGE_CHARS`.
    """
    if count <= 0 or not isinstance(request, dict):
        return []
    for key in ("messages", "input"):
        items = request.get(key)
        if not isinstance(items, list):
            continue
        qualifying = [found for found in (_qualifying_text(item) for item in items) if found]
        latest = next((i for i in range(len(qualifying) - 1, -1, -1)
                       if qualifying[i][0] == "user"), None)
        if latest is None:
            continue
        earlier = qualifying[max(0, latest - count):latest]
        return [(role, _jev_client.truncate_prompt(text.strip(), DIALOGUE_MESSAGE_CHARS))
                for role, text in earlier]
    return []


# ── continuation hysteresis (issue #32) ──────────────────────────────────────

CONTINUATION_MAX_VOTES = 5
ESCALATION_REASON = "repeated_tool_error"
GOAL_ESCALATION_REASON = "goal_continuation"
_ESCALATION_SEEN_LIMIT = 64
#: The one effort order: ``none`` below ``minimal`` when the route offers it. Every comparison
#: of two effort levels uses this table, so a decision at ``none`` ranks like any other level.
_EFFORT_RANK = {level: index for index, level in enumerate(_effort.EFFORT_ORDER)}


def _downgrade_votes(value: Any) -> int:
    """Consecutive lower votes before a downgrade: invalid or negative is 0 (off), above 5 is 5."""
    if isinstance(value, bool):
        return 0
    try:
        count = int(float(value))
    except Exception:
        return 0
    return max(0, min(count, CONTINUATION_MAX_VOTES))


def continuation_state(settings: Dict[str, Any]) -> str:
    """Operator-facing state of the feature: ``off``, inactive without dialogue, or active."""
    votes = int(settings.get("continuation_downgrade_votes") or 0)
    if votes <= 0:
        return "off"
    if int(settings.get("dialogue_context_messages") or 0) <= 0:
        return "inactive (no dialogue context)"
    return f"active (downgrade after {votes} consecutive lower votes)"


def _classify_continuation(prompt: str, settings: Dict[str, Any]) -> "Tuple[Any, Optional[str]]":
    """One separate yes/no continuation call; ``(probability, failure)``, never raises.

    It deliberately touches neither the circuit breaker nor the latency histogram: only the
    effort call counts for those. An adapter without the question is simply unsupported.
    """
    try:
        factory = _classifier_factory
        if factory is None:
            client, build_failure = _scorers.build_client(settings)
            if client is None:
                return None, build_failure or "classifier_error"
        else:
            client = _build_client(factory, settings)
            if client is None:
                return None, "classifier_error"
        ask = getattr(client, "classify_continuation", None)
        if not callable(ask):
            return None, "unsupported_provider"
        value, failure = ask(prompt)
        if value is None:
            return None, failure or "classifier_error"
        probability = _rubric.probability(value)
        return (probability, None) if probability is not None else (None, "malformed_response")
    except Exception:
        logger.debug("hermes-adaptive-effort: continuation call raised; ignoring", exc_info=True)
        return None, "classifier_error"


def _start_continuation(prompt: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Launch the continuation call on a worker thread, in parallel with the effort call."""
    job: Dict[str, Any] = {"result": None, "started": float(_monotonic())}
    context = contextvars.copy_context()

    def work() -> None:
        try:
            job["result"] = context.run(_classify_continuation, prompt, settings)
        except Exception:
            job["result"] = None

    thread = threading.Thread(target=work, name="hae-continuation", daemon=True)
    job["thread"] = thread
    try:
        thread.start()
    except Exception:
        job["thread"] = None
    return job


def _join_continuation(job: Dict[str, Any], settings: Dict[str, Any]) -> Optional[bool]:
    """The continuation answer within the shared ``timeout_s`` deadline, else ``None`` (ignored)."""
    thread = job.get("thread")
    if thread is None:
        return None
    remaining = float(settings["timeout_s"]) - (float(_monotonic()) - float(job["started"]))
    thread.join(max(0.0, remaining))
    if thread.is_alive():
        return None
    result = job.get("result")
    if not isinstance(result, tuple) or len(result) != 2 or result[1] is not None:
        return None
    return _rubric.is_continuation(result[0])


def _hysteresis(route_key: str, session_id: str, label: str, continuation: Optional[bool],
                votes: int, max_turns: int) -> "Tuple[str, bool]":
    """Applied label for this turn on this route, and whether it was held at the prior level."""
    with _lock:
        prior = _CONTINUITY.get(route_key)
        # A route change starts fresh: this session's memory of any other route is dropped.
        for other in [k for k, v in _CONTINUITY.items()
                      if v.get("session_id") == session_id and k != route_key]:
            del _CONTINUITY[other]
        applied, held, streak = label, False, 0
        previous = prior.get("label") if prior else None
        if continuation is True and previous in _EFFORT_RANK and label in _EFFORT_RANK:
            if _EFFORT_RANK[label] < _EFFORT_RANK[previous]:
                streak = int(prior.get("streak") or 0) + 1
                if streak < votes:
                    applied, held = previous, True
                else:
                    streak = 0
        _CONTINUITY[route_key] = {"session_id": session_id, "label": applied, "streak": streak}
        _CONTINUITY.move_to_end(route_key)
        while len(_CONTINUITY) > max(1, int(max_turns)):
            _CONTINUITY.popitem(last=False)
    return applied, held


def _remember_escalation(route_key: str, session_id: str, target: str) -> None:
    """Let a same-task continuation remember the level actually sent after a local raise.

    ``_hysteresis`` stores the scorer's applied label when the turn is classified, before
    ``tool_error_escalation`` may raise the target. Updating that continuity record here keeps
    the raise under the existing vote rule instead of comparing the next continuation against
    the pre-escalation label. A new, unrelated turn still starts from the scorer's decision.
    Only an existing record is touched, so hysteresis remains the gate; values only are kept.
    """
    if target not in _EFFORT_RANK:
        return
    with _lock:
        record = _CONTINUITY.get(route_key)
        if not record or record.get("session_id") != session_id:
            return
        previous = record.get("label")
        if previous in _EFFORT_RANK and _EFFORT_RANK[target] < _EFFORT_RANK[previous]:
            return
        record["label"] = target
        record["streak"] = 0
        _CONTINUITY.move_to_end(route_key)


def _latest_user_text(messages: Any) -> Optional[str]:
    """Latest user message: history and trailing tool results are not the new task."""
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            parts = [block.get("text", "") for block in content
                     if isinstance(block, dict) and isinstance(block.get("text"), str)]
            text = "".join(parts)
            if text.strip():
                return text
    return None


def _latest_responses_text(input_items: Any) -> Optional[str]:
    """Latest user text of a *preflighted* ``codex_responses`` payload.

    On that route the middleware sees the payload AFTER
    ``agent._get_transport().preflight_kwargs()`` has replaced ``messages`` with
    ``input`` (``codex_responses_adapter._preflight_codex_api_kwargs``), so
    ``_latest_user_text(request["messages"])`` is always ``None`` and every normal
    Codex session was a silent no-op — only subagents, classified from the goal
    their parent wrote, ever worked.
    """
    if not isinstance(input_items, list):
        return None
    for item in reversed(input_items):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            parts = [part.get("text", "") for part in content
                     if isinstance(part, dict) and isinstance(part.get("text"), str)]
            text = "".join(parts)
            if text.strip():
                return text
    return None


def _latest_user_prompt(request: Dict[str, Any]) -> Optional[str]:
    """Classification target of a request in any of the shapes we can see.

    Chat Completions carries ``messages``; a preflighted Codex payload carries
    ``input`` instead. Read both so the decision does not depend on the api_mode.
    """
    prompt = _latest_user_text(request.get("messages"))
    if prompt:
        return prompt
    return _latest_responses_text(request.get("input"))


def _has_competing_effort_carrier(request: Dict[str, Any]) -> bool:
    """Does the request carry a second effort field besides ``verbosity``?"""
    extra_body = request.get("extra_body")
    if isinstance(extra_body, dict):
        if "reasoning_effort" in extra_body:
            return True
        reasoning = extra_body.get("reasoning")
        if isinstance(reasoning, dict) and "effort" in reasoning:
            return True
    if "reasoning_effort" in request:
        return True
    reasoning = request.get("reasoning")
    if isinstance(reasoning, dict) and "effort" in reasoning:
        return True
    output_config = request.get("output_config")
    return isinstance(output_config, dict) and "effort" in output_config


_GEMINI_LEVEL_KEYS = ("thinkingLevel", "thinking_level")


def _gemini_thinking_controls_conflict(config: Dict[str, Any]) -> bool:
    """Hidden thoughts, a disabled budget or a budget next to a level: stand down."""
    if config.get("includeThoughts") is False or config.get("include_thoughts") is False:
        return True
    for budget_key in ("thinkingBudget", "thinking_budget"):
        if budget_key in config:
            return True  # any budget is a competing control, or a disabled/malformed one
    return False


def _gemini_thinking_slot(request: Dict[str, Any], choices: Tuple[str, ...]
                          ) -> Optional[Tuple[Dict[str, Any], str, str]]:
    """Existing ``extra_body.thinking_config`` level of the native Gemini route, key style kept."""
    extra_body = request.get("extra_body")
    if not isinstance(extra_body, dict):
        return None
    config = extra_body.get("thinking_config")
    if not isinstance(config, dict) or _gemini_thinking_controls_conflict(config):
        return None
    present = [key for key in _GEMINI_LEVEL_KEYS if key in config]
    if len(present) != 1:
        return None  # absent (never injected) or two spellings that may disagree
    value = config[present[0]]
    if isinstance(value, str) and value.strip().lower() in choices:
        return config, present[0], value.strip().lower()
    return None


def _gemini_openai_config(request: Dict[str, Any]) -> Any:
    """``extra_body.extra_body.google.thinking_config`` or ``None`` when any level is absent."""
    node: Any = request
    for key in ("extra_body", "extra_body", "google", "thinking_config"):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _gemini_openai_slot(request: Dict[str, Any], choices: Tuple[str, ...]
                        ) -> Optional[Tuple[Dict[str, Any], str, str]]:
    """Existing snake_case ``thinking_level`` of the OpenAI-compatible Gemini route."""
    config = _gemini_openai_config(request)
    if not isinstance(config, dict) or _gemini_thinking_controls_conflict(config):
        return None
    if "thinkingLevel" in config:
        return None  # camelCase is not this surface's key; both spellings may disagree
    value = config.get("thinking_level")
    if isinstance(value, str) and value.strip().lower() in choices:
        return config, "thinking_level", value.strip().lower()
    return None


def _effort_slot(request: Dict[str, Any], provider: Any = None, model: Any = None,
                 api_mode: Any = None, base_url: Any = None,
                 route_choices: Optional[Tuple[str, ...]] = None
                 ) -> Optional[Tuple[Dict[str, Any], str, str]]:
    """Locate an *existing* effort field to rewrite: ``(container, key, old)``.

    Only two shapes are treated as authoritative, because both are the shapes
    Hermes itself writes (``agent/transports/chat_completions.py``):
    ``extra_body.reasoning.effort`` and top-level ``reasoning_effort``. An
    absent field, an explicit ``"none"`` level, or ``enabled: false`` is not an
    invitation to turn reasoning on: we refuse and report ``unsupported``.
    """
    # OpenRouter's exact Claude routes carry effort in the top-level ``verbosity``
    # field. Never fall through to a generic carrier on these routes: that would
    # rewrite a different field than the one the route documents.
    if _effort.openrouter_verbosity_route(provider, model, api_mode, base_url):
        if _has_competing_effort_carrier(request):
            return None
        choices = (route_choices if route_choices is not None
                   else _effort.route_choice_levels(provider, model, api_mode, base_url))
        value = request.get("verbosity")
        if isinstance(value, str) and value.strip().lower() in choices:
            return request, "verbosity", value.strip().lower()
        return None
    # Exact native Gemini route: the carrier is ``extra_body.thinking_config``; any other
    # effort field would be ignored by the native adapter, so it never counts.
    if _effort.native_gemini_thinking_route(provider, model, api_mode, base_url):
        if _has_competing_effort_carrier(request) or "verbosity" in request:
            return None
        choices = (route_choices if route_choices is not None
                   else _effort.route_choice_levels(provider, model, api_mode, base_url))
        return _gemini_thinking_slot(request, choices)
    # Exact OpenAI-compatible Gemini route: nested snake_case carrier. The server rejects a
    # top-level ``reasoning_effort`` next to it (HTTP 400), so any other field stands down.
    if _effort.gemini_openai_thinking_route(provider, model, api_mode, base_url):
        if _has_competing_effort_carrier(request) or "verbosity" in request:
            return None
        choices = (route_choices if route_choices is not None
                   else _effort.route_choice_levels(provider, model, api_mode, base_url))
        return _gemini_openai_slot(request, choices)
    extra_body = request.get("extra_body")
    if isinstance(extra_body, dict):
        reasoning = extra_body.get("reasoning")
        if isinstance(reasoning, dict):
            value = reasoning.get("effort")
            if (isinstance(value, str) and value.strip()
                    and value.strip().lower() != "none"
                    and reasoning.get("enabled") is not False):
                return reasoning, "effort", value.strip().lower()
            return None
    value = request.get("reasoning_effort")
    if isinstance(value, str) and value.strip() and value.strip().lower() != "none":
        return request, "reasoning_effort", value.strip().lower()
    # codex_responses (and the Responses family generally) carries effort in a
    # TOP-LEVEL ``reasoning`` object — verified live against ResponsesApiTransport:
    # build_kwargs() returns reasoning={"effort":…,"summary":…} with extra_body
    # absent. Without this branch every subagent on our delegation route would be
    # a silent no-op, because the parent session never uses it.
    reasoning = request.get("reasoning")
    if isinstance(reasoning, dict):
        if reasoning.get("enabled") is False:
            return None
        value = reasoning.get("effort")
        if (isinstance(value, str) and value.strip()
                and value.strip().lower() != "none"):
            return reasoning, "effort", value.strip().lower()
    if str(provider or "").strip().lower() == "anthropic" and (
            route_choices if route_choices is not None
            else _effort.route_choice_levels(provider, model, api_mode, base_url)):
        output_config = request.get("output_config")
        if isinstance(output_config, dict) and "effort" in output_config:
            value = output_config.get("effort")
            if isinstance(value, str) and value.strip() and value.strip().lower() != "none":
                return output_config, "effort", value.strip().lower()
    return None


def _reasoning_is_explicitly_disabled(request: Dict[str, Any], native_gemini: bool = False,
                                      gemini_openai: bool = False) -> bool:
    """Do not rewrite or insert effort when a host control disables or malforms thinking."""
    reasoning = request.get("reasoning")
    if isinstance(reasoning, dict):
        if reasoning.get("enabled") is False:
            return True
        if "enabled" in reasoning and not isinstance(reasoning.get("enabled"), bool):
            return True
    thinking = request.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "disabled":
        return True
    extra = request.get("extra_body")
    if isinstance(extra, dict):
        reasoning = extra.get("reasoning")
        if isinstance(reasoning, dict):
            if reasoning.get("enabled") is False:
                return True
            if "enabled" in reasoning and not isinstance(reasoning.get("enabled"), bool):
                return True
        thinking = extra.get("thinking")
        if isinstance(thinking, dict) and thinking.get("type") == "disabled":
            return True
        config = extra.get("thinking_config") if native_gemini else None
        if config is not None and (
                not isinstance(config, dict) or _gemini_thinking_controls_conflict(config)):
            return True
        if gemini_openai and _gemini_openai_unusable(extra):
            return True
    return False


def _gemini_openai_unusable(extra: Dict[str, Any]) -> bool:
    """Malformed or hidden/budgeted nested Gemini controls (absent containers are not)."""
    node: Any = extra
    for key in ("extra_body", "google", "thinking_config"):
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
        if not isinstance(node, dict):
            return True
    return _gemini_thinking_controls_conflict(node)


def _apply(request: Dict[str, Any], slot: Tuple[Dict[str, Any], str, str],
           target: str) -> Dict[str, Any]:
    """Full replacement payload with exactly one value changed.

    ``slot`` is ``(container, key, old)`` where ``container`` is the dict that
    actually holds the value. Writing back into that same container — rather than
    rebuilding a fixed path — is what keeps a read/write pair honest: any shape
    ``_effort_slot`` can read is a shape ``_apply`` can write, so a discovered
    slot can never degrade into a silent no-op.
    """
    container, key, old = slot
    if target == old:
        return request
    new = dict(request)
    new_container = dict(container)
    new_container[key] = target
    if container is request:
        new[key] = target
        return new
    if container is request.get("output_config"):
        new["output_config"] = new_container
        return new
    nested_config = _gemini_openai_config(request)
    if nested_config is not None and container is nested_config:
        extra_body = dict(request["extra_body"])
        inner = dict(extra_body["extra_body"])
        google = dict(inner["google"])
        google["thinking_config"] = new_container
        inner["google"] = google
        extra_body["extra_body"] = inner
        new["extra_body"] = extra_body
        return new
    extra_config = (request.get("extra_body") or {}).get("thinking_config") \
        if isinstance(request.get("extra_body"), dict) else None
    if extra_config is not None and container is extra_config:
        extra_body = dict(request["extra_body"])
        extra_body["thinking_config"] = new_container
        new["extra_body"] = extra_body
        return new
    if container is new.get("extra_body", {}).get("reasoning"):
        extra_body = dict(request.get("extra_body") or {})
        extra_body["reasoning"] = new_container
        new["extra_body"] = extra_body
        return new
    # Nested top-level container (codex_responses ``reasoning``): replace that
    # key with the mutated copy, leaving every sibling untouched.
    for owner_key, owner in request.items():
        if owner is container:
            new[owner_key] = new_container
            return new
    return request


# ── route-aware reuse of a stored decision ──────────────────────────────────

_MUSE_ZEN_PROVIDERS = frozenset({"opencode", "opencode-zen", "opencode_zen", "zen"})
_MUSE_GO_PROVIDERS = frozenset({"opencode-go", "opencode_go", "go", "opencode-go-sub"})


def _injection_path(request: Dict[str, Any], provider: Any, model: Any,
                    api_mode: Any, forced_models: Tuple[str, ...] = (),
                    base_url: Any = None,
                    route_choices: Optional[Tuple[str, ...]] = None) -> Optional[str]:
    """Verified provider/model/API combinations; never use the generic fallback.

    The registry binds exact provider-family routes to a writable field shape.
    Existing malformed/disabled controls are never an invitation to inject.
    """
    provider_name = str(provider or "").strip().lower()
    bare_model = str(model or "").strip().lower().rsplit("/", 1)[-1]
    api = str(api_mode or "").strip().lower()
    if _effort.openrouter_choice_route(provider_name, model, api, base_url):
        # These exact routes may rewrite an existing carrier, never add one.
        return None
    if _effort.directsdk_choice_route(provider_name, model, api):
        # The adapter reads only ``extra_body.reasoning.effort``; a top-level
        # ``reasoning_effort`` would be an applied change with no wire effect.
        return None
    if (provider_name in _effort.GEMINI_NATIVE_PROVIDERS and api == "chat_completions"
            and _effort.native_gemini_host(base_url)):
        # The native adapter ignores ``reasoning_effort``: an injection would be an
        # applied change with no wire effect, even through ``effort_models``.
        return None
    if (provider_name in _effort.GEMINI_NATIVE_PROVIDERS and api == "chat_completions"
            and _effort.gemini_openai_host(base_url)
            and (_effort.gemini_openai_thinking_route(provider_name, model, api, base_url)
                 or _gemini_openai_config(request) is not None)):
        # The server answers HTTP 400 when ``thinking_config`` and a top-level
        # ``reasoning_effort`` are both present, so never add one next to the nested carrier.
        return None
    claude_choices = (
        (route_choices if route_choices is not None
         else _effort.route_choice_levels(provider_name, model, api, base_url))
        if provider_name == "anthropic" else ())
    if claude_choices:
        output_config = request.get("output_config")
        if output_config is not None and not isinstance(output_config, dict):
            return None
        if isinstance(output_config, dict) and "effort" in output_config:
            return None
        if "reasoning_effort" in request or "reasoning" in request:
            return None
        if isinstance(request.get("thinking"), dict) and \
                request["thinking"].get("type") == "between_tools":
            return None
        return "output_config.effort"
    if provider_name in _MUSE_ZEN_PROVIDERS and api == "codex_responses":
        if bare_model in {"muse-spark-1.3", "muse-spark-1.2",
                          "muse-spark-1.3-contributor-free"}:
            route = ("reasoning", _effort.MUSE_INJECTION_EFFORTS.get(bare_model))
        else:
            route = None
    elif provider_name in _MUSE_GO_PROVIDERS:
        route = _effort.OPEN_CODE_GO_INJECTION_ROUTES.get(api, {}).get(bare_model)
    else:
        route = None
    if route is None and bare_model in forced_models:
        if api == "codex_responses":
            route = ("reasoning", ())
        elif api == "chat_completions":
            route = ("reasoning_effort", ())
        else:
            return None
    if route is None:
        return None
    path, _vocabulary = route
    if "reasoning_effort" in request or "thinking" in request:
        return None
    reasoning = request.get("reasoning", {})
    if not isinstance(reasoning, dict) or "effort" in reasoning or reasoning.get("enabled") is False:
        return None
    extra = request.get("extra_body", {})
    if not isinstance(extra, dict):
        return None
    if path == "paired_effort":
        thinking = extra.get("thinking")
        if not isinstance(thinking, dict) or thinking.get("type") != "enabled":
            return None
        if any(key in extra for key in ("reasoning", "reasoning_effort")):
            return None
        return "reasoning_effort"
    if any(key in extra for key in ("reasoning", "reasoning_effort", "thinking")):
        return None
    return path


def _inject(request: Dict[str, Any], path: str, target: str) -> Dict[str, Any]:
    """Copy only the owners of the new field, preserving caller-owned siblings."""
    new = dict(request)
    if path == "output_config.effort":
        new["output_config"] = dict(request.get("output_config") or {}, effort=target)
    elif path == "reasoning":
        new["reasoning"] = dict(request.get("reasoning", {}), effort=target)
    else:
        new["reasoning_effort"] = target
    return new

def _target_for_route(entry: Dict[str, Any], provider: Any, model: Any,
                      api_mode: Any = None, base_url: Any = None,
                      route_choices: Optional[Tuple[str, ...]] = None) -> Optional[str]:
    """The wire target *entry* gets on the CURRENT route, or ``None``.

    A stored target is only legal for the route that produced it. A provider
    fallback inside one turn — or a retained session/route decision followed by
    a route change — keeps the same decision key while the route
    changes underneath it, and applying the recorded level verbatim is exactly
    how a narrow route receives a value its vendor rejects (HTTP 400).

    The label is the route-independent part (it describes the PROMPT), so on a
    route change it is re-clamped onto the new route's wire vocabulary. The
    re-clamped value is written back, so the record always shows what was
    actually applied. ``None`` means the new route cannot express the label at
    all: the caller reports ``unsupported`` and rewrites nothing.
    """
    label = entry.get("label")
    if not isinstance(label, str) or not label:
        return None
    choices = (route_choices if route_choices is not None
               else _effort.route_choice_levels(provider, model, api_mode, base_url))
    if label.strip().lower() == _effort.NONE_LEVEL and _effort.NONE_LEVEL not in choices:
        # An opt-in ``none`` decision only survives while this route still offers it
        # (``allow_none`` off, a route change, or a lost trial all drop it).
        entry.update(target=None, provider=provider, model=model, api_mode=api_mode)
        return None
    if (entry.get("provider"), entry.get("model"), entry.get("api_mode")) == (
            provider, model, api_mode):
        target = entry.get("target")
        if isinstance(target, str) and target:
            return target
    if entry.get("decision_type") == "native_choice" and choices:
        target = _effort.map_named_choice(label, choices)
        entry["choices"] = list(choices)
    else:
        target = _effort.map_effort(label, provider, model)
    entry["target"] = target
    entry["provider"] = provider
    entry["model"] = model
    entry["api_mode"] = api_mode
    return target


def _unsupported_route(entry: Dict[str, Any], failure: str, provider: Any,
                       model: Any, api_mode: Any) -> None:
    """Report the current route while retaining a same-turn label for later reuse."""
    # A failed scorer claim must remain failed for this turn. Clearing that state
    # on an ineligible fallback would permit a second scorer call later on.
    if entry.get("state") in ("failed", "probing"):
        return
    entry.update(
        state="unsupported", failure=failure, target=None,
        provider=provider, model=model, api_mode=api_mode,
        choices=[], cache_behavior=None,
    )


def _anthropic_beta_header(request: Any) -> Optional[Tuple[str, str]]:
    """Find an existing mutable beta header without discarding its other values."""
    if not isinstance(request, dict):
        return None
    headers = request.get("extra_headers")
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == "anthropic-beta" \
                and isinstance(value, str):
            return key, value
    return None


def _anthropic_beta_ready(request: Any) -> bool:
    """The request must expose the effective header so the plugin can add the beta."""
    return _anthropic_beta_header(request) is not None


def _with_anthropic_effort_beta(request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Add the per-message beta to an existing Anthropic header, preserving siblings."""
    header = _anthropic_beta_header(request)
    if header is None:
        return None
    header_name, value = header
    required = "mid-conversation-output-config-2026-07-01"
    if required in {item.strip() for item in value.split(",") if item.strip()}:
        return request
    separator = "" if not value or value.rstrip().endswith(",") else ","
    headers = dict(request["extra_headers"])
    headers[header_name] = value + separator + required
    updated = dict(request)
    updated["extra_headers"] = headers
    return updated


def _dynamic_effort_route(provider: Any, model: Any, api_mode: Any,
                          request: Any = None, base_url: Any = None,
                          route_choices: Optional[Tuple[str, ...]] = None,
                          settings: Optional[Dict[str, Any]] = None) -> bool:
    """True only for exact model/API routes with explicit effort and cache evidence."""
    route = _route_identity(provider, model, api_mode)
    provider_name, model_id, api = route
    bare_model = model_id.lower().rsplit("/", 1)[-1]
    if provider_name == "anthropic" and api == "anthropic_messages":
        return (
            bare_model in _effort.ANTHROPIC_PER_MESSAGE_MODELS
            and bool(route_choices if route_choices is not None
                     else _effort.route_choice_levels(provider_name, model_id, api, base_url))
            and _anthropic_beta_ready(request)
            and isinstance(request, dict)
            and isinstance(request.get("messages"), list)
            and not (isinstance(request.get("thinking"), dict)
                     and request["thinking"].get("type") == "between_tools")
        )
    if not _cache_safety.effort_is_cache_safe(provider_name, model_id, api):
        return False
    if settings is not None and _operator_dynamic_route(
            settings, provider, model, api_mode, base_url, route_choices):
        # Operator opt-in (``adaptive_effort_routes``): dynamic status only, never what may be
        # written. The route keeps its own vocabulary and its own existing field.
        return True
    if provider_name == "openai-codex" and api == "codex_responses":
        return bare_model == "gpt-6.1-sol"
    if provider_name == "opencode-zen" and api == "codex_responses":
        return bare_model in {
            "muse-spark-1.3", "muse-spark-1.2", "muse-spark-1.3-contributor-free",
        }
    if provider_name == "opencode-go":
        # Responses only. These Chat routes stay registered (vocabulary, injection, field) but
        # keep one decision per route as a precaution, because the plugin changes effort between
        # turns and the 2026-11-14 matrix (docs/validation/runs/opencode-go-cache-20261114) shows
        # that shape costs a cache miss: the effort value partitions the prefix cache, so the
        # first call at a newly used value misses once and the next call at it hits (3/3 at
        # ~2.1k, 3/3 for low -> max at ~7.6k), while prefix size only sets the cost of that miss.
        # A 10 s or 30 s delay never rescued it, so an asynchronous commit is refuted. Weaker
        # between adjacent levels (low -> medium: one miss, one hit, n=1 each); none renders 25
        # fewer prompt tokens and is not a same-prefix value. Pin on unproven cost, not a verdict
        # on the provider.
        if api != "codex_responses":
            return False
        return bare_model in _effort.OPEN_CODE_GO_INJECTION_ROUTES.get(api, {})
    return False


def _none_choice_allowed(settings: Dict[str, Any], mode: str, provider: Any, model: Any,
                          api_mode: Any, base_url: Any, route_choices: Any, slot: Any,
                          dynamic_info: Any) -> bool:
    """May ``none`` be *offered* to the scorer on this request (issue #83)?

    Every condition must hold; anything unexpected is a no. The operator opted in
    (``allow_none``), the mode re-decides per user turn (``auto``/``always``), the route is
    an exact registered model/API pair that already declares ``none`` in its own vocabulary,
    it has positive transport cache-safety evidence (the same gate as
    ``_dynamic_effort_route``, and not a trial route, which has no named choices), it is not
    Anthropic, and the effort field already exists and is writable. The field is never
    injected for ``none``.
    """
    try:
        if not settings.get("allow_none") or mode not in ("auto", "always"):
            return False
        if str(provider or "").strip().lower() == "anthropic":
            return False
        if not route_choices or slot is None:
            return False
        if (dynamic_info or {}).get("dynamic_reason") != _route_trial.LISTED:
            return False
        route = _route_identity(provider, model, api_mode)
        if not _cache_safety.effort_is_cache_safe(*route):
            return False
        return _effort.route_declares_none(provider, model, api_mode, base_url)
    except Exception:
        logger.debug("hermes-adaptive-effort: none eligibility failed; not offered",
                     exc_info=True)
        return False


def _dynamic_info(settings: Dict[str, Any], provider: Any, model: Any, api_mode: Any,
                  request: Any, base_url: Any, has_effort_field: bool,
                  dynamic_route: Optional[bool] = None,
                  route_choices: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
    """Whether this route changes effort every turn, and why (stable ``dynamic_reason`` code).

    Fail-open: any error reports nothing and leaves the route pinned.
    """
    try:
        if dynamic_route is None:
            dynamic_route = _dynamic_effort_route(
                provider, model, api_mode, request=request, base_url=base_url,
                route_choices=route_choices, settings=settings)
        if dynamic_route:
            # ``listed`` when the registry itself grants it; ``operator`` when only
            # ``adaptive_effort_routes`` does (the route is otherwise pinned).
            listed = _dynamic_effort_route(
                provider, model, api_mode, request=request, base_url=base_url,
                route_choices=route_choices)
            reason = _route_trial.LISTED if listed else OPERATOR
            return {"dynamic": True, "dynamic_reason": reason, "trial_progress": None}
        route = _route_identity(provider, model, api_mode)
        if route[0] == "anthropic" or not _cache_safety.effort_is_cache_safe(*route):
            return {"dynamic": False, "dynamic_reason": _route_trial.API_MODE,
                    "trial_progress": None}
        if not settings.get("dynamic_trial"):
            return {"dynamic": False, "dynamic_reason": _route_trial.TRIAL_DISABLED,
                    "trial_progress": None}
        choices = (route_choices if route_choices is not None
                   else _effort.route_choice_levels(provider, model, api_mode, base_url))
        return _route_trial.status(route, choices, has_effort_field)
    except Exception:
        logger.debug("hermes-adaptive-effort: dynamic status unavailable", exc_info=True)
        return {"dynamic": None, "dynamic_reason": None, "trial_progress": None}


def _claude_anchor_content(content: Any) -> Any:
    """Drop request-local prompt-cache decoration so a turn hashes the same every request.

    Hermes marks only the latest messages, turning a string into text parts (possibly split
    at a registered scaffold) with ``cache_control``; the marker moves as the chat grows."""
    if not isinstance(content, list):
        return content
    parts = [
        {k: v for k, v in block.items() if k != "cache_control"}
        if isinstance(block, dict) else block
        for block in content
    ]
    if parts and all(isinstance(block, dict) and set(block) == {"type", "text"}
                     and block["type"] == "text" and isinstance(block["text"], str)
                     for block in parts):
        return "".join(block["text"] for block in parts)
    return parts


def _claude_user_anchors(messages: Any) -> Tuple[Dict[Tuple[int, str], int],
                                                   Optional[Tuple[int, str]]]:
    """Hash user-message positions without retaining their content."""
    if not isinstance(messages, list):
        return {}, None
    anchors: Dict[Tuple[int, str], int] = {}
    latest = None
    ordinal = 0
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list) and any(
                isinstance(block, dict) and block.get("type") == "tool_result"
                for block in content):
            continue
        ordinal += 1
        try:
            serialized = json.dumps(_claude_anchor_content(content), ensure_ascii=True,
                                    sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            return {}, None
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        latest = (ordinal, digest)
        anchors[latest] = index
    return anchors, latest


def _claude_initial_effort(request: Dict[str, Any]) -> Optional[str]:
    config = request.get("output_config")
    value = config.get("effort") if isinstance(config, dict) else None
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _claude_history_snapshot(route_key: str, request: Dict[str, Any], max_turns: int
                             ) -> Tuple[Optional[Dict[str, Any]], Optional[str],
                                        Optional[Tuple[int, str]], bool]:
    """Validate stored marker anchors and the initial setting before reuse."""
    anchors, latest = _claude_user_anchors(request.get("messages"))
    if latest is None:
        return None, "cache_continuity_invalid", None, False
    with _lock:
        current = _CLAUDE_HISTORY.get(route_key)
        state = dict(current) if isinstance(current, dict) else None
        if state is not None:
            state["markers"] = [dict(marker) for marker in state.get("markers", [])]
    if state is None:
        with _lock:
            registry_full = len(_CLAUDE_HISTORY) >= max(1, int(max_turns))
        if registry_full:
            return {"session_id": _session_of(route_key), "invalid": True,
                    "markers": []}, "cache_continuity_invalid", latest, False
        return {"session_id": _session_of(route_key),
                "initial": _claude_initial_effort(request), "markers": []}, None, latest, False
    if state.get("invalid"):
        return state, "cache_continuity_invalid", latest, False
    if state.get("initial") != _claude_initial_effort(request):
        return state, "cache_continuity_invalid", latest, False
    for marker in state.get("markers", []):
        anchor = (marker.get("ordinal"), marker.get("anchor"))
        if anchor not in anchors:
            return state, "cache_continuity_invalid", latest, False
    current_has_marker = any(
        marker.get("ordinal") == latest[0] and marker.get("anchor") == latest[1]
        for marker in state.get("markers", [])
    )
    full = len(state.get("markers", [])) >= max(1, int(max_turns)) and not current_has_marker
    return state, None, latest, full


def _is_effort_marker(message: Any) -> Optional[str]:
    if not isinstance(message, dict) or message.get("role") != "system" \
            or message.get("content") != []:
        return None
    config = message.get("output_config")
    if not isinstance(config, dict) or set(config) != {"effort"}:
        return None
    effort = config.get("effort")
    return effort if isinstance(effort, str) else None


def _claude_apply_choice(route_key: str, request: Dict[str, Any], target: str,
                         max_turns: int) -> Tuple[Optional[Dict[str, Any]], str, bool,
                                                  Optional[str]]:
    """Replay stored per-turn markers and append one validated choice, if needed."""
    state, failure, latest, full = _claude_history_snapshot(route_key, request, max_turns)
    if failure or state is None or latest is None:
        return None, "absent", False, failure or "cache_continuity_invalid"
    markers = [dict(marker) for marker in state.get("markers", [])]
    effective_before = (markers[-1].get("effort") if markers else state.get("initial")) or "absent"
    changed_effort = target != effective_before
    if changed_effort:
        if full:
            target = effective_before if effective_before != "absent" else target
            changed_effort = False
        else:
            markers.append({"ordinal": latest[0], "anchor": latest[1], "effort": target})

    anchors, _ = _claude_user_anchors(request.get("messages"))
    anchor_by_index = {index: digest for (ordinal, digest), index in anchors.items()}
    markers_by_anchor: Dict[Tuple[int, str], list] = {}
    for marker in markers:
        key = (marker["ordinal"], marker["anchor"])
        markers_by_anchor.setdefault(key, []).append(marker["effort"])
    output = []
    ordinal = 0
    messages = request.get("messages")
    if not isinstance(messages, list):
        return None, effective_before, False, "cache_continuity_invalid"
    for index, message in enumerate(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list) and any(
                    isinstance(block, dict) and block.get("type") == "tool_result"
                    for block in content):
                output.append(message)
                continue
            ordinal += 1
            key = (ordinal, anchor_by_index.get(index, ""))
            expected = markers_by_anchor.get(key, [])
            if expected:
                observed = []
                cursor = len(output)
                while cursor > 0:
                    effort = _is_effort_marker(output[cursor - 1])
                    if effort is None:
                        break
                    observed.insert(0, effort)
                    cursor -= 1
                if observed and observed != expected:
                    return None, effective_before, changed_effort, "cache_continuity_invalid"
                if observed != expected:
                    output.extend({"role": "system", "content": [],
                                   "output_config": {"effort": effort}}
                                  for effort in expected)
        output.append(message)
    new_request = request
    if output != messages:
        new_request = dict(request)
        new_request["messages"] = output
    if markers:
        new_request = _with_anthropic_effort_beta(new_request)
        if new_request is None:
            return None, effective_before, changed_effort, "cache_continuity_invalid"
    next_state = {
        "session_id": state.get("session_id"),
        "initial": state.get("initial"),
        "markers": markers,
    }
    with _lock:
        if route_key not in _CLAUDE_HISTORY and \
                len(_CLAUDE_HISTORY) >= max(1, int(max_turns)):
            return None, effective_before, changed_effort, "cache_continuity_invalid"
        _CLAUDE_HISTORY[route_key] = next_state
        _CLAUDE_HISTORY.move_to_end(route_key)
    return new_request, effective_before, changed_effort, None


def _invalidate_claude_history(route_key: str) -> None:
    with _lock:
        existing = _CLAUDE_HISTORY.get(route_key)
        if existing:
            _CLAUDE_HISTORY[route_key] = {
                "session_id": existing.get("session_id"), "invalid": True, "markers": []}
            _CLAUDE_HISTORY.move_to_end(route_key)


def _escalated_target(request: Dict[str, Any], turn_entry: Dict[str, Any], target: str,
                      choices: Any) -> str:
    """Raise *target* once per repeated tool error of this turn (issue #34); local only.

    The state is a list of SHA-256 digests plus a step count on the turn record; the error
    text itself is never kept. The raise is re-derived from the current route's own choices
    on every request, so a route change within the turn re-clamps it like any other label.
    """
    fingerprints = _tool_errors.repeated_error_fingerprints(request)
    with _lock:
        state = turn_entry.setdefault("_escalation", {"seen": [], "steps": 0})
        for digest in fingerprints:
            if digest not in state["seen"]:
                state["seen"].append(digest)
                state["steps"] += 1
        del state["seen"][:-_ESCALATION_SEEN_LIMIT]
        steps = state["steps"]
    raised = _effort.raise_choice_level(target, choices, steps) if steps else target
    if raised != target:
        with _lock:
            turn_entry.update(escalated=True, escalation_reason=ESCALATION_REASON)
    return raised


def _cap_to_ceiling(raised: str, target: str, choices: Any, ceiling: Optional[str]) -> str:
    """An operator ceiling is absolute: tool-error escalation never lifts the target above it."""
    capped = _effort.bound_label(raised, None, ceiling)
    if not ceiling or capped == raised:
        return raised
    mapped = _effort.map_named_choice(capped, choices)
    if mapped is None or _EFFORT_RANK.get(mapped, -1) <= _EFFORT_RANK.get(target, -1):
        return target
    return mapped


def _level_rank(value: Any) -> int:
    return _EFFORT_RANK.get(value, -1) if isinstance(value, str) else -1


def _previous_applied_target(session_id: str, route: Tuple[str, str, str],
                             current_key: str) -> Optional[str]:
    """The last applied level for this session and route before the current turn.

    The goal and kanban loops retry the same task in a new turn. Their continuation prompt is
    short for kanban, so the previous attempt is a better baseline than a fresh score of the
    prompt. Reads only the bounded in-memory turn ledger; no prompt text.
    """
    provider, model, api_mode = route
    with _lock:
        for key, prior in reversed(_SESSIONS.items()):
            if key == current_key or prior.get("conversation_id") != session_id:
                continue
            if (prior.get("provider"), prior.get("model"), prior.get("api_mode")) != (
                    provider, model, api_mode):
                continue
            if prior.get("state") == "decided":
                applied = prior.get("_applied_target") or prior.get("target")
                if applied in _EFFORT_RANK:
                    return applied
    return None


def _goal_continuation_target(request: Dict[str, Any], session_id: str,
                              route: Tuple[str, str, str], current_key: str, target: str,
                              choices: Any) -> str:
    """One level above the previous attempt for a host-generated goal continuation.

    The host sends a new turn only after the goal judge or a quality gate rejected the previous
    attempt (``hermes_cli/goals.py``). The marker is compared locally and never stored. A missing
    or evicted previous entry falls back to the current decision, so the ladder still moves;
    the caller applies the operator ceiling and takes the higher of this and tool-error escalation.
    """
    if not _goal_loop.is_goal_continuation(_latest_user_prompt(request)):
        return target
    baseline = _previous_applied_target(session_id, route, current_key) or target
    raised = _effort.raise_choice_level(baseline, choices, 1)
    if raised not in choices or _level_rank(raised) < _level_rank(target):
        return target
    return raised


def _copy_decision(source: Dict[str, Any], target: Dict[str, Any]) -> None:
    """Copy only prompt-free decision fields between the turn and route ledgers."""
    for field in ("state", "label", "target", "score", "failure", "elapsed_ms",
                  "probes", "provider", "model", "api_mode", "scorer_provider",
                  "scorer_model", "updated_at", "decision_type", "choices",
                  "cache_behavior", "continuation", "held", "_applied_from"):
        target[field] = source.get(field)


# ── the middleware itself ───────────────────────────────────────────────────

def on_llm_request(**kwargs: Any) -> Optional[Dict[str, Any]]:
    """Fail-open: returns ``None`` for every path that must not change a request."""
    _TLS.dynamic = None
    _TLS.trial = None
    try:
        session_id = str(kwargs.get("session_id") or "")
        child_goal = _child_goal(session_id)
        # The host can mark child execution even when the caller's goal registry
        # is in another profile or has lost this session. There is no safe prompt fallback.
        if child_goal is None and _is_delegated_child():
            return None
        result = _handle(kwargs, session_id, child_goal)
        _note_trial_request(kwargs, result)
        _note_cache_request(kwargs, result)
        return result
    except Exception:
        logger.debug("hermes-adaptive-effort: middleware error; failing open", exc_info=True)
        # Cleanup is best effort: a failure here must never replace the fail-open return.
        try:
            session_id = str(kwargs.get("session_id") or "")
            if (session_id and str(kwargs.get("provider") or "").lower() == "anthropic"
                    and str(kwargs.get("api_mode") or "").lower() == "anthropic_messages"):
                _invalidate_claude_history(_pin_key(
                    session_id, _route_identity(kwargs.get("provider"), kwargs.get("model"),
                                                kwargs.get("api_mode"))))
        except Exception:
            logger.debug("hermes-adaptive-effort: error cleanup failed", exc_info=True)
        return None
    finally:
        _TLS.dynamic = None
        _TLS.trial = None


def _note_trial_request(kwargs: Dict[str, Any], result: Optional[Dict[str, Any]]) -> None:
    """Tell the route trial which effort this request finally carries (counts only)."""
    trial = getattr(_TLS, "trial", None)
    if not trial:
        return
    try:
        if result:
            slot = _effort_slot(result["request"], kwargs.get("provider"), kwargs.get("model"),
                                kwargs.get("api_mode"), kwargs.get("base_url"),
                                trial.get("choices"))
        else:
            slot = trial.get("slot")  # the request is unchanged: the slot found for it stands
        if slot is not None:
            _route_trial.note_request(
                kwargs.get("session_id"), trial["route"], kwargs.get("api_request_id"),
                slot[2], rewritten=result is not None)
    except Exception:
        logger.debug("hermes-adaptive-effort: trial bookkeeping failed", exc_info=True)


def _note_cache_request(kwargs: Dict[str, Any], result: Optional[Dict[str, Any]]) -> None:
    """Tell the cache diagnostic what this request carries (counters only, every route).

    The applied value is read back from the request this plugin is about to send, so a rewrite
    and an untouched request are treated the same way; a request with no readable effort value
    (or ``none``) is not attributed.
    """
    try:
        request = result["request"] if result else kwargs.get("request")
        slot = _effort_slot(request, kwargs.get("provider"), kwargs.get("model"),
                            kwargs.get("api_mode"), kwargs.get("base_url"))
        if slot is None:
            return
        _cache_stats.note_request(
            kwargs.get("session_id"),
            _route_identity(kwargs.get("provider"), kwargs.get("model"),
                            kwargs.get("api_mode")),
            kwargs.get("api_request_id"), slot[2], _cache_stats.message_count(request))
    except Exception:
        logger.debug("hermes-adaptive-effort: cache statistics bookkeeping failed",
                     exc_info=True)


def on_post_api_request(**kwargs: Any) -> None:
    """``post_api_request`` observer: feed the provider's cache counters to the route trial."""
    try:
        _route_trial.on_response(
            kwargs.get("api_request_id"), kwargs.get("usage"), kwargs.get("message_count"))
    except Exception:
        logger.debug("hermes-adaptive-effort: post_api_request ignored", exc_info=True)
    try:
        _cache_stats.on_response(
            kwargs.get("api_request_id"), kwargs.get("usage"), kwargs.get("message_count"))
        _cache_stats.flush(force=False)
    except Exception:
        logger.debug("hermes-adaptive-effort: cache statistics ignored", exc_info=True)


def on_api_request_error(**kwargs: Any) -> None:
    """``api_request_error`` observer: a 4xx rejection of a trial level pins the route."""
    try:
        _route_trial.on_error(kwargs.get("api_request_id"), kwargs.get("status_code"))
    except Exception:
        logger.debug("hermes-adaptive-effort: api_request_error ignored", exc_info=True)
    try:
        _cache_stats.on_error(kwargs.get("api_request_id"))
    except Exception:
        logger.debug("hermes-adaptive-effort: cache statistics error ignored", exc_info=True)


def _handle(kwargs: Dict[str, Any], session_id: str,
            child_goal: Optional[str]) -> Optional[Dict[str, Any]]:
    request = kwargs.get("request")
    if not isinstance(request, dict):
        return None

    settings = _settings()
    _sync_cli_status(settings)
    provider = kwargs.get("provider")
    model = kwargs.get("model")
    api_mode = kwargs.get("api_mode")
    base_url = kwargs.get("base_url")
    # The route facts are computed once per request and passed down.
    route_choices = _effort.route_choice_levels(provider, model, api_mode, base_url)
    raw_slot = _effort_slot(request, provider, model, api_mode, base_url, route_choices)
    try:
        dynamic_route: Optional[bool] = _dynamic_effort_route(
            provider, model, api_mode, request=request, base_url=base_url,
            route_choices=route_choices, settings=settings)
    except Exception:
        dynamic_route = None  # _dynamic_info retries it under its own fail-open guard
    dynamic_info = _dynamic_info(
        settings, provider, model, api_mode, request, base_url, raw_slot is not None,
        dynamic_route=dynamic_route, route_choices=route_choices)
    _TLS.dynamic = dynamic_info
    # A conversation override replaces the default mode for a parent session only;
    # children keep subagent_mode. The store is read outside _lock and fails open.
    if session_id and child_goal is None:
        override = conversation_mode_override(_history_identity(session_id)[1])
        if override is not None:
            settings = dict(settings, mode=override, mode_source="conversation")
    mode = settings["mode"]
    if mode == "off":
        if session_id:
            with _lock:
                _EFFORT_WATCH.pop(session_id, None)  # an inactive plugin watches nothing
            key = _decision_key(session_id, kwargs.get("turn_id"))
            with _lock:
                prior = _SESSIONS.get(key)
                preserve_decision = bool(prior and prior.get("label"))
            entry = _touch(
                key, settings, mode, kwargs.get("provider"), kwargs.get("model"),
                kwargs.get("api_mode"), conversation_id=session_id,
            )
            # The Desktop popup can name the active route while scoring is off.
            # Preserve a prior same-turn decision as memo data, but never classify
            # or change the request while this mode is active.
            with _lock:
                if not preserve_decision:
                    entry.update(provider=kwargs.get("provider"), model=kwargs.get("model"),
                                 api_mode=kwargs.get("api_mode"))
                    entry.update(state="off", score=None, label=None, target=None, failure=None)
            off_entry = dict(entry)
            off_entry.update(state="off", score=None, label=None, target=None, failure=None)
            _publish_desktop_decision(
                session_id, kwargs.get("provider"), kwargs.get("model"),
                kwargs.get("api_mode"), off_entry)
        return None  # no classification or request change

    if not session_id:
        logger.debug("hermes-adaptive-effort: no session id; failing open")
        return None

    # A subagent is classified from the goal its PARENT wrote, not from its own
    # first prompt. subagent_mode is a second, independent gate: the session mode
    # alone never starts rewriting children's effort.
    if child_goal is not None and settings["subagent_mode"] == "off":
        return None
    if child_goal is not None:
        mode = settings["subagent_mode"]
    elif not settings["respect_manual_effort"]:
        clear_manual_effort((session_id,))
    elif _manual_effort_gate(session_id, _route_identity(provider, model, api_mode),
                             raw_slot, settings["max_turns"]):
        # The user set the effort by hand: no scorer call, no rewrite, nothing shared.
        _stand_down(session_id, settings, mode, provider, model, api_mode,
                    kwargs.get("turn_id"))
        return None

    slot = raw_slot
    injection_path = None
    if slot is None and mode in ("auto", "once", "always"):
        injection_path = _injection_path(
            request, provider, model, api_mode, settings["effort_models"], base_url,
            route_choices)
    thinking = request.get("thinking")
    if (str(provider or "").strip().lower() == "anthropic"
            and str(api_mode or "").strip().lower() == "anthropic_messages"
            and route_choices
            and isinstance(thinking, dict) and thinking.get("type") == "between_tools"):
        slot = None
        injection_path = None
    if _reasoning_is_explicitly_disabled(
            request, _effort.native_gemini_thinking_route(provider, model, api_mode, base_url),
            _effort.gemini_openai_thinking_route(provider, model, api_mode, base_url)):
        key = _decision_key(session_id, kwargs.get("turn_id"))
        entry = _touch(key, settings, mode, provider, model, api_mode,
                       conversation_id=session_id)
        _unsupported_route(entry, "reasoning_disabled", provider, model, api_mode)
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        return None
    if slot is None and injection_path is None:
        # Report the route to status without creating a persistent decision or
        # spending a scorer call; a later eligible request can still be handled.
        key = _decision_key(session_id, kwargs.get("turn_id"))
        entry = _touch(key, settings, mode, provider, model, api_mode,
                       conversation_id=session_id)
        _unsupported_route(entry, "effort_control_unsupported", provider, model, api_mode)
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        logger.debug("hermes-adaptive-effort: no writable effort field; no change")
        return None

    if _none_choice_allowed(settings, mode, provider, model, api_mode, base_url,
                            route_choices, slot, dynamic_info):
        # Opt-in lowest level: offered on this exact route only, after all checks passed.
        route_choices = (_effort.NONE_LEVEL,) + tuple(route_choices)

    turn_id = kwargs.get("turn_id")
    turn_key = _decision_key(session_id, turn_id)
    route = _route_identity(provider, model, api_mode)
    if dynamic_route is None:
        dynamic_route = _dynamic_effort_route(
            provider, model, api_mode, request=request, base_url=base_url,
            route_choices=route_choices, settings=settings)
    # An unlisted cache-safe route earns dynamic status only from a trial (in progress or
    # observed); the trial changes an existing field and never injects one.
    trial_route = (
        not dynamic_route and slot is not None
        and dynamic_info.get("dynamic_reason") in (_route_trial.TRIAL, _route_trial.OBSERVED))
    if trial_route:
        dynamic_route = True
        if dynamic_info["dynamic_reason"] == _route_trial.TRIAL and mode in ("auto", "always"):
            _TLS.trial = {"route": route, "choices": route_choices, "slot": raw_slot}
    persistent_scope = (
        mode == "once"
        or (mode == "auto" and not dynamic_route)
        or not str(turn_id or "").strip()
    )
    route_key = _pin_key(session_id, route)
    claude_per_message = (
        not persistent_scope and mode in ("auto", "always")
        and str(provider or "").strip().lower() == "anthropic"
        and str(api_mode or "").strip().lower() == "anthropic_messages"
        and dynamic_route
    )
    claude_history = None
    claude_latest_anchor = None
    claude_at_capacity = False
    if claude_per_message:
        claude_history, history_failure, claude_latest_anchor, claude_at_capacity = \
            _claude_history_snapshot(route_key, request, settings["max_turns"])
        if history_failure:
            _invalidate_claude_history(route_key)
            key = _decision_key(session_id, turn_id)
            entry = _touch(key, settings, mode, provider, model, api_mode,
                           conversation_id=session_id)
            entry.update(state="unsupported", failure=history_failure, score=None,
                         cache_behavior="invalidated")
            _publish_desktop_decision(session_id, provider, model, api_mode, entry)
            return None
    seed_pin = False

    # Keep one per-turn record for tool-loop reuse, even when this route is
    # governed by a session pin. It also prevents a route fallback in the same
    # turn from spending a second scorer call.
    turn_entry = _touch(
        turn_key, settings, mode, provider, model, api_mode,
        conversation_id=session_id,
    )
    if "probe_owner" not in turn_entry:
        turn_entry["probe_owner"] = "session_route" if persistent_scope else "turn"

    with _lock:
        pinned_entry = _PINNED.get(route_key)
    if turn_entry.get("state") in ("decided", "unsupported", "failed") \
            and turn_entry.get("label"):
        # A route changed within an already-classified turn. Its prompt decision
        # wins for this tool loop; re-clamp it on the current model. Seed a pin
        # only when this route has not already retained its own session decision.
        entry = turn_entry
        seed_pin = persistent_scope and pinned_entry is None
    elif persistent_scope and pinned_entry is not None:
        entry = _touch_pin(route_key, settings, mode, provider, model, api_mode, session_id)
        # A pre-existing route pin wins when this is the first eligible request
        # of the turn. Remember it on the turn record to prevent another scorer.
        if turn_entry.get("state") in ("new", "probing"):
            _copy_decision(entry, turn_entry)
            turn_entry["probe_owner"] = "session_route"
    else:
        entry = turn_entry

    if entry.get("state") == "failed":
        return None
    if entry.get("state") == "probing":
        return None

    if claude_per_message and claude_at_capacity \
            and (entry.get("state") not in ("decided", "unsupported")
                 or not entry.get("label")):
        markers = claude_history.get("markers", []) if claude_history else []
        retained = (markers[-1].get("effort") if markers else None) \
            or (claude_history.get("initial") if claude_history else None)
        if not retained:
            _invalidate_claude_history(route_key)
            entry.update(state="unsupported", failure="cache_continuity_invalid",
                         cache_behavior="invalidated")
            _publish_desktop_decision(session_id, provider, model, api_mode, entry)
            return None
        entry.update(
            state="decided", decision_type="fixed", choices=list(route_choices),
            score=None, label=retained, target=retained, failure=None,
            cache_behavior="per_message", updated_at=time.time(),
        )

    if entry.get("state") not in ("decided", "unsupported") or not entry.get("label"):
        # A subagent classifies the terse goal its parent wrote; a normal session
        # classifies its current user message, not the oldest one in its history.
        prompt = child_goal if child_goal is not None else _latest_user_prompt(request)
        if not prompt:
            return None
        # One scorer call per user turn even when a provider changes route during
        # a tool loop. Persistent decisions are copied into the route ledger below.
        claim_key = turn_key
        fixed_choice = len(route_choices) == 1
        if fixed_choice:
            label = route_choices[0]
            entry.update(
                state="decided", decision_type="fixed", choices=list(route_choices),
                score=None, label=label, target=label, failure=None, elapsed_ms=0.0,
                cache_behavior=("per_message" if claude_per_message else
                                "top_level_cache_may_reset"
                                if str(provider or "").strip().lower() == "anthropic"
                                and mode == "always" else
                                "route_pinned" if str(provider or "").strip().lower()
                                == "anthropic" and persistent_scope else None),
                updated_at=time.time(),
            )
            if persistent_scope:
                pinned = _touch_pin(route_key, settings, mode, provider, model, api_mode, session_id)
                _copy_decision(entry, pinned)
        elif _scorer_paused_remaining(settings) > 0:
            # The selected scorer is paused after repeated failures: no call is made, the
            # request stays untouched. Only the turn memo records it; the route pin (and
            # any decision it holds) is left alone so the route is scored once the pause ends.
            turn_entry.update(state="failed", score=None, failure="scorer_paused",
                              updated_at=time.time())
            _publish_desktop_decision(session_id, provider, model, api_mode, turn_entry)
            return None
        elif not _claim_scoring(
                claim_key, route_key, persistent_scope, serialize_route=claude_per_message):
            # Another request of this same session is classifying right now:
            # never a second scorer call, and its entry stays untouched.
            logger.debug("hermes-adaptive-effort: probe already in flight; failing open")
            return None
        else:
            try:
                entry = turn_entry
                entry["state"] = "probing"
                _publish_desktop_decision(session_id, provider, model, api_mode, entry)
                started = time.monotonic()
                scoring_prompt = prompt
                scoring_settings = settings
                # Subagents are classified from the goal their parent wrote: never from dialogue.
                dialogue = (_dialogue_context(request, settings["dialogue_context_messages"])
                            if child_goal is None else [])
                # Continuation hysteresis: only where every new user turn is scored (`always`,
                # `auto` on an exact dynamic route), for a parent session with dialogue context.
                hysteresis_on = (settings["continuation_downgrade_votes"] > 0
                                 and settings["dialogue_context_messages"] > 0
                                 and child_goal is None and not persistent_scope)
                continuation_job = None
                continuation_vote: Optional[bool] = None
                if settings["use_target_model_context"] or dialogue:
                    try:
                        task_text = _jev_client.truncate_prompt(prompt, settings["prompt_chars"])
                        context = (_model_profiles.target_context(
                            provider, model, api_mode, slot[2] if slot is not None else None)
                            if settings["use_target_model_context"] else "")
                        scoring_prompt = (
                            _model_profiles.wrap_dialogue_task(task_text, context, dialogue)
                            if dialogue else _model_profiles.wrap_task(task_text, context))
                        scoring_settings = dict(settings)
                        # Task text has its own cap; context is a separate, opt-in addition.
                        scoring_settings["prompt_chars"] = len(scoring_prompt)
                    except Exception:
                        logger.debug(
                            "hermes-adaptive-effort: scorer context preparation failed; failing open",
                            exc_info=True,
                        )
                        scoring_prompt = ""
                        scoring_settings = settings
                        result, failure = None, "classifier_error"
                    else:
                        if hysteresis_on and dialogue:
                            # A separate question on its own call, in parallel with the
                            # unchanged effort call and bounded by the same deadline.
                            continuation_job = _start_continuation(
                                scoring_prompt, scoring_settings)
                        result, failure = _classify_timed(
                            scoring_prompt, scoring_settings,
                            tuple(route_choices) if len(route_choices) > 1 else None)
                        if continuation_job is not None and not (failure or result is None):
                            continuation_vote = _join_continuation(continuation_job, settings)
                else:
                    result, failure = _classify_timed(
                        scoring_prompt, scoring_settings,
                        tuple(route_choices) if len(route_choices) > 1 else None)
                _scorer_breaker_record(
                    settings, (failure or "classifier_error") if (failure or result is None)
                    else None)
                entry["elapsed_ms"] = (time.monotonic() - started) * 1000.0
                entry["probes"] = int(entry.get("probes") or 0) + 1
                entry["updated_at"] = time.time()
                entry["cache_behavior"] = (
                    "per_message" if claude_per_message else
                    "top_level_cache_may_reset"
                    if str(provider or "").strip().lower() == "anthropic" and mode == "always" else
                    "route_pinned" if str(provider or "").strip().lower() == "anthropic"
                    and persistent_scope else None)
                if failure or result is None:
                    entry.update(state="failed", score=None, failure=failure or "classifier_error")
                    if claude_per_message:
                        _invalidate_claude_history(route_key)
                    if persistent_scope:
                        pinned = _touch_pin(
                            route_key, settings, mode, provider, model, api_mode, session_id)
                        _copy_decision(entry, pinned)
                    _publish_desktop_decision(session_id, provider, model, api_mode, entry)
                    return None

                held = False
                if len(route_choices) > 1:
                    label = result
                    _label_distribution_record(provider, model, api_mode, label)
                    if hysteresis_on:
                        label, held = _hysteresis(
                            route_key, session_id, label, continuation_vote,
                            settings["continuation_downgrade_votes"], settings["max_turns"])
                    label = _effort.bound_label(
                        label, settings["effort_floor"], settings["effort_ceiling"])
                    entry.update(decision_type="native_choice", choices=list(route_choices),
                                 score=None, label=label)
                    target = _effort.map_effort(label, provider, model, route_choices)
                else:
                    score = result
                    entry["score"] = score
                    label = _effort.score_to_label(score)
                    _label_distribution_record(provider, model, api_mode, label)
                    if label and hysteresis_on:
                        label, held = _hysteresis(
                            route_key, session_id, label, continuation_vote,
                            settings["continuation_downgrade_votes"], settings["max_turns"])
                    label = _effort.bound_label(
                        label, settings["effort_floor"], settings["effort_ceiling"])
                    entry.update(decision_type="legacy_score", choices=[], label=label)
                    target = _effort.map_effort(label, provider, model) if label else None
                entry["continuation"] = (None if continuation_vote is None else
                                         "yes" if continuation_vote else "no")
                entry["held"] = held
                entry["target"] = target
                entry["provider"] = provider
                entry["model"] = model
                entry["api_mode"] = api_mode
                entry["state"] = "decided" if target is not None else "unsupported"
                entry["failure"] = None if target is not None else "effort_value_unsupported"
                if target is None and label is None:
                    entry["state"] = "failed"
                    entry["failure"] = "malformed_response"
                if persistent_scope:
                    pinned = _touch_pin(
                        route_key, settings, mode, provider, model, api_mode, session_id)
                    _copy_decision(entry, pinned)
            finally:
                _release_scoring(
                    claim_key, route_key, persistent_scope, serialize_route=claude_per_message)

    target = _target_for_route(entry, provider, model, api_mode, base_url, route_choices)
    if target is None:
        entry["state"] = "unsupported"
        entry["failure"] = "effort_value_unsupported"
        if seed_pin:
            pinned = _touch_pin(route_key, settings, mode, provider, model, api_mode, session_id)
            _copy_decision(entry, pinned)
            # This route inherits the turn's score; no scorer call was made for it.
            pinned["probes"] = 0
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        return None
    entry["state"] = "decided"
    entry["failure"] = None
    if seed_pin:
        pinned = _touch_pin(route_key, settings, mode, provider, model, api_mode, session_id)
        _copy_decision(entry, pinned)
        # This route inherits the turn's score; no scorer call was made for it.
        pinned["probes"] = 0
    if claude_per_message:
        new_request, before, changed_effort, failure = _claude_apply_choice(
            route_key, request, target, settings["max_turns"])
        if failure or new_request is None:
            _invalidate_claude_history(route_key)
            entry.update(state="unsupported", failure=failure or "cache_continuity_invalid",
                         cache_behavior="invalidated")
            _publish_desktop_decision(session_id, provider, model, api_mode, entry)
            return None
        entry["previous"] = turn_entry["previous"] = before
        event = None
        if changed_effort:
            event = _record_effort_change(
                turn_key, before, target, session_id, provider, model, api_mode,
                details=entry)
            if event is not None:
                entry["_applied_from"] = before
        applied = event
        if applied is None and entry.get("_applied_from"):
            applied = _existing_effort_change(turn_key, entry["_applied_from"], target)
        _publish_desktop_decision(
            session_id, provider, model, api_mode, entry, applied=applied)
        if new_request is request:
            _update_cli_status(_transition_text(before, target), settings)
            return None
        if event is not None:
            try:
                logger.info("Effort changed: %s -> %s", event["from"], event["to"])
            except Exception:
                pass
            _update_cli_status(_transition_text(event["from"], event["to"]), settings)
            _notify_cli(f"Effort changed: {event['from']} -> {event['to']}")
        return {
            "request": new_request,
            "source": PLUGIN_ID,
            "reason": f"{mode} {before} -> {target} ({entry.get('label')}, per-message)",
        }
    escalated = False
    escalation_reason = None
    local_escalation = (dynamic_route and route_choices
                        and str(provider or "").strip().lower() != "anthropic")
    goal_scope = local_escalation and mode in ("auto", "always") and not persistent_scope
    goal_raised = target
    if settings["goal_continuation_escalation"] and goal_scope:
        goal_raised = _cap_to_ceiling(
            _goal_continuation_target(request, session_id, route, turn_key, target,
                                      route_choices),
            target, route_choices, settings["effort_ceiling"])
    tool_raised = target
    if settings["tool_error_escalation"] and local_escalation:
        # Local signal, no scorer: only ever raises, only on cache-safe dynamic routes.
        tool_raised = _cap_to_ceiling(
            _escalated_target(request, turn_entry, target, route_choices),
            target, route_choices, settings["effort_ceiling"])
    decided_target = target
    if (_level_rank(goal_raised) > _level_rank(target)
            and _level_rank(goal_raised) >= _level_rank(tool_raised)):
        target, escalated, escalation_reason = goal_raised, True, GOAL_ESCALATION_REASON
    elif _level_rank(tool_raised) > _level_rank(target):
        target, escalated, escalation_reason = tool_raised, True, ESCALATION_REASON
    if escalated:
        if entry is not turn_entry:
            entry = dict(entry, escalated=True, escalation_reason=escalation_reason)
        else:
            entry["escalated"] = True
            entry["escalation_reason"] = escalation_reason
        if _level_rank(tool_raised) > _level_rank(decided_target):
            # Let a same-task continuation remember the level actually sent after a local raise.
            _remember_escalation(route_key, session_id, tool_raised)
    with _lock:
        # The applied level, not the decision label, is the baseline for the next goal retry.
        turn_entry["_applied_target"] = target
    before = slot[2] if slot is not None else "absent"
    entry["previous"] = turn_entry["previous"] = before
    if target == before:
        # The route already sits at the level the scorer picked: nothing to send, so we
        # report no decision at all rather than a rewrite identical to the input.
        # The display (not the change feed) still shows the kept level as ``high → high``.
        _update_cli_status(_transition_text(before, target), settings)
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        return None
    if (dynamic_info.get("dynamic_reason") == _route_trial.REJECTED_LEVEL
            and _route_trial.level_rejected(route, target)):
        # The provider rejected this level during the trial: never send it again.
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        return None
    new_request = (_apply(request, slot, target) if slot is not None
                   else _inject(request, injection_path, target))
    if new_request is request:
        _publish_desktop_decision(session_id, provider, model, api_mode, entry)
        return None
    if child_goal is None:
        _note_applied_effort(session_id, target)
    event = _record_effort_change(
        turn_key, before, target, session_id, provider, model, api_mode,
        details=entry)
    applied = event or _existing_effort_change(turn_key, before, target)
    _publish_desktop_decision(
        session_id, provider, model, api_mode, entry, applied=applied)
    if event is not None:
        try:
            logger.info("Effort changed: %s -> %s", event["from"], event["to"])
        except Exception:
            # A logging handler must never turn an optional rewrite into a failure.
            pass
        _update_cli_status(_transition_text(event["from"], event["to"]), settings)
        _notify_cli(f"Effort changed: {event['from']} -> {event['to']}")
    return {
        "request": new_request,
        "source": PLUGIN_ID,
        "reason": f"{mode} {before} -> {target} ({entry.get('label')}"
                  f"{', ' + ESCALATION_REASON if escalated else ''})",
    }
