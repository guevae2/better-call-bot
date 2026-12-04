# Better Call Bot (`BCB`) — Phase 2 Specification: Locked Worktree Sandboxes, 4 Core Workers, `$0` Schedulers & CLI (`v0.2.0`)

- **Status:** Spec Ready — Target Release `v0.2.0`
- **Depends On:** [PHASE_1_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_1_SPEC.md) (`v0.1.0` green)
- **Source Architecture:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)

---

## 1. Assumptions

- Phase 1 (`v0.1.0`) is complete with `ActionVerdict`, `AtomicFileLock`, `ProcessLeaseRegistry`, `spec.py`, `linter.py`, and Gates 1–3 green (`34/34` tests).
- Target repositories support `git worktree add/lock/unlock/remove/prune`, `git format-patch`, and `git apply --check --3way` (Git `>=2.35`).
- Unattended `mode: auto` LLM inference uses either a loopback `/v1/chat/completions` server (`127.0.0.1` / `::1`) or user-supplied `official_api` credentials (`BCB_API_KEY`); `mode: semi` may additionally emit `ide` delegation packets.
- `$0` scheduled execution is opt-in via generated OS user timer/CI templates (`systemd --user`, `launchd`, `/schedule`, GitHub Actions) with zero automatic background service installation.

---

## 2. Context & Scope

### Problem
1. Without worktree locking, cache/port isolation, and non-destructive conflict probing, concurrent overnight workers collide on shared `.pytest_cache` / `TMPDIR` / TCP ports, leave orphaned worktrees after crashes, or silently invalidate earlier patches via forced rebases.
2. Without role-specific trap mitigations, `bug_hunter` weakens tests, `security_hunter` performs breaking major bumps or leaks keys, `project_researcher` stalls on SSRF/login URLs, and `recursive_improver` churns whitespace.

### Outcome
- `better-call-bot` executes `mode: auto` workers in isolated, locked `.bcb/worktrees/<task-id>` sandboxes (`100%` clean primary branch), writes verified `.bot-proposals/<id>/` bundles (`state-packet.v1.json`, `patch.diff`, `oracle.json`, `judge.json`, `summary.md`) with non-destructive `CLEAN` / `NEEDS_REBASE` tagging, and provides complete CLI parity (`bcb init|run|status|review|schedule|doctor`) verified by `+34` new tests (`68/68` cumulative).

### In-Scope (`v0.2.0`)
- `storage/worktree.py`: `git worktree add/lock/unlock/remove/prune`, env/cache/port isolation (`TMPDIR`, `PYTEST_CACHE_DIR`, `RUFF_CACHE_DIR`, `CARGO_TARGET_DIR`, `NODE_V8_COVERAGE`, deterministic port `3100 + (sha256_int % 100)`), crash-orphan lease sweeper preserving `.bot-proposals/`, and upstream-first `git apply --check --3way` conflict tagging.
- `storage/bundler.py`: `.bot-proposals/<id>/` bundle serializer separating prepared intent (`state-packet.v1.json`) from observed oracle/judge proof (`patch_sha256`), plus `old/` archiving for dismissed/superseded bundles.
- `workers/llm_bridge.py`: Loopback `local_http` client (`<= 60 s`, `<= 512 KiB`), metered `official_api` client (`cost_cap_usd` pre-turn check), and `ide` delegation formatter (`mode: semi` only).
- `workers/{bug_hunter,security_hunter,project_researcher,recursive_improver}.py`: 4 core role implementations with deterministic trap mitigations.
- `scheduler.py`: `bcb schedule --render systemd|launchd|agy-schedule|github-actions`.
- `cli.py`: `bcb init`, `bcb run`, `bcb status` (`--json` / table), `bcb review` (`--list`, `--show`, `--apply`, `--draft-pr`, `--revise`, `--dismiss`), `bcb schedule`, and `bcb doctor`.

### Out-of-Scope (Deferred to Phases 3–4)
- Native Antigravity MCP App UI (`ui://bcb/dashboard.html`), `mcp_server.py` / `actions.py`, and `plugin/better-call-bot/` (Phase 3).
- `GoogleEcosystemAdapter`, `projects.json`, `agy-handoff-hub`, and `notebook-mcp-proxy` integration (Phase 4).

---

## 3. Flows

