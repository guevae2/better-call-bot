# Better Call Bot (`BCB`) — Phase 1 Specification: Standalone Core, Atomic Locks, `ActionVerdict` & 3-Gate Engine (`v0.1.0`)

- **Status:** Spec Ready — Target Release `v0.1.0`
- **Source Architecture:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)
- **Master Spec:** [SPEC.md](file:///home/ed/Dev/better-call-bot/SPEC.md)

---

## 1. Assumptions

- Host environment runs Python `>=3.12,<3.14` managed via `uv` and Git `>=2.35`.
- Runtime dependencies are restricted strictly to `fastmcp>=2.12.0` and `pyyaml>=6.0`, with zero `google-cloud-*`, `google-auth`, or resident background daemon dependencies.
- Local state files (`.bcb/bot-ledger.json`, `.bcb/live-state.json`, `.bcb/approval-tokens.json`, `.bcb/leases.json`, `.bcb/audit.jsonl`) reside on a local filesystem supporting advisory file locks (`fcntl.flock` on POSIX or `msvcrt.locking` on Windows).
- Target repositories use `.bots/<name>.md` manifests and optional `.bcb/config.yaml` overrides to configure worker behavior.

---

## 2. Context & Scope

### Problem
1. Without a single decision authority, cross-platform atomic locks, and deterministic pre-filters, concurrent repository bots corrupt JSON state files, bypass mode restrictions across components, burn tokens on unchanged commits, or loop overnight on identical errors.
2. Permitting unvalidated manifests or test-assertion rewrites compromises both compute Terms of Service compliance and oracle trustworthiness.

### Outcome
- `better-call-bot` establishes an isolated `v0.1.0` core (`34/34` `pytest` tests passing) with `AtomicFileLock`, immutable `ActionVerdict` mode resolution, ToS/loopback enforcement, and the deterministic 3-gate engine (`< 100 ms` Gate 1 skip, `< 50 ms` Gate 2 `Q` scoring with `S_test` immutability check, and 2-strike Gate 3 `STUCK` halt).

### In-Scope (`v0.1.0`)
- `pyproject.toml` (`bcb`, `bcb-mcp` entrypoints; `fastmcp>=2.12.0`, `pyyaml>=6.0`).
- `storage/locking.py`: `AtomicFileLock` (`fcntl.flock` + `win32` `msvcrt.locking` seek-0), `atomic_write_json`, `read_json_locked`, `update_json_locked`, `append_jsonl_locked`, and `ProcessLeaseRegistry` (`pid`, `process_start_time`).
- `action_gate.py`: Single-verdict authority emitting immutable `ActionVerdict` (`verdict_sha256` verification).
- `spec.py`: `.bots/<name>.md` + `.bcb/config.yaml` parser, 4-tier mode precedence resolver, `realpath` containment, Unicode line-break normalizer, tool allowlist, and ToS/loopback guard.
- `linter.py`: Standalone secret/PII scanner, banned-prose check, `<= 204,800 B` cap, and collision-safe `archive_to_old()` (`0` deletes).
- `gates/dispatch.py` (Gate 1), `gates/oracle.py` (Gate 2A), `gates/judge.py` (Gate 2B), and `gates/stop_policy.py` (Gate 3).

### Out-of-Scope (Deferred to Phases 2–4)
- `git worktree` creation/teardown, `.bot-proposals/<id>/` bundling, LLM HTTP/IDE bridges, role worker runners, and full `bcb` CLI commands (Phase 2).
- MCP App UI (`ui://bcb/dashboard.html`), `plugin/better-call-bot/`, and scheduler template emitters (Phase 3).
- `GoogleEcosystemAdapter`, `projects.json` discovery, `agy-handoff-hub` sync, and `notebook-mcp-proxy` subprocess staging (Phase 4).

---

## 3. Flows

### Flow 1A: Config Load, Mode Resolution & Single-Verdict Enforcement
1. Caller invokes `spec.load_bot_spec(path, bots_dir, config_path=..., cli_mode=..., env=...)`.
2. `spec.py` verifies `os.path.realpath(path)` stays inside `os.path.realpath(bots_dir)`, normalizes `\r\n`, `\r`, `\u2028`, and `\u2029` to `\n`, checks ToS/OAuth bans, runs `linter.validate_markdown_note`, and resolves mode via 4-tier precedence (`--mode` CLI > `BCB_MODE` env > `.bcb/config.yaml` worker override / `default_mode` > `.bots/<name>.md`).
   - *Branch — Symlink escapes `.bots/`, unknown/disallowed tool, `write_worktree_file` when resolved `mode == "semi"` or `role == "project_researcher"`, `ide` backend when `mode == "auto"`, or forbidden Colab/ngrok/trycloudflare/OAuth path:* Raises `BotSpecError` with line number and exits non-zero (`0` side effects).
3. `action_gate.evaluate_action_verdict(...)` constructs an immutable `ActionVerdict` binding `resolved_mode`, `allowed_tools`, `forbidden_paths`, `requires_pre_approval`, `delivery`, and `verdict_sha256`.
   - *Branch — Downstream packet dispatch flags disagree with `ActionVerdict`:* `action_gate.verify_verdict_alignment()` rejects execution immediately with `ActionVerdictMismatchError`.

### Flow 1B: 3-Gate Evaluation & Anti-Thrash Loop
1. Gate 3 (`stop_policy.check_pre_run_guards`) acquires `AtomicFileLock` on `.bcb/bot-ledger.json` and verifies `enabled == true`, `status != "STUCK"`, `cooldown_seconds >= 60` elapsed, `runs_today < max_runs_per_day`, `tokens_last_hour < hourly_token_cap`, and `proposals_today < max_daily_proposals`.
   - *Branch — Guard violated or `X-Bot-Execution-ID` header/tag present:* Returns `skipped_guard` (`0` inference calls).
2. Gate 1 (`dispatch.evaluate_gate1`) computes `TriggerHash = SHA256(TargetBranch || CommitSHA || EventPayload || BotManifestHash)` and classifies signal (`IGNORE` | `DETERMINISTIC_FIX` | `WORKER_DISPATCH`).
   - *Branch — `TriggerHash` matches `.bcb/bot-ledger.json` within TTL or unreviewed proposal already covers state, or signal is `IGNORE`:* Returns `should_wake=False` in `< 100 ms` with `0` inference calls.
3. On candidate verification, Gate 2A (`oracle.run_oracle`) runs shell-free tests/linters (`subprocess.run(..., shell=False)`), checks `linter.py`, checks `git diff --diff-filter=D` (`0` unapproved deletes), and runs **G4 Test Immutability Lock** on pre-existing `test_*` / `*_test.*` assertions.
   - *Branch — Any Gate 2A check fails:* Forces `S_test = 0`, `Q = 0.0`. `stop_policy.FailureTracker` computes normalized `Sig_failure = SHA256(Normalize(Stderr || Traceback))`; on `2` consecutive matching signatures (or `retries > max_retries`), locks task as `STUCK` in `.bcb/bot-ledger.json`.
4. When `S_test == 1`, Gate 2B (`judge.score_proposal`) computes deterministic `Q = S_test * (0.40*S_strength + 0.20*(1 - S_blast) + 0.25*S_sev + 0.15*S_diff)` in `< 50 ms`, drops cosmetic diffs (`S_diff = 0.0`), quarantines `Q < 0.75`, and ranks `Q >= 0.75`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P1-01` | **P0** | `pyproject.toml` MUST target Python `>=3.12,<3.14` (`uv`), declare ONLY `fastmcp>=2.12.0` and `pyyaml>=6.0` runtime dependencies, expose `bcb` and `bcb-mcp` scripts, and contain zero `google-cloud-*` or `google-auth` imports. | `uv sync --python 3.12` succeeds; AST/import scan across `pyproject.toml` and `src/` finds `0` cloud/auth dependencies. |
| `FR-P1-02` | **P0** | `storage/locking.py` MUST guard state files via `AtomicFileLock` (`fcntl.flock` on POSIX; `os.lseek(fd, 0, os.SEEK_SET)` immediately before `msvcrt.locking` lock and unlock on `win32`), `os.fsync` + `os.replace` atomic JSON writes, `append_jsonl_locked`, and `(pid, process_start_time)` `ProcessLeaseRegistry`. | Concurrent lock test incurs `0` lost updates; mocked `win32` test verifies exact `lseek(0)` -> `locking` -> `lseek(0)` -> `unlock` trace; dead/recycled PID leases reclaim cleanly. |
| `FR-P1-03` | **P0** | `spec.py` MUST load `.bots/<name>.md` and `.bcb/config.yaml` with `os.path.realpath` containment, normalize `\r\n`/`\r`/`\u2028`/`\u2029` line breaks, resolve mode via 4-tier precedence (`--mode` > `BCB_MODE` > `.bcb/config.yaml` > `.bots/*.md`), and enforce `cooldown_seconds >= 60`, `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, and `watchdog_timeout_seconds <= 1800`. | Unit tests pass for all 4 precedence tiers and Unicode line breaks, while symlink escapes and out-of-bounds caps raise `BotSpecError` with line numbers. |
| `FR-P1-04` | **P0** | `spec.py` MUST reject unknown/disallowed tools, reject `write_worktree_file` when resolved mode is `semi` or role is `project_researcher`, reject `llm_backend: ide` when resolved mode is `auto`, reject non-loopback `local_http` hosts, and reject Colab/notebook tunnel hosts (`*.colab.*`, `ngrok`, `trycloudflare`) and consumer OAuth credential paths. | Unit tests confirm every disallowed mode/tool/ToS/non-loopback combination raises `BotSpecError`, while `127.0.0.1` and `[::1]` `local_http` pass. |
| `FR-P1-05` | **P0** | `action_gate.py` MUST evaluate mode, allowed tools, `forbidden_paths`, confirmation requirements, and delivery mode into one immutable `ActionVerdict` with `verdict_sha256`, and `verify_verdict_alignment()` MUST raise `ActionVerdictMismatchError` if downstream dispatch flags diverge from it. | Tests prove `ActionVerdict` immutability and confirm mismatched dispatch mode, forbidden path access, or tool flags raise `ActionVerdictMismatchError`. |
| `FR-P1-06` | **P0** | `linter.py` MUST reject secrets/PII (`sk-`, `hf_`, `ghp_`, `gho_`, `github_pat_`, `AKIA`, `AIza`, `GOCSPX-`, PEM keys, `Bearer`, `.env` assignments, SSNs) without leaking matched literals in error text, reject banned AI vendor/model prose outside markdown links, enforce `<= 204,800 B` note caps, and move superseded files collision-safely via `archive_to_old()` (`0` deletes). | All secret/banned-prose/size assertions pass; `archive_to_old()` preserves colliding files with timestamp/counter suffixes under `old/`. |
| `FR-P1-07` | **P0** | `gates/dispatch.py` (Gate 1) MUST compute `TriggerHash = SHA256(TargetBranch \|\| CommitSHA \|\| EventPayload \|\| BotManifestHash)`, drop `X-Bot-Execution-ID` events, skip unchanged hashes or active unreviewed-proposal states in `< 100 ms` with `0` inference calls, and classify novel signals deterministically into `IGNORE`, `DETERMINISTIC_FIX`, or `WORKER_DISPATCH` (`tier_1_local` / `tier_2_balanced` / `tier_3_deep`). | Gate 1 tests verify `< 100 ms` skip (`0` calls), `X-Bot-Execution-ID` drop, and accurate `IGNORE` / `DETERMINISTIC_FIX` / `WORKER_DISPATCH` tier routing. |
| `FR-P1-08` | **P0** | `gates/oracle.py` (Gate 2A) MUST run test/lint commands shell-free (`shell=False`), reject unapproved tracked deletions (`git diff --diff-filter=D`), enforce `linter.py` on patch/summary, and enforce **G4 Test Immutability Lock** (verifying SHA-256 of pre-existing `test_*` / `*_test.*` assertions unless `allow_test_edit=True`), forcing `S_test = 0` on any failure. | Oracle tests accurately parse pass/fail counts, block tracked deletes and secrets, and set `S_test = 0` when an existing test assertion is weakened. |
| `FR-P1-09` | **P0** | `gates/judge.py` (Gate 2B) MUST compute `Q = S_test * (0.40*S_strength + 0.20*(1 - S_blast) + 0.25*S_sev + 0.15*S_diff)` in `< 50 ms`, force `Q = 0.0` when `S_test == 0` or diff is cosmetic (`S_diff == 0.0`), support opt-in borderline critique (`0.70 <= Q < 0.80`, clamped `+/- 0.08`), quarantine `Q < 0.75`, and rank `Q >= 0.75` deterministically. | Judge tests verify exact `Q` math, `S_test=0 => Q=0`, cosmetic diff auto-drop, borderline critique bounds, `< 0.75` quarantine, and tie-breaker ordering. |
| `FR-P1-10` | **P0** | `gates/stop_policy.py` (Gate 3) MUST enforce `enabled`, `cooldown_seconds`, `max_runs_per_day`, `hourly_token_cap`, `max_daily_proposals`, `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, `1800 s` watchdog, and lock tasks as `STUCK` in `.bcb/bot-ledger.json` after `2` consecutive matching `Sig_failure = SHA256(Normalize(Stderr \|\| Traceback))` hashes. | Stop policy tests verify all rate/spend/turn/watchdog limits and confirm 2 matching normalized tracebacks transition ledger state to `STUCK`. |

---

## 5. Technical Contracts

### A. `.bcb/config.yaml` & `.bots/<name>.md` Schemas
- **`.bcb/config.yaml`:**
  ```yaml
  version: 1
  default_mode: semi
  worker_overrides:
    bug-hunter-core: auto
  oracle:
    test_command: ["pytest", "-q"]
    lint_command: []
  judge:
    min_oracle_score: 0.75
    borderline_critique_enabled: false
  ```
- **`.bots/<name>.md`:** Frontmatter keys `name` (`^[a-z0-9][a-z0-9-]{0,63}$`), `role` (`bug_hunter | security_hunter | project_researcher | recursive_improver | custom`), `mode` (`semi | auto`), `enabled` (`bool`), `version`, `model_tier` (`tier_1_local | tier_2_balanced | tier_3_deep`), `llm_backend` (`local_http | official_api | ide`), `llm_endpoint` (optional), `goal`, `trigger` (`type`, `cron`, `watch_globs`, `cooldown_seconds >= 60`), `allowed_tools`, `forbidden_paths`, `gate_thresholds` (`min_oracle_score: 0.75`, `max_blast_radius: 0.20`, `delivery: local_bundle|draft_pr|both`), `resource_limits` (`max_retries <= 2`, `max_turns <= 15`, `max_runs_per_day`, `max_tokens_per_execution`, `hourly_token_cap`, `max_daily_proposals`, `cost_cap_usd <= 2.00`, `watchdog_timeout_seconds <= 1800`).
- **Allowed Tools Enum:** `read_file`, `search_ast`, `git_diff_readonly`, `git_blame_context`, `write_worktree_file`, `run_oracle_suite`, `fetch_https_doc_safe`, `list_hub_index`, `read_project_snapshot`, `read_recent_runs`, `stage_notebook_source`, `draft_inbox_plan`.

### B. Python Interfaces & State Records
- `action_gate.py`:
  - `ActionVerdict(bot_name, role, resolved_mode, mode_source, llm_backend, allowed_tools, forbidden_paths, requires_pre_approval, delivery, allow_test_edit, verdict_sha256)`
  - `evaluate_action_verdict(spec: BotSpec, *, cli_mode: str | None = None, env: Mapping[str, str] | None = None, repo_config: RepoConfig | None = None, allow_test_edit: bool = False) -> ActionVerdict`
  - `verify_verdict_alignment(verdict: ActionVerdict, *, mode: str, requested_tools: Sequence[str] = (), target_paths: Sequence[str] = ()) -> None`
- `gates/dispatch.py`:
  - `compute_trigger_hash(target_branch: str, commit_sha: str, event_payload: str, bot_manifest_hash: str) -> str`
  - `classify_signal(signal_type: str, changed_files: Sequence[str], labels: Sequence[str] = ()) -> Literal["IGNORE", "DETERMINISTIC_FIX", "WORKER_DISPATCH"]`
  - `evaluate_gate1(...) -> Gate1Decision(should_wake, classification, reason, trigger_hash, model_tier, elapsed_ms)`
- `gates/oracle.py`:
  - `verify_test_immutability(base_root: Path, worktree_root: Path, *, allow_test_edit: bool = False) -> tuple[bool, tuple[str, ...]]`
  - `run_oracle(...) -> OracleResult(s_test, passed, exit_code, test_command, passed_count, failed_count, duration_ms, red_to_green_verified, secret_scan_clean, deleted_files_count, tests_immutable, lint_clean, failure_reasons, stderr_excerpt)`
- `gates/judge.py`:
  - `score_proposal(...) -> JudgeResult(proposal_id, role, q_score, s_test, s_strength, s_blast, s_sev, s_diff, critique_delta, promoted, quarantined, dropped_cosmetic, blast_radius_loc, files_touched, upstream_dep_order, verified_timestamp, rationale)`
- `gates/stop_policy.py`:
  - `normalize_failure_output(stderr_or_traceback: str) -> str` (strips worktree temp paths, hex pointers `0x[0-9a-fA-F]+`, timestamps, and durations before SHA-256).
  - `compute_failure_signature(stderr_or_traceback: str) -> str`
- **`.bcb/bot-ledger.json`:** `{"version": 1, "bots": {"<repo_id>::<bot_name>": {"enabled": bool, "status": "idle"|"running"|"STUCK", "last_run_at": ISO8601, "last_trigger_hash": sha256, "last_proposal_id": str|null, "runs_today": int, "proposals_today": int, "runs_date": YYYY-MM-DD, "consecutive_failures": int, "last_failure_sig": sha256|null, "tokens_window": [{"ts": ISO8601, "tokens": int}]}}}`

### C. State Transitions
- **Task Lifecycle:** `idle` -> `skipped_guard` / `ignored` / `deterministic_fix` **OR** `running` -> (`ok` -> `idle`) **OR** (`retry_1` -> `ok` **OR** `retry_2` with matching `Sig_failure` -> `STUCK` until manual reset/spec change).
- **Verdict Lifecycle:** `resolved` (immutable `ActionVerdict` hashed) -> `verified` (`verify_verdict_alignment` passes) **OR** `rejected` (`ActionVerdictMismatchError`).

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Performance** | Gate 1 `TriggerHash` skip `< 100 ms` (`0` LLM calls); Gate 2 deterministic `Q` scoring `< 50 ms` (`0` extra LLM tokens). |
| **Caps & Bounds** | `cooldown_seconds >= 60`; `max_retries <= 2`; `max_turns <= 15`; `cost_cap_usd <= 2.00`; `watchdog_timeout_seconds <= 1800`; `min_oracle_score = 0.75` default; borderline critique window `[0.70, 0.80)` with `|critique_delta| <= 0.08`. |
| **Payload & Storage** | Max note/spec size `<= 204,800 B`; JSON writes via temp file + `os.fsync()` + `os.replace()`; JSONL appends via single locked `os.write()` + `os.fsync()`. |
| **Locking & Leases** | Lock timeout default `10.0 s`; Windows `msvcrt.locking` seeks to `0` (`os.SEEK_SET`) before every lock/unlock; `(pid, process_start_time)` lease check prevents PID reuse conflicts. |
| **Security & Isolation** | `0` `google-cloud-*` or `google-auth` deps; `0` open TCP ports; `shell=False` with `--` pathspec; `local_http` restricted to `127.0.0.1` / `::1` / `localhost`. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **Concurrent state writes / crash mid-write** | `AtomicFileLock` serializes access; `os.replace` preserves prior valid JSON if serialization fails; orphan `.tmp` files are unlinked in `except` cleanup. |
| **Recycled OS PID matches stale lease** | `ProcessLeaseRegistry` compares `process_start_time` from `/proc/<pid>/stat` against recorded value and reclaims stale leases automatically. |
| **Worker modifies existing test assertions to fake green** | `oracle.py` G4 immutability check detects changed existing test hashes/AST assertions, forces `S_test = 0` and `Q = 0.0`, and blocks promotion. |
| **Repeating error signature with differing line timings/paths** | `normalize_failure_output()` strips temp worktree paths, hex pointers, and durations so `Sig_failure` matches reliably and trips `STUCK` on strike 2. |
| **Secret or banned prose inside generated text** | `linter.py` aborts before disk write, raises `LintError` carrying rule label + SHA-256 only, and never echoes raw secret text. |

### Abort Criteria & Rollback
- **Abort Criteria:** Stop Phase 1 sign-off immediately if any `google-cloud-*`/`google-auth` dependency enters `pyproject.toml` or `src/`, if `S_test == 0` can yield `Q > 0`, if `ActionVerdict` can be bypassed downstream, or if any of the `34` Phase 1 tests fail or skip.
- **Rollback:** Revert `src/better_call_bot/` and `tests/` changes via `git checkout -- .` (returning cleanly to baseline `a09e49a`).

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P1-01` | `uv sync` & AST import isolation scan | `uv sync --python 3.12 && uv run --python 3.12 pytest tests/test_spec_and_action_gate.py -k isolation` | `0` cloud/auth dependencies or imports; `uv sync` exits `0`. |
| `FR-P1-02` | Concurrent `flock`, mocked `win32` `msvcrt` seek-0 & PID lease tests | `uv run --python 3.12 pytest tests/test_locking_and_leases.py` | `8/8` tests pass: `0` lost updates, exact `lseek(0)` -> `locking` -> `lseek(0)` -> `unlock` trace, dead/recycled leases reclaimed. |
| `FR-P1-03` | Spec loader, containment, 4-tier precedence & cap tests | `uv run --python 3.12 pytest tests/test_spec_and_action_gate.py -k spec` | Valid specs load with Unicode normalization and 4-tier mode resolution; escapes/bad caps raise `BotSpecError`. |
| `FR-P1-04` | Mode/tool, loopback & ToS rejection tests | `uv run --python 3.12 pytest tests/test_spec_and_action_gate.py -k tos` | `semi` write tool, `auto` `ide`, Colab/ngrok/OAuth paths, and non-loopback `local_http` rejected. |
| `FR-P1-05` | Single-authority `ActionVerdict` alignment tests | `uv run --python 3.12 pytest tests/test_spec_and_action_gate.py -k action_verdict` | `10/10` tests pass in `test_spec_and_action_gate.py`; diverging dispatch flags raise `ActionVerdictMismatchError`. |
| `FR-P1-06` | Secret/PII, banned-prose, cap & `archive_to_old` tests | `uv run --python 3.12 pytest tests/test_spec_and_action_gate.py -k linter` | Secrets rejected without literal leakage; banned prose caught; `archive_to_old` moves safely to `old/`. |
| `FR-P1-07` | Gate 1 `TriggerHash` skip, loop drop & tier routing tests | `uv run --python 3.12 pytest tests/test_gates_pipeline.py -k gate1` | Unchanged `TriggerHash` skips in `< 100 ms` (`0` calls); `X-Bot-Execution-ID` dropped; tiers & classes accurate. |
| `FR-P1-08` | Gate 2A oracle, delete block & G4 test-immutability tests | `uv run --python 3.12 pytest tests/test_gates_pipeline.py -k oracle` | Shell-free runs work; deletes/secrets/existing-test-edits force `S_test = 0`. |
| `FR-P1-09` | Gate 2B `Q` formula, cosmetic drop & ranking tests | `uv run --python 3.12 pytest tests/test_gates_pipeline.py -k judge` | `Q` math exact (`< 50 ms`), `S_test=0 => Q=0`, cosmetic diffs dropped, `Q < 0.75` quarantined, ties deterministic. |
| `FR-P1-10` | Gate 3 caps & normalized 2-strike `Sig_failure` tests | `uv run --python 3.12 pytest tests/test_gates_pipeline.py -k stop_policy` | `16/16` tests pass in `test_gates_pipeline.py`; 2 matching failures lock `STUCK` in `.bcb/bot-ledger.json`. |

*(Verification coverage: **10 of 10 P0 requirements** have explicit executable proofs totaling **34/34** Phase 1 tests.)*

---

## 9. Bottlenecks & Trade-offs

1. **`Sig_failure` Normalization Sensitivity:** Hashing raw `Stderr || Traceback` without normalization causes false-negative loop misses because temporary worktree paths (`.bcb/worktrees/<id>/`), memory addresses (`0x7f...`), and elapsed timings change on every retry. **Mitigation:** `normalize_failure_output()` strips transient paths, hex pointers, and timing strings prior to SHA-256 hashing.
2. **G4 Test Immutability vs. Legitimate Test Fixes:** Hashing whole pre-existing test files blocks `bug_hunter` from adding a new regression test to an existing `tests/test_*.py` file. **Mitigation:** `verify_test_immutability()` hashes existing test function/assertion nodes (permitting purely additive new `def test_*` cases while rejecting edits/deletions to existing test bodies unless `--allow-test-edit` is set).
3. **Reconciliation with Prior Draft (`1011` -> `1043`):** Existing uncommitted Phase 1 code implemented the earlier `1011` `0..100` `judge.py` scale (`S >= 65.0`), lacked `action_gate.py`, `.bcb/config.yaml` 4-tier mode precedence, G4 test-immutability lock, and `S_test * (...)` `Q` formula (`[0.0, 1.0]`). **Mitigation:** Reconcile Phase 1 modules and `tests/` to match `PHASE_1_SPEC.md` (`34/34` tests) before starting Phase 2.
