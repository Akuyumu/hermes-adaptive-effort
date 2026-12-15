# Operator handoff

Documentation/source review: **2026-10-07, Europe/Paris**. Host deployments below are dated evidence, not current health checks.

## Start here

| Need | Reference |
| --- | --- |
| Install and try routing | [Project README](../README.md) |
| Configure providers, keys or sharing | [Configuration](CONFIGURATION.md) |
| Understand modes/status and diagnose a problem | [Usage](USAGE.md) |
| Understand implementation and guarantees | [Design](DESIGN.md), [Contracts](CONTRACTS.md), [Compatibility](MODEL_COMPATIBILITY.md) |
| Change the source | [AGENTS.md](../AGENTS.md), [Development](DEVELOPMENT.md), [CI](CI.md) |
| Recover previous operator context | [Preserved 2026-10-07 handoff](handoff-snapshot-2026-10-07.md) |

## Source and publication evidence

The repository is `atostivint/hermes-adaptive-effort`; its default branch is `master`. Release **v0.3.0** is the first tagged GitHub release and is marked as a **pre-release**; its [release notes](releases/v0.3.0.md) list the shipped features, contract changes and validation limits. Check the GitHub Releases page and `plugin.yaml` for the current version rather than this sentence.

That source includes five scorer providers, the four public modes, route-specific named effort choices, guarded Anthropic per-message continuity, per-conversation history, the opt-in target-model context/catalog, the compact Desktop interface, and the model-validation tooling with its 2026-10-07 reports. Parent and child modes default to `off`. Exact runtime behavior belongs to Contracts and the implementation.

Earlier "not pushed", "unpublished" or "local work in progress" statements about these features are superseded: they are committed and published with v0.3.0. They remain in the archive as historical statements. Publication of source does not establish that every host has reloaded it.

## Dated deployment and validation records

