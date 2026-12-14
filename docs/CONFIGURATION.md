# Configuration

[Quick start](../README.md#quick-start) · [Usage and troubleshooting](USAGE.md) · [Runtime contracts](CONTRACTS.md)

The scorer classifies the task; your conversation model answers it. Selecting a scorer while `mode: off` sends no task text. Enabling `auto`, `once` or `always` authorizes sharing the bounded task, configured guidance and—on exact named-choice routes—the allowed effort names with that scorer.

## Save settings

In Desktop, open **Capabilities → Plugins → Hermes Adaptive Effort**. The settings form groups fields by their labels: mode, scorer, classification, advanced limits and display.

![Plugin settings in Hermes Desktop with the scorer provider list open](images/desktop-settings.png)

You can also merge settings into your Hermes home's `config.yaml`:

```yaml
plugins:
  enabled:
    - hermes-adaptive-effort
  entries:
    hermes-adaptive-effort:
      settings:
        mode: auto
        scorer_provider: jev
        jev_model: jev-latest
```

Preserve other enabled plugins and existing entries. Each `settings:` example below replaces only the settings block for this plugin. Supply secrets separately.

Chat commands such as `/hae auto` override the mode for future requests in the current process only. Save `plugins.entries.hermes-adaptive-effort.settings.mode` to keep it after restart. A running process can retain its chat override until it reloads.

## Make credentials available

Required keys resolve through Hermes' secret scope first, then the process environment. `/hae status` reports presence without exposing values.

| Scorer | Credential | Other required configuration |
| --- | --- | --- |
| Jev | `TYPESAFE_API_KEY` | None; `jev_model` defaults to `jev-latest` |
| OpenAI Decisions | `OPENAI_API_KEY` | None; empty `scorer_model` uses `gpt-6-luna` |
| OpenCode Go | `OPENCODE_GO_API_KEY` (legacy `OPENCODE_API_KEY` also accepted) | None; empty `scorer_model` uses `jev-1.14` |
| OpenRouter | `OPENROUTER_API_KEY` | Explicit `scorer_model` naming an OpenRouter decision model |
| Cloudflare | `CLOUDFLARE_AUTH_TOKEN` | 32-character hexadecimal `cloudflare_account_id` |
| Nace | `NACE_API_KEY` (legacy `DREX_API_KEY` also accepted) | None; `nace_model` defaults to `drex-v2.0` |
| Ollama (local) | No key lookup | `ollama_model` naming a model already pulled on the server; `ollama_endpoint` defaults to `http://localhost:11434` |
| Custom, `custom_auth: none` | No key lookup | Exact endpoint and explicit model |
| Custom, `custom_auth: bearer` | `CUSTOM_SCORER_API_KEY` | Exact endpoint and explicit model |

### Persistent keys

Add the appropriate variable to the `.env` file used by the serving Hermes profile:

```dotenv
TYPESAFE_API_KEY=YOUR_KEY
```

For the default profile, the verified Hermes source uses `~/.hermes/.env` on Linux/macOS and `%LOCALAPPDATA%\hermes\.env` on Windows. Respect the active profile and any `HERMES_HOME` override or configured data-directory suffix; a key in another profile's file may not reach the serving process.

Restart the serving process after changing its environment. Keep the file private and out of Git. Never place keys in `config.yaml`.

### Keys for one terminal session

Set the variable before launching Hermes from the same terminal.

Linux / macOS:

```bash
export TYPESAFE_API_KEY="YOUR_KEY"
```

Windows PowerShell:

```powershell
$env:TYPESAFE_API_KEY = "YOUR_KEY"
```

Substitute the selected scorer's variable name. An already running gateway or Desktop agent does not inherit a later shell export: configure that service's environment and restart it. Since Hermes v0.23 this includes `hermes chat`, which runs its turns in a gateway that it starts on first use and that keeps running between chats; a key or `NACE_BASE_URL` exported after that gateway started never reaches the plugin. On the default profile, use the `.env` above and stop the gateway (`hermes gateway stop`) if it is already running; the next `hermes chat` starts a fresh one. Named profiles share the default profile's gateway by default: their keys are read through Hermes' secret scope, but `NACE_BASE_URL` is read only from the gateway process environment, so set it for the default profile.

A secrets manager can supply the environment before launch. The plugin reads Hermes' secret scope and environment; it has no direct Bitwarden, 1Password or vault integration.

## Configure your scorer

### Route any scorer through a gateway endpoint

`scorer_gateway_endpoint` (empty by default) sends the **selected** scorer's existing request to one operator-supplied full HTTP(S) URL instead of that provider's own endpoint setting or fixed default. It applies to every scorer provider: Jev, OpenAI Decisions, OpenCode Go, OpenRouter, Cloudflare, Nace, Ollama and custom. Only the selected provider is affected; credentials, required settings, request bodies, headers and timeouts stay exactly as they are for that adapter.

The URL is used verbatim as the complete route: no provider-specific path (`/systemone`, `/v1/chat/completions`, `/v1/decisions`, the Cloudflare account route, and so on) is appended, so point it at the full gateway route for the selected provider's API format. An empty value keeps today's exact behavior and every provider's default endpoint. When both are set, `scorer_gateway_endpoint` takes precedence over `endpoint` (Jev), `openai_decision_endpoint`, `custom_endpoint`, `ollama_endpoint` and `NACE_BASE_URL`; `openai_decision_endpoint` stays its own OpenAI-specific setting and is not an alias.

```yaml
settings:
  mode: auto
  scorer_provider: opencode_go
  scorer_gateway_endpoint: "https://gate.example.internal/routes/opencode-go/systemone"
```

The value must be a full HTTP(S) URL with a host, without embedded credentials, without a fragment and without whitespace; any other non-empty value fails open with `endpoint_invalid` and leaves requests untouched. `openai_decision_endpoint` keeps its own default and behavior; when the generic gateway is empty, the OpenAI-specific setting is still used. `/hae status` and `/hae status full` show the configured gateway URL with query values redacted, and an invalid value as `[invalid endpoint]`, so an embedded token in the URL is never printed.

### Jev

Jev is the default. Obtain `TYPESAFE_API_KEY` from your TypeSafe account.

```yaml
settings:
  mode: auto
  scorer_provider: jev
  jev_model: jev-latest
```

`endpoint` defaults to `https://api.typesafe.ai/v1/systemone`. Jev accepts a complete scoring route, API base or bare host; status shows the effective URL. Changing `jev_model` passes that name to the endpoint.

### OpenAI Decisions

Make `OPENAI_API_KEY` from your OpenAI API account available to Hermes.

```yaml
settings:
  mode: auto
  scorer_provider: openai_decision
```

The plugin posts to `openai_decision_endpoint`, which defaults to `https://api.openai.com/v1/decisions`, and defaults to `gpt-6-luna`. `scorer_model` can pass an explicit model, but the [official Decisions guide](https://developers.openai.com/api/docs/guides/decisions) listed only `gpt-6-luna` during the 2026-10-07 review. The API was in public beta at that review.

Set `openai_decision_endpoint` to send the same request through an internal gateway, so the OpenAI key stays on the gateway instead of the agent host.
The value must be a full HTTP(S) URL with a host, without embedded credentials and without a fragment; any other value fails open with `endpoint_invalid`.
`/hae status full` shows the configured URL on the endpoint line, with query values redacted.
The gateway still receives the bearer key the plugin resolves for `OPENAI_API_KEY`, so give the agent host a gateway-issued token in that variable instead of the real OpenAI key.

```yaml
settings:
  mode: auto
  scorer_provider: openai_decision
  openai_decision_endpoint: "https://gate.example.internal/v1/provider/openai/decisions"
```

For an exact model/API route with a registered effort vocabulary, the adapter asks one choice question containing those named levels and accepts exactly one of them. Other routes use the legacy ordered score question. A refusal, unavailable model or invalid response leaves the original request unchanged.

### OpenCode Go

Use a Go API key as `OPENCODE_GO_API_KEY`. Keys resolve through Hermes' secret scope first, then the process environment (see [Make credentials available](#make-credentials-available)); the legacy `OPENCODE_API_KEY` is read only when the primary is absent or empty. `/hae status` reports presence without exposing the key.

```yaml
settings:
  mode: auto
  scorer_provider: opencode_go
  scorer_model: "jev-1.14"
```

The endpoint is fixed at `https://opencode.ai/inference/go/systemone/v1/systemone`: there is no operator-configurable URL, and the body is the shared System One rubric. Every request carries the named `hermes-adaptive-effort/<version>` User-Agent; a generic `Python-urllib` User-Agent is rejected by Cloudflare with HTTP 403, code 1010. Decision requests need no `x-opencode-session` header. An empty `scorer_model` defaults to `jev-1.14`; the other known decision model IDs are `gemini-decision-1` and `gpt-6-luna-decision`. A non-empty value is passed through as an operator assertion — the adapter does not verify that the endpoint accepts it. The Go decision endpoint is distinct from the OpenCode console / pay-as-you-go API: use a key valid for the Go endpoint, not a console-only key.

The default deadline is 3.0 s (`timeout_s: 0`; see [Default scoring deadline per provider](#default-scoring-deadline-per-provider)). There is no provider fallback: a missing key (`credential_missing`), timeout, transport error or malformed answer leaves the original request unchanged and appears in status. Routing still starts `off`.

Check the connection with `/hae probe <text>` after selecting this provider. Probe scores the text you type with the selected scorer, uses the shared numeric `0..2` score contract (not the route's named choices), stores no decision and may incur charges; it works even while routing is off. An HTTP 403/1010 there means the named User-Agent was not sent; a `credential_missing` result means no Go key resolved. The adapter is fail-open like every other one; see [adapter contracts](CONTRACTS.md#scorer-adapter-contracts).

An operator probe on 2026-11-24 used synthetic tasks and an operator key (never printed) and returned finite `0..2` scores plus correct named choices for all three known models. Any latency or cost figures from that probe are single-call observations, not an A/B measurement.

### OpenRouter

Create an [OpenRouter key](https://openrouter.ai/keys) and set the exact OpenRouter **decision model** you intend to use (for example `typesafe/jev-1.13` or `cloudflare/clef-omni`). A chat model slug is not a decision model.

```yaml
settings:
  mode: auto
  scorer_provider: openrouter
  scorer_model: "YOUR_OPENROUTER_DECISION_MODEL"
```

The model is required; the plugin does not choose one for you. It uses OpenRouter's fixed Decisions API (`POST https://openrouter.ai/api/alpha/decisions`) and sends the same System One rubric as Jev: `state.prompt` plus the shared `questions`, read back from `answers.effort`. The request also sets `provider.zdr: true` and `data_collection: deny`; OpenRouter's Decisions request schema documents these preferences; they have not yet been exercised by a live call (see [ZDR note](CONTRACTS.md#scorer-adapter-contracts)). If no eligible endpoint is available or the request is rejected, classification fails open. **Breaking change:** OpenRouter chat-model scoring was removed; a chat model slug no longer works as `scorer_model`.

### Cloudflare Clef, Clef Flash or Clef Omni

From **Cloudflare dashboard → Workers AI → Use REST API**, create a Workers AI API token and copy the Account ID. Cloudflare's [REST setup guide](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) describes the token template and permissions.

```yaml
settings:
  mode: auto
  scorer_provider: cloudflare
  cloudflare_account_id: "YOUR_32_HEX_ACCOUNT_ID"
  cloudflare_model: clef
```

Provide the token as `CLOUDFLARE_AUTH_TOKEN`. Replace the account placeholder with 32 hexadecimal characters. Select `clef`, `clef-flash` or `clef-omni` (`@cf/cloudflare/clef-omni`; an unknown value falls back to `clef`); the plugin builds the corresponding account-scoped Workers AI endpoint.

### Nace Drex

Create a key in the [Nace console](https://console.nace.ai) and make it available as `NACE_API_KEY`. The legacy name `DREX_API_KEY` is still read; when both are set, `NACE_API_KEY` wins.

```yaml
settings:
  mode: auto
  scorer_provider: nace
  nace_model: drex-v2.0
```

The plugin posts to `https://console.nace.ai/v1/systemone`. Set `NACE_BASE_URL` in the serving environment to use another base; a bare host or `/v1` base gets `/v1/systemone` appended. `drex-v2.0` is pinned; `drex-latest` is an alias that moves on dates Nace announces. Drex answers requests beyond its documented state limits with an older model at that model's price; the plugin does not retry or upgrade. Nace bills only successful (HTTP 200) answers. A missing key, no credit (402), rate limit (429) or server error fails open for that turn and never falls back to Jev. Nace requests identify the plugin with `User-Agent` and `X-Nace-Client` set to `hermes-adaptive-effort/<version>` (name and version only, no key or prompt text); other scorers receive only the `User-Agent`.

`nace_model` also accepts the validated Drex Max ids: `drex-max-v1.1` (released 2026-10-28) and `drex-max-finance` (2026-11-01) are active Max models, `drex-latest` is a moving alias for `drex-max-v1.1`, and `drex-max` was retired on 2026-11-08 and is served by `drex-max-v1.1` at that model's price. Asking `drex-max` or `drex-latest` returns a response whose `model` is `drex-max-v1.1`; the plugin does not compare the requested and reported ids. Max models differ from Drex 2.0 in three ways: they share one whole-request 262,144-token budget (state plus all questions and markers) instead of per-question limits, a state above roughly 8k tokens is read as a subset selected for the questions, and Nace answers `422 invalid_request_error` when a Max model is unavailable or a limit is exceeded and `529 overloaded` on an evaluate timeout. A 422 fails open at once; a 529 gets the same one bounded retry as other transient statuses. All four ids returned valid answers for the named-choice, numeric-score and continuation questions in the [2026-11-19 live check](validation/runs/nace-drex-max-20261119/report.md), with no adapter change. Cost, answer quality and long-state subset behaviour were not measured here; `drex-v2.0` stays the default.

### Ollama (local model)

No key and no account. Point the plugin at your Ollama server and name a model you already pulled:

```yaml
settings:
  mode: auto
  scorer_provider: ollama
  ollama_endpoint: "http://localhost:11434"
  ollama_model: "llama3.2:3b"
```

The plugin posts to `<ollama_endpoint>/v1/chat/completions` on Ollama's OpenAI-compatible surface and asks for a single token (`max_tokens: 1`, `temperature: 0`, `logprobs: true`, `top_logprobs: 5`) with no `Authorization` header. It reads `choices[0].logprobs.content[0].top_logprobs`, keeps only tokens that spell an allowed answer (the letters offered for a named-choice route, or one digit `0`/`1`/`2` for the numeric score used by `/hae probe` and unknown vocabularies) and takes the highest logprob. A tie, an empty or missing `logprobs` list, or a token outside the allowed set fails open as `malformed_response`; a transient status gets the same one bounded retry as every other scorer, and a received answer is never retried. `ollama_endpoint` must be an `http`/`https` URL with a host; anything else fails open as `endpoint_invalid`, and an empty `ollama_model` fails open as `model_missing`. The default deadline is 10 s because a local model may have to load on the first call; a longer cold start still fails open on that call.

Only a local endpoint keeps the task text on this machine. The plugin cannot vouch for a remote URL an operator types, and it sends no thinking toggle: the OpenAI-compatible surface documents none (`think` belongs to Ollama's native `/api/chat`), so use a non-thinking model — a thinking model can spend the single requested token on reasoning and the answer is rejected.

### Custom hosted or local endpoint

Supply the full endpoint URL, served model name and matching API format:

```yaml
settings:
  mode: once
  scorer_provider: custom
  scorer_model: "YOUR_SERVED_MODEL_NAME"
  custom_endpoint: "http://127.0.0.1:8099/v1/systemone"
  custom_api_format: systemone
  custom_auth: none
```

This example assumes you already run a local System One server at that address. A local server such as llama.cpp or a llama-swap setup must expose the exact route and model you configure.

Use the complete URL of a System One server, with `custom_api_format: systemone` (the only supported format). The server returns `answers.effort.choice` for named choices on exact registered routes, or a finite numeric `answers.effort.score` in `0..2` elsewhere and for `/hae probe`. The OpenAI-compatible `chat_completions` format was removed: a configured `chat_completions` value fails open with `unsupported_api_format` and makes no network call. The server must implement the matching named-choice response when you use a registered route; an old score-only server fails open, with no second call or score fallback. See [adapter contracts](CONTRACTS.md#scorer-adapter-contracts).

For bearer authentication, set `custom_auth: bearer` and supply `CUSTOM_SCORER_API_KEY`. With `none`, the plugin does not look up a key. It uses the endpoint exactly as configured, rejects embedded credentials and fragments, and does not follow redirects. Status masks query parameter values.

Local scoring needs no cloud account or token. Task text goes to the selected local endpoint; review any logging, proxying or remote forwarding by that server. A cold model can exceed the default timeout. The [local scorer trial](reviews/local-scorer-benchmark-20261005T090911Z.md) records startup timeouts and limited synthetic-label agreement; it is not a quality recommendation.

## All settings

The defaults below match `middleware.DEFAULTS` and the manifest settings schema.

| Setting | Default | Purpose |
| --- | --- | --- |
| `mode` | `off` | Main mode: `auto`, `once`, `always`, `off` |
| `subagent_mode` | `off` | Independent child mode; the main mode must also be active |
| `scorer_provider` | `jev` | `jev`, `openai_decision`, `opencode_go`, `openrouter`, `cloudflare`, `nace`, `ollama`, `custom` |
| `jev_model` | `jev-latest` | Jev model name |
| `endpoint` | `https://api.typesafe.ai/v1/systemone` | Jev endpoint; ignored by other scorers |
| `scorer_model` | empty | Optional for OpenAI Decisions and OpenCode Go (defaults noted above); required for OpenRouter/custom |
| `cloudflare_account_id` | empty | Cloudflare account ID |
| `cloudflare_model` | `clef` | `clef`, `clef-flash` or `clef-omni` |
| `nace_model` | `drex-v2.0` | Nace Drex model name |
| `ollama_endpoint` | `http://localhost:11434` | Base URL of the Ollama server; `/v1/chat/completions` is appended |
| `ollama_model` | empty | Model name already pulled on that server; required when Ollama is selected |
| `openai_decision_endpoint` | `https://api.openai.com/v1/decisions` | Full HTTP(S) Decisions URL for `openai_decision`; an invalid value fails open as `endpoint_invalid` |
| `scorer_gateway_endpoint` | empty | Full HTTP(S) gateway URL used verbatim by the selected scorer instead of its own endpoint; empty keeps provider defaults; an invalid value fails open as `endpoint_invalid` |
| `custom_endpoint` | empty | Exact HTTP(S) scoring URL |
| `custom_api_format` | `systemone` | `systemone` only; `chat_completions` was removed and fails open as `unsupported_api_format`; exact-choice routes require named-choice support |
| `custom_auth` | `none` | `none` or `bearer` |
| `classification_instructions` | empty | Extra guidance, capped at 2,000 characters |
| `use_target_model_context` | `false` | Include bounded target route/profile context when classifying a request |
| `dialogue_context_messages` | `4` | Earlier user/assistant text messages (0-6, each at most 1,200 characters) also sent to the scorer as untrusted context; `0` sends none and turns continuation hysteresis off, larger values clamp to 6, invalid or negative values mean `0` |
| `continuation_downgrade_votes` | `2` | `0` is off (no second scorer request); `1`-`5` enables continuation hysteresis (default `2`; larger clamps to 5, invalid or negative means `0`). Active only with `dialogue_context_messages` above 0, otherwise ignored and `/hae status full` reports `Continuation: inactive (no dialogue context)` |
| `effort_floor` | empty | Lowest named level the scorer's choice may take (`low`, `medium`, `high`, ...). Empty, `off` or `none` means no floor; an unrecognised value is ignored. A floor above the ceiling makes both ignored |
| `effort_ceiling` | empty | Highest named level the scorer's choice may take. Empty, `off` or `none` means no ceiling; also caps tool-error and goal-continuation escalation. Applied to the scorer's answer before the route clamp, so a level the route lacks resolves to the nearest allowed one |
| `tool_error_escalation` | `true` | Raise effort one level, locally, when the same tool error repeats after a file edit within one turn. Applies only on exact dynamic-effort routes (never Claude); `false` disables it entirely. See [Raise effort on repeated tool errors](#raise-effort-on-repeated-tool-errors) |
| `goal_continuation_escalation` | `false` | Raise effort one level above the previous attempt when a `/goal`, `/subgoal`, failed-gate or kanban goal-loop continuation says the previous turn was not done. Local marker only; no scorer call and no prompt text stored. Applies only on exact dynamic-effort routes with per-turn decisions (never Claude, `once` or retained `auto`); the ceiling caps it. Off by default because the goal judge can fail open. See [Raise effort after a failed goal check](#raise-effort-after-a-failed-goal-check) |
| `respect_manual_effort` | `true` | Stand down for a conversation once its effort is changed by hand (config or selector): no scorer call, no rewrite, nothing shared, until `/hae <mode> here` or the Desktop mode popup re-enables it, or the session resets. Inference only: a manual choice equal to a value the plugin last read or wrote is invisible. Parent sessions only. `false` is the previous behaviour. See [Stand down on a manual effort change](#stand-down-on-a-manual-effort-change) |
| `dynamic_trial` | `true` | In `auto`, change effort every turn *on trial* on an unlisted cache-safe route that already has an effort field, and watch the provider's cache counters (token counts only). Three effort changes that keep the cache make the route dynamic; a clear cache drop, a rejected level or no cache counters pin it. Verdicts persist in the profile data directory. `false` keeps one decision per unlisted route. Cost and cache effect are unmeasured. See [Trial of unlisted routes](#trial-of-unlisted-routes) |
| `adaptive_effort_routes` | empty | Comma-separated exact `provider/model` entries whose registered route may change effort every turn again, reporting `dynamic_reason: operator`. Empty keeps every pinned route pinned. Each new effort value costs one full-prefix replay on that route; listing an Anthropic route, a trial-only route or an unknown model changes nothing, and an injection rule never changes. See [Re-enable adaptive effort on a pinned route](#re-enable-adaptive-effort-on-a-pinned-route) |
| `effort_models` | empty | Exact model IDs whose effort support the operator asserts |
| `timeout_s` | `0` | Timeout in seconds for one scoring request. `0`, a negative or an invalid value uses the selected provider's default deadline (table below); any positive value wins, including an explicit `3.0`. A timeout fails open |
| `scorer_pause_failures` | `3` | Consecutive failed scorer calls (timeout, transport, HTTP, malformed, unexpected) before the selected scorer is paused; `0` disables the pause; negative or invalid values use the default |
| `scorer_pause_s` | `60` | Seconds the paused scorer is skipped before one trial call; non-positive or invalid values use the default |
| `prompt_chars` | `4000` | Maximum task characters sent; not a retention control |
| `max_turns` | `64` | Capacity of each bounded turn/route decision ledger |
| `show_tui_status` | `true` | Show terminal Effort status item |
| `show_desktop_popup` | `true` | Show Desktop chip, popup and notifications |
| `chip_display` | `transition` | What the Desktop status-bar chip shows: `transition` shows the previous and the chosen effort (for example `low -> high`), `effort` shows only the chosen level (for example `med`). Anything else uses `transition`. Cosmetic: it is read from the status payload, never used for classification |
| `debug` | `false` | Append a diagnostic code and counts to Desktop selector-sync notices and log each sync step to the Desktop developer console |

### Default scoring deadline per provider

When `timeout_s` is `0` (the default) the deadline follows the selected `scorer_provider`:

| Provider | Default deadline |
| --- | --- |
| `jev` | 2.0 s |
| `openrouter` | 3.0 s |
| `cloudflare` | 3.0 s |
| `openai_decision` | 3.0 s |
| `opencode_go` | 3.0 s |
| `nace` | 3.0 s |
| `ollama` | 10.0 s (a local model may have to load into memory on the first call; a longer cold start still fails open on that call) |
| `custom` | 10.0 s (often fronts a local model that must load on its first call; a longer cold start still fails open on that call) |

These values are not measured on this plugin's traffic; the Jev/Clef figures come from claude-router's synthetic probe. `/hae status` shows the effective value and whether it is a provider default or configured. Installs that never set `timeout_s` move to these values automatically; the plugin never rewrites configuration.

### Guide classification

```yaml
settings:
  classification_instructions: "Prefer low for short, clearly scoped requests; reserve high for ambiguous, multi-step work."
  use_target_model_context: false
  dialogue_context_messages: 4
```

Merge these fields into your scorer settings. Guidance supplements the fixed legacy score rubric and named-choice instructions; it cannot change the route's allowed values or output format. The evaluator considers complexity, ambiguity, scope, reasoning steps, tool/research depth and explicit speed/cost priorities. A longer prompt or technical subject alone is not a reason to select more effort.

With `use_target_model_context: true`, a request classification also shares target provider, exact model, API mode, observed effort and any matching local model profile. The context has its own 1,400-character cap. The observed effort is reference context, not a desired score. Profiles use exact IDs and never grant route support. Probe remains typed text plus guidance, without target context.

With `dialogue_context_messages: N` (1-6), a request classification also shares up to N user and assistant text messages that precede the latest user message, oldest first, each cut to 1,200 characters. It helps a follow-up ("now fix the tests") be judged with the task it refers to. `prompt_chars` still caps only the latest user text. System and developer messages, tool calls, tool results, images and other non-text parts are never included. Subagents (classified from the parent-written goal) and `probe` never carry dialogue context. The block format is in [Contracts](CONTRACTS.md#scorer-input-with-dialogue-context).

### Avoid effort oscillation on one task

On by default (these are the default values; set either to `0` to turn it off):

```yaml
settings:
  mode: always
  dialogue_context_messages: 4
  continuation_downgrade_votes: 2
```

In `always` mode (and `auto` on an exact dynamic route) every new user turn is scored on its own, so a short follow-up can be scored below the work it continues. With `continuation_downgrade_votes: N` the plugin also asks the selected scorer one separate yes/no question (does the latest message continue the task under way?). The call goes out in parallel with the unchanged effort call and shares its `timeout_s` deadline; it carries the same bounded dialogue block and task text, costs one more scorer request per turn, and its failure, timeout or malformed answer is ignored. A probability of 0.5 or more counts as yes. On a continuation a higher choice applies at once, an equal one keeps the level, and a lower one applies only after N consecutive lower votes (until then the previous level is held and re-clamped for the route). A no or unknown answer behaves as before. State is kept per session and exact route and cleared on a route change or reset. `once` and retained `auto` routes are unaffected. Added cost and latency are unmeasured.

### Raise effort on repeated tool errors

`tool_error_escalation` is on by default and needs no scorer call. When the same tool error appears twice in one user turn with a `write_file` or `patch` call in between (a turn stuck on the same failing test), the plugin raises the effort one level within the route's own choices for the rest of that turn. It acts once per distinct error, never lowers effort, never selects `none` or `ultra`, and does nothing at the top of the route's list. A new, unrelated user turn starts from its normal decision again.

- Only exact dynamic-effort routes (the OpenCode Go/Zen control routes and `openai-codex/gpt-6.1-sol`) are affected. Claude routes, `effort_models` additions and every other route keep their previous behaviour, so no cache-sensitive route is touched. The effect on cost, latency and cache hits is unmeasured.
- An error is a tool result whose JSON has a non-empty `error` or a non-zero `exit_code` (or an Anthropic `tool_result` with `is_error`). Only the last 20 tool results of the current turn are compared.
- The error text is normalised (colours, line endings, `file.py:123` positions, timings, hex addresses, temp paths) and only its SHA-256 is compared in memory. Nothing is sent anywhere, and the text or hash never appears in status, logs, the history store or the change feed.
- With continuation hysteresis active, the raised level replaces the route's remembered level. A later turn that the continuation question marks as the same task holds the raise under the existing vote rule instead of dropping back to the scorer's lower label at once; a new, unrelated turn is unaffected. This is the closest local approximation of the [paper's retry at a higher level](https://arxiv.org/abs/2610.34491), but it is still a continuation, not a fresh retry.
- The raise is recorded in the applied-change feed like any rewrite; the status entry shows `escalated: true` and `escalation_reason: repeated_tool_error`.

Set `tool_error_escalation: false` to turn it off.

### Raise effort after a failed goal check

`goal_continuation_escalation` is off by default. Hermes' goal loops retry the same task in a new turn after a failed check, and the host starts that turn with a fixed marker:

- `[Continuing toward your standing goal...` for `/goal`, `/subgoal` and quality-gate retries
- `[Continuing toward this kanban task...` for a kanban goal-mode worker whose judge says the task is not done

The marker means the previous turn did not satisfy the goal judge or a quality gate. With the setting on, the plugin uses the previous turn's applied effort on the same session and route as the baseline and raises one level within the route's own choices for this retry turn. It combines with `tool_error_escalation` by taking the higher target. The status entry shows `escalated: true` and `escalation_reason: goal_continuation`; the decision's `target` stays the scorer's level, and a rewrite that changes the request is recorded in the change feed. A normal user turn is unaffected; a new goal kickoff (`[Goal set]...`), a kanban finalize nudge (`[The work looks complete...]`), a pause and a done verdict do not match.

- Scope: exact dynamic-effort routes with named choices, `always` or `auto` on a dynamic route, parent or child per its mode. A kanban goal-mode worker runs as its own session, so enable the routing `mode` (and this setting) in the worker's profile; `subagent_mode` only governs any registered child sessions it starts. `once`, retained `auto`, trial routes and Claude's per-message path are unchanged. The `effort_ceiling` caps the raise.
- The check is local: the plugin compares the first characters of the latest user text, sends no scorer call and stores no prompt text.
- The goal judge can fail open: a judge transport or parse failure also produces a continuation prompt, and the plugin cannot tell that from a real "not done" verdict. That is why the setting is off by default. Enable it when the goal judge is healthy and one bounded raise per retry is acceptable.
- The effect on cost, latency and cache hits is unmeasured.

### Cost-conscious configuration

Effort economics are task-dependent: a higher level can lose a task a lower level solved, and on tasks every level solves it can cost many times more. The [paper cited in the README](../README.md#what-to-expect) found that starting low and retrying at the highest level only after an externally verified failure beat fixed top effort on most of its benchmarks. This plugin cannot restart a turn, so it cannot implement that fresh retry. The closest opt-in posture is a soft low-first bias plus the existing up-only escalation:

```yaml
settings:
  mode: auto
  classification_instructions: "Prefer the lowest effort that can plausibly solve the task. Choose a higher level only when the task clearly needs multi-step planning, formal proof, repeated debugging or careful verification."
  tool_error_escalation: true
```

Leave `effort_ceiling` empty. It is a hard cap, it also caps `tool_error_escalation`, and it would prevent the high-level retry this posture relies on. This is a heuristic, not a measured saving: the scorer can ignore guidance, and the paper measured other systems and benchmarks.

### Stand down on a manual effort change

`respect_manual_effort` is on by default and needs no scorer call. Hermes rebuilds the request from its own state on every attempt, so the effort the plugin receives stays what the user configured until the user changes it; a rewrite by this plugin never comes back as the next incoming value. For each parent conversation the plugin therefore remembers, per current route, the last effort it read and the last it applied. An incoming value equal to neither means you changed it (a config edit or the selector), and the plugin stands down for that conversation.

- While stood down: no scorer call, no rewrite and nothing shared. `/hae status` shows `Manual effort: ... standing down` and the status entry carries `manual_effort: true` (values are never stored or shown).
- It stays stood down until you choose a mode for the conversation again: `/hae <mode> here` (also `default here`), or the Desktop mode popup (`POST /mode` with `scope: conversation`). A session reset also clears it. `/hae <mode>` without `here` does not.
- The first request of a conversation, and the first on a new route, only record a value: a route change is never a manual change. Subagents never stand down on this signal. `off` mode records nothing.
- Limits: a manual choice equal to the last read or applied value cannot be detected; a host that mutates the effort itself would look manual. The memory is in process only, bounded by `max_turns`, and never written to your config or the history store.

Set `respect_manual_effort: false` for the previous behaviour.

### Trial of unlisted routes

`dynamic_trial` is on by default. Without it, `auto` keeps one decision per session and route for every route outside the exact registry. With it, a route that is cache-safe (Responses or Chat Completions), not Claude, and already carries an effort field is trialled: `auto` scores each new turn and may change effort, while the plugin reads `cache_read_tokens` and `prompt_tokens` from Hermes' `post_api_request` hook (and a 400/422 from `api_request_error`). The plugin never injects an effort field for a trial.

- `/hae status` shows `Effort changes: every turn — on trial (k/3)` while it runs, then `dynamic (observed)` after three effort changes kept at least half of the previous request's cached tokens.
- A cache read below 10% of the previous one right after a change (with a healthy no-change request in the same session) pins the route as `observed_cache_loss`, at the cost of one cache miss. A rejected level (`rejected_level`) is never sent again; five responses without any cache counter pin the route as `no_cache_data`.
- Gaps over five minutes, shrinking history (compression) and a previous request without a cache read are ignored. Thresholds are heuristics defined in `route_trial.py`.
- Verdicts live in the plugin-data SQLite file (`route_verdicts`), not in `config.yaml`; only token counts, effort values and request ids are held. If that file cannot be used, routes stay pinned.

Set `dynamic_trial: false` to restore the previous behaviour. Cost and cache effects are unmeasured.

### Re-enable adaptive effort on a pinned route

`adaptive_effort_routes` is empty by default, which keeps every pinned route pinned. It is the explicit opt-in that trades a prefix cache for adaptivity: list exact `provider/model` entries (comma-separated, trimmed, case-insensitive, no wildcard), for example `opencode-go/deepseek-v4.1-flash`.

The measurement behind the pin (2026-11-14) says the effort value partitions the prefix cache: the first request at a value the session has not used misses, then that value hits, so the prefix size only sets the size of that one replay. A listed route therefore becomes dynamic again — `auto` and `always` may change effort per turn — and reports `dynamic_reason: operator` in `/hae status`, the status JSON and the Desktop decision event.

Everything else is unchanged. The route must be cache-safe, carry its own registered vocabulary, and already have a writable effort field: the list never injects a field, never adds a level, never overrides a disabled or malformed control, and `auto`/`always` still re-clamp a label on a route change. `anthropic_messages` routes can never be forced (the per-message path is a different mechanism and is not cache-safe), and neither can trial-only routes (they have no vocabulary) or unknown models: an entry that names no registered route is ignored silently, and a malformed string never fails a request. Tool-error and goal-continuation escalation follow the resulting dynamic status; the `allow_none` gate does not, because it also requires the route to be listed dynamic by the registry.

`claude-subscription-directsdk-experimental` routes are cache-safe Chat Completions with a registered vocabulary, so listing one is honoured. The same measurement recommends against it: those ids run large Claude contexts, where one new effort value can cost one full-prefix replay. Leave the setting empty when the cache matters more than per-turn adaptivity.

### Check whether an effort change cost the cache

`/hae cache` prints one line per route and day for the last 7 days; `/hae cache json` returns the same numbers as `hermes-adaptive-effort.cache.v1`. A line reads:

```
2026-11-15  opencode-go/deepseek-v4.1-flash (codex_responses)  req 42  cache 61.2%  changes 7  cold 2  kept 4  between 1  excluded 3 (idle gap)
```

`req` is completed requests and `cache` the share of prompt tokens the provider served from cache. `changes` is the effort changes this plugin made that could be judged, split into `cold` (the change cost the prefix cache), `kept` (it did not) and `between` (10–50% of the previous read, inconclusive). `excluded` counts the changes it refused to judge and names the largest reason: idle gap, new session, compaction, no counter or already cold.

Read `changes` as a floor, not as every change you made: a change is judged only when the request that immediately preceded it on the same route and session left a usable baseline, a change whose own response reported no cache counter is skipped, and a manual or selector change of the effort field looks the same as the plugin's own. A cold miss caused by a cache-node change, a provider eviction or a request the plugin never saw is indistinguishable from one it caused, and an adjacent step such as `low -> medium` is weak evidence — so treat `cold` as a reason to investigate, not a verdict.

### Assert support for an exact model

`effort_models` accepts comma- or newline-separated exact model IDs, with an optional provider/namespace prefix stripped for matching. It permits adding a missing field only to known Responses or Chat Completions containers.

This is an operator assertion. It cannot establish dynamic effort support, enable thinking, bypass disabled/malformed controls, or authorize an Anthropic/unknown API shape. Check the [compatibility matrix](MODEL_COMPATIBILITY.md#operator-force-list-for-unverified-model-ids) before using it.

## Command output language

The `/hae` command's own text — the help banner, the status, history and cache labels, and the human phrases inside status such as `key present` or `not verified` — is translated on the host's `core` translation surface. The shipped catalogs are French, German and Spanish, in `locales/fr.yaml`, `locales/de.yaml` and `locales/es.yaml`.

The language follows the host setting (`HERMES_LANGUAGE`, then `display.language`, then the default); the plugin adds no setting of its own. Each catalog is registered at plugin load with `register_locale`, and the English string stays at every call site, so an unknown language, an unregistered key, a missing or malformed catalog, or a host whose context has no `register_locale` all fall back to the English text — a raw key is never rendered.

Only `/hae` output is translated. Status values, reason codes (`scorer_paused`, `model_missing`, …), schema ids (`status.v2`, `cache.v1`), field names, effort level names and provider ids stay exactly as the contract defines them; `/hae status json`, `/hae probe` and `/hae cache json` are untouched, and the Desktop surface keeps its own strings. The cache line's column words (`req`, `cache`, `changes`, `cold`, `kept`, `between`, `excluded`) are human labels and are translated too, so the sample line above reads in the session's language.

To add a language, copy `locales/fr.yaml` to `locales/<lang>.yaml`, translate the values, keep every `{placeholder}` and every line break, add the id to `CATALOG_LANGUAGES` in `i18n_text.py`, and keep the same 116 keys: `tests/test_i18n_command.py` fails on a missing or extra key, on a lost placeholder and on a changed line count.

## Data sharing

| Action | Data sent to the selected scorer |
| --- | --- |
| Install, select a scorer, read status, or leave routing `off` | None |
| Eligible classification in an active mode | Bounded latest user text, optional guidance, and the route's allowed effort names when using named-choice classification |
| Child classification with both gates enabled | Bounded parent-written goal, optional guidance, and allowed effort names on named-choice routes |
| Request classification with target context enabled | The above task/guidance plus bounded target route/profile context |
| Continuation call (`continuation_downgrade_votes` above 0, with dialogue context) | The same bounded latest user text and dialogue block, sent as a second, separate request with one yes/no question; never for child classification or `probe` |
| Request classification with `dialogue_context_messages` above 0 | The above plus up to that many earlier user/assistant texts (each at most 1,200 characters); never for child classification or `probe` |
| Explicit `probe`, including while `off` | Operator-typed text plus optional guidance; no target context |

A reused decision makes no new scoring request. The plugin sends neither the whole conversation nor tool results as task text; with `dialogue_context_messages` above 0 it adds only the bounded earlier user/assistant texts described above. The allowed-choice list is part of the question; model identity, observed effort and any local model profile remain governed by `use_target_model_context`. It excludes prompts, guidance contents, dialogue context and composed target context from logs, status and change feeds. Child goals exist transiently in bounded memory.

These limits describe the plugin. They do not guarantee how an external service retains data:

- OpenRouter requests ask for ZDR endpoints and deny data-collecting endpoints (`provider` preferences; documented in the Decisions request schema). OpenRouter still processes the input; see its [ZDR policy and routing controls](https://openrouter.ai/docs/guides/features/zdr).
- OpenAI documents Decisions ZDR support for eligible customers. The plugin cannot verify account eligibility; see the [Decisions guide](https://developers.openai.com/api/docs/guides/decisions).
- The plugin gives no ZDR guarantee for Jev, Cloudflare, Nace, OpenCode Go or custom endpoints. The Go decision endpoint is distinct from the OpenCode console / pay-as-you-go API, and no ZDR is claimed for Go decision models. With `scorer_provider: ollama`, task text stays on this machine only when `ollama_endpoint` is local; the plugin cannot vouch for a remote URL an operator types.

No provider falls back to another scorer. Missing configuration, transport errors, timeouts or malformed scores leave requests unchanged and appear in status. See [troubleshooting](USAGE.md#troubleshooting).
