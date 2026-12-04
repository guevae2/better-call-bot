# Better Call Bot (`BCB`) — Phase 5A Specification: Async Inbox Dispatcher, Single-Claim CAS Lock & `snapshot.md` Loop-Back (`v1.1.0-alpha`)

- **Status:** Spec Ready — Target Release `v1.1.0-alpha`
- **Depends On:** [PHASE_4_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_4_SPEC.md) (`v1.0.1` baseline at `3e97e50`, `134/134` cumulative tests green)
- **Source Architecture:** [BCB plan - bcb-v1-1-async-bus-fleet-ui-20261204-1646.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-1-async-bus-fleet-ui-20261204-1646.md)

---

## 1. Assumptions

- Phases 1–4 (`v0.1.0`–`v1.0.1` at commit `3e97e50`) are complete and passing (`134/134` `pytest` tests + `node ui/build.mjs --check`).
- Both `StandaloneAdapter` (`.bcb/inbox/*.md`) and `GoogleEcosystemAdapter` (`projects/<slug>/inbox/*.md` inside a local `agy-handoff-hub` Git clone or `--hub-dir` override) use one canonical addressed task schema with zero new runtime dependencies beyond `fastmcp>=2.12.0` and `pyyaml>=6.0`.
- When a Git hub remote (`origin`) is configured, non-force fast-forward `git push origin HEAD:main` acts as a linearizable Compare-And-Swap (CAS) across workstation timers (`systemd --user` / `launchd` / `/schedule`) and GitHub Actions runners; when offline or standalone, `AtomicFileLock` + bounded `claimed_task_ids` (`<= 512` FIFO) in `.bcb/bot-ledger.json` provides intra-host single-claim mutual exclusion.

---

## 2. Context & Scope

### Problem
1. Human/IDE architecture plans (`status: approved` without `target_bot`) share `inbox/` with async worker tasks; without explicit addressing and a cross-host atomic claim lock, workers either hijack interactive IDE plans or double-execute the same task across local timers and CI runners.
2. Allowing `--task` strings or `inbox/*.md` frontmatter to override `.bots/<name>.md` governance (`mode`, `allowed_tools`, `forbidden_paths`, `G4` test immutability, `Q >= 0.75`) or writing unguarded `snapshot.md` commits would enable prompt-injection privilege escalation and infinite CI push-run-push feedback loops.

### Outcome
- `better-call-bot` ships `v1.1.0-alpha` with `src/better_call_bot/dispatcher.py`, extended `adapters/{base,ecosystem}.py`, and extended `cli.py` enforcing **G10** ("Override Goal, Never Envelope") and **G11** (2-layer local `AtomicFileLock` + non-force Git fast-forward CAS single-claim lock & 3-breaker `snapshot.md` loop-back), verified by **`>= 18` new `pytest` tests** (**`>= 152` cumulative passing**).

### In-Scope (`v1.1.0-alpha`)
- `src/better_call_bot/dispatcher.py`: `TASK_FILENAME_RE`, `TaskValidationError`, `AddressedTask`, `ClaimResult`, `parse_inline_or_file_task()`, `parse_addressed_task()`, `discover_inbox_tasks()`, `validate_task_against_verdict()`, `build_task_messages()`, `compute_task_trigger_hash()`, `claim_inbox_task_atomic()`, `complete_claimed_task()`, `refresh_project_snapshot()`.
- `src/better_call_bot/adapters/{__init__,base,ecosystem}.py`: `resolve_inbox_dir()`, `discover_inbox_tasks()`, and `refresh_snapshot()` (`<= 16,384 B`).
- `src/better_call_bot/cli.py`: `bcb run [<bot>|--all] [--task <str|@file>] [--from-inbox] [--hub-dir <path>] [--max-tasks <N>] [--claim-mode auto|force-local]`.

### Out-of-Scope (Deferred to Phases 5B & 5C)
- `github-pr` / `github-inbox` GitHub Actions YAML renderers and `gates/github_trigger.py` (Phase 5B).
- `VALID_BOT_STAGES`, animated Fleet UI, `+ Add Bot` / `Workspace Settings` drawers, and `1.1.0` version bump (Phase 5C).
- Unconfirmed background `notebook-mcp-proxy` invocations (`confirmed=True` + `300 s` `approval_id` gate remains strictly manual).

