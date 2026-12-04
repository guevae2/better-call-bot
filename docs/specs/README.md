# Better Call Bot (`BCB`) — Compiled Parent Specification Index

- **Master Spec:** [SPEC.md](file:///home/ed/Dev/better-call-bot/SPEC.md)
- **Approved Architecture Plan:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)
- **Target Baseline:** `guevae2/better-call-bot` (`main` at `a09e49a`, Python `>=3.12,<3.14`, `uv`, `$0.00/mo` baseline, `0` cloud/auth SDKs, `0` resident daemons)

---

## Compiled Specification Matrix (Phases 1–4)

| Phase | Release | Spec File | Core Modules Delivered | Requirements (P0 / P1 / P2) | Cumulative Test Gate |
| :---: | :---: | :--- | :--- | :---: | :---: |
| **Master** | `v0.1.0`–`v1.0.0` | [`SPEC.md`](file:///home/ed/Dev/better-call-bot/SPEC.md) | System boundaries, locked Option-A architecture, security matrix (`G1`–`G9`) | `4` P0 master (`34` phase reqs) | `116 / 116` |
| **Phase 1** | `v0.1.0` | [`docs/specs/PHASE_1_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md) | `pyproject.toml`, `storage/locking.py`, `action_gate.py`, `spec.py`, `linter.py`, `gates/{dispatch,oracle,judge,stop_policy}.py` | `10` P0, `0` P1, `0` P2 | `34 / 34` |
| **Phase 2** | `v0.2.0` | [`docs/specs/PHASE_2_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md) | `storage/{worktree,bundler}.py`, `workers/{llm_bridge,bug_hunter,security_hunter,project_researcher,recursive_improver}.py`, `scheduler.py`, `cli.py` | `8` P0, `2` P1, `0` P2 | `68 / 68` (`+34`) |
| **Phase 3** | `v0.3.0` | [`docs/specs/PHASE_3_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md) | `mcp_server.py`, `actions.py`, `ui/src/*` -> `static/dashboard.html`, `plugin/better-call-bot/*`, `skills/better-call-bot/SKILL.md` | `6` P0, `2` P1, `0` P2 | `96 / 96` (`+28`) |
| **Phase 4** | `v1.0.0` | [`docs/specs/PHASE_4_SPEC.md`](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md) | `adapters/{base,ecosystem}.py`, reference `.bots/*.md` (`enabled: false`), `docs/ARCHITECTURE.md`, `.github/workflows/ci.yml` | `5` P0, `1` P1, `1` P2 | `116 / 116` (`+20`) |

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
- **Entry / Exit Gate:** Phase 3 green -> `0` `google.auth` imports, `ecosystem-hub-mcp` untouched -> **`116/116`** total tests passing (`test_ecosystem_adapter.py`).

---

## Verification Command Cheatsheet

```bash
# Phase 1 (v0.1.0)
uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py -v

# Phase 2 (v0.2.0, cumulative)
uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py tests/test_worktree_and_rebase.py tests/test_workers_and_cli.py -v

# Phase 3 (v0.3.0, cumulative)
node ui/build.mjs --check && uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py tests/test_worktree_and_rebase.py tests/test_workers_and_cli.py tests/test_mcp_app_and_plugin.py -v

# Phase 4 / Full CI Gate (v1.0.0)
node ui/build.mjs --check && uv run --python 3.12 pytest -v
```
