# Phase 6 Spec — Single Rolling Conversation Per Repo (`v1.2.0`)

> **Status:** Approved (Validated Q1–Q4) (`v1.2.0` / **G15**)  
> **Parent Index:** [Compiled Spec Index](file:///home/ed/Dev/better-call-bot/docs/specs/README.md)  
> **Baseline:** `guevae2/better-call-bot` `main` @ `7de0175` (`v1.1.1`, `250/250` `pytest` passing)

---

## 1. Assumptions

- Verified baseline is `guevae2/better-call-bot` `main` @ `7de0175` (`v1.1.1`, `250/250` `pytest` passing, Python `>=3.12,<3.14`, `uv`, `dashboard.html` `245,504 B <= 245,760 B`, `mcp_server.py` locked at `7` tools, `ecosystem-hub-mcp` untouched at `9` tools, live `better-call-bot-watch` sidecar enabled and verified).
- `better-call-bot` (`BCB`) stays 100% standalone (`pyproject.toml` locked at `["fastmcp>=2.12.0", "pyyaml>=6.0"]`, `0` `shell=True`, `0` cloud/auth SDKs, **G14** zero writes to `<config_dir>/config.json` or `user_config.json`).
- Live `agentapi` CLI contracts verified at `--help` and runtime:
  - `agentapi new-conversation [--model=...] [--title=<title>] [--profile=...] [--] <prompt>`
  - `agentapi get-conversation-metadata <conversation_id>` -> exit `0` returning JSON `{"response": {"conversationMetadata": {"metadata": {"rootConversationId": "...", "workspaceUris": [...], "projectId": "...", "createdAt": "..."}}}}`; exit `1` returning JSON `{"response": {}, "error": "rpc error: code = NotFound ..."}` when missing or deleted.
  - `agentapi send-message [--title=<title>] [--as-user [--model=...]] <recipient_id> <content>` -> `--as-user` is documented as available only to sidecars.
- Sidecar `agent_permissions` preserves strict read-only review (`A2`) and single global `--all-repos` default (`A1`).

---

## 2. Context & Scope

- **Problem:** In `v1.1.1`, every new verified batch of `.bot-proposals/` or inbox tasks calls `agentapi new-conversation`, creating a brand-new conversation thread each time. Across multiple repositories over days or weeks, this fragments Morning Review context and clutters the user's conversation list; conversely, appending blindly to an unverified thread fails silently if the user deleted/archived the chat or bloats its context window indefinitely.
- **Outcome:** Ship `v1.2.0` (Phase 6) maintaining **one bounded rolling conversation per repository** inside `<repo>/.bcb/wake-thread.json`, probing thread liveness before append via `agentapi get-conversation-metadata`, continuing active threads via `agentapi send-message`, auto-rotating cleanly on missing/archived/stale/high-turn threads (bounded to `1` fallback retry, `0` duplicate wakes), preserving strictly zero-write `--dry-run`, exposing `--thread-mode {rolling,fresh}` + `--reset-thread` + read-only `bcb doctor` / `bcb status` thread telemetry, and adding `>= 22` regression tests (`>= 272` cumulative `pytest` green).
- **In-scope:**
  - Validated **Q1–Q4** operator decisions locked:
    - **Q1 (Default Mode):** `bcb watch` and `antigravity-sidecar` default to `--thread-mode rolling` (`--thread-mode fresh` opt-out).
    - **Q2 (Rotation Caps):** Auto-rotate after `20` wakes (`max_thread_turns=20`) OR `14` days (`max_thread_age_days=14`) (configurable), plus immediately if archived/deleted.
    - **Q3 (`--as-user` Fallback):** Try `agentapi send-message --as-user` first; if rejected as a non-sidecar caller, retry `send-message` without `--as-user` (rotate to `new-conversation` only on dead/archived thread).
    - **Q4 (Live Smoke Gate):** All `>= 272` automated tests AND the 3-step live workstation smoke test (`create` -> `append` -> `auto-rotate`) MUST pass BEFORE pushing `v1.2.0`.
  - `src/better_call_bot/watcher.py`: atomic `<repo>/.bcb/wake-thread.json` state store + `<repo>/.bcb/wake-thread-history.jsonl` archive log, defensive `conversation_id` parser from `agentapi new-conversation` stdout (nested JSON keys + strict UUID regex fallback), `check_agentapi_conversation_alive()` via `get-conversation-metadata`, rolling append via `send-message`, bounded `1`-attempt rotation fallback to `new-conversation`, configurable rotation caps (`max_thread_turns=20`, `max_thread_age_days=14`), `repo_path` binding check, `reset_watch_thread()`, and strictly zero-write `dry_run=True` planning preview (`planned_action: "new" | "append" | "rotate"`).
  - `src/better_call_bot/scheduler.py`: `--thread-mode {rolling,fresh}` support on `antigravity-sidecar` args and `inspect_antigravity_sidecars()` validation of `--thread-mode` flags.
  - `src/better_call_bot/cli.py`: `bcb watch [--thread-mode {rolling,fresh}] [--max-thread-turns N] [--max-thread-age-days D] [--reset-thread]`, `bcb schedule --render antigravity-sidecar [--thread-mode {rolling,fresh}]`, and read-only `wake_thread` summary in `bcb doctor` and `bcb status`.
  - `tests/test_rolling_thread_wake.py`: `>= 22` new unit/integration tests proving `FR-P6-01`..`FR-P6-08`.
  - `1.2.0` manifest parity (`pyproject.toml`, `src/better_call_bot/__init__.py`, `plugin/better-call-bot/plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, rebuilt `dashboard.html <= 245,760 B`), `README.md`, `docs/ARCHITECTURE.md`, `skills/better-call-bot/SKILL.md`.
- **Out-of-scope:**
  - Modifying `<config_dir>/config.json`, `user_config.json`, or Antigravity internal storage (**G14**).
  - Altering `mcp_server.py` (`7` tools locked) or `ecosystem-hub-mcp` (`9` tools untouched).
  - Deleting or archiving remote/IDE conversation transcripts (`agentapi` exposes no delete RPC; `BCB` rotates only its local pointer).

---

## 3. Flows

### Flow A — Rolling Wake Lifecycle (`bcb watch --wake review --thread-mode rolling`)
1. Run `v1.1.1` watch discovery (decoupled `HTTP 304` + local `.bot-proposals/` + inbox scan) and check `(project_slug, content_sha256)` in `<repo>/.bcb/wake-ledger.jsonl`.
   - *Branch A1 (Idle, `wake == "none"`, or `content_sha256` already marked `woken` in `wake-ledger.jsonl`):* Return `idle` / `idle_not_modified` / `quiet` / `deduplicated` with `0` `agentapi` subprocess calls.
2. Read `<repo>/.bcb/wake-thread.json` (read-only if `dry_run=True`, locked via `AtomicFileLock` otherwise; fail closed on symlink).
   - *Branch A2 (`thread_mode == "fresh"`):* Skip `get-conversation-metadata` and jump directly to Step 4 (`new-conversation`, `delivery="new"`, preserving any prior rolling state untouched unless replaced by `--reset-thread`).
   - *Branch A3 (Missing/corrupt `wake-thread.json`, `repo_path` mismatch, invalid `conversation_id`, `turn_count >= max_thread_turns`, or thread age `>= max_thread_age_days`):* Record `rotation_reason` (`"missing" | "corrupt" | "repo_mismatch" | "invalid_id" | "max_turns" | "max_age"`), skip `get-conversation-metadata`, and jump to Step 4 (`new-conversation`).
3. Probe liveness of `conversation_id` (`^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$`, never leading `-`) via `[resolved_bin, "get-conversation-metadata", conversation_id]` (`shell=False`, `timeout <= 15.0 s`).
   - *Branch A4 (`dry_run == True`):* Skip mutating `send-message` and `new-conversation` RPCs and return `status: "dry_run"` with `planned_action` (`"new" | "append" | "rotate"`), `conversation_id`, `cmd`, `title`, `prompt`, `cwd`, and `0` disk writes.
   - *Branch A5 (Probe exit != `0`, JSON `error` non-empty, `archived`/`isArchived` true, or `workspaceUris` explicitly conflicts with `safe_repo`):* Record `rotation_reason = "not_found_or_archived" | "workspace_mismatch"` and jump to Step 4 (`new-conversation`).
   - *Branch A6 (Probe healthy):* Invoke `agentapi send-message` per Q3 policy (`[--as-user]`, `f"--title={safe_ascii_title}"`, `conversation_id`, `prompt`, `shell=False`, `timeout <= 30.0 s`).
     - *Sub-branch A6a (Exit `0`):* Under lock, increment `turn_count`, update `last_woken_at` and `last_content_sha256` atomically in `wake-thread.json`, append `woken` record (`delivery="append"`, `conversation_id`) to `wake-ledger.jsonl`, and return `status="woken"`, `delivery="append"`, `conversation_id`.
     - *Sub-branch A6b (Terminal thread error — `NotFound`, archived, or invalid recipient TOCTOU):* Perform **at most `1`** bounded fallback to Step 4 (`rotation_reason="send_failed_terminal"`).
     - *Sub-branch A6c (Transient error — timeout, transport failure, or caller permission rejection when fallback disallowed):* Return `status="error"`, `woken=False`; leave existing `wake-thread.json` untouched and do **not** write `woken` to `wake-ledger.jsonl` so the next tick retries cleanly.
4. Start a fresh conversation via `[resolved_bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]` (`shell=False`, `timeout <= 30.0 s`).
   - *Branch A7 (Exit != `0` or timeout):* Return `status="error"`, `woken=False`; preserve prior `wake-thread.json` untouched and do **not** mark digest woken in `wake-ledger.jsonl`.
   - *Branch A8 (Exit `0`):* Parse `conversation_id` from stdout (check JSON `conversationId`, `conversation_id`, `rootConversationId`, nested under `response` / `conversationMetadata.metadata`, then strict UUID regex fallback).
     - *Sub-branch A8a (ID parsed):* If prior active `wake-thread.json` existed, append it with `rotated_at` and `rotation_reason` to `wake-thread-history.jsonl`, atomically write new `wake-thread.json` (`turn_count=1`), append `woken` to `wake-ledger.jsonl`, and return `status="woken"`, `delivery="new" | "rotated"`, `conversation_id`.
     - *Sub-branch A8b (Stdout yields no valid ID):* Append `woken` to `wake-ledger.jsonl` (`conversation_id=None`, `warning="conversation_id_unparsed"`), archive stale `wake-thread.json` if rotating, and return `status="woken"`, `warning="conversation_id_unparsed"` without crashing or double-waking.

### Flow B — Explicit Thread Reset (`bcb watch --repo <path> --reset-thread`)
1. If `--dry-run`: inspect `.bcb/wake-thread.json` read-only and report `{status: "dry_run", reset: false, had_active_thread: bool, active_conversation_id: str | None}` (`0` disk writes).
2. Otherwise acquire `AtomicFileLock` on `wake-thread.json`: if active record exists, append it with `rotation_reason="manual_reset"` and `rotated_at` to `wake-thread-history.jsonl` (zero-delete audit trail) and remove `.bcb/wake-thread.json` so the next wake opens a fresh thread.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
| :--- | :---: | :--- | :--- |
| `FR-P6-01` | **P0** | `watcher.py` MUST persist per-repo active thread state atomically in `<repo>/.bcb/wake-thread.json` and append rotated/reset records to `<repo>/.bcb/wake-thread-history.jsonl`, enforcing symlink containment, `repo_path` canonical equality, and `^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$` `conversation_id` validation. | Unit tests prove atomic write, history append on rotation, symlink rejection, `repo_path` mismatch invalidation, and rejection of flag-like (`-foo`) or malformed IDs. |
| `FR-P6-02` | **P0** | `extract_conversation_id(stdout: str)` MUST parse `conversation_id` defensively from JSON payloads (top-level or nested) and strict UUID regex fallback, and `invoke_agentapi_wake()` MUST degrade safely without crashing or double-waking if `stdout` contains no parseable ID. | Tests cover JSON variants, UUID plain text output, and empty/unparseable stdout (`woken: True` logged in ledger, `warning == "conversation_id_unparsed"`). |
| `FR-P6-03` | **P0** | `check_agentapi_conversation_alive()` MUST invoke `[bin, "get-conversation-metadata", conversation_id]` (`shell=False`, `1.0 s <= timeout <= 15.0 s`) and classify exit != `0`, non-empty JSON `"error"`, archived metadata, or mismatched `workspaceUris` cleanly as not alive without raising unhandled exceptions. | Live-schema metadata JSON returns alive; `NotFound` exit `1`, archived JSON, wrong-repo `workspaceUris`, and subprocess timeout return `alive=False` with exact reason. |
| `FR-P6-04` | **P0** | Rolling append MUST invoke `[bin, "send-message", ...]` (`shell=False`, `timeout <= 30.0 s`) per validated Q3 `--as-user` contract, increment `turn_count` atomically on exit `0`, perform at most `1` fallback rotation to `new-conversation` on terminal missing/archived thread error, and preserve thread state + withhold ledger `woken` on transient errors. | Mocked subprocess sequences prove: append exit `0` (`turn_count += 1`), terminal send failure -> `1` fallback `new-conversation` (`delivery="rotated"`), transient failure -> `0` rotation & no ledger entry. |
| `FR-P6-05` | **P0** | `watcher.py` MUST enforce configurable context-bloat rotation limits (`max_thread_turns` default `20`, range `1..100`; `max_thread_age_days` default `14`, range `1..90`), support `thread_mode in ("rolling", "fresh")`, and keep `dry_run=True` strictly zero-disk-mutation while reporting `planned_action` (`"new" | "append" | "rotate"`). | Tests verify auto-rotation at `turn_count >= max_thread_turns` and age `>= max_thread_age_days`, invalid range rejection, `fresh` bypass, and byte-identical filesystem under `dry_run=True`. |
| `FR-P6-06` | **P1** | `bcb watch` and `run_watch_all_repos()` MUST support `--thread-mode`, `--max-thread-turns`, `--max-thread-age-days`, and `--reset-thread` (zero-write under `--dry-run`, archiving to history before unlink otherwise), keeping per-repo failures isolated across multi-repo sweeps. | Multi-repo test verifies independent `wake-thread.json` per repo, `--reset-thread` archiving + unlink, and `--dry-run --reset-thread` zero-write preview. |
| `FR-P6-07` | **P1** | `bcb doctor` and `bcb status` MUST expose read-only `wake_thread` diagnostics (active ID, turn count, age, corrupt JSON warning without crashing), and `scheduler.py` MUST accept `--thread-mode {rolling,fresh}` on `antigravity-sidecar` and validate it read-only in `inspect_antigravity_sidecars()`. | CLI tests verify `bcb doctor` / `bcb status` JSON output on healthy, missing, and corrupt `wake-thread.json`, plus `sidecar.json` rendering and validation of `--thread-mode`. |
| `FR-P6-08` | **P1** | All release manifests (`pyproject.toml`, `__init__.py`, `plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`) MUST align on `1.2.0`, rebuild `dashboard.html <= 245,760 B`, preserve the `7`-tool MCP lock & untouched `9`-tool `ecosystem-hub-mcp`, and pass `validate_content()` on all docs with `0` banned words or secrets. | Release parity test, `uv sync --python 3.12 --locked --check`, `node ui/build.mjs --check`, `npm --prefix ui run typecheck`, `validate_content()`, and MCP 7-tool tests all exit `0`. |

---

## 5. Technical Contracts

### 5.1 `<repo>/.bcb/wake-thread.json` & `wake-thread-history.jsonl` Schema

Active record (`wake-thread.json`):

```json
{
  "version": 1,
  "project_slug": "better-call-bot",
  "repo_path": "/abs/path/to/better-call-bot",
  "conversation_id": "7b425c5b-e503-4d31-8234-29c40db1ee4e",
  "created_at": "2026-12-04T13:50:00Z",
  "last_woken_at": "2026-12-04T13:55:00Z",
  "turn_count": 3,
  "last_content_sha256": "0d8895e4df517388210d4024160d1e47a2590f995d4b3e3e9233915cd22fef6d",
  "last_kind": "review"
}
```

Archived history record (`wake-thread-history.jsonl` — one JSON object per line, identical fields plus `"rotated_at"` and `"rotation_reason"`):

```json
{
  "version": 1,
  "project_slug": "better-call-bot",
  "repo_path": "/abs/path/to/better-call-bot",
  "conversation_id": "7b425c5b-e503-4d31-8234-29c40db1ee4e",
  "created_at": "2026-12-04T13:50:00Z",
  "last_woken_at": "2026-12-04T13:55:00Z",
  "turn_count": 20,
  "rotated_at": "2026-12-10T01:30:00Z",
  "rotation_reason": "max_turns"
}
```

### 5.2 Python Interfaces & Subprocess Argv Contracts

- `extract_conversation_id(stdout: str) -> str | None`
- `check_agentapi_conversation_alive(agentapi_bin: str, conversation_id: str, *, expected_repo: Path, timeout_seconds: float = 15.0) -> dict[str, Any]` (`{"alive": bool, "reason": str, "metadata": dict | None, "transient_error": bool}`)
- `reset_watch_thread(repo_root: Path, *, dry_run: bool = False) -> dict[str, Any]`
- `invoke_agentapi_wake(..., thread_mode: Literal["rolling", "fresh"] = "rolling", thread_path: Path | None = None, history_path: Path | None = None, max_thread_turns: int = 20, max_thread_age_days: int = 14) -> dict[str, Any]`
- Exact `agentapi` argv lists (`shell=False`):
  - Probe: `[resolved_bin, "get-conversation-metadata", validated_conversation_id]`
  - Append (`--as-user`, sidecar primary): `[resolved_bin, "send-message", "--as-user", validated_conversation_id, prompt]` (`--title` MUST be omitted when `--as-user` is set, per live `agentapi` CLI constraint).
  - Append (Q3 non-sidecar retry): `[resolved_bin, "send-message", f"--title={safe_ascii_title}", validated_conversation_id, prompt]`
  - Create / Rotate: `[resolved_bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]`

### 5.3 State Transitions (`wake-thread.json`)

| Current State | Trigger | Next State | Side Effect |
| :--- | :--- | :--- | :--- |
| `NONE` | Wake succeeds with parsed ID | `ACTIVE (turn_count=1)` | Write `wake-thread.json`, append `wake-ledger.jsonl` |
| `ACTIVE` | Metadata alive + append succeeds | `ACTIVE (turn_count += 1)` | Update `wake-thread.json`, append `wake-ledger.jsonl` |
| `ACTIVE` | Metadata dead/archived, cap hit, mismatch, corrupt, or terminal send fail | `ACTIVE (new ID, turn_count=1)` | Archive prior to `wake-thread-history.jsonl`, overwrite `wake-thread.json` |
| `ACTIVE` | Transient send/new error or timeout | `ACTIVE` (unchanged) | Return `status="error"`, `woken=False`, `0` ledger writes |
| `ACTIVE` | `bcb watch --reset-thread` | `NONE` | Archive prior to `wake-thread-history.jsonl`, remove `wake-thread.json` |

---

## 6. Non-Functional Requirements

- **Probe Timeout:** `1.0 s <= metadata_timeout <= 15.0 s`; write RPC timeout `1.0 s <= wake_timeout <= 30.0 s`.
- **Bounded Retry:** Maximum `1` fallback retry (`<= 2` write RPCs: `1` `send-message` + at most `1` `new-conversation`) per repo per tick.
- **Rotation Bounds:** `max_thread_turns` validated in `1..100` (default `20`); `max_thread_age_days` validated in `1..90` (default `14`).
- **Prompt Ceiling:** 1-line printable ASCII (`0x20..0x7E`), `<= 1,000` bytes, `0` `\r`/`\n`/`\u2028`/`\u2029`.
- **Dry-Run Immutability:** `0` filesystem creations and `0` byte modifications across `.bcb/` under `--dry-run`.
- **Bundle & Surface Locks:** `static/dashboard.html <= 245,760 B`, `mcp_server.py` locked at exact `7` tools (`1` visible + `6` `APP_ONLY`), `ecosystem-hub-mcp` untouched at `9` tools, `0` `shell=True`, `0` writes to `<config_dir>/config.json` (**G14**).

---

## 7. Failure Modes & Rollback

| Failure Scenario | Deterministic Handling |
| :--- | :--- |
| Conversation deleted or `NotFound` (`exit 1`) | Rotate cleanly (`rotation_reason="not_found_or_archived"`), archive old record to history, call `new-conversation`. |
| Conversation archived (`archived` / `isArchived: true`) | Rotate cleanly via `new-conversation`; never append to archived chats. |
| Race: thread deleted between metadata probe and `send-message` | Bounded `1`-attempt fallback to `new-conversation` (`rotation_reason="send_failed_terminal"`). |
| `--as-user` rejected when run outside Antigravity sidecar | Follow validated Q3 rule deterministically (retry without `--as-user`, or fail closed / fresh per selection). |
| Corrupt JSON or symlink at `wake-thread.json` | Symlink fails closed (`LintError` / error return); corrupt JSON moves safely / overwrites after history note and starts clean thread (`0` crashes). |
| `.bcb/` copied from another repository (`repo_path` mismatch) | Treat stored ID as non-matching (`rotation_reason="repo_mismatch"`), never send repo A alerts into repo B's chat. |
| `agentapi new-conversation` prints unparseable stdout | Still log `woken` in `wake-ledger.jsonl` (`warning="conversation_id_unparsed"`) to prevent wake storms, skip `wake-thread.json` overwrite of missing ID. |
| Network/daemon timeout on `send-message` or `new-conversation` | Return `status="error"`, `woken=False`; keep `wake-thread.json` and `wake-ledger.jsonl` unchanged so next tick retries safely. |

### Abort Criteria
Stop the build and revert if ANY of the following occurs:
1. Any `--dry-run` invocation creates or modifies `wake-thread.json`, `wake-thread-history.jsonl`, or `wake-ledger.jsonl`.
2. Any tick executes `> 2` `agentapi` write RPCs for one repository or creates duplicate conversations for an already-woken `(project_slug, content_sha256)`.
3. Any `bcb` code edits `<config_dir>/config.json`, breaks the `7`-tool MCP lock, exceeds `245,760 B` for `dashboard.html`, or adds dependencies outside `["fastmcp>=2.12.0", "pyyaml>=6.0"]`.

---

## 8. Verification Plan

**Coverage:** `8` of `8` (`100%`) `FR-P6-*` requirements have automated tests + verification commands below.

| Req ID | Test / Proof Method | Command or Step | Expected Result |
| :---: | :--- | :--- | :--- |
| `FR-P6-01` | Atomic `wake-thread.json`, history archive, symlink & `repo_path` mismatch tests | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "store or mismatch or symlink" -v` | Valid JSON written atomically, history preserved on rotate, symlinks rejected, mismatched repo rotated. |
| `FR-P6-02` | `extract_conversation_id()` JSON + UUID + unparseable graceful fallback tests | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "extract_conversation_id or unparsed" -v` | Parses nested JSON & UUID stdout cleanly; unparseable stdout logs ledger wake without crashing. |
| `FR-P6-03` | `check_agentapi_conversation_alive()` metadata probe tests | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "metadata" -v` | Active JSON -> `alive=True`; `NotFound`/archived/wrong-workspace/timeout -> `alive=False`. |
| `FR-P6-04` | Rolling append, Q3 `--as-user` contract, 1-shot terminal fallback & transient isolation | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "append or fallback or transient" -v` | Appends (`turn_count += 1`), rotates at most once on terminal error, preserves state on transient error. |
| `FR-P6-05` | Rotation caps (`max_turns`, `max_age`), `fresh` mode & zero-write `--dry-run` preview | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "rotation or dry_run or fresh" -v` | Auto-rotates at cap/age limits; `dry_run=True` leaves `.bcb/` SHA-256 byte-identical. |
| `FR-P6-06` | `--reset-thread` & `run_watch_all_repos()` per-repo rolling thread isolation | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "reset or all_repos" -v` | Resets cleanly to history; 2 repos maintain isolated `wake-thread.json` files. |
| `FR-P6-07` | `bcb doctor`, `bcb status` `wake_thread` diagnostics & sidecar `--thread-mode` checks | `uv run --python 3.12 pytest tests/test_rolling_thread_wake.py -k "doctor or status or sidecar_thread" -v` | Reports active/corrupt `wake_thread` read-only and validates `--thread-mode` in `sidecar.json`. |
| `FR-P6-08` | Full suite (`>= 272`), `1.2.0` parity, UI `<= 245,760 B`, MCP lock & docs lint | `uv run --python 3.12 pytest -v && node ui/build.mjs --check && npm --prefix ui run typecheck && uv sync --python 3.12 --locked --check && uv run --python 3.12 bcb doctor --repo .` | `>= 272` tests green, `bcb 1.2.0`, `dashboard.html <= 245,760 B`, `validate_content()` OK. |

### Live Workstation Smoke Test (3-Step Verification)
1. **Tick 1 (Create):** Stage disposable proposal #1 -> run `bcb watch --repo . --wake review --thread-mode rolling` -> confirm `delivery="new"`, live `conversation_id` persisted in `.bcb/wake-thread.json`, verified via live `agentapi get-conversation-metadata <id>`.
2. **Tick 2 (Append same thread):** Update proposal #1 hash -> run `bcb watch --repo . --wake review --thread-mode rolling` -> confirm **same `conversation_id`**, `delivery="append"`, `turn_count == 2`, and `bcb watch ...` again returns `"deduplicated"`.
3. **Tick 3 (Auto-rotate on dead thread + cleanup):** Point `.bcb/wake-thread.json` at `00000000-0000-0000-0000-000000000000`, stage proposal #2 -> confirm `get-conversation-metadata` detects `NotFound`, auto-rotates (`rotation_reason="not_found_or_archived"`), writes new active ID + history entry, then reset & clean disposable test artifacts cleanly.

---

## 9. Bottlenecks & Trade-offs

1. **Context-Window Bloat vs. Thread Continuity:** Reusing one thread indefinitely degrades agent quality once history grows huge. **Mitigation:** Deterministic defaults (`max_thread_turns=20`, `max_thread_age_days=14`) plus explicit `bcb watch --reset-thread`.
2. **Sidecar-Scoped `--as-user` vs. Terminal Runs:** `agentapi send-message --as-user` is restricted to sidecars (`agentapi send-message --help`), whereas developers also test `bcb watch` directly in a terminal. **Mitigation:** Lock the exact Q3 caller/fallback behavior upfront and cover both caller paths in tests and live verification.
3. **Opaque / Changing `agentapi new-conversation` Output:** Because `agentapi new-conversation` CLI output shape is owned by the host IDE rather than `BCB`, strict schema assumptions are fragile. **Mitigation:** Combine nested JSON parsing with UUID extraction and graceful fallback so an unrecognized stdout format still records the wake (`no duplicate wake storm`) and safely continues in fresh mode.