---

## 3. Flows

### Flow 5A-1: `--task` Authority-Preserving Goal Override ("Override Goal, Never Envelope" — `G10`)
1. `cli._cmd_run` loads `repo_cfg = load_repo_config(...)` and `bot_spec = load_bot_spec(...)` from `.bots/<name>.md`, then freezes `verdict = evaluate_action_verdict(...)` **before** reading `--task` or `inbox/*.md`.
   - *Branch — Task payload specifies `mode`, `allowed_tools`, `forbidden_paths`, `allow_test_edit`, or `min_oracle_score`:* Task-level authority keys are ignored/rejected; `ActionVerdict` remains immutable from `.bots/<name>.md` + `.bcb/config.yaml` + CLI/env mode flags.
2. Dispatcher validates `task.goal` (`<= 1,024 B`, single-line) and `task.body` (`<= 32,768 B`) via `linter.check_no_secrets()`, `linter.check_no_banned_prose()`, and `spec._check_tos_and_oauth()`, and validates every `task.target_files` entry via `verify_verdict_alignment(verdict, target_paths=task.target_files, repo_root=repo)`.
   - *Branch — Secret detected, banned prose present, or any `target_files` entry matches `.git/`, `.bcb/`, `.github/`, `.env*`, `secrets/`, traversal `..`, or `verdict.forbidden_paths`:* Fails closed with `ActionVerdictMismatchError` / `LintError` **before** worktree provisioning (`0` LLM calls, `0` file writes).
3. Dispatcher computes task-bound `TriggerHash = SHA256(TargetBranch || CommitSHA || f"{signal}:{task_id}:{task_sha256}" || BotManifestHash)`, checks Gate 1 & Gate 3 guards, and frames the worker prompt with an immutable `system` boundary notice plus `<addressed_task task_id="..." target_files="...">...</addressed_task>` in `user` content.

### Flow 5A-2: `--from-inbox` Discovery, Affinity Filter & 2-Layer Single-Claim CAS Lock (`G11`)
1. `discover_inbox_tasks()` scans `projects/<slug>/inbox/*.md` (hub mode) or `.bcb/inbox/*.md` (standalone), checking filename regex `^[a-z0-9][a-z0-9-]{0,63}-\d{8}-\d{4}\.md$`, `_assert_contained_no_symlinks()`, `validate_markdown_note()`, `status == "approved"`, presence of `target_bot` (`BOT_NAME_RE`), absence of `bot_execution_id` / `x_bot_execution_id`, and `executor_preference` affinity (`local` vs `cloud` vs `any`).
   - *Branch — `status: approved` file lacks `target_bot`, has `status != "approved"`, or resides in `inbox/old/`:* Skipped completely untouched (`0` mutations, `0` archive moves) so IDE architecture plans coexist safely.
   - *Branch — `executor_preference == "cloud"` on local host (`GITHUB_ACTIONS != "true"`) without `--claim-mode force-local`, or `local` inside CI:* Skipped without claiming so `$0` local hardware retains local-only work.
2. If a remote Git origin exists on the hub repo, runner executes `git pull --ff-only`; then acquires intra-host `AtomicFileLock(inbox_dir / ".claim.lock")`, verifies `task_id` is absent from `.bcb/bot-ledger.json` `claimed_task_ids` (`<= 512` FIFO), moves `inbox/<f>.md` -> `inbox/old/<f>.md` stamped `status: claimed`, `claim_execution_id`, and `runner_id`, and executes `git commit` + non-force `git push origin HEAD:main`.
   - *Branch — `git push` exits non-zero (race contention):* Runner fetches `origin/main` and inspects whether `inbox/<f>.md` is already gone / moved to `inbox/old/`. If already claimed, runner runs `git reset --hard origin/main`, logs `skipped_already_claimed_remote`, and exits `0` with `0` inference calls. If an unrelated `projects/<other>/` path changed while `inbox/<f>.md` remains `status: approved`, runner rebases and retries up to `max_cas_retries = 2`.
3. Winning runner (or standalone host under `AtomicFileLock`) provisions `.bcb/worktrees/<task-id>` and dispatches up to `--max-tasks` (default `1`) bounded 3-Gate workers.