| Record | Evidence and boundary |
| --- | --- |
| Scorer evaluation tooling | Synthetic corpus, manual script and Desktop view. [Guide](validation/SCORER_EVAL.md) |
| Rubric wording campaign, 2026-10-21 | Four wordings (#72, #75, both, master) on corpus `2026-10-20`; gating scorer Nace `drex-v2.0`, two repeats; label agreement only, no quality, cost or savings claim. [Results](validation/SCORER_EVAL.md#2026-10-21-rubric-wording-campaign-issues-72-and-75) |
| Prior operator handoff | Iris/Windows rollout, recovery paths, process-reload caveats and test results recorded at their original revisions; [archive](handoff-snapshot-2026-10-07.md) |
| Iris use cases, 2026-10-03 | Completed individual Codex/Go requests and request-field observations; [report](reviews/live-iris-use-cases-20261003.md) |
| Local scorer trial, 2026-10-05 | Kev 0.8B/4B synthetic-label agreement and cold/warm behavior; [report](reviews/local-scorer-benchmark-20261005T090911Z.md) |
| Model compatibility | Exact route registry, vendor references and limits of local/live evidence; [matrix](MODEL_COMPATIBILITY.md) |

No fresh inspection of Iris, Windows's installed plugin, the gateway or Desktop was performed for this documentation refresh. Use the archive's deployment/recovery notes as context, then inspect the actual serving host before asserting that its state is current.

2026-10-22 host change (operator-requested): the operator's Windows Desktop source checkout, which the installed Python payload and the linked Desktop extension both point to, was moved from an old v0.2.0 working copy to `origin/master` at `6b0f2fc` (plugin version 0.4.0). Its earlier local edits were already contained in `master` and were kept as a stash and a backup branch in that checkout. After the move, that checkout's `run_tests.ps1` passed (1231) and `run_lint.ps1` passed. Not verified: the running Desktop and agent were not reloaded or inspected, so the extension and the plugin payload in the running processes may still be the old version until they are reloaded.

2026-11-17 host change (operator-requested): on Oracle, the installed plugin checkout at `/var/lib/hermes-agent/.hermes/plugins/hermes-adaptive-effort` was fast-forwarded from `4a23b79` to `b607a595` (tag `v0.6.0`, `plugin.yaml` version `0.6.0`) with `git fetch origin --prune` and `git pull --ff-only origin master`. The tree was clean before and after, and the new payload files (`ollama_client.py`, `cache_stats.py`, `i18n_text.py`, `locales/fr.yaml`) are present. Per the operator's instruction the gateway service was NOT restarted: the running process still holds the previous code in memory until it is reloaded, and no live behaviour of 0.6.0 was verified on that host. No config, key or host service was changed.

2026-11-24 source and validation record (no host change): the optional `opencode_go` decision scorer is implemented in `opencode_go_client.py` (`OpenCodeGoClient`) and registered in `scorers.py` and `plugin.yaml`. It POSTs the plugin's shared System One rubric to the fixed `https://opencode.ai/inference/go/systemone/v1/systemone` endpoint with a named `hermes-adaptive-effort/<version>` User-Agent and no `x-opencode-session` header; a generic `Python-urllib` User-Agent was rejected by Cloudflare with HTTP 403 code 1010. The credential is `OPENCODE_GO_API_KEY` (legacy `OPENCODE_API_KEY` fallback) resolved through secret scope then environment, an empty `scorer_model` defaults to `jev-1.14` (other known IDs `gemini-decision-1`, `gpt-6-luna-decision`), and the provider default timeout is 3 s. It is fail-open like every adapter, has no fallback to Jev, and mode remains `off` by default. The full Python suite passed 1732 tests and Ruff was clean before this documentation-only change; no Python was edited here. A 2026-11-24 live probe by the operator validated all three known decision models against the plugin's exact rubric, returning finite 0..2 scores and correct named choices. Limits: one call per model (single-call observations), not an A/B measurement; cost, answer quality, cache behaviour and route-specific effort vocabulary were not measured, and no host was reloaded or inspected. No commit, push, tag, pull request, release or deployment was made.

2026-12-12 verification record (read-only, no host change): the plugin's network-free suite and lint were run against a fresh checkout of Hermes v1.0.2 (published 2026-12-11; annotated tag object `1b2bfa83bc7b66bfeafaacacaf711e560df19ee6`, tested commit `750c82d8c6ea29fe0d431cd71d4baef86692eb64`, `git describe --tags --always` = `v1.0.2`) placed in a temporary directory with `HERMES_SOURCE_ROOT` pointing at it and `agent/reasoning_effort.py` present. `.\scripts\run_tests.ps1 -q` exited 0 with `1755 passed in 55.07s` and no skips (non-blocking scratch `--basetemp` fallback warning); `.\scripts\run_lint.ps1` exited 0 with `All checks passed!`. The weekly `Hermes master canary` (run `47908302044`, 2026-12-07) is green against Hermes `master` but is non-blocking and predates v1.0.2, so it is context, not proof for v1.0.2. Limits: no real scorer call, Desktop and TUI rendering not verified, one OS (Windows) and one Python version (3.12.10 in the test venv) tested, no local Hermes installation or host modified (nothing installed, restarted or reconfigured). This checks the plugin's own suite against that single revision; it is not a compatibility statement about other Hermes versions or platforms.

## Features published in v0.3.0

Route-specific named effort choices keep numeric `0..2` scoring for unknown vocabularies and `/hae probe`. Jev, OpenAI Decisions, Cloudflare and both custom formats have strict named-choice request/response contracts; OpenRouter/custom Chat Completions require exactly `{"effort":"<allowed level>"}`. Named values outside the route list fail open without a second scorer call. Status and Desktop decision events use schema v2 with decision type, allowed choices and cache behavior; the Desktop reader accepts both v1 and v2 during transition.

The native Anthropic path is limited to exact registered models on HTTPS `api.anthropic.com`. For the five per-message IDs, it merges Anthropic's dated beta into an already-exposed `anthropic-beta` header and replays effort markers before matching user turns while leaving top-level effort unchanged. The marker registry retains levels and hashed positions only. Without the header, `auto` pins per route and `always` uses top-level effort with a visible cache-reset caveat. Compression, missing anchors, manual initial-setting changes, reset/eviction and errors invalidate continuity. Local tests cover generated payloads; live API acceptance, cache effects, cost and response quality remain unmeasured.

The Desktop identity fix matches the chip and REST lookup to the stored conversation ID (middleware's `agent.session_id`), not the SDK's temporary `focusedSessionId`, with owner-scoped `session.info` mappings for rotations. Native selector writes use the runtime ID and require an acknowledgment confirming ownership, model, effort and conversation; a canonical gateway policy snapshot may omit `stored_session_id` when marked `desktop_protocol: hermes-gateway-v1` and the envelope `session_id` equals both the verified runtime session ID and the stored conversation ID (see [Contracts](CONTRACTS.md#desktop-events-and-selector-synchronization)). Events add `conversation_id` and retain the historically mislabeled `runtime_session_id` alias for compatibility. Hosts need the Desktop extension reloaded; already-running agent processes can keep sending the older event shape.

The per-conversation history journal stores prompt-free metadata for applied effort changes under the Hermes profile and clears one conversation on explicit reset. No live scorer or cache benchmark was run; the cache label is route evidence, not a measured savings claim.

The live model validation plan (`docs/plans/live-model-effort-validation.md`), runner/probe scripts and campaign reports under `docs/validation/runs/` are published with v0.3.0. The 2026-10-07 [campaign report](validation/runs/live-20261007/report.md) records a partially executed Codex campaign with deterministic local classifier scores: only `gpt-6.1-sol` has complete `low/medium/high` evidence; other Codex models are partial or unproven, and OpenRouter/Go generation cases were blocked before send. Paid calls were not repeated after the final probe hardening. This is neither a live scorer evaluation nor exhaustive compatibility proof.

Release verification for v0.3.0 reran the Python suite, the Node Desktop scenarios and Ruff locally, then required the GitHub CI matrix and Security checks before merge. No new paid model call was made for the release. Deployment to Iris and the Hermes catalog submission are outside this release. The catalog entry was later submitted for review as [NousResearch/hermes-agent#135532](https://github.com/NousResearch/hermes-agent/pull/135532) on 2026-10-09, pinned to `master` commit `0998a08` (plugin payload identical to v0.3.1) with `requires_hermes: ">=0.21.6"`, and merged on 2026-10-10.

On 2026-10-20 release v0.4.0 was tagged at `c84f138` (the release merge `16e63df` plus a dev-only Ruff bump) and published as a pre-release. The catalog bump to that pin was submitted as [NousResearch/hermes-agent#142092](https://github.com/NousResearch/hermes-agent/pull/142092). It declares the new `post_api_request` / `api_request_error` hooks, keeps `requires_hermes: ">=0.21.6"` (both hooks exist at the Hermes `v0.21.6` tag), and extends the disclosure for Nace, the opt-in scorer context and the per-route cache verdicts. At that pin, `hermes plugins validate` on a `git archive` export passed with Hermes `v0.22.2+2563`, with warnings only (private core imports, probe-script isolation note), and the catalog validator reported the directory valid. Acceptance is the maintainers' decision.

The Decisions and target-context plans describe implemented source paths. Their live scorer/quality/cost evaluations remain separate work, as recorded in their [design records](README.md#implemented-design-records).

The 2026-10-07 fallback fix has two parts. An ineligible request after a scored primary now reports its own route as `unsupported`, clears the unapplied target, and retains the label for a later eligible request. OpenCode Go `mimo-v2.6-flash` on Chat Completions is now an exact registered route: it injects top-level `reasoning_effort` with low/medium/high when no field exists and reuses the primary's turn decision on fallback. The [dsh-opencode-go maintainer's direct Go probes](https://github.com/Duskriver/dsh-opencode-go/blob/6a834cfda0f4db4e08243b40883eec71abddf655/docs/verification.md#issue-28-mimo-reasoning-controls-2026-10-02) returned HTTP 200 for these three values; OpenCode Go's catalog still declares `reasoning_options = []`. Xiaomi's Responses documentation says all non-`none` values enable the same reasoning behavior. No Hermes live Go request or graded-intensity/cost difference was measured for this plugin.

The 2026-10-14 branch `feat/nace-drex-scorer` adds a sixth scorer, `nace` (Nace Drex, System One on `https://console.nace.ai/v1/systemone`, pinned `drex-v2.0`, `NACE_API_KEY` with legacy `DREX_API_KEY` as fallback, `NACE_BASE_URL` override). Its request/response shapes, including `choice` question support, follow the published `llms-full.txt`. All tests use fake transports. No live Nace call was made, so live acceptance, score quality and cost are unmeasured.

## Operational follow-up

- Ox Alpha / `x-preview-f-free` is a retired route. Keep its earlier rejection observations in historical reports rather than current user-facing warnings. The operator reported on 2026-10-07 that it had been unavailable for at least a month; it is absent from the [current Zen model table](https://opencode.ai/docs/zen/#endpoints). The exact removal date was not independently established.
- Treat provider availability, scorer quality, cache effects and net savings as separate measurements.
- Distinguish route acceptance from reasoning-budget changes and answer quality.
- Validate host compatibility after Hermes updates because effort mapping and some integration paths use lazy internal imports.
- Follow the operator's backup policy for the archived recovery locations; this refresh did not inspect or clean them.

## Maintenance rule

Keep this file focused on source/publication evidence, dated deployments and outstanding operator work. Link to current guides for behavior. Preserve dated findings rather than updating old observations into present-tense claims.