### Flow 2A: `mode: auto` Worktree Provisioning, Role Execution & Bundling
1. `bcb run <bot>` resolves `ActionVerdict` (`mode == "auto"`), checks Gate 3 pre-run guards + Gate 1 `TriggerHash`, and acquires a `ProcessLeaseRegistry` lease for `<task-id>`.
2. `worktree.py` runs `git worktree add .bcb/worktrees/<task-id> -b bot/<role>/<slug>-YYYYMMDD-HHMM <base_ref>` and `git worktree lock --reason "BCB_WORKER_ACTIVE: <task-id>"`, configuring isolated cache env vars and deterministic ephemeral port (`3100..3199`).
   - *Branch — Prior crash left dead PID lease:* Startup `reconcile_worktrees()` reclaims dead lease, unlocks/removes orphan `.bcb/worktrees/<orphan>`, runs `git worktree prune`, and leaves `.bot-proposals/` untouched.
3. Role worker executes via `llm_bridge.py` within `max_turns`, `max_tokens_per_execution`, `cost_cap_usd`, and `watchdog_timeout_seconds`.
   - *Branch — `local_http` non-loopback or unreachable, or `official_api` cost cap reached:* Fails closed, records `error` in `.bcb/audit.jsonl`, leaves `last_trigger_hash` unadvanced, and cleans up worktree.
4. Worker runs Gate 2A (`oracle.py`) and Gate 2B (`judge.py`).
   - *Branch — `Q < min_oracle_score` (`0.75`):* Moves artifacts to `.bcb/quarantine/<task-id>/` and cleans up worktree.
   - *Branch — `Q >= 0.75`:* `bundler.py` writes `.bot-proposals/<id>/{state-packet.v1.json, patch.diff, oracle.json, judge.json, summary.md}` (validated via `linter.py`), then unlocks and removes `.bcb/worktrees/<task-id>` (retaining branch only if `delivery: draft_pr | both`).

### Flow 2B: `mode: semi` Co-Pilot Staging & `project_researcher` SSRF Guard
1. `bcb run <bot>` resolves `ActionVerdict` (`mode == "semi"`), captures pre-run `git status --porcelain`, and runs worker read-only.
   - *Branch — `project_researcher` fetches an external doc URL resolving to loopback/RFC1918/CGNAT/link-local (`169.254.0.0/16`) or cross-scheme redirect:* SSRF guard aborts before connect, logs `source_unavailable` exception flag, and continues digest compilation.
   - *Branch — Post-run `git status --porcelain` differs from pre-run:* Aborts immediately (`security_abort`), blocks draft write, and pauses bot in `.bcb/bot-ledger.json`.
2. Worker writes linted `status: draft` plan to `.bcb/approval-queue/<task-id>.md`.

