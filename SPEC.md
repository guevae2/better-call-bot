# Better Call Bot (`BCB`) — Master Architecture & Phased Specification

- **Status:** Approved Architecture (`bcb-v1-architecture-20261204-1043.md`) — Phased Spec Ready (`v0.1.0` -> `v1.0.0`)
- **Target Baseline:** `guevae2/better-call-bot` (`main` at `a09e49a`, `tag: BCB`, `$0` standalone repository)
- **Source Plan:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)
- **Compiled Spec Index:** [docs/specs/README.md](file:///home/ed/Dev/better-call-bot/docs/specs/README.md)
- **Phase Specifications:**
  - Phase 1 (`v0.1.0`): [PHASE_1_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md)
  - Phase 2 (`v0.2.0`): [PHASE_2_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md)
  - Phase 3 (`v0.3.0`): [PHASE_3_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md)
  - Phase 4 (`v1.0.0`): [PHASE_4_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md)

---

## 1. Assumptions

- Host runs Python `>=3.12,<3.14` managed by `uv`, Git `>=2.35`, and (for Phase 3) Antigravity IDE/Desktop with `SEP-1865` MCP Apps (`ui://` resources and `com.google.antigravity/ui` entrypoints).
- Runtime dependencies are restricted to `fastmcp>=2.12.0` and `pyyaml>=6.0`, with **`0` `google-cloud-*` or `google-auth` imports**, **`0` resident daemons**, **`0` open TCP ports**, and **`0` end-user Node.js runtime requirements** (`static/dashboard.html` is pre-built).
- Baseline compute costs **`$0.00/month`** using loopback `local_http` (`127.0.0.1` / `::1`, e.g., `llama.cpp` or Ollama), `ide` delegation (`mode: semi` only), or optional user-supplied `official_api` / GitHub Actions runners (`cost_cap_usd <= 2.00`).
- Optional `GoogleEcosystemAdapter` activates only when `.ecosystem.json`, `~/.config/google-ecosystem/projects.json`, or `--adapter ecosystem` is present, leaving `ecosystem-hub-mcp` frozen at its 9-tool surface.

---

## 2. Context & Scope

### Problem
1. Unattended repo bots without deterministic pre-filters, single-authority mode enforcement, and loop breakers burn quota on unchanged commits, rewrite existing tests to fake green passes, or corrupt shared state across concurrent runs.
2. Existing ecosystem tooling lacks a standalone Git worktree worker engine with local `.bot-proposals/` Morning Review bundles and terminal CLI parity.

### Outcome
- `better-call-bot` operates standalone on any Git repository with dual execution modes (`mode: semi` co-pilot staging vs. `mode: auto` locked `git worktree` sandboxes), deterministic 3-gate governance (`< 100 ms` Gate 1 skip, `< 50 ms` Gate 2 `Q >= 0.75` scoring with test immutability, 2-strike Gate 3 `STUCK` lock), and 2-minute Morning Review via Antigravity MCP App (`ui://bcb/dashboard.html`) or `bcb review` CLI (`116/116` total `pytest` tests across Phases 1–4).

### Tech Stack & Locked Decisions

| Dimension | Locked Option-A Choice | Details |
| :--- | :--- | :--- |
| **State Store** | Atomic JSON/JSONL | `.bcb/{bot-ledger,live-state,approval-tokens,leases}.json` + `audit.jsonl` via `AtomicFileLock` (`fcntl.flock` / `msvcrt.locking` seek-0 + PID leases + `os.fsync`/`os.replace`). |
| **Mode Authority** | 4-Tier Precedence + `ActionVerdict` | `--mode` CLI > `BCB_MODE` env > `.bcb/config.yaml` > `.bots/*.md`, frozen into one immutable `ActionVerdict`. |
| **Gate 2 Judge** | Deterministic `Q in [0.0, 1.0]` (`< 50 ms`) | `Q = S_test * (0.40*S_strength + 0.20*(1 - S_blast) + 0.25*S_sev + 0.15*S_diff)`; opt-in borderline critique only on `0.70 <= Q < 0.80`; threshold `Q >= 0.75`. |
| **Delivery & Rebase** | Local `.bot-proposals/` + Non-Destructive Check | Default `delivery: local_bundle`; `git apply --check --3way` badges `CLEAN` / `NEEDS_REBASE` without rewriting overnight commits; Draft PR push requires explicit opt-in/confirmation. |
| **UI & Adapter** | `ui://bcb/dashboard.html` + `WorkspaceAdapter` | Single-file `< 250 KiB` bundle (omitted `_meta.ui.csp` -> `default-src 'none'`, `0` `innerHTML`); optional `GoogleEcosystemAdapter`. |

### In-Scope vs. Out-of-Scope
- **In-Scope:** Phases 1–4 as specified in [PHASE_1_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md), [PHASE_2_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md), [PHASE_3_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md), and [PHASE_4_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md).
- **Out-of-Scope:** 24/7 Colab/interactive cloud notebook daemons, consumer browser/IDE OAuth credential scraping, direct `main` commits, destructive deletions (`unlink`/`rmtree` outside temp worktrees), modifying `ecosystem-hub-mcp`'s 9 tools, or importing cloud/auth SDKs.

---

## 3. Flows

1. **Ingestion & `ActionVerdict` (Phase 1):** `spec.py` loads `.bots/<name>.md` + `.bcb/config.yaml`, resolves mode via 4-tier hierarchy, enforces ToS/loopback/tool rules, and `action_gate.py` emits immutable `ActionVerdict`. *Branch:* Mismatched dispatch flags or forbidden tools/paths fail closed immediately.
2. **Gate 1 & Gate 3 Pre-Filter (Phase 1):** `stop_policy.py` checks `enabled`, `cooldown_seconds >= 60`, daily/hourly caps, and `STUCK` status; `dispatch.py` checks `X-Bot-Execution-ID` and `TriggerHash`. *Branch:* Unchanged `TriggerHash` or `IGNORE` signal exits in `< 100 ms` with `0` inference calls.
3. **Sandboxed Worker & Gate 2 (Phase 2):** `mode: semi` asserts `git status --porcelain` unchanged and writes to `.bcb/approval-queue/` (or `inbox/`). `mode: auto` provisions locked `.bcb/worktrees/<task-id>` (`TMPDIR`/cache/port `3100..3199` isolated), runs role worker, verifies Gate 2A (`S_test`, G4 test immutability, `linter.py`, `0` deletes) and Gate 2B (`Q >= 0.75`), and writes `.bot-proposals/<id>/`. *Branch:* 2 consecutive matching `Sig_failure` hashes trip `STUCK`.
4. **Morning Review UI / CLI & Ecosystem Bridge (Phases 3–4):** Operator reviews ranked `MERGE_READY` bundles via `open_bcb_dashboard({})` or `bcb review`, confirming 2-step `approval_id` (`TTL 300 s`) for Apply (`git am --3way`), Draft PR, Revise, or Dismiss (`old/`). When `.ecosystem.json` or `projects.json` exists, `GoogleEcosystemAdapter` aggregates multi-repo queues and handles `inbox/` + user-confirmed `notebook-mcp-proxy` staging.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-BCB-01` | **P0** | `[Phase 1]` System MUST deliver `pyproject.toml`, `storage/locking.py`, `action_gate.py`, `spec.py`, `linter.py`, and Gates 1–3 (`dispatch.py`, `oracle.py`, `judge.py`, `stop_policy.py`) satisfying `FR-P1-01`..`FR-P1-10`. | All `34/34` Phase 1 tests pass in `test_locking_and_leases.py`, `test_spec_and_action_gate.py`, and `test_gates_pipeline.py`. |
| `FR-BCB-02` | **P0** | `[Phase 2]` System MUST deliver locked `storage/worktree.py`, `storage/bundler.py`, `workers/llm_bridge.py`, 4 role workers (`bug_hunter`, `security_hunter`, `project_researcher`, `recursive_improver`), `scheduler.py`, and `cli.py` satisfying `FR-P2-01`..`FR-P2-10`. | All `+34` Phase 2 tests (`68/68` cumulative) pass in `test_worktree_and_rebase.py` and `test_workers_and_cli.py`. |
| `FR-BCB-03` | **P0** | `[Phase 3]` System MUST deliver `mcp_server.py`, `actions.py`, pre-built `static/dashboard.html` (`< 250 KiB`, omitted `_meta.ui.csp`, `0` `innerHTML`), 10-key `plugin/better-call-bot/`, and `skills/better-call-bot/SKILL.md` satisfying `FR-P3-01`..`FR-P3-08`. | All `+28` Phase 3 tests (`96/96` cumulative) pass in `test_mcp_app_and_plugin.py` and `node ui/build.mjs --check` exits `0`. |
| `FR-BCB-04` | **P0** | `[Phase 4]` System MUST deliver `adapters/base.py` (`StandaloneAdapter`), `adapters/ecosystem.py` (`GoogleEcosystemAdapter`), reference `.bots/*.md`, `docs/ARCHITECTURE.md`, and `.github/workflows/ci.yml` satisfying `FR-P4-01`..`FR-P4-07`. | All `+20` Phase 4 tests (`116/116` total) pass in `test_ecosystem_adapter.py` with `0` `google.auth` imports and untouched 9-tool hub. |

---

## 5. Technical Contracts

- **Directory Layout:** `src/better_call_bot/{action_gate.py,spec.py,linter.py,cli.py,scheduler.py,mcp_server.py,actions.py}`, `storage/{locking,worktree,bundler}.py`, `gates/{dispatch,oracle,judge,stop_policy}.py`, `workers/{llm_bridge,bug_hunter,security_hunter,project_researcher,recursive_improver}.py`, `adapters/{base,ecosystem}.py`, `static/dashboard.html`, `plugin/better-call-bot/`, `ui/src/`, `skills/better-call-bot/`.
- **State Store (`.bcb/` & `${PLUGIN_DATA}/`):** `bot-ledger.json`, `live-state.json`, `approval-tokens.json`, `leases.json`, `audit.jsonl`, `worktrees/<task-id>/`, `quarantine/<task-id>/`, `approval-queue/`.
- **Proposal Store (`.bot-proposals/<id>/`):** `state-packet.v1.json`, `patch.diff`, `oracle.json`, `judge.json`, `summary.md`, plus `applied/` and `old/` subdirectories.
- **Security Matrix (`G1`–`G9`):** G1 primary tree isolation, G2 `APP_ONLY` + `300 s` `approval_id`, G3 `default-src 'none'` CSP & `0` `innerHTML`, G4 SHA-256 test-immutability lock, G5 2-strike `Sig_failure` `STUCK` & spend caps, G6 `realpath` & `shell=False` `--`, G7 `linter.py` & `old/` zero-delete, G8 SSRF & loopback-only `local_http`, G9 Colab/notebook-tunnel & OAuth-scrape ToS blocks.

---

## 6. Non-Functional Requirements

| Category | Quantified Target |
| :--- | :--- |
| **Latency** | Gate 1 `TriggerHash` skip `< 100 ms` (`0` LLM calls); Gate 2 deterministic `Q` score `< 50 ms` (`0` extra tokens); MCP `stdio` startup `<= 1,000 ms`. |
| **Size & Network Caps** | `static/dashboard.html` `< 250 KiB`; `open_bcb_dashboard` text `<= 512 B`; `local_http` timeout `<= 60 s` & response `<= 512 KiB`; note cap `<= 204,800 B`; audit query `<= 200` rows. |
| **Limits & Concurrency** | `cooldown_seconds >= 60`; `max_retries <= 2`; `max_turns <= 15`; `cost_cap_usd <= 2.00`; `watchdog <= 1800 s`; `approval_id` TTL `= 300 s`; max `4` concurrent UI server calls. |
| **Footprint & Cost** | `$0.00/month` baseline; `0` resident daemons; `0` open TCP ports; `0` GCP/Auth SDK dependencies; `116/116` automated tests. |

---

## 7. Failure Modes & Rollback

- **Concrete Failure Handling:** Specified per subsystem in Section 7 of `PHASE_1_SPEC.md` through `PHASE_4_SPEC.md` (cross-platform lock crash recovery, orphan worktree lease sweep, normalized `Sig_failure` `STUCK` lock, expired `approval_id` rejection, SSRF `source_unavailable` continuation, `git am --abort` on rebase conflicts).
- **Abort Criteria:** Halt build/release on any `main` branch dirtying in `mode: auto`, `S_test == 0` yielding `Q > 0`, `ActionVerdict` bypass, SSRF/non-loopback bypass, `google.auth` import, `ecosystem-hub-mcp` tool count `!= 9`, UI bundle `>= 250 KiB` or `build.mjs --check` mismatch, or `< 116/116` passing tests.
- **Rollback:** `git worktree prune`, unlink optional plugin from user Antigravity plugins directory, and `git checkout -- .` to baseline `a09e49a`.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-BCB-01` | Phase 1 test suites (`34` tests) + AST isolation check | `uv run --python 3.12 pytest tests/test_locking_and_leases.py tests/test_spec_and_action_gate.py tests/test_gates_pipeline.py` | `34/34` pass; `0` cloud/auth deps. |
| `FR-BCB-02` | Phase 2 test suites (`+34` -> `68` cumulative) | `uv run --python 3.12 pytest tests/test_worktree_and_rebase.py tests/test_workers_and_cli.py` | `68/68` pass; primary tree clean; SSRF/G4/perf gates verified. |
| `FR-BCB-03` | Phase 3 test suite (`+28` -> `96` cumulative) + UI build check | `node ui/build.mjs --check && uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py` | `96/96` pass; bundle `< 250 KiB`, SHA-256 matches, `0` `innerHTML`. |
| `FR-BCB-04` | Phase 4 test suite (`+20` -> `116` total) + full CI gate | `uv run --python 3.12 pytest -v && node ui/build.mjs --check` | `116/116` pass; standalone & ecosystem modes verified; 9-tool hub intact. |

*(Verification coverage: **4 of 4 master phase requirements** and **34 of 34 P0/P1 phase-level requirements** across Phases 1–4 have explicit executable proofs totaling **116/116** tests.)*

---

## 9. Bottlenecks & Trade-offs

1. **Single-Authority `ActionVerdict` + Normalized `Sig_failure` vs. Initial Overhead:** Enforcing immutable verdicts and normalizing paths/pointers in tracebacks adds strict Phase 1 schema plumbing, but eliminates downstream mode-drift bugs and false-negative retry loops.
2. **Deterministic `Q` Gate (`< 50 ms`) vs. LLM Judge Calls:** Scoring proposals deterministically from observed oracle, AST diff, and `git blame` metrics eliminates extra token spend and latency while keeping Morning Review noise `< 10%`, reserving optional critique strictly for borderline `[0.70, 0.80)` scores.
3. **Uncommitted Phase 1 Delta (`1011` -> `1043`):** Current uncommitted Phase 1 files in the repo reflect the earlier `1011` spec (`0..100` `judge.py` scale, missing `action_gate.py`, `.bcb/config.yaml` 4-tier mode resolver, and G4 test-immutability lock) and must be reconciled against [PHASE_1_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md) before Phase 2 implementation begins.