### Flow 5A-3: Post-Run Receipt Transition, `snapshot.md` Loop-Back & Anti-Loop Drop (`G11`)
1. `complete_claimed_task()` atomically updates `inbox/old/<f>.md` frontmatter from `status: claimed` to `completed` (for `bundled` / `draft_staged`), `quarantined` (on Gate 2 fail / quarantine), or `stuck` (on Gate 3 `STUCK`), stamping `completed_at`, `worker_status`, and `proposal_id`, and records `task_id` in `claimed_task_ids`.
2. When `GoogleEcosystemAdapter` hub is active, `refresh_project_snapshot()` updates `projects/<slug>/snapshot.md`: preserves `project`, `project_slug`, `tag`; updates `git_sha`, `updated`, `source: better-call-bot`, `bot_execution_id: <exec_id>`; upserts `## Latest BCB Async Run` (`<= 1,500 B`); validates via `linter.validate_artifact("snapshot", rendered)` (`<= 16,384 B`); and pushes `snapshot.md` + `inbox/old/<f>.md` with commit trailer `X-Bot-Execution-ID: <exec_id>`.
   - *Branch — CI run (`GITHUB_ACTIONS == "true"`) produces a promoted `mode: auto` bundle (`S_test == 1`, `Q >= 0.75`):* Calls `actions.create_draft_pr_or_fallback()` to push `bot/<role>/<slug>-YYYYMMDD-HHMM` and open a Draft PR (`--draft`, `0` auto-merge).
   - *Branch — Re-ingested commit/note carries `bot_execution_id` or `X-Bot-Execution-ID`:* Gate 1 (`is_bot_originated_event`) and `stop_policy.check_pre_run_guards` drop the event immediately (`0` re-triggers).

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P5A-01` | **P0** | `dispatcher.parse_addressed_task()` and `discover_inbox_tasks()` MUST require BOTH `status == "approved"` and `target_bot` matching `BOT_NAME_RE`, valid filename `^[a-z0-9][a-z0-9-]{0,63}-\d{8}-\d{4}\.md$`, direct containment in `inbox/` (`_assert_contained_no_symlinks`), `linter.validate_markdown_note()` compliance, and absence of `bot_execution_id`/`x_bot_execution_id`; non-task `status: approved` plans lacking `target_bot` MUST remain untouched. | Tests confirm `status: approved` plans without `target_bot` and `status: draft` notes are skipped with `0` mutations and `0` moves to `inbox/old/`. |
| `FR-P5A-02` | **P0** | `discover_inbox_tasks()` MUST enforce `executor_preference` (`any`, `local`, `cloud`): `local` tasks claim only when `GITHUB_ACTIONS != "true"`, and `cloud` tasks claim only when `GITHUB_ACTIONS == "true"` unless `--claim-mode force-local` is explicitly passed. | Tests verify `local` vs `cloud` vs `any` filtering under simulated CI and workstation env vars, including `--claim-mode force-local`. |
| `FR-P5A-03` | **P0** | `[G10]` `--task` and `--from-inbox` MUST evaluate `ActionVerdict` from `.bots/<name>.md` + `.bcb/config.yaml` + CLI/env flags BEFORE reading task payloads; validate `task.goal` (`<= 1,024 B`, single-line) and `task.body` (`<= 32,768 B`) for secrets/banned prose/ToS; enforce `verify_verdict_alignment(verdict, target_paths=task.target_files, repo_root=repo)`; frame task data in `<addressed_task>` delimiters; and compute task-bound `TriggerHash`. | Tests verify task payloads cannot widen `mode: semi`, `allowed_tools`, `forbidden_paths`, `G4` test immutability, or `Q >= 0.75`, and reject `target_files` (or `@file`) targeting `.bcb/`, `.github/`, `.git/`, `.env*`, or `secrets/`. |
| `FR-P5A-04` | **P0** | `[G11]` `claim_inbox_task_atomic()` MUST serialize local claims via `AtomicFileLock(inbox_dir / ".claim.lock")`, reject `task_id` already in `.bcb/bot-ledger.json` `claimed_task_ids` (`<= 512` FIFO), atomically move `inbox/<f>.md` -> `inbox/old/<f>.md` (`status: claimed` + `claim_execution_id`), and perform non-force `git push origin HEAD:main` CAS when a Git origin exists (`max_cas_retries = 2` only on unrelated project edits; losing runner runs `git reset --hard origin/main`, logs `skipped_already_claimed_remote`, and exits `0` with `0` LLM calls). | Concurrent bare-Git-origin race test proves `1` winner and `1` clean `already_claimed` exit `0` with `0` duplicate inference runs. |
| `FR-P5A-05` | **P0** | `complete_claimed_task()` MUST atomically transition `inbox/old/<file>.md` from `status: claimed` to `completed`, `quarantined`, or `stuck`, stamping `completed_at`, `worker_status`, and `proposal_id`, and append `task_id` to bounded `claimed_task_ids` (`<= 512` FIFO). | Tests assert exact receipt state transitions across `bundled`, `quarantined`, and `STUCK` outcomes plus FIFO eviction at `512` entries. |
| `FR-P5A-06` | **P0** | `[G11]` `refresh_project_snapshot()` MUST preserve `project`/`project_slug`/`tag`, stamp `git_sha`, `updated`, `source: better-call-bot`, and `bot_execution_id`, upsert `## Latest BCB Async Run` (`<= 1,500 B`), pass `linter.validate_artifact("snapshot", rendered)` (`<= 16,384 B`), push with `X-Bot-Execution-ID: <exec_id>`, and drop re-ingested bot-originated events in Gate 1 (`0` loops); background runs MUST NOT spawn `notebook-mcp-proxy`. | Tests verify `snapshot.md <= 16,384 B`, section `<= 1,500 B`, `bot_execution_id` Gate 1 drop (`0` re-triggers), and `0` unconfirmed `notebook-mcp-proxy` spawns. |
| `FR-P5A-07` | **P1** | `cli.py` MUST support `bcb run <bot> --task <str\|@file>` and `bcb run [<bot>\|--all] --from-inbox [--hub-dir <path>] [--max-tasks <N>] [--claim-mode auto\|force-local]`, and inside `GITHUB_ACTIONS == "true"` invoke `actions.create_draft_pr_or_fallback()` for promoted `mode: auto` bundles (`0` auto-merge). | End-to-end CLI tests verify `--task`, `--from-inbox --all --max-tasks`, and Draft PR fallback output in simulated CI env. |