### Flow 2C: Morning Review CLI (`bcb review`) & Non-Destructive Conflict Tagging
1. User runs `bcb review --list` or `bcb review --show <id>`.
2. `worktree.tag_proposal_conflicts()` runs `git apply --check --3way` across pending `.bot-proposals/*/patch.diff` in upstream-first priority order without rewriting commits, updating `rebase_status` (`CLEAN` or `NEEDS_REBASE`) in `state-packet.v1.json`.
3. User runs `--apply <id>` (`git am --3way` -> moves bundle to `.bot-proposals/applied/`), `--draft-pr <id>` (pushes branch + opens GitHub Draft PR), `--revise <id>`, or `--dismiss <id>` (moves bundle to `.bot-proposals/old/`).
   - *Branch — `--apply <id>` missing valid observed `oracle.json` (`s_test == 1`) matching `patch_sha256`:* Refuses apply (`Prepared vs. Observed` boundary violation).

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P2-01` | **P0** | `storage/worktree.py` MUST create isolated `mode: auto` sandboxes under `.bcb/worktrees/<task-id>` on `bot/<role>/<slug>-YYYYMMDD-HHMM`, lock them with `git worktree lock`, isolate `TMPDIR`/`PYTEST_CACHE_DIR`/`RUFF_CACHE_DIR`/`CARGO_TARGET_DIR`/`NODE_V8_COVERAGE` inside `.cache/`, assign deterministic ports `3100 + (sha256_int % 100)`, and unlock/remove them cleanly on exit. | Worktree tests prove primary tree `git status --porcelain` remains `100%` clean during concurrent runs and isolated env/ports do not collide. |
| `FR-P2-02` | **P0** | `storage/worktree.py` MUST reconcile crash-orphaned worktrees using `ProcessLeaseRegistry` without deleting `.bot-proposals/`, and MUST run non-destructive `git apply --check --3way` in upstream-first priority order to tag bundles `CLEAN` or `NEEDS_REBASE`. | Tests verify dead-lease worktrees are unlocked/pruned while `.bot-proposals/` stays intact, and overlapping patches tag lower-priority items `NEEDS_REBASE`. |
| `FR-P2-03` | **P0** | `storage/bundler.py` MUST serialize `.bot-proposals/<id>/{state-packet.v1.json, patch.diff, oracle.json, judge.json, summary.md}` binding `oracle.json` to `patch_sha256`, enforce `linter.py` before disk writes, and move dismissed/superseded bundles collision-safely into `.bot-proposals/old/` (`0` deletes). | Bundler tests confirm all 5 artifacts persist cleanly, reject mismatched `patch_sha256` on apply, and preserve dismissed bundles under `old/`. |
| `FR-P2-04` | **P0** | `workers/llm_bridge.py` MUST enforce `<= max_tokens_per_execution` context truncation, restrict `local_http` to verified loopback IPs (`127.0.0.1` / `::1`) with `<= 60 s` timeout and `<= 512 KiB` response cap, enforce `cost_cap_usd` on `official_api`, and format `ide` payloads only when `ActionVerdict.resolved_mode == "semi"`. | Bridge tests reject non-loopback hosts/DNS rebinding, enforce `60 s`/`512 KiB`/`cost_cap_usd` limits, and reject `ide` under `mode: auto`. |
| `FR-P2-05` | **P0** | `workers/bug_hunter.py` MUST enforce G4 pre-existing test immutability, require a new failing regression test proven red-to-green in `oracle.json` for `mode: auto`, and respect `max_retries <= 2`. | Bug hunter tests pass on net-new red-to-green fixes and reject edits to existing test assertions. |
| `FR-P2-06` | **P0** | `workers/security_hunter.py` MUST audit diffs/dependencies for security defects, cap automated lockfile/dependency bumps to semver `patch` or `minor` (rejecting `major`), require full suite pass, and redact secret literals across all logs and diffs. | Security hunter tests block `major` version bumps, verify regression proof, and confirm `0` raw secret strings in logs/bundles. |
| `FR-P2-07` | **P0** | `workers/project_researcher.py` MUST preserve an unchanged `git status --porcelain` (`mode: semi` & `auto`), block SSRF targets (loopback, RFC1918, `100.64.0.0/10`, `169.254.0.0/16`, cross-scheme redirects), emit at most one daily digest `summary.md` in `mode: auto`, and log `source_unavailable` on unreachable/auth-walled URLs without failing the run. | Researcher tests block SSRF IPs/redirects, abort on dirty tree mutations, and record `source_unavailable` cleanly while finishing digest. |
| `FR-P2-08` | **P0** | `workers/recursive_improver.py` MUST auto-drop cosmetic/comment-only diffs (`0` Judge tokens), enforce `git blame` 14-day Chesterton's Fence checks, and require `>= 15%` verified speedup on performance-optimization runs. | Improver tests drop cosmetic diffs, penalize/block recent-blame deletions, and reject perf patches with `< 15%` speedup. |
| `FR-P2-09` | **P1** | `scheduler.py` (`bcb schedule --render systemd\|launchd\|agy-schedule\|github-actions`) MUST generate `$0` non-destructive schedule templates (`permissions: contents: read` on GitHub Actions) without installing or enabling live system timers automatically. | Scheduler tests validate unit/plist/YAML outputs and confirm zero `systemctl`/`launchctl` side effects on `--render`. |
| `FR-P2-10` | **P1** | `cli.py` MUST expose `bcb init`, `bcb run`, `bcb status` (`--json`/table), `bcb review` (`--list`, `--show`, `--apply`, `--draft-pr`, `--revise`, `--dismiss`), `bcb schedule`, and `bcb doctor` (verifying Git, locks, orphan worktrees, and ToS rules). | CLI integration tests verify all 6 subcommands exit `0` on valid flows and exit non-zero on ToS/oracle/reconciliation violations. |

---

## 5. Technical Contracts

### A. `.bot-proposals/<proposal_id>/` Bundle Schema
- **`state-packet.v1.json`:**
  ```json
  {
    "schema_version": 1,
    "proposal_id": "prop-20261204-0130-bug-hunter",
    "bot_name": "bug-hunter-core",
    "role": "bug_hunter",
    "resolved_mode": "auto",
    "verdict_sha256": "<sha256>",
    "base_sha": "<git_sha>",
    "branch_name": "bot/bug-hunter/fix-parser-20261204-0130",
    "patch_sha256": "<sha256_of_patch_diff>",
    "rebase_status": "CLEAN",
    "claim_boundary": "observed_local_oracle",
    "created_at": "2026-12-04T01:30:00Z"
  }
  ```
- **Sibling files:** `patch.diff` (`git format-patch --stdout <base_sha>..HEAD`), `oracle.json` (serialized `OracleResult` + `patch_sha256`), `judge.json` (serialized `JudgeResult`), `summary.md` (`<= 204,800 B` linted Morning Review card).

### B. Module Signatures
- `storage/worktree.py`:
  - `WorktreeHandle(task_id, path, branch_name, base_sha, cache_dir, port, env)`
  - `provision_worktree(repo_root: Path, state_dir: Path, task_id: str, role: str, slug: str, base_ref: str = "HEAD") -> WorktreeHandle`
  - `teardown_worktree(repo_root: Path, handle: WorktreeHandle, *, keep_branch: bool = False) -> None`
  - `reconcile_worktrees(repo_root: Path, state_dir: Path, lease_registry: ProcessLeaseRegistry) -> list[str]`
  - `tag_proposal_conflicts(repo_root: Path, proposals_dir: Path) -> dict[str, str]`
- `storage/bundler.py`:
  - `write_proposal_bundle(...) -> Path`
  - `apply_proposal_bundle(repo_root: Path, proposals_dir: Path, proposal_id: str) -> Path`
  - `dismiss_proposal_bundle(proposals_dir: Path, proposal_id: str, reason: str = "") -> Path`
- `workers/llm_bridge.py`:
  - `validate_loopback_url(url: str) -> str` (resolves hostname via `socket.getaddrinfo`, rejects any non-loopback IP).
  - `invoke_llm(verdict: ActionVerdict, spec: BotSpec, messages: Sequence[dict[str, str]], *, api_key: str | None = None) -> LLMResponse`

### C. State Transitions
- **Worktree State:** `provisioned + locked` -> `oracle_evaluated` -> `unlocked + removed` (and `branch_deleted` unless `delivery in {"draft_pr", "both"}`).
- **Bundle State:** `CLEAN | NEEDS_REBASE` (in `.bot-proposals/<id>/`) -> `applied` (`.bot-proposals/applied/<id>/`) **OR** `old` (`.bot-proposals/old/<id>/` via `--dismiss` / `--revise`).

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Network & LLM Caps** | `local_http` timeout `<= 60 s`; response body `<= 512 KiB`; context bundle `<= max_tokens_per_execution`; `official_api` `cost_cap_usd <= 2.00`. |
| **Worktree Isolation** | Deterministic port range `3100..3199`; `0` tracked/untracked mutations on primary working tree during `mode: auto` (`git status --porcelain` bit-identical). |
| **Worker Constraints** | `bug_hunter` `max_retries <= 2`; `security_hunter` dependency bumps `major_delta == 0`; `recursive_improver` perf threshold `>= 15%` speedup; `project_researcher` `<= 1` daily digest per run. |
| **Security & SSRF** | `validate_loopback_url` & SSRF fetcher resolve DNS before socket connect, blocking `127.0.0.0/8`, `::1`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `169.254.0.0/16`, `fc00::/7`, `fe80::/10`, and cross-scheme redirects. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **Worker crashes leaving locked `.bcb/worktrees/<id>`** | Next CLI/UI startup `reconcile_worktrees()` detects dead `(pid, process_start_time)` lease, executes `git worktree unlock` + `remove --force` + `prune`, preserving `.bot-proposals/`. |
| **Two proposals modify overlapping lines overnight** | `tag_proposal_conflicts()` leaves both verified patches untouched and tags lower-priority bundle `NEEDS_REBASE` via `git apply --check --3way`. |
| **Ephemeral port hash collision on local test server** | Deterministic base port `3100 + (sha256_int % 100)` probes `socket.bind(("127.0.0.1", port))` and steps `+1` on `EADDRINUSE` before launching test server. |
| **`project_researcher` hits paywalled/403/SSRF URL** | SSRF targets fail closed (`SecurityError`); HTTP 401/403/404/timeout logs `source_unavailable` entry into digest and continues remaining sources. |
| **`--apply` attempted on stale/tampered bundle** | Verifies `oracle.json.s_test == 1` and `sha256(patch.diff) == state-packet.v1.json.patch_sha256` before running `git am --3way`. |

### Abort Criteria & Rollback
- **Abort Criteria:** Stop Phase 2 if any `mode: auto` worker dirties the primary working tree, bypasses `ActionVerdict`, allows SSRF or non-loopback `local_http` calls, or fails any of the `68` cumulative tests.
- **Rollback:** Run `git worktree prune`, move/archive `.bcb/worktrees/`, and restore source via `git checkout -- .`.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P2-01` | Worktree lock, cache & port isolation tests | `uv run --python 3.12 pytest tests/test_worktree_and_rebase.py -k isolation` | Primary tree clean across concurrent runs; isolated caches & deterministic ports `3100..3199` verified. |
| `FR-P2-02` | Orphan crash sweep & 3-way conflict tagging tests | `uv run --python 3.12 pytest tests/test_worktree_and_rebase.py` | `14/14` tests pass: orphan worktree pruned preserving `.bot-proposals/`; conflicting patch tagged `NEEDS_REBASE`. |
| `FR-P2-03` | Bundle serialization, tamper check & `old/` archive tests | `uv run --python 3.12 pytest tests/test_worktree_and_rebase.py -k bundler` | All 5 bundle files written; tampered `patch_sha256` blocked; `--dismiss` moves to `old/`. |
| `FR-P2-04` | LLM bridge loopback, timeout, cap & `ide` mode tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k bridge` | Non-loopback/DNS-rebind blocked; `60 s`/`512 KiB`/`cost_cap_usd` enforced; `ide` rejected in `auto`. |
| `FR-P2-05` | `bug_hunter` R2G & test-immutability integration tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k bug_hunter` | Net-new R2G fix passes; editing existing test assertions fails `oracle.py`. |
| `FR-P2-06` | `security_hunter` semver cap & redaction tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k security_hunter` | Major bump rejected; minor/patch bump + regression test passes; secrets redacted. |
| `FR-P2-07` | `project_researcher` SSRF, read-only & digest tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k researcher` | Loopback/RFC1918/metadata/redirects blocked; `source_unavailable` logged; tree unchanged. |
| `FR-P2-08` | `recursive_improver` cosmetic drop, blame & perf gate tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k improver` | Cosmetic diff dropped; recent blame penalized; `< 15%` perf gain rejected. |
| `FR-P2-09` | Scheduler template syntax & `contents: read` tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py -k schedule` | `systemd`, `launchd`, `/schedule`, and GitHub Actions (`contents: read`) render cleanly with `0` live timer changes. |
| `FR-P2-10` | Full `bcb` CLI (`init`, `run`, `status`, `review`, `doctor`) tests | `uv run --python 3.12 pytest tests/test_workers_and_cli.py` | `20/20` tests pass (`68/68` cumulative green). |

*(Verification coverage: **10 of 10 P0/P1 requirements** have explicit executable proofs totaling **+34** new tests, **68/68** cumulative.)*

---

## 9. Bottlenecks & Trade-offs

1. **Cross-Process Hash Determinism (`hash()` vs. `sha256`):** Python's built-in `hash(task_id)` is randomized per process via `PYTHONHASHSEED`, causing port assignments to diverge across `bcb` invocations. **Mitigation:** Derive ephemeral ports via `3100 + (int(hashlib.sha256(task_id.encode()).hexdigest()[:8], 16) % 100)` with a bind-probe fallback.
2. **Parallel Worktree Disk & Build-Cache Overhead:** Redirecting `CARGO_TARGET_DIR` and `TMPDIR` per worktree prevents cross-worker lock corruption at the cost of cold-cache rebuild disk usage. **Mitigation:** Teardown deletes `.bcb/worktrees/<task-id>` immediately after `.bot-proposals/<id>/` serialization.
3. **DNS Rebinding in Loopback / SSRF Checks:** Checking URL hostnames alone misses DNS names resolving to private/loopback IPs. **Mitigation:** Resolve addresses via `socket.getaddrinfo` immediately before HTTP connection and validate every returned IP against `ipaddress` policy.
