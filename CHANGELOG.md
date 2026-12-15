# Changelog

All notable changes to Hermes Adaptive Effort are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- New `openai_decision_endpoint` setting (default `https://api.openai.com/v1/decisions`) lets the OpenAI Decisions scorer post through an internal gateway; an invalid URL fails open as `endpoint_invalid`, and `/hae status full` shows the configured endpoint with query values redacted.
- New `scorer_gateway_endpoint` setting (empty by default): when set to a full HTTP(S) URL, the selected scorer posts its unchanged request to that gateway URL verbatim, overriding the provider's endpoint setting or fixed default for Jev, OpenAI Decisions, OpenCode Go, OpenRouter, Cloudflare, Nace, Ollama and custom. No provider path is appended, credentials/headers/body/timeout are unchanged, empty keeps today's exact behavior, an invalid URL fails open as `endpoint_invalid`, and status shows the URL with query values redacted. For `openai_decision`, this generic gateway takes precedence over `openai_decision_endpoint`, which stays a separate setting.

### Fixed

- Desktop selector sync now recognises the canonical gateway `session.mutate` receipts: a deferred receipt reports that Hermes queued the selector change for the turn boundary instead of claiming or warning about a failed sync, a committed canonical receipt without an echo is accepted, and a canonical policy `session.info` snapshot without `stored_session_id` can confirm the effort when it carries `desktop_protocol: hermes-gateway-v1`. Mismatched receipts and stored session ids are still rejected, and superseded decisions do not show queued or accepted notices.

## [0.7.3] - 2026-12-13

### Fixed

- Desktop selector sync now treats a successful session-scoped `config.set` as an acknowledgement even when no `session.info` echo arrives, matches the configured `reasoning_effort` as well as the clamped wire level, reports a JSON-RPC error as a failed write, and says which effort the request used when the selector cannot be verified. No change to classification or the request path.

## [0.7.2] - 2026-12-12

### Added

- A README compatibility section records that the network-free suite and lint were verified against a fresh Hermes v1.0.2 checkout (published 2026-12-11, tested commit `750c82d8c6ea29fe0d431cd71d4baef86692eb64`): 1755 tests passed with no skips and Ruff was clean on Windows with Python 3.12.10. This is a check of the plugin on that one revision, not a compatibility guarantee for other Hermes versions or platforms; no live scorer call, Desktop/TUI check or host change was involved.

### Fixed

- The Desktop extension now resets its retained module state on `onDispose` (subscribers, revision counter, chip-display setting/preference, popup and debug flags), so re-registering in the same host process starts clean instead of inheriting stale state.
- `route_trial.clear_session()` now drops the session's `_LAST` contiguity markers along with its trial state, so a later request in that session can no longer be compared against a stale previous request.

## [0.7.1] - 2026-11-26

### Fixed

- Scorer credentials no longer fall back to the process environment when Hermes secret scope says the active profile has no key, and the 30 s key cache is partitioned by the active profile, closing cross-profile key reuse. Single-profile environment resolution still works through `get_secret`.

## [0.7.0] - 2026-11-24

### Added

- The existing `nace_model` setting now has validated Drex Max ids: `drex-max-v1.1`, `drex-max-finance`, the moving alias `drex-latest` and the retired `drex-max` (served by v1.1). A live 2026-11-19 check returned valid named-choice, numeric-score and continuation answers for all four through the unchanged adapter; `drex-max` and `drex-latest` report `model: drex-max-v1.1`. Max models share one whole-request 262,144-token budget and add 422 / 529 failure paths. No default change (`drex-v2.0`) and no runtime change. Cost, quality and long-state behaviour are unmeasured (see `docs/validation/runs/nace-drex-max-20261119/report.md`).