---

## 5. Technical Contracts

### A. Addressed Task Schema (`projects/<slug>/inbox/<slug>-YYYYMMDD-HHMM.md` & `.bcb/inbox/`)
```yaml
---
project: Better Call Bot
project_slug: better-call-bot
tag: BCB
title: Fix edge-case crash on empty diff hunk header
status: approved                  # MUST equal exact string "approved"
target_bot: bug-hunter            # REQUIRED for worker pickup (BOT_NAME_RE)
task_id: bcb-task-20261204-1645   # Optional; defaults to <slug>:<stem>:<sha256[:12]>
executor_preference: any          # any | local | cloud (default: any)
signal: failing_test              # Optional Gate 1 signal override (default: inbox_task)
target_files:                     # Optional narrowing hints; checked against forbidden_paths
  - "src/better_call_bot/gates/judge.py"
updated: 2026-12-04 16:45 +08:00
source: web-planner
---
```

### B. Interfaces (`dispatcher.py`, `adapters/`, `cli.py`)
```python
TASK_FILENAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}-\d{8}-\d{4}\.md$")
MAX_TASK_GOAL_BYTES = 1024
MAX_TASK_BODY_BYTES = 32768
MAX_CLAIMED_LEDGER_IDS = 512
MAX_SNAPSHOT_SECTION_BYTES = 1500

class TaskValidationError(ValueError): ...

@dataclass(frozen=True)
class AddressedTask:
    task_id: str
    path: Path | None
    filename: str
    project_slug: str
    tag: str
    title: str
    target_bot: str
    goal: str
    body: str
    executor_preference: Literal["any", "local", "cloud"]
    signal: str
    target_files: tuple[str, ...]
    task_sha256: str
    frontmatter: dict[str, Any]

@dataclass(frozen=True)
class ClaimResult:
    won: bool
    reason: str
    task: AddressedTask
    execution_id: str
    archived_path: Path | None
    runner_id: str
    cas_retries: int

def parse_inline_or_file_task(raw_task: str, *, repo_root: Path, target_bot: str, signal: str = "manual_task") -> AddressedTask: ...
def parse_addressed_task(path: Path, inbox_dir: Path) -> AddressedTask | None: ...
def discover_inbox_tasks(inbox_dir: Path, *, target_bot: str | None = None, is_cloud: bool | None = None, claim_mode: str = "auto", ledger: Mapping[str, Any] | None = None) -> list[AddressedTask]: ...
def validate_task_against_verdict(task: AddressedTask, verdict: ActionVerdict, repo_root: Path) -> None: ...
def build_task_messages(bot_spec: BotSpec, task: AddressedTask) -> list[dict[str, str]]: ...
def compute_task_trigger_hash(branch_name: str, commit_sha: str, task: AddressedTask, manifest_sha256: str) -> str: ...
def claim_inbox_task_atomic(task: AddressedTask, inbox_dir: Path, *, ledger_path: Path, hub_git_root: Path | None = None, remote_name: str = "origin", branch_name: str = "main", runner_id: str | None = None, max_cas_retries: int = 2, now: datetime | None = None) -> ClaimResult: ...
def complete_claimed_task(archived_path: Path, *, status: Literal["completed", "quarantined", "stuck"], worker_status: str, proposal_id: str | None, execution_id: str, now: datetime | None = None) -> Path: ...
def refresh_project_snapshot(snapshot_path: Path, *, project: str, project_slug: str, tag: str, git_sha: str, task_id: str, bot_name: str, worker_status: str, proposal_id: str | None, q_score: float | None, rebase_status: str | None, execution_id: str, hub_git_root: Path | None = None, remote_name: str = "origin", branch_name: str = "main", archived_receipt_path: Path | None = None, now: datetime | None = None) -> Path: ...
```
- `TriggerHash` for task-bound runs: `SHA256(TargetBranch || CommitSHA || f"{signal}:{task_id}:{task_sha256}" || BotManifestHash)`.

