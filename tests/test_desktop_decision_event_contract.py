"""Source contract for the Desktop half of live decision events and selector sync."""

from pathlib import Path


DESKTOP = Path(__file__).parents[1] / "desktop" / "plugin.js"


def test_desktop_subscribes_to_live_decisions_and_session_acknowledgments():
    source = DESKTOP.read_text(encoding="utf-8")

    assert "ctx.onEvent(DECISION_EVENT" in source
    assert "ctx.onEvent(SESSION_INFO_EVENT" in source
    assert "rememberDecision(event)" in source
    assert "publishSessionInfo(event)" in source
    assert "notifyDecisionOutcome(record)" in source
    assert "syncAppliedEffort(ctx, record)" in source


def test_live_status_is_scoped_to_source_and_rejects_replays_and_old_revisions():
    source = DESKTOP.read_text(encoding="utf-8")

    assert "event?.replayed === true" in source
    assert "event?.type !== DECISION_EVENT" in source
    assert "'hermes-adaptive-effort.desktop-status.v1'" in source
    assert "'hermes-adaptive-effort.desktop-status.v2'" in source
    assert "].includes(payload.schema)" in source
    assert "liveKey(source.connectionId, source.profile, sessionId)" in source
    assert "revision <= prior.revision" in source
    assert "retired.includes(streamId)" in source
    assert "liveFor(record.connectionId, record.profile, record.sessionId)" in source


def test_native_selector_rpc_is_explicitly_session_scoped_and_confirmed():
    source = DESKTOP.read_text(encoding="utf-8")
    sync = source.split("async function syncAppliedEffort", 1)[1].split(
        "function notifyDecisionOutcome", 1
    )[0]

    assert "focused.conversationId !== record.sessionId" in sync
    assert "latestFocus.model !== record.route.model" in sync
    assert "record.selectorSyncSupported" in sync
    assert "host.requestProfile(route, 'config.set'" in sync
    assert "configResult = await host.requestProfile(route, 'config.set'" in sync
    assert "configResult.error" in sync
    assert "info.reasoning_effort === waiter.target" in source
    assert "key: 'reasoning'" in sync
    assert "scope: 'session'" in sync
    assert "session_id: focused.sessionId" in sync
    assert "latestFocus.sessionId !== focused.sessionId" in sync
    assert "info?.stored_session_id === waiter.conversationId" in source
    assert "info?.desktop_protocol === 'hermes-gateway-v1'" in source
    assert "sessionId === waiter.conversationId" in source
    assert "waitForSessionInfo(ctx" in sync
    assert "const deadline = Date.now() + 5000" in source
    assert "const remainingMs = Math.max(1, deadline - Date.now())" in source
    assert "reasoning_effort_wire === waiter.target" in source


def test_popup_visibility_does_not_gate_event_listener_or_native_sync():
    source = DESKTOP.read_text(encoding="utf-8")
    register = source.split("register(ctx) {", 1)[1].split("\n  }\n}", 1)[0]

    assert "ctx.onEvent(DECISION_EVENT" in register
    assert "showDesktopPopup" in source
    assert "if (showDesktopPopup) host.notify(input)" in source


def test_desktop_details_show_the_dynamic_effort_line_from_allowlisted_fields():
    source = DESKTOP.read_text(encoding="utf-8")
    public = source.split("function publicStatus", 1)[1].split("function sameRoute", 1)[0]

    for field in ("'dynamic'", "'dynamic_reason'", "'trial_progress'"):
        assert field in public
    assert "function effortChangesLine(entry)" in source
    assert "effortChangesLine(focusedEntry)" in source
    for text in ("every turn — dynamic", "every turn — on trial", "once, then kept — not dynamic"):
        assert text in source