- An optional OpenCode Go decision scorer (`scorer_provider: opencode_go`) that sends the plugin's rubric as a System One body to the fixed `https://opencode.ai/inference/go/systemone/v1/systemone` endpoint with a named `hermes-adaptive-effort/<version>` User-Agent and no `x-opencode-session` header, using `OPENCODE_GO_API_KEY` (legacy `OPENCODE_API_KEY` fallback) and an empty `scorer_model` that defaults to `jev-1.14` (known IDs `gemini-decision-1` and `gpt-6-luna-decision`; provider timeout 3 s). It is fail-open with no fallback and mode stays `off` by default. A 2026-11-24 live probe returned finite 0..2 scores and correct named choices for all three models on the plugin's exact rubric; that was one call per model, not an A/B measurement of cost, quality or cache.

## [0.6.0] - 2026-11-16

### Added

- `/hae` now speaks French, German and Spanish on the host's `core` translation surface: `locales/fr.yaml`, `locales/de.yaml` and `locales/es.yaml` carry the command's own wording (help banner, status and history labels, cache table, the human phrases inside status) and are registered through `register_locale` at plugin load, while the English string stays at every call site, so an unregistered key, an unknown language, a missing catalog or a host without `register_locale` renders exactly the text it rendered before. Reason codes, schema ids, field names, effort level names and provider ids are never translated, the JSON verbs are unchanged, and the Desktop surface keeps its own strings. The catalogs were translated by the local `Qwen3.6-35B-A3B-UD-IQ2_XXS` model and reviewed line by line by hand — not by a native speaker.
- `chip_display` (str, default `transition`, choices `transition` / `effort`): what the Desktop status-bar chip shows - the previous and chosen effort, or the chosen level alone. It replaces the Chip display toggle that used to live in the popover, is read from the status payload's `settings`, and a value saved by the old toggle is migrated once and never overrides the setting afterwards. Cosmetic only: the middleware never uses it for classification.
- `adaptive_effort_routes` (str, default empty): the operator's opt-in that lets listed exact `provider/model` routes change effort every turn again. Empty keeps every pinned route pinned; the list changes dynamic status only, so named choices, the existing writable effort field and every injection rule are unchanged, Anthropic Messages, trial-only and unknown routes can never be forced, and a malformed entry is ignored silently. A forced route reports the additive `dynamic_reason: operator`. The measurement behind the pin (2026-11-14) says each new effort value costs one full-prefix replay on that route, so list only routes where adaptivity outweighs that.
- `/hae cache` and `/hae cache json` (`hermes-adaptive-effort.cache.v1`): a cache diagnostic that answers one question - when this plugin changed the effort between two turns on a route, did that change cost a cold prefix-cache miss? Only attributable changes count: a completed request is judged against the request that immediately preceded it on the same route and session, and a change that was idle, in a new session, after a compaction, without a previous cache counter or already cold goes into its own exclusion bucket instead of the rate, so `changes` equals `cold_after_change + kept_after_change + between` and means attributable changes, not every change you made. Counters accumulate per route and day in the profile plugin-data SQLite table `cache_daily`, pruned to the last 7 days in the same transaction as each write and buffered (15 s or 64 route-days) so the response path never writes SQLite; up to 15 s of counters can be lost if the process is killed. The table holds counters, the day, the route and effort classes only - no prompt text, session ids, request ids or finer timestamps - and an unusable store reads as no data instead of failing a request.
- Five more OpenCode Go `chat_completions` routes now have named vocabularies on the existing top-level `reasoning_effort`: `hy4-flash-free` (`minimal/low/medium/high/xhigh/max`), `qwen4-max`, `kimi-k2.7-code` and `longcat-2.0` (`low/medium/high/xhigh/max`), and `iceman-contributor-free` (`low/medium/high/xhigh`). One live POST per listed level against `https://opencode.ai/zen/go/v1` returned HTTP 200 on 2026-11-16, and the gateway itself refused `max` on `iceman-contributor-free`, naming low through xhigh as its supported set. `minimal` was probed on `hy4-flash-free` only and is not inferred for the other four. Acceptance does not prove a distinct reasoning intensity: intensity, cache, cost and quality are unmeasured, the routes stay non-dynamic, and the nine ids that answered HTTP 403 "Model access is disabled" plus the rate-limited `longcat-2.5-free` are deliberately not registered - no access is not evidence about an effort field.