### C. State Transitions
- **Inbox Task Lifecycle:** `inbox/<f>.md` (`status: approved`) -> `inbox/old/<f>.md` (`status: claimed`, `claim_execution_id`) -> `inbox/old/<f>.md` (`status: completed | quarantined | stuck`, `completed_at`, `worker_status`, `proposal_id`).
- **Ledger Deduplication:** `.bcb/bot-ledger.json` stores `claimed_task_ids: list[str]` (bounded FIFO `<= 512` IDs).

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Input & Artifact Caps** | `task.goal <= 1,024 B` (single-line); `task.body <= 32,768 B`; inbox note `<= 204,800 B`; `snapshot.md` `## Latest BCB Async Run` section `<= 1,500 B`; total `snapshot.md <= 16,384 B`. |
| **Concurrency & Retries** | `max_cas_retries = 2`; default `--max-tasks = 1`; `claimed_task_ids` capped at `512` FIFO entries; `0` force pushes (`git push --force` forbidden). |
| **Resource & Security** | `0` LLM calls on lost CAS race, skipped non-task plans, or Gate 1 `bot_execution_id` drops; `0` unconfirmed `notebook-mcp-proxy` spawns; `0` auto-merges; `>= 18` new tests (`>= 152` cumulative). |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **Concurrent local timer + CI runner claim race** | Non-force `git push origin HEAD:main` succeeds for exactly `1` runner; loser detects `inbox/<f>.md` already archived on `origin/main`, executes `git reset --hard origin/main`, logs `skipped_already_claimed_remote`, and exits `0` (`0` LLM calls). |
| **Unrelated `projects/<other>/` commit collides during claim push** | Runner fetches `origin/main`, verifies `inbox/<f>.md` still has `status: approved` on remote, rebases cleanly up to `max_cas_retries = 2`, and retries push. |
| **Task injects `target_files: [".bcb/config.yaml"]` or `mode: auto`** | `ActionVerdict` freezes from `.bots/<name>.md` before task parsing; `verify_verdict_alignment()` raises `ActionVerdictMismatchError` before worktree setup (`0` writes). |
| **`snapshot.md` approaches `16,384 B` or section exceeds `1,500 B`** | `refresh_project_snapshot()` replaces the existing `## Latest BCB Async Run` block in-place (truncated cleanly to `<= 1,500 B`) and validates via `linter.validate_artifact("snapshot", rendered)` before atomic write; fails closed if total exceeds `16,384 B`. |
| **Hub remote offline or missing** | `GoogleEcosystemAdapter` / `StandaloneAdapter` falls back to local `AtomicFileLock` + `.bcb/bot-ledger.json` `claimed_task_ids` without touching remote refs. |

