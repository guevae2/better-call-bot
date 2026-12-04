# Phase 5D Spec — Antigravity Sidecar, Multi-Repo Watch & `agentapi` Wake Hardening (`v1.1.1`)

> **Status:** Approved (Validated A1–A4) (`v1.1.1` / **G14**)  
> **Parent Index:** [Compiled Spec Index](file:///home/ed/Dev/better-call-bot/docs/specs/README.md)  
> **Baseline:** `guevae2/better-call-bot` `main` @ `dc5e1aa` (`v1.1.0`, `221/221` `pytest` passing)

---

## 1. Assumptions

- Verified baseline is `guevae2/better-call-bot` `main` @ `dc5e1aa` (`v1.1.0`, `221/221` `pytest` passing, Python `>=3.12,<3.14`, `uv`, `dashboard.html` `245,504 B <= 245,760 B`, `mcp_server.py` locked at `7` tools, `ecosystem-hub-mcp` untouched at `9` tools).
- `better-call-bot` (`BCB`) remains 100% standalone with `0` runtime coupling to `google-ecosystem` (`GE`), `pyproject.toml` runtime dependencies locked to `["fastmcp>=2.12.0", "pyyaml>=6.0"]`, and `0` `shell=True` subprocess calls.
- Antigravity's official Sidecars and Scheduled Automations runtime expects these exact host conventions:
  - Global sidecars live at `<config_dir>/sidecars/<sidecar_id>/sidecar.json` (and plugin sidecars at `<config_dir>/plugins/<plugin>/sidecars/<sidecar_id>/sidecar.json`), where `<config_dir>` is resolved by `resolve_antigravity_config_dir()`.
  - Scheduled sidecars use `"builtin": "schedule"`, `"restart_policy": "always"`, and `args[0] = "CRON_TZ=<IANA> <5-field-cron>"`.
  - Unattended Mode 2 permissions use `agent_permissions` with snake_case keys `workspace_uris` (`["file:///abs/path"]`) and `access_grants` (explicit least-privilege grants; `0` wildcard patterns such as `command(*)`, `read_file(*)`, `read_file(/)`, `write_file(*)`, or `mcp(*)`).
  - Invoking `agentapi new-conversation [--model=...] [--title=<title>] [--profile=...] [--] <prompt>` from inside a sidecar requires `projectId` to be configured on that sidecar's entry in `<config_dir>/config.json`.
  - `BCB` MUST NEVER edit `<config_dir>/config.json` or `user_config.json` to auto-enable a sidecar (`G14`).
- Antigravity sidecars only execute while the Antigravity application is open; OS schedulers (`systemd`, `launchd`, `windows-task`) remain the headless fallback when the IDE is closed.

---

## 2. Context & Scope

- **Problem:** Auditing `v1.1.0` against Antigravity's official Sidecar specification and live `agentapi new-conversation --help` revealed four systemic defects blocking reliable unattended sidecar usage:
  1. `scheduler.py` writes invented keys (`mode`, `allow_new_conversation`, `pointer_prompt_only`) inside `agent_permissions` instead of `workspace_uris` and `access_grants`, hardcodes `CRON_TZ=UTC`, and mislabels `wake="ide"` as `"Better Call Bot Auto-Sync"`.
  2. `watcher.py` short-circuits on GitHub `HTTP 304 Not Modified` *before* scanning local `.bot-proposals/` and local `.bcb/inbox/`, silently suppressing local Morning Review wakes whenever the remote hub is unchanged.
  3. `watcher.py --dry-run` still creates `.bcb/`, acquires `.bcb/.watch.lock`, and writes `.bcb/etag-cache.json` on disk.
  4. `bcb watch` and `antigravity-sidecar` only target a single `--repo` (encouraging $N$ sidecars / $N$ timers), omit exact `repo_path` anchoring in `agentapi` prompts for multi-window disambiguation, pass `--title <title>` instead of `--title=<title>`, omit a safe non-enabling `--install` + `bcb doctor` sidecar inspection path, and lack an installed Antigravity binary fallback when `agentapi` is not on `PATH`.
- **Outcome:** Ship `v1.1.1` (Phase 5D) providing one spec-compliant global Antigravity sidecar (`--all-repos` + optional `--repo`), decoupled remote `304` vs. local discovery, strictly zero-mutation `--dry-run`, exact `agent_permissions` + `--title=<title>` parity, safe non-enabling `--install`, read-only `bcb doctor` sidecar diagnostics, and a live smoke-test runbook — adding `>= 24` regression tests (`>= 245` cumulative `pytest` green) with `0` MCP tool count changes and `0` new dependencies.
- **In-scope:**
  - Validated **A1–A4** operator decisions locked:
    - **A1 (Scope):** `bcb schedule --render antigravity-sidecar` defaults to single global multi-repo (`--all-repos`) when `--repo` is omitted; `--repo <path>` opts into single-repo mode.
    - **A2 (Permissions):** Default Mode 2 `access_grants` enforces strict read-only review (`read_file` on each watched repo's `.bot-proposals` and resolved inbox dir, `mcp(better-call-bot_bcb/open_bcb_dashboard)`, `command(bcb status)`, `command(bcb review --list)`, `command(bcb review --show)`, `0` `write_file` grants, `0` wildcards).
    - **A3 (Threading):** `v1.1.1` ships SHA-256 deduplicated fresh conversations per verified batch; **single rolling conversation per repo** (persisting `conversation_id` and appending via `agentapi send-message`) is tracked as the next planned phase (`v1.2.0` follow-up).
    - **A4 (Live Gate):** All `>= 245` automated tests AND a 1-shot live workstation smoke test MUST pass BEFORE pushing `v1.1.1`.
  - `src/better_call_bot/scheduler.py`: official `agent_permissions` (`workspace_uris`, `access_grants`), IANA `--tz` validation, `--all-repos`, `wake in ("review", "ide")` display/description parity, and `install_antigravity_sidecar()` (`--install`, `--config-dir`, `--sidecar-id`, zero-delete `old/` archiving).
  - `src/better_call_bot/watcher.py`: decoupled ETag `304` (skip remote fetch only; always scan local `.bot-proposals/` and local inbox), strictly zero-disk-mutation `dry_run=True`, `run_watch_all_repos()`, `kind: Literal["review", "inbox", "mixed"]`, absolute `repo_path`-anchored 1-line ASCII prompts, `--title=<title>` argv flag, and `shutil.which("agentapi")` + installed Antigravity bin fallback.
  - `src/better_call_bot/cli.py`: `bcb watch --all-repos`, `bcb schedule --render antigravity-sidecar [--all-repos] [--tz <IANA>] [--install] [--config-dir <dir>] [--sidecar-id <id>]`, and read-only `bcb doctor` sidecar validation (`--sidecar-dir` optional override).
  - `tests/test_watcher_and_agentapi.py`: `>= 24` new unit/integration tests proving every `P0` and `P1` requirement.
  - `docs/ARCHITECTURE.md`, `README.md`, `skills/better-call-bot/SKILL.md`, and `1.1.1` version parity across `pyproject.toml`, `src/better_call_bot/__init__.py`, `plugin/better-call-bot/plugin.json`, `ui/package.json`, `ui/package-lock.json`, and `uv.lock`.
- **Out-of-scope:**
  - Automatically editing `<config_dir>/config.json` or `user_config.json`, or invoking IDE RPCs to enable/start sidecars (`G14`).
  - Rolling conversation reuse via `agentapi send-message <conversation_id>` (per **A3**, `v1.1.1` uses SHA-256 deduplicated fresh conversations per verified batch; persisting `conversation_id` for rolling per-repo `agentapi send-message` threads is deferred to `v1.2.0`).
  - Modifying `mcp_server.py` (`7` tools locked), `static/dashboard.html`, or `google-ecosystem` (`ecosystem-hub-mcp` untouched at `9` tools).
  - Replacing `systemd`, `launchd`, or `windows-task` for headless closed-IDE execution.

---

## 3. Flows

### Flow A — Render & Safely Install Antigravity Sidecar (`bcb schedule --render antigravity-sidecar [--install]`)
1. Parse and validate `cron` (strict 5-field ASCII cron), `tz` (`zoneinfo.ZoneInfo`, rejecting offsets or abbreviations), `wake` (`none | review | ide`), `sidecar_id` (`^[a-z0-9][a-z0-9-]{0,63}$`), and target repositories (`--all-repos` via `WorkspaceAdapter.discover_workspaces()` or explicit `--repo`).
   - *Branch A1 (Invalid cron / IANA timezone / `sidecar_id` / symlink escape in repo or config path):* Raise `ValueError` / exit `1` with `0` files created or modified.
2. Construct `sidecar.json` with `"builtin": "schedule"`, `"restart_policy": "always"`, `args[0] = "CRON_TZ=<tz> <cron>"`, resolved absolute `uv` executable path, and `bcb watch` arguments (`--all-repos` or `--repo <abs_path>`).
   - *Branch A2 (`wake == "none"`):* Omit `agent_permissions` completely so Mode 1 registers zero project clutter.
   - *Branch A3 (`wake in ("review", "ide")`):* Emit `agent_permissions` containing deduplicated `file://` `workspace_uris` and least-privilege `access_grants` verified against the wildcard denylist.
3. If `--install` is omitted, print the valid JSON to stdout (`0` filesystem writes). If `--install` is set, resolve `<config_dir>/sidecars/<sidecar_id>/sidecar.json`, archive any pre-existing `sidecar.json` to `<config_dir>/sidecars/<sidecar_id>/old/sidecar-<YYYYMMDD-HHMMSS>.json` (appending numeric suffix on collision, `0` deletions), atomically replace `sidecar.json` (`temp + os.replace`), NEVER touch `config.json` or `user_config.json`, and print a setup summary with exact `display_name`, installed path, `[Open Automations Dashboard](sidecar://dashboard)`, and Mode 2 `projectId` JSON snippet.
   - *Branch A4 (Symlink detected along `<config_dir>/sidecars/<sidecar_id>` or `sidecar.json`):* Abort before archiving or writing (`0` writes, exit `1`).

### Flow B — Multi-Repo Watch Tick & Decoupled `304` Wake (`bcb watch [--all-repos]`)
1. If `--dry-run` is set, bypass `.bcb/` directory creation and `.watch.lock` acquisition, read existing `etag-cache.json` and `wake-ledger.jsonl` read-only if present, and never mutate disk state.
   - *Branch B1 (Non-dry-run `.watch.lock` held):* Return `status: "skipped_locked"` for that repository and continue remaining repositories in `--all-repos`.
2. If `--hub-repo` is provided, execute **at most `1`** ETag (`If-None-Match`) check per tick shared across all watched repositories.
   - *Branch B2 (`HTTP 304 Not Modified`):* Record `etag_check.changed = False`, skip remote hub fetch, and proceed to step 3 (local `.bot-proposals/` and local inbox scan).
   - *Branch B3 (Public hub without `--allow-public-hub` or transport error):* Fail closed for remote hub check (`status: "error"`, `woken: False`) without issuing wakes.
3. For each discovered repository, collect `ready` bundles in `.bot-proposals/` (`status: "ready"`, valid `bundle.json` / `patch.diff` / `oracle.json`) and eligible `approved` tasks in the resolved inbox via `discover_inbox_tasks(..., invalid_tasks=...)` (isolating invalid notes per file).
   - *Branch B4 (`0` proposals and `0` inbox tasks):* Return `idle_not_modified` (if `etag_check.changed == False`) or `idle` (`0` tokens, `0` `agentapi` calls).
   - *Branch B5 (`wake == "none"`):* Return `quiet` with counts, `pointer_paths`, and `content_sha256` (`0` `agentapi` calls).
4. For `wake in ("review", "ide")` when `pointer_paths` is non-empty: set `kind = "mixed"` if both proposals and inbox tasks exist, else `"review"` or `"inbox"`; check `(project_slug, content_sha256)` in `<repo>/.bcb/wake-ledger.jsonl`.
   - *Branch B6 (Digest already recorded with `woken: true`):* Return `deduplicated` (`woken: False`).
   - *Branch B7 (`dry_run == True`):* Return `dry_run` containing exact `cmd`, `title`, `prompt`, and `cwd` with `0` subprocess calls and `0` disk writes.
   - *Branch B8 (Live wake):* Resolve `agentapi` via `shutil.which("agentapi")` then installed Antigravity bin fallback; execute `[bin, "new-conversation", f"--title={title}", "--", prompt]` (`shell=False`, `timeout <= 30.0 s`, `cwd=repo_root`, absolute `repo_path` embedded in `prompt`). On exit `0`, append `(project_slug, content_sha256, woken: true)` to `wake-ledger.jsonl`. On missing binary, timeout, or non-zero exit, return `status: "unavailable" | "error"` (`woken: False`) and do **not** mark the digest woken so a subsequent tick can retry cleanly.

### Flow C — `bcb doctor` Sidecar Diagnostics & Live Smoke-Test Runbook
1. `bcb doctor [--repo <path>] [--sidecar-dir <dir>]` inspects installed BCB sidecars read-only: validates JSON structure, `builtin == "schedule"`, `restart_policy == "always"`, valid `CRON_TZ=<IANA> <cron>`, executable target existence, zero wildcard `access_grants`, `file://` `workspace_uris`, `agentapi` binary discoverability, and whether Mode 2 sidecars have `projectId` configured inside `config.json` (warnings surfaced in JSON output; exit stays `0` if core repo invariants pass unless malformed JSON/symlink corruption is found).
2. Live 1-shot smoke test after automated tests pass: install sidecar -> run `bcb watch --all-repos --wake review --dry-run` -> operator enables sidecar + configures `projectId` in Antigravity -> stage 1 disposable proposal -> allow 1 scheduled/manual trigger -> confirm 1 conversation opens with exact `repo_path` and pointer -> confirm second tick returns `deduplicated`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
| :--- | :---: | :--- | :--- |
| `FR-P5D-01` | **P0** | `scheduler.render_schedule("antigravity-sidecar", ...)` MUST default to single global multi-repo (`all_repos=True` when `--repo` is omitted in CLI, `--repo` optional for single-repo per **A1**), accept valid IANA `--tz` (default `UTC`), reject invalid TZ/offsets/abbreviations, label `wake="ide"` distinctly, omit `agent_permissions` when `wake="none"`, and emit strict read-only review `agent_permissions` (`workspace_uris` + zero-wildcard `access_grants` per **A2**) when `wake in ("review", "ide")`. | Generated JSON emits `--all-repos` by default when `--repo` is omitted, contains zero legacy keys (`mode`, `allow_new_conversation`, `pointer_prompt_only`), valid `CRON_TZ=<IANA> <cron>`, valid `file://` `workspace_uris`, exact read-only review `access_grants`, zero wildcards, and distinct non-sync labels for `wake="ide"`. |
| `FR-P5D-02` | **P0** | `watcher.run_watch_tick()` and `watcher.run_watch_all_repos()` MUST decouple remote ETag `304 Not Modified` from local discovery: `304` skips only remote hub fetches and MUST still scan local `.bot-proposals/` and local inbox before returning `idle_not_modified` when local count is `0`. | Mocking `HTTP 304` while placing a `ready` proposal in `.bot-proposals/` returns pending proposal status (and wakes under `wake="review"`), whereas empty local state returns `idle_not_modified`. |
| `FR-P5D-03` | **P0** | `watcher.run_watch_tick(..., dry_run=True)` and `watcher.run_watch_all_repos(..., dry_run=True)` MUST perform `0` filesystem creations or writes (no `.bcb/` creation, no `.watch.lock`, no `etag-cache.json` mutation, no `wake-ledger.jsonl` mutation) and `0` `agentapi` subprocess calls. | Running with `dry_run=True` on both fresh directories (no `.bcb/`) and pre-seeded caches leaves filesystem tree and file SHA-256 digests 100% byte-identical. |
| `FR-P5D-04` | **P0** | `watcher.run_watch_all_repos()` and `cli` (`bcb watch --all-repos`, `bcb schedule --render antigravity-sidecar --all-repos`) MUST support watching all workspaces from `WorkspaceAdapter.discover_workspaces()` in `1` global sidecar, sharing `1` GitHub ETag check per tick, isolating locked/broken repos cleanly, and consolidating at most `1` wake per pending repository. | Multi-repo test with 3 discovered repos (1 idle, 1 locked, 1 pending) executes `<= 1` remote ETag request, isolates `skipped_locked` without failing siblings, and issues `1` consolidated wake containing the pending repo. |
| `FR-P5D-05` | **P0** | `watcher.invoke_agentapi_wake()` MUST pass `[bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]` (`shell=False`, `timeout <= 30.0 s`), embed absolute `repo_path` in the 1-line printable ASCII prompt (`<= 1,000 B`), support `kind in ("review", "inbox", "mixed")`, and fall back from `shutil.which("agentapi")` to known Antigravity install bin paths without hardcoding user-specific paths. | Subprocess capture asserts exact `--title=<title>` + `--` argv layout, exact `repo_path` inside prompt, `kind="mixed"` phrasing when both proposals and inbox tasks exist, and fallback discovery from a mock Antigravity bin dir. |
| `FR-P5D-06` | **P1** | `[G14]` `scheduler.install_antigravity_sidecar()` (`bcb schedule --render antigravity-sidecar --install [--config-dir] [--sidecar-id]`) MUST validate `sidecar_id`, reject symlink escapes, archive prior `sidecar.json` to `old/` without deletion, atomically write `sidecar.json`, NEVER touch `config.json` or `user_config.json`, and print exact setup guidance (`display_name`, dashboard link, Mode 2 `projectId`). | Install test verifies zero-delete `old/` backup, byte-exact unchanged `config.json`, failure on symlinked target directory, and presence of `display_name` + `projectId` guidance in output. |
| `FR-P5D-07` | **P1** | `cli._cmd_doctor()` MUST read-only inspect any BCB-managed `sidecar.json` files (under `--sidecar-dir` or default `<config_dir>/sidecars`), reporting schema validity, `CRON_TZ`, executable existence, wildcard grant violations, `agentapi` resolution, and missing Mode 2 `projectId` warnings under `sidecar_checks` in JSON output. | `bcb doctor --repo . --sidecar-dir <tmp>` reports `sidecar_checks` accurately for valid, wildcard-containing, and missing-`projectId` sidecars without writing any files. |
| `FR-P5D-08` | **P1** | Release manifests and docs (`pyproject.toml`, `__init__.py`, `plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, `README.md`, `docs/ARCHITECTURE.md`, `skills/better-call-bot/SKILL.md`) MUST align cleanly on `1.1.1`, preserve the `7`-tool MCP lock, keep `dashboard.html <= 245,760 B`, and pass `ecosystem_hub_mcp.linter.validate_content()` with `0` banned words or secrets. | Version parity test, `uv sync --python 3.12 --locked --check`, `node ui/build.mjs --check`, `validate_content()`, and `mcp_server` 7-tool AST/unit checks all exit `0`. |

---

## 5. Technical Contracts

### 5.1 Official `sidecar.json` Contract (`antigravity-sidecar`)

Mode 1 (`--wake none`, default):

```json
{
  "display_name": "Better Call Bot Auto-Sync",
  "description": "Zero-token background multi-repo watch poll for Better Call Bot (default).",
  "builtin": "schedule",
  "restart_policy": "always",
  "args": [
    "CRON_TZ=UTC */5 * * * *",
    "/abs/path/to/uv",
    "run",
    "--python",
    "3.12",
    "bcb",
    "watch",
    "--all-repos",
    "--wake",
    "none"
  ]
}
```

Mode 2 (`--wake review`, opt-in; when `wake == "ide"`, `display_name` is `"Better Call Bot IDE Wake"`):

```json
{
  "display_name": "Better Call Bot Auto-Handoff",
  "description": "Zero-token multi-repo watch poll with Mode 2 review wake for Better Call Bot (default).",
  "builtin": "schedule",
  "restart_policy": "always",
  "args": [
    "CRON_TZ=Asia/Manila */5 * * * *",
    "/abs/path/to/uv",
    "--project",
    "/abs/path/to/better-call-bot",
    "run",
    "--python",
    "3.12",
    "bcb",
    "watch",
    "--all-repos",
    "--repo",
    "/abs/path/to/repo-a",
    "--wake",
    "review"
  ],
  "agent_permissions": {
    "workspace_uris": [
      "file:///abs/path/to/repo-a",
      "file:///abs/path/to/repo-b"
    ],
    "access_grants": [
      "read_file(/abs/path/to/repo-a/.bot-proposals)",
      "read_file(/abs/path/to/repo-a/.bcb/inbox)",
      "read_file(/abs/path/to/repo-b/.bot-proposals)",
      "mcp(better-call-bot_bcb/open_bcb_dashboard)",
      "command(bcb status)",
      "command(bcb review --list)",
      "command(bcb review --show)"
    ]
  }
}
```

### 5.2 Grant Allowlist & Wildcard Denylist Rules

- Allowed `access_grants` prefixes (strictly scoped literals per **A2**, validated per item):
  - `read_file(<abs_path>)` scoped to `.bot-proposals` or resolved inbox directory (`<abs_path>` MUST NOT be `/` or contain `*`).
  - `mcp(better-call-bot_bcb/<tool>)` (`<tool>` MUST NOT be `*`; default `open_bcb_dashboard`).
  - `command(bcb status)`, `command(bcb review --list)`, `command(bcb review --show)` (strict read-only subcommands; literal `*`, `?`, `;`, `&&`, `||`, `|`, backticks, and `$()` forbidden).
- Wildcard denylist regex (`WILDCARD_GRANT_RE`): rejects any grant containing `*` (e.g., `command(*)`, `read_file(*)`, `read_file(/)`, `write_file(*)`, `mcp(*)`), unrequested `write_file(...)` grants in read-only review defaults, or arbitrary shell meta characters.

### 5.3 Function & CLI Signatures

- `scheduler.py`:
  - `render_schedule(target: ScheduleTarget, *, repo_path: str, bot_name: str = "default", cron: str = "*/5 * * * *", tz: str = "UTC", command_bin: str = "bcb", wake: Literal["none", "review", "ide"] = "none", hub_repo: str | None = None, all_repos: bool = False, workspace_paths: Sequence[str] | None = None, grant_profile: Literal["read_only", "read_plus_dry_run", "mcp_only"] = "read_only") -> str`
  - `install_antigravity_sidecar(*, config_dir: Path | None = None, sidecar_id: str = "better-call-bot-watch", payload_json: str) -> dict[str, Any]` -> returns `{"sidecar_id": str, "sidecar_path": str, "archived_previous": str | None, "display_name": str, "wake": str, "requires_project_id": bool, "dashboard_link": "[Open Automations Dashboard](sidecar://dashboard)"}`.
  - `inspect_antigravity_sidecars(*, config_dir: Path | None = None) -> dict[str, Any]` -> returns `{"config_dir": str, "sidecars_checked": int, "agentapi_bin": str | None, "sidecars": list[dict[str, Any]], "warnings": list[str], "errors": list[str]}`.
- `watcher.py`:
  - `build_agentapi_pointer_prompt(project_slug: str, pointer_paths: Sequence[str], *, repo_path: Path | str, kind: Literal["review", "inbox", "mixed"] = "review") -> str`
  - `run_watch_all_repos(root_hint: Path, *, wake: Literal["none", "review", "ide"] = "none", hub_repo: str | None = None, hub_dir: Path | None = None, allow_public_hub: bool = False, dry_run: bool = False, adapter_mode: str = "auto", etag_request_fn: RequestFn | None = None, agentapi_bin: str | None = None) -> dict[str, Any]`
  - Return shape for `run_watch_all_repos()`:
    ```python
    {
        "status": "idle" | "idle_not_modified" | "quiet" | "ok" | "partial_error" | "error",
        "workspaces_scanned": int,
        "woken_count": int,
        "etag_check": dict[str, Any] | None,
        "results": list[dict[str, Any]],
    }
    ```
- `cli.py`:
  - `bcb watch [--repo PATH | --all-repos] [--wake {none,review,ide}] [--hub-repo OWNER/REPO] [--hub-dir PATH] [--allow-public-hub] [--dry-run] [--adapter {auto,standalone,ecosystem}]`
  - `bcb schedule --render <target> [--repo PATH | --all-repos] [--tz IANA] [--cron EXPR] [--wake {none,review,ide}] [--hub-repo OWNER/REPO] [--install] [--config-dir PATH] [--sidecar-id ID]`
  - `bcb doctor [--repo PATH] [--sidecar-dir PATH]`

### 5.4 Pointer Prompt & Argv Contract

- `cmd = [resolved_bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]` (`shell=False`).
- `prompt` MUST include `repo=<abs_posix_path>` (single-line printable ASCII `0x20..0x7E`, `<= 1,000 B`), `slug=<project_slug>`, `kind=<review|inbox|mixed>`, exact repo-relative `pointer_paths`, and read-only first instruction.

---

## 6. Non-Functional Requirements

- **Watch Latency:** Idle local scan (`0` remote HTTP or cached `HTTP 304`) MUST finish in `<= 150 ms` p95 per repository.
- **Process Budget:** Multi-repo watch MUST run in `1` Antigravity scheduler process across `1 <= N <= 50` discovered repositories.
- **Network Budget:** Single `--hub-repo` ETag check MUST execute at most `1` remote HTTP request per `--all-repos` tick (never $N$ duplicate tree fetches).
- **Subprocess Bounds:** `agentapi new-conversation` timeout MUST be clamped to `1.0 s <= timeout <= 30.0 s`; `0` `shell=True` anywhere in the codebase.
- **Prompt Ceiling:** 1-line printable ASCII (`0x20..0x7E`), `<= 1,000` bytes, `0` `\r`/`\n`/`\u2028`/`\u2029`.
- **Dry-Run Immutability:** `0` directory creations and `0` byte modifications under `--dry-run` (verified by before/after recursive tree + SHA-256 snapshot).
- **Bundle & Surface Locks:** `static/dashboard.html <= 245,760 B`, `mcp_server.py` locked at exact `7` tools (`1` visible + `6` `APP_ONLY`), `ecosystem-hub-mcp` untouched at exact `9` tools, `0` edits to `<config_dir>/config.json` or `user_config.json` (`G14`).

---

## 7. Failure Modes & Rollback

| Failure Scenario | Deterministic Handling |
| :--- | :--- |
| GitHub Hub returns `HTTP 304`, local `.bot-proposals/` has `ready` bundle | Do NOT return early; finish local scan and fire consolidated local wake (`status: "woken"` or `"quiet"`). |
| Public `--hub-repo` without `--allow-public-hub` | Fail closed on remote check; return explicit error, record `0` ETag changes, issue `0` wakes. |
| Corrupt `etag-cache.json` or `wake-ledger.jsonl` during `--dry-run` | Ignore unreadable entries read-only with warning in result; write `0` bytes to disk. |
| Missing `agentapi` on `PATH` and fallback dirs, or non-zero exit / timeout | Return `status: "unavailable" | "error"` with `woken: False`; do NOT write `woken: true` to ledger so next tick retries cleanly. |
| Mode 2 sidecar lacks `projectId` in `<config_dir>/config.json` | Detected by `bcb doctor` (`warnings`) and documented in `--install` output; BCB never mutates `config.json`. |
| One repository locked (`.watch.lock`) or corrupt inside `--all-repos` | Record `skipped_locked` / `error` for that repo only and continue scanning sibling repos (`status: "partial_error"` on hard error). |
| Symlink inside `--config-dir` or invalid `--sidecar-id` on `--install` | Reject immediately with `ValueError` / exit `1` before creating `old/` or writing `sidecar.json`. |
| Wildcard grant injected into `agent_permissions` | Reject before rendering/installing JSON; raise `ValueError`. |

### Abort Criteria
Stop the release and revert changes if ANY of the following occurs:
1. Any test mutates disk state during `dry_run=True` or writes `<config_dir>/config.json` / `user_config.json`.
2. `agent_permissions` emits any wildcard grant (`*`), `/` read grant, or non-`file://` `workspace_uris`.
3. `mcp_server.py` tool count changes from `7` (`1` visible + `6` `APP_ONLY`) or `pyproject.toml` adds any dependency outside `["fastmcp>=2.12.0", "pyyaml>=6.0"]`.
4. Live 1-shot smoke test (when run) spawns `> 1` conversation for the same `(project_slug, content_sha256)` or wakes without exact `repo_path`.

---

## 8. Verification Plan

**Coverage:** `8` of `8` (`100%`) `FR-P5D-*` requirements have automated tests + verification commands below.

| Req ID | Test / Proof Method | Command or Step | Expected Result |
| :---: | :--- | :--- | :--- |
| `FR-P5D-01` | Unit + schema assertions in `tests/test_watcher_and_agentapi.py` | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "sidecar_schema or tz" -v` | Valid `workspace_uris` (`file://`), least-privilege `access_grants`, `0` wildcards, invalid `--tz` rejected, `wake="ide"` distinct label. |
| `FR-P5D-02` | Decoupled ETag `304` + local proposal/inbox fixture test | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "304_still_scans_local" -v` | `304` + empty local returns `idle_not_modified`; `304` + local proposal wakes cleanly. |
| `FR-P5D-03` | Tree + SHA-256 snapshot invariance assertion under `--dry-run` | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "dry_run_zero_disk" -v` | `0` `.bcb/` dirs created; existing `etag-cache.json` & `wake-ledger.jsonl` untouched. |
| `FR-P5D-04` | Multi-repo `--all-repos` fixture (idle + locked + pending + shared hub) | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "watch_all_repos" -v` | At most `1` ETag call, `skipped_locked` isolated, `1` consolidated wake on pending repo. |
| `FR-P5D-05` | Argv `--title=`, `repo=` prompt anchor, `mixed` kind, fallback bin lookup | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "agentapi_argv_and_fallback" -v` | Exact `["...", "new-conversation", "--title=...", "--", "...repo=..."]`, fallback resolves `agentapi`. |
| `FR-P5D-06` | Safe installer + zero-delete `old/` backup + immutable `config.json` test | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "install_sidecar" -v` | Old `sidecar.json` archived to `old/`, `config.json` untouched, symlink paths rejected. |
| `FR-P5D-07` | Read-only `bcb doctor --sidecar-dir` JSON output test | `uv run --python 3.12 pytest tests/test_watcher_and_agentapi.py -k "doctor_sidecar" -v` | Reports valid sidecar clean, warns on missing Mode 2 `projectId`, fails on wildcard grant. |
| `FR-P5D-08` | Full suite, UI parity, MCP lock, docs & version checks | `uv run --python 3.12 pytest -v && node ui/build.mjs --check && uv sync --python 3.12 --locked --check && uv run --python 3.12 bcb doctor --repo .` | `>= 245` tests green (`0` skipped/failed), `dashboard.html <= 245,760 B`, `bcb 1.1.1`, `validate_content` OK. |

### Live Workstation Smoke Test (Mandatory Pre-Push Gate per A4)
1. Run `bcb schedule --render antigravity-sidecar --all-repos --wake review --tz <local_iana> --install`.
2. Run `bcb watch --all-repos --wake review --dry-run` -> confirm `0` disk writes and exact `--title=` + `--` command preview.
3. Operator enables sidecar + sets `projectId` in Antigravity Automations / `<config_dir>/config.json`.
4. Stage 1 disposable proposal (`status: ready`), trigger 1 wake -> verify 1 Antigravity conversation opens referencing exact repo path & pointer -> re-run `bcb watch --all-repos --wake review` -> confirm `status: "deduplicated"`, `woken: false`, then clean up test fixture.

---

## 9. Bottlenecks & Trade-offs

1. **Single Global Sidecar (`projectId` binding) vs. Per-Repo Sidecars:** One global sidecar eliminates $N$ background cron processes and duplicate IDE wake timers, at the trade-off that Antigravity maps `agentapi new-conversation` to a single configured `projectId` in `config.json`. **Mitigation:** Include all discovered repository `file://` URIs in `workspace_uris` and embed the exact absolute `repo_path` in every 1-line wake prompt.
2. **Python `$0` Pre-Gate (`uv run bcb watch`) vs. Direct `builtin: schedule -> agentapi`:** Wrapping `agentapi` inside `bcb watch` guarantees `0` AI tokens whenever nothing changed locally or remotely, at the cost that Antigravity's builtin `--reuse-conversation` schedule flag cannot pass through `uv`. **Mitigation:** Ship SHA-256 deduplicated fresh conversations per verified batch in `v1.1.1`, and track single rolling conversation per repo (`agentapi send-message <conversation_id>`) as the dedicated `v1.2.0` follow-up per **A3**.
3. **IDE Session Dependency:** Antigravity sidecars pause whenever the desktop IDE is closed. **Mitigation:** Retain non-destructive `systemd`, `launchd`, and `windows-task` renderers for unattended closed-IDE polling (`--wake none`).