### Changed

- The Desktop popover is four rows instead of a stacked column: this chat's mode as one full-width control (the visible `This conversation` label is gone, the scope lives in its accessible name and title), one tertiary line with the effort change and the route, an `All chats` disclosure showing its current mode, and a single `More` disclosure holding `Use default`, scorer evaluation and this chat's recent applied changes. The `Chip display` section and its buttons are removed. The panel is 288 px wide instead of 256 px so the four mode segments fit on one line.
- OpenCode Go `chat_completions` routes no longer change effort every turn: `auto` and `always` keep one decision per route there by default, and `adaptive_effort_routes` is the opt-in back. A 100-request matrix on 2026-11-14 measured that the effort value partitions the prefix cache (the first call at a newly used value misses, the next call at it hits; 3/3 at ~2.1k and 3/3 for `low` -> `max` at ~7.6k), that the prefix size only sets the cost of that miss, and that a 10 s or 30 s delay never rescues it, while `low` -> `medium` was weaker (one miss, one hit, n=1 each) and `none` renders a 25-token-shorter prompt. Named vocabularies, writable fields and injection are unchanged, the OpenCode Go `codex_responses` routes stay dynamic, and tool-error escalation no longer applies to those Chat routes because it is scoped to dynamic routes.

### Fixed

- A route-trial cache loss is only counted when the baseline read comes from the request that immediately preceded the change on the same route and in the same session. A miss after a change is no longer read as `observed_cache_loss` when another conversation answered in between, or when the previous request had itself missed; the 2026-11-14 probe showed that changing only `x-opencode-session`, with a byte-identical body and the same effort, loses the prefix once, so such a miss cannot be attributed to the plugin's rewrite. Contiguous misses, kept changes, `no_cache_data` and `rejected_level` are unchanged.

## [0.5.0] - 2026-11-11

### Changed