### Abort Criteria & Rollback
- **Abort Criteria:** Halt `v1.1.0-alpha` if `< 152` tests pass, if a `status: approved` plan missing `target_bot` is moved/executed, if any concurrent bare-origin race test runs the same task twice, if `--task` alters `ActionVerdict`, or if `snapshot.md` triggers a second Gate 1 run.
- **Rollback:** Disable `--from-inbox` cron/workflow triggers, run `git reset --hard origin/main` on the hub clone if a claim commit failed mid-flight, and move any stranded receipt from `inbox/old/` back to `inbox/` if manual re-run is desired.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P5A-01` | Plan coexistence & schema validation test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k schema` | `status: approved` plans missing `target_bot` stay untouched; invalid filenames/symlinks/secrets fail closed. |
| `FR-P5A-02` | Executor affinity (`local` / `cloud` / `any`) test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k affinity` | `local` skipped in `GITHUB_ACTIONS=true`; `cloud` skipped locally unless `--claim-mode force-local`. |
| `FR-P5A-03` | `G10` envelope immutability & `target_files` lock test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k authority` | `--task` / inbox payloads cannot relax `mode`, `allowed_tools`, `forbidden_paths`, `G4`, or `Q >= 0.75`. |
| `FR-P5A-04` | Concurrent local vs bare-Git-origin CAS race test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k cas_race` | Exact `1` claim winner executes worker; losing runner resets cleanly and exits `0` with `0` LLM calls. |
| `FR-P5A-05` | Receipt lifecycle & `claimed_task_ids` FIFO test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k receipt` | `claimed` transitions atomically to `completed`/`quarantined`/`stuck`; FIFO caps at `512`. |
| `FR-P5A-06` | `snapshot.md` loop-back & Gate 1 anti-loop test | `uv run --python 3.12 pytest tests/test_inbox_dispatcher.py -k snapshot_loop` | Section `<= 1,500 B`, total `<= 16,384 B`, `bot_execution_id` stamped, Gate 1 drops re-ingestion (`0` re-triggers). |
| `FR-P5A-07` | Full Phase 5A CLI + cumulative suite gate | `uv run --python 3.12 pytest -v` | `>= 18` new tests pass in `test_inbox_dispatcher.py`; `>= 152` cumulative tests pass. |

*(Verification coverage: **7 of 7 requirements** (`6` P0, `1` P1) have explicit executable proofs totaling **>= 18** new tests, **>= 152** cumulative.)*

---

## 9. Bottlenecks & Trade-offs

1. **Git Push CAS Contention on Shared Multi-Project Hub:** Pushing claim commits directly to `hub main` serializes claims across all projects in `agy-handoff-hub`; high multi-bot frequency could cause push retries. **Mitigation:** Limit automatic rebase retries (`max_cas_retries = 2`) strictly to non-conflicting commits on other `projects/<other>/` paths and default `--max-tasks` to `1`.
2. **`snapshot.md` `16,384 B` Ceiling Over Long History:** Appending every async run summary indefinitely would breach `linter.MAX_SNAPSHOT_BYTES` (`16 KiB`) and break `snapshot.md` syncs. **Mitigation:** Upsert a single bounded `## Latest BCB Async Run` section (`<= 1,500 B`) in place rather than appending an unbounded log.
3. **Mid-Run Crash Leaving `status: claimed` Receipt:** If a worker is killed with `SIGKILL` after claiming `inbox/old/<f>.md` but before `complete_claimed_task()`, the task remains `claimed` so another runner will not silently duplicate work or loop on a broken task. **Mitigation:** Pair `claimed` state with `ProcessLeaseRegistry` PID leases and surface stale `claimed` receipts in `bcb status` for explicit operator re-queue.
