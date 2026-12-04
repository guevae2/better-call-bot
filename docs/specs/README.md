# Better Call Bot (`BCB`) — Compiled Parent Specification Index

- **Master Spec:** [SPEC.md](file:///home/ed/Dev/better-call-bot/SPEC.md)
- **Approved Architecture Plans:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md) (`v1.0.0`) & [BCB plan - bcb-v1-1-async-bus-fleet-ui-20261204-1646.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-async-bus-fleet-ui-20261204-1646.md) (`v1.1.0`), & [BCB plan - bcb-v1-3-pixel-workshop-20261204-2335.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-3-pixel-workshop-20261204-2335.md) (`v1.3.0`)
- **Current Verified Baseline:** `guevae2/better-call-bot` (`main`, `v1.3.0`, `310/310` `pytest` passing + `7/7` `ui/test.mjs`, `dashboard.html` `289,165 B` / `282.39 KiB`, Python `>=3.12,<3.14`, `uv`, `$0.00/mo` baseline, `0` cloud/auth SDKs, `0` resident daemons)

---

## Compiled Specification Matrix (Phases 1–7)

| Phase | Release | Spec File | Core Modules Delivered | Requirements (P0 / P1 / P2) | Cumulative Test Gate |
| :---: | :---: | :--- | :--- | :---: | :---: |
| **Master** | `v0.1.0`–`v1.0.0` | [`SPEC.md`](file:///home/ed/Dev/better-call-bot/SPEC.md) | System boundaries, locked Option-A architecture, security matrix (`G1`–`G9`) | `4` P0 master (`34` phase reqs) | `116 / 116` |
| **Phase 1** | `v0.1.0` | [`docs/specs/PHASE_1_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md) | `pyproject.toml`, `storage/locking.py`, `action_gate.py`, `spec.py`, `linter.py`, `gates/{dispatch,oracle,judge,stop_policy}.py` | `10` P0, `0` P1, `0` P2 | `34 / 34` |
| **Phase 2** | `v0.2.0` | [`docs/specs/PHASE_2_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md) | `storage/{worktree,bundler}.py`, `workers/{llm_bridge,bug_hunter,security_hunter,project_researcher,recursive_improver}.py`, `scheduler.py`, `cli.py` | `8` P0, `2` P1, `0` P2 | `68 / 68` (`+34`) |
| **Phase 3** | `v0.3.0` | [`docs/specs/PHASE_3_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md) | `mcp_server.py`, `actions.py`, `ui/src/*` -> `static/dashboard.html`, `plugin/better-call-bot/*`, `skills/better-call-bot/SKILL.md` | `6` P0, `2` P1, `0` P2 | `96 / 96` (`+28`) |
| **Phase 4** | `v1.0.0` | [`docs/specs/PHASE_4_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md) | `adapters/{base,ecosystem}.py`, reference `.bots/*.md` (`enabled: false`), `docs/ARCHITECTURE.md`, `.github/workflows/ci.yml` | `5` P0, `1` P1, `1` P2 | `116 / 116` (`+20`; `134/134` at `v1.0.1` `3e97e50`) |
| **Phase 5A** | `v1.1.0-alpha` | [`docs/specs/PHASE_5A_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5A_SPEC.md) | `dispatcher.py`, `adapters/{base,ecosystem}.py` inbox/snapshot extensions, `cli.py` (`--task`, `--from-inbox`), `G10`–`G11` | `6` P0, `1` P1, `0` P2 | `>= 152 / 152` (`+18`) |
| **Phase 5B** | `v1.1.0-beta` | [`docs/specs/PHASE_5B_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5B_SPEC.md) | `gates/github_trigger.py`, `scheduler.py` (`github-pr`, `github-inbox`, `antigravity-sidecar`, `windows-task`), `watcher.py`, `dispatcher.py` (`handler`/`runner`), `cli.py` (`--from-github-event`, `bcb watch`), `G12` | `4` P0, `1` P1, `0` P2 | `>= 184 / 184` (`+26`) |
| **Phase 5C** | `v1.1.0` | [`docs/specs/PHASE_5C_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5C_SPEC.md) | `stop_policy.py` (`VALID_BOT_STAGES`), `actions.py` + `mcp_server.py` (`upsert_bot`, `update_repo_config`), animated `ui/src/*` -> `static/dashboard.html`, `G13`, `1.1.0` bump | `5` P0, `1` P1, `0` P2 | `>= 178 / 178` (`+14`; `221/221` at `dc5e1aa`) |
| **Phase 5D** | `v1.1.1` | [`docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md) | `scheduler.py` (`agent_permissions`, `--tz`, `--all-repos`, `--install`), `watcher.py` (decoupled `304`, zero-write `--dry-run`, `run_watch_all_repos()`, `--title=`, `agentapi` fallback), `cli.py` (`bcb watch --all-repos`, `bcb doctor` sidecar checks), `G14` | `5` P0, `3` P1, `0` P2 | `250 / 250` (`+29` @ `7de0175`) |
| **Phase 6** | `v1.2.0` | [`docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md) | `watcher.py` (`wake-thread.json`, `get-conversation-metadata` probe, `send-message` rolling append, rotation caps, `--reset-thread`), `scheduler.py` + `cli.py` (`--thread-mode`, `wake_thread` diagnostics), `G15` | `5` P0, `3` P1, `0` P2 | `291 / 291` (`+41` @ `ce94a36`) |
| **Phase 7** | `v1.3.0` | [`docs/specs/PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md) | `ui/src/workshop/*` (`320×180` dimetric `<canvas>`, `6` clickable stations + `stuck_alarm`, `5` `16×20` 1-byte RLE sprites, `8-slot` ring `7.84 px` min sep, `2,400 ms` corridor smoothstep, `12`/`60`/`0%` `rAF` gating, `DARK`/`LIGHT` palettes), `actions.py` (`last_updated`, `last_title`, `blocked_reason`), `ui/build.mjs` (`<= 320 KiB` + nested scan), `ui/test.mjs` | `6` P0, `3` P1, `0` P2 | `310 / 310` (`+19` + `7/7` `ui/test.mjs`) |

---

## Per-Phase Architecture Summaries

### Phase 1 (`v0.1.0`) — Standalone Core, Atomic Locks, `ActionVerdict` & 3-Gate Engine
- **Spec:** [`docs/specs/PHASE_1_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md)
- **Key Contracts:** Cross-platform `AtomicFileLock` (`fcntl.flock` + `win32` `msvcrt.locking` seek-0 + `(pid, process_start_time)` leases); single-authority `ActionVerdict` resolved via `--mode` > `BCB_MODE` > `.bcb/config.yaml` > `.bots/*.md`; Gate 1 `< 100 ms` `TriggerHash` skip + 3-way classifier; Gate 2A `S_test` binary multiplier + G4 pre-existing test-assertion immutability lock; Gate 2B `< 50 ms` `Q = S_test * (0.40*S_strength + 0.20*(1 - S_blast) + 0.25*S_sev + 0.15*S_diff)` (`>= 0.75`); Gate 3 `Sig_failure` normalized 2-strike `STUCK` lock.
- **Entry / Exit Gate:** Zero `google-cloud-*` or `google.auth` imports; **`34/34`** `pytest` tests passing (`test_locking_and_leases.py`, `test_spec_and_action_gate.py`, `test_gates_pipeline.py`).

### Phase 2 (`v0.2.0`) — Locked Worktree Sandboxes, 4 Core Workers, `$0` Schedulers & CLI
- **Spec:** [`docs/specs/PHASE_2_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md)
- **Key Contracts:** Locked `.bcb/worktrees/<task-id>` sandboxes with isolated `TMPDIR`/cache env vars and SHA-256 deterministic ephemeral ports (`3100..3199`); non-destructive upstream-first `git apply --check --3way` tagging (`CLEAN` / `NEEDS_REBASE`); `.bot-proposals/<id>/` bundles binding `patch_sha256` to observed `oracle.json`; loopback-only `local_http` (`127.0.0.1` / `::1`) + `official_api` + `ide` (`mode: semi` only); 4 core role workers (`bug_hunter`, `security_hunter`, `project_researcher`, `recursive_improver`); `$0` scheduler renderers; full `bcb` CLI parity.
- **Entry / Exit Gate:** Phase 1 green -> primary working tree `100%` clean across `mode: auto` runs -> **`68/68`** cumulative tests passing (`test_worktree_and_rebase.py`, `test_workers_and_cli.py`).

### Phase 3 (`v0.3.0`) — Native Antigravity MCP App UI, Plugin Bundle & Skill
- **Spec:** [`docs/specs/PHASE_3_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md)
- **Key Contracts:** `stdio`-only `bcb-mcp` server exposing `1` model-visible tool (`open_bcb_dashboard({})`, `<= 512 B` fallback, `aux_pane` + `global` entrypoints); `ui://bcb/dashboard.html` (`< 250 KiB`, zero Node runtime, omitted `_meta.ui.csp` -> `default-src 'none'`, `0` `innerHTML`); `APP_ONLY` tokenized mutations (`300 s` single-use `approval_id`); `MERGE_READY` gated on matching `patch_sha256` & `ActionVerdict`; strict 10-key `plugin.json`.
- **Entry / Exit Gate:** Phase 2 green -> `node ui/build.mjs --check` SHA-256 parity -> **`96/96`** cumulative tests passing (`test_mcp_app_and_plugin.py`).

### Phase 4 (`v1.0.0`) — Optional `GoogleEcosystemAdapter` & `v1.0.0` Release Gate
- **Spec:** [`docs/specs/PHASE_4_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md)
- **Key Contracts:** `WorkspaceAdapter` `Protocol` with default `StandaloneAdapter` (`0` ecosystem files needed) and auto-detected `GoogleEcosystemAdapter` (`projects.json` multi-repo merge, linted `status: draft` `inbox/` publishing, user-confirmed `notebook-mcp-proxy` `stdio` staging); frozen 9-tool `ecosystem-hub-mcp` invariant; disabled-by-default reference `.bots/*.md` manifests; `.github/workflows/ci.yml`.
- **Entry / Exit Gate:** Phase 3 green -> `0` `google.auth` imports, `ecosystem-hub-mcp` untouched -> **`116/116`** initial tests passing (`test_ecosystem_adapter.py`; **`134/134`** cumulative at `v1.0.1` `3e97e50` baseline).

### Phase 5A (`v1.1.0-alpha`) — Async Inbox Dispatcher, Single-Claim CAS Lock & `snapshot.md` Loop-Back
- **Spec:** [`docs/specs/PHASE_5A_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5A_SPEC.md)
- **Key Contracts:** Addressed task schema requiring both `status: approved` and `target_bot` (human/IDE plans without `target_bot` untouched); `ActionVerdict` envelope immutability (`G10` "Override Goal, Never Envelope") over `--task` & `--from-inbox`; 2-layer local `AtomicFileLock` + non-force Git fast-forward CAS single-claim lock (`G11`); `inbox/old/` receipt transitions (`claimed` -> `completed | quarantined | stuck`); loop-safe `snapshot.md` (`<= 1,500 B` section / `<= 16,384 B` total, `bot_execution_id` + `X-Bot-Execution-ID` Gate 1 drop).
- **Entry / Exit Gate:** `v1.0.1` (`3e97e50`, `134/134`) green -> **`>= 18`** new tests in `test_inbox_dispatcher.py` -> **`>= 152/152`** cumulative tests passing.

### Phase 5B (`v1.1.0-beta`) — GitHub Issue / PR Trigger Gate, `watcher.py` & Workflow Renderer
- **Spec:** [`docs/specs/PHASE_5B_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5B_SPEC.md)
- **Key Contracts:** Hardened `github-pr` & `github-inbox` templates (`0` `pull_request_target`, `0` `${{ ... }}` shell interpolation) plus `antigravity-sidecar` & `windows-task` renderers; dual-layer YAML + Python `gates/github_trigger.py` enforcement (`OWNER`/`COLLABORATOR`, `fork == False`, non-bot actor — `G12`); `/bcb <bot>` & `bcb:run` / `bcb:<bot>` routing; `<untrusted_github_event>` framing + secret redaction + `.github/`/`.bcb/`/`.git/`/`.env*`/`secrets/` `forbidden_paths` lock; `watcher.py` ETag `304` private-hub polling & Mode 2 opt-in `agentapi` pointer wake; shared `inbox/` `handler`/`runner` contract; Draft PR delivery (`0` auto-merge).
- **Entry / Exit Gate:** Phase 5A (`158/158`) green -> **`>= 14`** new tests in `test_github_pr_trigger.py` + **`>= 12`** in `test_watcher_and_agentapi.py` -> **`>= 184/184`** cumulative tests passing.

### Phase 5C (`v1.1.0` Release) — Stage Telemetry, Animated Fleet UI & Zero-Secret Configuration
- **Spec:** [`docs/specs/PHASE_5C_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5C_SPEC.md)
- **Key Contracts:** `VALID_BOT_STAGES` + `120 s` dead-lease auto-heal; pure CSS/SVG 6-node Fleet progress track (`prefers-reduced-motion`) + conditional active-only `4 s` polling within `dashboard.html <= 245,760 B` (`240 KiB` soft / `< 250 KiB` hard); exact `7`-tool MCP lock via `app_preview_action` optional `payload` (`upsert_bot` & `update_repo_config`); TOCTOU `prior_manifest_sha256` + `.bcb/spec-history/old/` archiving + `300 s` `approval_id` + zero-secret UI (`G13`); `1.1.0` release parity.
- **Entry / Exit Gate:** Phase 5B (`>= 164`) green -> **`>= 14`** new tests in `test_fleet_ui_and_settings.py`, `node ui/build.mjs --check`, `npm --prefix ui run typecheck`, `uv sync --python 3.12 --locked --check`, `bcb doctor --repo .` -> **`221/221`** cumulative tests passing (`dc5e1aa`).

### Phase 5D (`v1.1.1` Release) — Antigravity Sidecar, Multi-Repo Watch & `agentapi` Wake Hardening
- **Spec:** [`docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md)
- **Key Contracts:** Single global `--all-repos` default (`A1`), strict read-only review `agent_permissions` (`workspace_uris` + zero-wildcard `access_grants` per `A2`) + validated IANA `--tz`, decoupled remote `304` vs. local `.bot-proposals/` + inbox scans, zero-disk-mutation `--dry-run`, `[agentapi, "new-conversation", "--title=...", "--", "...repo=..."]` + fallback discovery, safe non-enabling `--install` (`old/` backup, never edits `config.json` — `G14`), read-only `bcb doctor` sidecar inspection, and live smoke test verified (`7de0175`).
- **Entry / Exit Gate:** `v1.1.0` (`dc5e1aa`, `221/221`) green -> **`+29`** tests in `test_watcher_and_agentapi.py` + `1.1.1` parity -> **`250/250`** cumulative tests passing (`7de0175`).

### Phase 6 (`v1.2.0` Release) — Single Rolling Conversation Per Repo
- **Spec:** [`docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md)
- **Key Contracts:** Per-repo atomic `<repo>/.bcb/wake-thread.json` + `.bcb/wake-thread-history.jsonl` archive; defensive `conversation_id` parsing (`extract_conversation_id()`); pre-append `agentapi get-conversation-metadata` liveness probe; `agentapi send-message` rolling append with `<= 1` fallback retry to `new-conversation`; configurable rotation caps (`max_thread_turns=20`, `max_thread_age_days=14`), `--thread-mode {rolling,fresh}`, `--reset-thread`, zero-write `--dry-run` preview, and `wake_thread` diagnostics (`G15`).
- **Entry / Exit Gate:** `v1.1.1` (`7de0175`, `250/250`) green -> `+41` tests & hardening across `test_rolling_thread_wake.py` + `1.2.0` parity -> **`291/291`** cumulative tests passing (`ce94a36`).

### Phase 7 (`v1.3.0` Release) — 2D Dimetric Pixel-Art Workshop
- **Spec:** [`docs/specs/PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md)
- **Key Contracts:** 4th `Workshop` tab hosting a `320×180` logical dimetric (`2:1`, `S ∈ {1, 2, 3}`, `7×7` floor) pixel-art `<canvas>`; `6` clickable stations + non-clickable `stuck_alarm` visual beacon rendered in strict 3-pass Z-order; `5` compact `16×20` role sprites encoded via zero-length-safe 1-byte RLE (`<= 4,096 B`); `7.84 px`-minimum-separation `8-slot` crowd ring clamped to `[0.45, 6.25]` with `2,400 ms` corridor smoothstep walks; adaptive `rAF` gating (`60 fps` transit / `12 fps` idle / `0%` hidden or static); `DARK_PALETTE` + `LIGHT_PALETTE`; read-only `actions.py` additive fields (`last_updated`, `last_title`, `blocked_reason`, still `7` MCP tools); recursive `ui/build.mjs` scan with `<= 320 KiB` (`327,680 B`) bundle ceiling (`305 KiB` warn).
- **Entry / Exit Gate:** `v1.2.0` (`ce94a36`, `291/291`) green -> **`+19`** `pytest` tests in `tests/test_workshop_ui.py` + `7/7` `node ui/test.mjs` + `dashboard.html` (`289,165 B` / `282.39 KiB`) + 2-cycle `/deep-solver` audit (`CLEAN`) + headless Chrome Dark/Light verified -> **`310/310`** cumulative tests passing.

---

## Verification Command Cheatsheet

```bash
# Phase 1 (v0.1.0)
uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py -v

# Phase 2 (v0.2.0, cumulative)
uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py tests/test_worktree_and_rebase.py tests/test_workers_and_cli.py -v

# Phase 3 (v0.3.0, cumulative)
node ui/build.mjs --check && uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py tests/test_worktree_and_rebase.py tests/test_workers_and_cli.py tests/test_mcp_app_and_plugin.py -v

# Phase 4 / v1.0.1 Baseline (3e97e50, 134/134)
node ui/build.mjs --check && uv run --python 3.12 pytest -v

# Phase 5A (v1.1.0-alpha, >= 152 cumulative)
uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -v && uv run --python 3.12 pytest -v

# Phase 5B (v1.1.0-beta, >= 164 cumulative)
uv run --python 3.12 pytest tests/test_github_pr_trigger.py -v && uv run --python 3.12 pytest -v

# Phase 5C / v1.1.0 Release Gate (221/221 @ dc5e1aa)
npm --prefix ui run typecheck && node ui/build.mjs --check && uv sync --python 3.12 --locked --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .

# Phase 5D / v1.1.1 Release Gate (250/250 @ 7de0175)
uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -v && npm --prefix ui run typecheck && node ui/build.mjs --check && uv sync --python 3.12 --locked --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .

# Phase 6 / v1.2.0 Release Gate (291/291 @ ce94a36)
uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -v && npm --prefix ui run typecheck && node ui/build.mjs --check && uv sync --python 3.12 --locked --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .

# Phase 7 / v1.3.0 Release Gate (310/310 + 7/7 ui/test.mjs)
node ui/test.mjs && npm --prefix ui run typecheck && node ui/build.mjs --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .
```