- Tool-error escalation now updates the route's continuation memory, so a later turn classified as the same task holds the raised level under the existing vote rule instead of dropping back to the pre-escalation label at once. A new, unrelated turn is unaffected; no new setting.
- Desktop effort names are shortened for display in the chip, details, history, activity and notifications (`minimal` → `min`, `medium` → `med`); wire values and the terminal status item keep their full names, and routing is unchanged
- Documented the reasoning-effort economics findings of [arXiv:2610.34491](https://arxiv.org/abs/2610.34491) and a cost-conscious configuration: prefer a low initial level, keep `tool_error_escalation` on, and leave `effort_ceiling` empty so escalation can still reach the top. Documentation only; no runtime or default change.
- Continuation hysteresis is now on by default: `continuation_downgrade_votes` defaults to `2` and `dialogue_context_messages` to `4` (it needs dialogue context). When a routing mode is on, the scorer now also receives up to 4 earlier user/assistant text messages and, in `always` and `auto` on exact dynamic routes, a second yes/no request per turn; set either setting to `0` to restore the previous behaviour. Added cost and latency are unmeasured.
- The effort rubric now tells the scorer to judge the difficulty of the immediate next step rather than the overall topic, and to raise the level for a request to redo, correct or change the plan only when that next step is itself hard. Question text only: choices, the 0..2 score contract and what is shared with the scorer are unchanged. Measured on 86 synthetic prompts with Nace `drex-v2.0` (two repeats): not worse than the previous wording within the 1-item noise, with no measured improvement; label agreement only, not answer quality or cost (see `docs/validation/SCORER_EVAL.md`, #72)
- The history store no longer opens SQLite several times per request: the schema is created once per database file, an unchanged status snapshot is not rewritten (nothing is written in `off` mode), per-conversation mode overrides are cached for one second and invalidated at once by `/hae <mode> here` and session reset, commits use `synchronous=NORMAL`, and the request path no longer waits on a locked store. Measured on one Windows machine with a fake scorer: 14 ms to 0.2 ms median per `off` request and about 40 ms to 28 ms per `auto`/`always` request
- Lower per-request overhead in the middleware: settings are read from the config once per request, route lookups and tool-result fingerprints are memoised, and the tool-error scan only walks the current turn's last 20 results (behaviour unchanged)
- Resolved scorer API keys are reused for 30 seconds per provider instead of being read from the secret scope and environment on every scorer call; a rotated or removed key can lag by up to 30 seconds, a newly added key is picked up at once, and `/hae status` credential checks never use the cache

### Added

- The exact OpenCode Go `chat_completions` routes `glm-5.3-flash` (`low/high/max`), `minimax-m3.1-flash` (`low/medium/high/xhigh/max`) and `step-5-preview` (`low/medium/high`) now have named choice vocabularies on the existing top-level `reasoning_effort`. One live POST per level against `https://opencode.ai/zen/go/v1` returned HTTP 200 on 2026-11-11, and the same run confirmed `deepseek-v4.1-flash` at four levels (the OpenCode CLI catalog lists only three) plus `deepseek-v4-pro`, `grok-4.7` and `muse-spark-1.3-contributor` unchanged; `beam-free` stayed rate-limited (HTTP 429) and is not registered. Acceptance does not prove a distinct reasoning intensity: intensity, cache, cost and quality are unmeasured, and the routes stay non-dynamic
- `allow_none` (bool, default `false`): opt-in `none` named choice. When enabled, `auto` and `always` may offer `none` to the scorer, but only on an exact registered dynamic route whose own vocabulary already lists `none`, with positive cache-safety evidence and an existing writable effort field. The field is never injected for `none`, an existing `none` or `enabled: false` is never touched, Anthropic, trial routes, `once`, `off` and `/hae probe` never use it, and `effort_floor` still lifts it. `none` appears in status v2 / Desktop decision event v2 `choices` only when offered; tool-error escalation treats it as the level below `minimal`. No registered dynamic route declares `none` today (the Codex IDs whose host ladder lists it are not dynamic), so the default behaviour is unchanged (#83)
- Exact DirectSDK routes (`claude-subscription-directsdk-experimental`, `chat_completions`; `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `claude-opus-4-8`, `claude-sonnet-5` and each `[1m]` variant) now have a named `low/medium/high/xhigh/max` vocabulary and rewrite only an existing `extra_body.reasoning.effort`. Missing, malformed, disabled or competing controls fail open, no field is injected (`effort_models` included), and Fable 5.1, Opus 5, Haiku 4.5 and Daybreak are not registered. `auto` retains a route decision; Claude Code 2.1.308 accepted all five levels on 2026-10-29 (acceptance only); cache, cost and quality are unmeasured (#100)
- The fifteen exact `openai-codex` / `codex_responses` IDs (`gpt-6.1-sol`, `gpt-6.1-sol-900k`, `gpt-6-astra`, `gpt-6-astra-900k`, `gpt-6.1-terra`, `gpt-6-sol`, `gpt-6-sol-900k`, `gpt-6-luna`, `gpt-6-luna-900k`, `gpt-5.6-sol`, `gpt-5.6-sol-900k`, `gpt-5.6-terra`, `gpt-5.6-terra-900k`, `gpt-5.6-luna`, `gpt-5.6-luna-900k`) and the exact `commandcode` / `chat_completions` route for `deepseek/deepseek-v4.1-flash` now have named choice vocabularies. The Codex lists come from Hermes' own `codex_supported_efforts` table (`low/medium/high/xhigh/max`, `low/medium/high/xhigh` for `gpt-6.1-terra`), `none` is never a named choice there, and DeepSeek uses `low/high/max` with `medium` mapped to `high` on an existing top-level `reasoning_effort` only (never injected). Only `gpt-6.1-sol` stays dynamic; the other routes keep one retained decision, and a registered vocabulary takes a route out of the automatic trial without granting dynamic status. Evidence is the host tables plus the acceptance probes recorded in #100 on 2026-10-29: no live call was made for this change, and cache, cost and quality are unmeasured (#100)

- The OpenAI-compatible Gemini surface (HTTPS `generativelanguage.googleapis.com`, path ending `/openai`) now has the same exact named vocabularies as the native routes and rewrites only an existing snake_case `extra_body.extra_body.google.thinking_config.thinking_level`, preserving `include_thoughts` and all siblings. camelCase-only, missing, hidden-thought, budget-conflicting or competing controls fail open, and no field is injected on that base (the server returns HTTP 400 for `thinking_config` plus `reasoning_effort`). Live HTTP 200 at all three levels on `gemini-3.6-flash` and at `low` on three more IDs (2026-11-01); 3.8 Flash and 3.1 Pro were quota-blocked. `auto` retains a route decision; cache, cost and quality are unmeasured (#102)

- Native Gemini `gemini-4-argon` (providers `gemini`, `google`, `google-gemini`, `google-ai-studio`, `chat_completions`, HTTPS `generativelanguage.googleapis.com`, not the `/openai` surface) now has a named `low`/`medium`/`high` vocabulary and rewrites only an existing `extra_body.thinking_config.thinkingLevel` (or `thinking_level`, key style kept). Missing, malformed, hidden-thought, budget-conflicting or competing controls fail open without injection, and `effort_models` can no longer inject a `reasoning_effort` the native adapter ignores on a native Gemini base. `auto` retains a route decision; cache behaviour is unmeasured (#102)

- Native Gemini 3 Chat Completions routes now have exact named vocabularies: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite` and `gemini-3-flash-preview` use `low`/`medium`/`high`, and `gemini-3.1-pro-preview` uses `low`/`high`, on the same exact host and existing `thinkingLevel` carrier as Argon. Flash/Flash-Lite acceptance was probed live on 2026-11-01; 3.8 Flash medium/high and 3.1 Pro were quota-blocked, so those levels follow Google's documented mapping. `auto` retains a route decision; cache, cost and quality are unmeasured (#102)

- Exact OpenRouter Chat Completions routes now have named effort vocabularies: the listed Claude 5.x models rewrite only an existing top-level `verbosity` (`low`/`medium`/`high`/`xhigh`/`max`), and `google/gemini-4-argon` rewrites only an existing `extra_body.reasoning.effort` (`low`/`medium`/`high`). Both require HTTPS `openrouter.ai`; missing, disabled, malformed or conflicting controls fail open without injection, and `auto` retains a route decision. Evidence and limits are in `docs/MODEL_COMPATIBILITY.md` (#101)
- **Chip display** toggle in the Desktop popup: show either the `previous → chosen` effort transition (default) or only the chosen effort in the status-bar chip. The preference is stored in Desktop plugin storage, never in `config.yaml`
- **Opt-in:** `goal_continuation_escalation` (default `false`). A `/goal`, `/subgoal`, failed-gate or kanban goal-loop continuation is recognised by its host-generated first line and raises effort one level above the previous attempt for that retry turn. It combines with tool-error escalation by taking the higher target and is capped by `effort_ceiling`; no scorer call and no prompt text stored. Off by default because the goal judge can fail open. See `docs/CONFIGURATION.md#raise-effort-after-a-failed-goal-check`.
- **Behaviour change, on by default:** `respect_manual_effort` (default `true`). When the effort of a conversation changes without the plugin having written it (a config or selector change you made), the plugin now stands down for that conversation: no scorer call, no rewrite, nothing shared, until you pick a mode for it again with `/hae <mode> here` or the Desktop mode popup (or the session resets). This changes behaviour for existing users, who previously had their manual choice overwritten on the next turn; set `respect_manual_effort: false` for the previous behaviour. Detection is inference (a manual choice equal to a value the plugin last read or wrote cannot be seen), subagents never stand down, nothing is written to your config, and `/hae status` plus an additive `manual_effort` status field show the state (#84)
- `effort_floor` and `effort_ceiling` operator bounds (empty, `off` or `none` = no bound; default is no bound, so behaviour is unchanged). The scorer's answer is clamped into the range after it is received, before the route clamp; the ceiling also caps tool-error and goal-continuation escalation. Invalid values are ignored, and a floor above the ceiling ignores both (#85)
- Manual, billed effort replay tooling (`scripts/run_effort_replay.py`, `scripts/compare_replay.py`, `tests/fixtures/effort_replay_corpus.json`) that derives the cheapest passing effort per synthetic item from a target model's own answers and compares it with hand labels and scorer choices; `run_scorer_eval.py` gains `--corpus` (default unchanged). Tooling only, no runtime change; see `docs/validation/EFFORT_REPLAY.md` (#71)
- `/hae status` and `status json` show a per-route count of the labels the scorer chose (`label_distribution`, additive under status v2, in memory, counts only) and note informationally when one label is at least 90% of at least 30 answers, so a collapsed scorer is visible

- **Local Ollama scorer** (`scorer_provider: ollama`): no key, `ollama_endpoint` (default `http://localhost:11434`; the adapter posts to `/v1/chat/completions` under it) and `ollama_model` (empty fails open as `model_missing`). The adapter asks for a single token (`max_tokens: 1`, `temperature: 0`, `logprobs: true`, `top_logprobs: 5`), reads the highest-logprob allowed letter on a named-choice route or digit `0`/`1`/`2` under the score contract from `choices[0].logprobs.content[0].top_logprobs`, and strictly rejects a tie between two answers, an empty or missing list or a token outside the offered set as `malformed_response`, so the request stays unchanged; a received answer is never retried, transient statuses keep the usual single retry, and no `Authorization` header is sent. The default deadline is 10 s because a local model may have to load on the first call. The prompt stays on this machine only when `ollama_endpoint` is local; the plugin cannot vouch for a remote URL an operator types. A live call was not made, so `logprobs` support on the operator's Ollama version is unverified (#33)

### Security

- Jev, OpenRouter, Cloudflare and Nace scorer calls no longer follow HTTP redirects (OpenAI and custom already refused them), so the `Authorization` header cannot be forwarded to another host; a redirect now fails open as `http_error`

### Fixed

- A scorer HTTP 529 (Jev `system_overloaded` under load) is now treated like 503: retried once inside the existing `timeout_s` deadline instead of failing the turn open as `http_error` on the first answer. The final non-2xx status code is also logged at INFO, without prompts or response bodies, so `http_error` is diagnosable from the agent log
- Scorer error responses (non-2xx, unreadable or malformed bodies) are now always closed on every adapter, ending a socket leak on Jev, OpenRouter, Cloudflare and Nace
- A failure while cleaning up after a middleware error (Claude history invalidation) can no longer escape `on_llm_request`; the request still fails open unchanged
- Scorer requests now report the real plugin version in `User-Agent` (`hermes-adaptive-effort/<version>`, read from `plugin.yaml`) instead of a fixed `0.1`; Nace requests also send `X-Nace-Client` with the same name and version, and no other scorer receives it. No key or prompt text is added to either header
- The dashboard manifest description now lists every supported scorer (Jev, OpenAI Decisions, OpenRouter, Cloudflare Clef, Nace Drex, custom)
- Documented that since Hermes v0.23 `hermes chat` runs turns in an auto-started gateway, so a scorer key or `NACE_BASE_URL` exported after it started never reaches the plugin; use the profile `.env` and stop the gateway so the next chat starts a fresh one

## [0.4.0] - 2026-10-20

### Changed

- OpenRouter scoring uses OpenRouter's Decisions API (`POST /api/alpha/decisions`) with the shared System One rubric, so `scorer_model` must name an OpenRouter decision model (for example `typesafe/jev-1.13`). `provider: {zdr: true, data_collection: "deny"}` is still sent; OpenRouter's Decisions request schema documents `provider` preferences including `zdr` and `data_collection`; no live OpenRouter call was made (#48)
- Scorer calls that end in a transient HTTP status (408, 429, 500, 502, 503, 504) are retried once inside the existing `timeout_s` deadline (at least 300 ms must remain; `Retry-After` honoured only if it fits, else a 100 ms wait); timeouts, transport errors, other statuses and received answers are never retried, and the breaker and latency histogram see one call
- Scorer deadline is now a per-provider default (`timeout_s: 0`): Jev 3.0 → 2.0 s, custom 3.0 → 10.0 s, others 3.0 s; installs that never set `timeout_s` move automatically, a positive value still wins, and configuration is never rewritten
- Desktop status chip drops the redundant `Effort: ` prefix from its visible label (the icon already identifies it); tooltip, details popover, notifications and the terminal status item are unchanged
- Terminal status item (`previous -> decided`, ASCII for Windows consoles) and Desktop chip show `previous → decided` (for example `low → high`; `default → high` when the request had no effort field; `high → high` when the decision keeps the level) with no `Effort:` prefix and `N/A` as placeholder; status entries and the Desktop decision event v2 gain an additive `previous` field, while the change feed, notifications, log lines and history store are unchanged (#56)

### Removed

- **Breaking:** the custom `chat_completions` API format and OpenRouter chat-model scoring. A configured `custom_api_format: chat_completions` now fails open with `unsupported_api_format` and makes no network call; an OpenRouter `scorer_model` that is a chat model fails open on the Decisions API. Move to a `systemone` endpoint or an OpenRouter decision model (#48)

### Added

- `dynamic_trial` (default `true`): in `auto`, an unlisted cache-safe route (not Claude) that already carries an effort field is trialled instead of pinned. Effort may change every turn while new `post_api_request` / `api_request_error` hooks read the provider's cache counters; three effort changes that keep the cache make the route dynamic (`observed`), a clear cache drop, a rejected level (400/422) or five responses without cache counters pin it again. Verdicts persist in the profile plugin-data SQLite (`route_verdicts`, bounded), only token counts and effort values are kept, thresholds are heuristics in `route_trial.py`, and cost and cache effects are unmeasured beyond the single bounded miss. Set `dynamic_trial: false` for the previous behaviour (#58)
- `/hae status` and the Desktop details show whether the route changes effort every turn and why (`Effort changes: every turn — dynamic (listed)`, `... on trial (1/3)`, `once, then kept — not dynamic (observed cache loss)`); status entries and the Desktop decision event v2 gain additive `dynamic`, `dynamic_reason` and `trial_progress` fields (#58)
- `tool_error_escalation` (default `true`, on by default): when the same tool error repeats after a `write_file`/`patch` attempt within one user turn, effort rises one level within the route's allowed choices for the rest of that turn, at most once per error and never to `none`/`ultra`. It is a local signal only (no scorer call; only a SHA-256 of the normalised error is compared and kept) and it only raises effort on exact cache-safe dynamic routes; Claude routes and every other route are unchanged. Set `tool_error_escalation: false` to restore the previous behaviour; the decision entry gains additive `escalated` / `escalation_reason` fields (#34)
- `debug` setting (default `false`): Desktop selector-sync notices gain a diagnostic code and counts (for example `route_ambiguous`, `route_none`, `routes_timeout`) explaining why "The chat owner could not be resolved safely" was shown, each sync step is logged to the Desktop developer console, and `/hae status full` reports `debug=on|off`. Diagnostics never include identifiers, prompts, paths or hosts
- Optional continuation hysteresis for `always` and `auto` on exact dynamic routes: `continuation_downgrade_votes` (default `0` = off, maximum 5, suggested 2; active only with `dialogue_context_messages` above 0) sends a separate yes/no continuation question (`noul`; OpenAI Decisions `predicate`) in parallel with the unchanged effort call under the same `timeout_s` deadline. On a continuation a higher choice applies at once and a lower one only after that many consecutive lower votes; an unanswered or malformed continuation answer is ignored. Decision entries gain `continuation` and `held`; off, or without dialogue context, no second call is made and request bodies are byte-identical. Wire shapes come from public provider documentation and no live scorer call was made (#32)
- Optional bounded dialogue context for the scorer: `dialogue_context_messages` (default `0` = off, maximum 6) also sends up to that many earlier user/assistant text messages, each capped at 1,200 characters, as labelled untrusted context. System/developer messages, tool calls and results and non-text parts are never sent, subagents and `/hae probe` never carry it, and with the default every scorer request body is byte-identical to before (#31). No live scorer call was made
- `clef-omni` Cloudflare model selector (`@cf/cloudflare/clef-omni`) for the `cloudflare` scorer; unknown selectors still fall back to `clef`. The model id matches Cloudflare's Workers AI model page; no live Cloudflare call was made
- Synthetic scorer evaluation: a 66-prompt corpus, a manual billed `scripts/run_scorer_eval.py` (accuracy, confusion matrix, p50/p95, failure codes per scorer) and a "Scorer evaluation" section in the Desktop popup backed by `GET /eval`
- Scorer circuit breaker: after `scorer_pause_failures` consecutive scorer failures the selected scorer is paused for `scorer_pause_s` seconds (reason `scorer_paused`, `scorer_pause` in `status json`)
- `/hae status` shows the selected scorer's p95 latency (`Scorer latency: p95 ≤ 350 ms (42 calls)`; `scorer_latency` in `status json`), from an in-process counts-only histogram
- `nace` scorer provider for the Nace Drex model (System One on `https://console.nace.ai/v1/systemone`), with the new `nace_model` setting (default pinned `drex-v2.0`), `NACE_API_KEY` (legacy `DREX_API_KEY` accepted) and an optional `NACE_BASE_URL` base. It supports named effort choices and the legacy score rubric, fails open, and never falls back to Jev. Live behaviour, score quality and cost are unmeasured
- `.env.example`; `.env` and `.env.*` are now git-ignored
- Per-conversation mode override (`/hae <mode> here`, `/hae default here`, Desktop "This conversation"), stored in the profile history database and leaving the default mode and config untouched

## [0.3.1] - 2026-10-08

### Added

- CHANGELOG.md in Keep a Changelog format with SemVer note
- Release scripts and workflow for tag-driven releases
- `.github/pull_request_template.md` and `.github/ISSUE_TEMPLATE/` (bug and feature forms)
- Test module `test_version_parity.py` validating plugin.yaml, dashboard/manifest.json and CHANGELOG.md alignment
- Coverage artifact collection in CI (informational, no threshold)
- `hermes-canary.yml` workflow: weekly Hermes master verification (non-blocking)

### Fixed

- dashboard/manifest.json version aligned with plugin.yaml (0.3.0)
- OpenCode Go `mimo-v2.6-flash` Chat Completions route is registered, so a fallback to it without an effort field receives `reasoning_effort` (`low`, `medium` or `high`) (#11)
- A fallback route without a usable effort control now reports `unsupported` for its own route and keeps the turn's decision for later reuse, without another scorer call (#11)

## [0.3.0] - 2026-10-07

First tagged pre-release with four routing modes, five scorer providers, and route-specific named effort choices.

- **Four routing modes**: `off` (default), `auto`, `once`, `always`, with independent subagent mode
- **Five scorer providers**: Jev (default), OpenAI Decisions, OpenRouter, Cloudflare Clef, and custom hosted/local endpoint
- **Route-specific named effort choices**: scorer picks directly from a route's allowed levels (e.g., `low/high/max`)
- **Anthropic per-message continuity**: exact registered native models on `api.anthropic.com` with guarded header extension
- **Per-conversation history**: bounded journal of applied effort changes (≤64 per conversation)
- **Desktop extension**: Effort chip with mode popup and recent changes
- **Status/Desktop schema v2**: decision type, allowed choices, cache behavior
- Opt-in model context for the scorer
- MIT license

See [full release notes](docs/releases/v0.3.0.md) for validation limits and contract changes.

[Unreleased]: https://github.com/atostivint/hermes-adaptive-effort/compare/v0.7.3...HEAD
[0.7.3]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.7.3
[0.7.2]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.7.2
[0.7.1]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.7.1
[0.7.0]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.7.0
[0.6.0]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.6.0
[0.5.0]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.5.0
[0.4.0]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.4.0
[0.3.1]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.3.1
[0.3.0]: https://github.com/atostivint/hermes-adaptive-effort/releases/tag/v0.3.0
