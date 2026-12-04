# Better Call Bot (`BCB`) — Phase 5C Specification: Stage Telemetry, Animated Fleet UI & Zero-Secret Configuration (`v1.1.0`)

- **Status:** Spec Ready — Target Release `v1.1.0`
- **Depends On:** [PHASE_5B_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5B_SPEC.md) (`>= 164` cumulative tests green)
- **Source Architecture:** [BCB plan - bcb-v1-1-async-bus-fleet-ui-20261204-1646.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-1-async-bus-fleet-ui-20261204-1646.md)

---

## 1. Assumptions

- Phases 5A and 5B (`v1.1.0-alpha` and `v1.1.0-beta`, `>= 164` cumulative tests) are complete and green.
- Baseline `src/better_call_bot/static/dashboard.html` stands at `234,804` bytes (`229.30 KiB`), leaving `21,196` bytes (`20.70 KiB`) under the `256,000`-byte (`250 KiB`) hard cap in `ui/build.mjs --check`, with `0` new npm dependencies allowed.
- `mcp_server.py` MUST remain locked at its exact `7`-tool MCP surface (`1` model-visible `open_bcb_dashboard` + `6` `APP_ONLY` tools) with omitted `_meta.ui.csp` (`default-src 'none'`) and `0` `innerHTML`/`eval`/`localStorage` usage.

---

## 2. Context & Scope

### Problem
1. The Fleet tab currently shows only static `idle`/`ok`/`STUCK` badges with no live lifecycle progress or automatic recovery when a worker crashes (`SIGKILL`) mid-run, while naive continuous polling would waste host RPC calls when the tab is hidden or all bots are idle.
2. Creating `.bots/*.md` manifests or tuning `.bcb/config.yaml` currently requires manual YAML editing, whereas adding extra MCP tools or credential inputs in UI forms would break the locked 7-tool MCP contract or introduce secret-leakage and TOCTOU overwrite hazards (**G13**).

### Outcome
- `better-call-bot` ships **`v1.1.0` Release** with atomic `VALID_BOT_STAGES` + `120 s` dead-lease auto-heal, a CSS/SVG 6-node animated Fleet track (`prefers-reduced-motion`) + conditional active-only `4 s` polling within `dashboard.html <= 245,760 B` (`240 KiB` soft / `< 250 KiB` hard), `APP_ONLY` `300 s` `approval_id` + `prior_manifest_sha256` TOCTOU-bound `upsert_bot` & `update_repo_config` (`7` MCP tools locked, `0` UI secrets), `1.1.0` version parity across all release files, and **`>= 14` new `pytest` tests** (**`>= 178` cumulative passing**).

### In-Scope (`v1.1.0`)
- `src/better_call_bot/gates/stop_policy.py`: `VALID_BOT_STAGES` and atomic `record_bot_stage()`.
- `src/better_call_bot/cli.py` & `dispatcher.py`: stage telemetry hooks across `pulling_inbox` -> `worktree` -> `running_tests` -> `scoring` -> `ready`/`idle`/`stuck`.
- `src/better_call_bot/actions.py`: `120 s` dead-lease stage auto-heal in `_scan_bots_and_exceptions()`, `bots` editable spec metadata & `repo_config` summary in `get_dashboard_state()`, and `preview_action` / `confirm_action` support for `upsert_bot` and `update_repo_config` (TOCTOU `prior_manifest_sha256` / `prior_config_sha256` verification, `.bcb/spec-history/old/` zero-delete archiving, `300 s` `approval_id`).
- `src/better_call_bot/mcp_server.py`: optional `payload: dict[str, Any] | None = None` (`proposal_id: str = ""` default) on `app_preview_action`, preserving exact `7` tools.
- `ui/src/{types.ts,dom.ts,app.ts,styles.css}` & rebuilt `src/better_call_bot/static/dashboard.html`.
- `1.1.0` version parity across `pyproject.toml`, `src/better_call_bot/__init__.py`, `plugin/better-call-bot/plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, `README.md`, `docs/ARCHITECTURE.md`, and `skills/better-call-bot/SKILL.md`.

### Out-of-Scope
- Adding an 8th MCP tool or exposing `upsert_bot` / `update_repo_config` to model-visible tool discovery (`APP_ONLY` only).
- Adding credential/API-key inputs anywhere in UI forms or storing secrets in `.bots/*.md` / `.bcb/config.yaml`.
- Exceeding `245,760 B` (`240 KiB` soft ceiling) or `256,000 B` (`250 KiB` hard ceiling) for `static/dashboard.html`.

---

## 3. Flows

### Flow 5C-1: Stage Telemetry, `120 s` Dead-Lease Auto-Heal & Active-Only `4 s` Polling
1. As `cli._cmd_run` or `dispatcher.py` executes a worker, `stop_policy.record_bot_stage(ledger_path, bot_key, stage=..., active_task_id=...)` atomically writes `stage`, `stage_updated_at`, and `active_task_id` into `.bcb/bot-ledger.json` along `pulling_inbox` -> `worktree` -> `running_tests` -> `scoring` -> `ready` (proposal awaiting review) / `idle` (clean no-op) / `stuck` (Gate 3 2-strike lock).
2. `actions._scan_bots_and_exceptions()` cross-checks any transient stage (`pulling_inbox | worktree | running_tests | scoring`) against `ProcessLeaseRegistry`.
   - *Branch — No live PID lease exists AND `now - stage_updated_at > 120 s`:* Returned `stage` auto-heals to `"stuck"` (when `status == "STUCK"`) or `"idle"`, eliminating permanent spinner ghosts after `SIGKILL`.
3. `ui/src/app.ts` renders the 6-node horizontal stage pill track + `createElementNS` SVG status glyph on every Fleet card with GPU-composited `transform`/`opacity` keyframes (honoring `prefers-reduced-motion: reduce`).
4. When `active_tab === "fleet"`, `!document.hidden`, and at least one bot is in an active transient stage, `app.ts` schedules a `4,000 ms` `app_get_dashboard_state` (`run_conflict_tagger=False`) poll.
   - *Branch — All bots reach terminal stages (`idle | ready | stuck`), user switches tab, or `document.hidden` becomes `true`:* Timer clears immediately (`0` background idle RPC calls).

### Flow 5C-2: `APP_ONLY` `upsert_bot` (`+ Add Bot` & `Configure`) Preview, TOCTOU & Archival (`G13`)
1. Operator clicks `+ Add Bot` or `Configure` on a Fleet card (`name` editable only on create, read-only on edit). Selecting `mode: auto` while `llm_backend == "ide"` auto-switches the UI backend selector to `local_http` with an inline notice (`ide` is `mode: semi` only; `local_http` uses `127.0.0.1`/`::1` `$0.00/mo`; `official_api` reads strictly from host `BCB_API_KEY` env var with **0** credential inputs).
2. UI calls `app_preview_action(proposal_id="", action="upsert_bot", payload=...)`.
3. `actions.preview_action()` -> `preview_upsert_bot()` rejects any unexpected or credential-like keys, renders `.bots/<name>.md` canonically, runs `spec.load_bot_spec()` + `scheduler.validate_cron_expression()` + `linter.validate_markdown_note()` (`0` secrets, `0` banned prose, `0` interactive cloud notebook/tunnel/OAuth patterns), checks `create_only` collision if creating, records `prior_manifest_sha256` (`None` if new), and mints a `300 s` `approval_id` with a unified diff preview.
   - *Branch — Unexpected key, credential pattern, banned prose, `ide`+`auto`, invalid cron, or `create_only=True` collision:* Returns `{error: ...}` without minting `approval_id` (`0` disk writes).
4. Upon operator confirmation, `app_confirm_action(approval_id=...)` consumes the single-use token, verifies disk SHA-256 matches `prior_manifest_sha256` (TOCTOU fail-closed), archives any prior `.bots/<name>.md` into `.bcb/spec-history/old/` (`0` deletes), atomically writes `.bots/<name>.md`, syncs `enabled` into `.bcb/bot-ledger.json`, and appends `upsert_bot` to `.bcb/audit.jsonl`.

### Flow 5C-3: `APP_ONLY` `update_repo_config` (`Workspace Settings`) Preview & Confirmation (`G13`)
1. Operator opens `Workspace Settings` in the Fleet header to edit safe `.bcb/config.yaml` fields (`default_mode`, `min_oracle_score` in `0.50..1.00`, `test_command` argv list, `lint_command` argv list) and calls `app_preview_action(proposal_id="", action="update_repo_config", payload=...)`.
2. Backend validates via `spec.load_repo_config()` + `linter.check_no_secrets()`, binds `prior_config_sha256`, and mints a `300 s` `approval_id` with unified diff preview.
3. `app_confirm_action()` verifies `prior_config_sha256`, archives prior `.bcb/config.yaml` into `.bcb/spec-history/old/`, atomically writes `.bcb/config.yaml`, and logs `update_repo_config` to `.bcb/audit.jsonl`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P5C-01` | **P0** | `stop_policy.py` MUST define `VALID_BOT_STAGES` and atomic `record_bot_stage()` updating `stage`, `stage_updated_at`, and `active_task_id` in `.bcb/bot-ledger.json`; `actions._scan_bots_and_exceptions()` MUST auto-heal any transient stage with no live PID lease and `age > 120 s` to `"stuck"` (if `status == "STUCK"`) or `"idle"`. | Tests verify atomic transitions across all 7 stages and `> 120 s` dead-PID normalization without altering healthy active leases. |
| `FR-P5C-02` | **P0** | `ui/src/{app.ts,dom.ts,styles.css}` MUST render a 6-node horizontal stage track + `createElementNS` SVG status glyph (`0` `innerHTML`) on every Fleet card, animate transient stages using GPU-composited `transform`/`opacity` keyframes respecting `prefers-reduced-motion: reduce`, and run `4,000 ms` `app_get_dashboard_state` (`run_conflict_tagger=False`) polling ONLY while `active_tab === "fleet" && !document.hidden` and at least one bot is in an active transient stage. | Tests and `ui/build.mjs --check` verify `0` `innerHTML`/`eval`/`localStorage`, reduced-motion CSS guard, and active-only polling behavior. |
| `FR-P5C-03` | **P0** | `mcp_server.py` MUST remain locked at exact `7` tools (`1` model-visible `open_bcb_dashboard` + `6` `APP_ONLY`) by extending `app_preview_action` with `proposal_id: str = ""` and optional `payload: dict[str, Any] \| None = None` supporting `"upsert_bot"` and `"update_repo_config"`, confirmed solely via `app_confirm_action`. | MCP surface test asserts `len(tools) == 7`, `1` model-visible tool, and working `app_preview_action` + `app_confirm_action` flow for `upsert_bot` & `update_repo_config`. |
| `FR-P5C-04` | **P0** | `[G13]` `upsert_bot` MUST provide zero credential/secret inputs in UI (`ide` `mode: semi` only; `local_http` loopback `$0.00/mo`; `official_api` host `BCB_API_KEY` env-only), reject unexpected/credential keys, run `load_bot_spec()` + `validate_cron_expression()` + `validate_markdown_note()`, enforce `create_only` collision checks, bind `prior_manifest_sha256` against TOCTOU, archive prior manifests to `.bcb/spec-history/old/`, require a `300 s` `approval_id`, sync `enabled` to `.bcb/bot-ledger.json`, and log to `.bcb/audit.jsonl`. | Tests verify rejection of planted credential keys, `ide`+`auto`, and banned prose; TOCTOU mismatch rejection; and `.bcb/spec-history/old/` archival on edit. |
| `FR-P5C-05` | **P0** | `[G13]` `update_repo_config` MUST restrict edits to `default_mode` (`None \| semi \| auto`), `min_oracle_score` (`0.50..1.00`), `test_command` (`list[str]`), and `lint_command` (`list[str]`), validate via `spec.load_repo_config()` + `linter.check_no_secrets()`, bind `prior_config_sha256`, archive prior config to `.bcb/spec-history/old/`, and write `.bcb/config.yaml` only after `300 s` `approval_id` confirmation. | Tests verify invalid `min_oracle_score`, shell-string `test_command`, secret injection, and TOCTOU drift fail closed; valid confirmed edits persist atomically. |
| `FR-P5C-06` | **P1** | Rebuilt `src/better_call_bot/static/dashboard.html` MUST remain `<= 245,760 B` (`240 KiB` soft ceiling, `< 256,000 B` hard ceiling) with `npm --prefix ui run typecheck` and `node ui/build.mjs --check` passing; package/doc metadata MUST bump cleanly to `1.1.0` (`uv sync --python 3.12 --locked --check` green, `bcb doctor --repo .` `ok: true`). | Release gate verifies `dashboard.html <= 245,760 B`, `bcb --version == "bcb 1.1.0"`, `uv.lock` parity, and `>= 178` total `pytest` tests passing. |

---

## 5. Technical Contracts

### A. Stage Telemetry & Dashboard State (`stop_policy.py`, `actions.py`, `ui/src/types.ts`)
```python
VALID_BOT_STAGES: tuple[str, ...] = (
    "idle",
    "pulling_inbox",
    "worktree",
    "running_tests",
    "scoring",
    "ready",
    "stuck",
)

def record_bot_stage(
    ledger_path: str | Path,
    bot_key: str,
    *,
    stage: str,
    active_task_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]: ...
```
- `BotFleetItem` adds: `stage: BotStage`, `stage_updated_at: string | null`, `active_task_id: string | null`, plus editable spec metadata (`name`, `role`, `mode`, `llm_backend`, `llm_endpoint`, `model_tier`, `goal`, `instructions`, `trigger_type`, `cron`, `cooldown_seconds`).
- `DashboardStateResponse` adds `repo_config: { default_mode, min_oracle_score, test_command, lint_command }`.

### B. Extended `app_preview_action` & Payloads (`mcp_server.py`, `actions.py`)
```python
def app_preview_action(
    proposal_id: str = "",
    action: Literal["apply", "draft_pr", "revise", "dismiss", "upsert_bot", "update_repo_config"] = "apply",
    repo_path: str | None = None,
    note: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]: ...
```
- `upsert_bot` allowed `payload` keys: `name`, `role`, `mode`, `llm_backend`, `llm_endpoint`, `model_tier`, `goal`, `instructions`, `trigger_type`, `cron`, `cooldown_seconds`, `enabled`, `create_only`. Any other key (e.g., credential/token fields) fails closed.
- `update_repo_config` allowed `payload` keys: `default_mode`, `min_oracle_score`, `test_command`, `lint_command`.

### C. State Transitions & Bundle Budget
- **Stage Lifecycle:** `idle` -> `pulling_inbox` -> `worktree` -> `running_tests` -> `scoring` -> `ready | idle | stuck` (auto-healed to `idle | stuck` if dead PID + `> 120 s`).
- **Config Mutation Lifecycle:** `preview_action` (`300 s` `approval_id` + `prior_*_sha256` + unified diff) -> `confirm_action` (verify `prior_*_sha256` -> `archive_to_old(..., ".bcb/spec-history/old")` -> atomic write -> `audit.jsonl`).
- **Bundle Size Target:** `+5.5 KiB` delta over `234,804 B` (`229.30 KiB`) -> `~240,434 B` (`~234.8 KiB`), strictly `<= 245,760 B` (`240 KiB` soft) and `< 256,000 B` (`250 KiB` hard).

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Bundle & Runtime** | `dashboard.html <= 245,760 B` soft (`< 256,000 B` hard); `0` new npm dependencies; `0` `innerHTML`/`eval`/`localStorage`/`fetch`; omitted `_meta.ui.csp` (`default-src 'none'`). |
| **Telemetry & Polling** | Dead-lease auto-heal threshold `= 120 s`; active-only poll interval `= 4,000 ms` (`0` polls when hidden, idle, or outside Fleet tab); `@media (prefers-reduced-motion: reduce)` disables animations. |
| **Security & MCP Lock** | Exact `7` MCP tools (`1` model-visible + `6` `APP_ONLY`); `0` credential UI inputs; `approval_id` TTL `= 300 s`; `0` deletes (`.bcb/spec-history/old/` archiving); `>= 14` new tests (`>= 178` cumulative). |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **Worker killed (`SIGKILL`) mid-run leaving transient stage** | `_scan_bots_and_exceptions()` checks `ProcessLeaseRegistry`; if no live PID lease and `stage_updated_at > 120 s`, stage normalizes to `"stuck"` or `"idle"`. |
| **Disk `.bots/<name>.md` or `.bcb/config.yaml` modified between preview & confirm** | `confirm_action()` compares current file SHA-256 against token's `prior_manifest_sha256` / `prior_config_sha256` and rejects fail-closed on mismatch (TOCTOU guard). |
| **Form submits planted credential, `ide`+`auto`, or banned prose** | Client auto-switches `ide` -> `local_http` on `auto`; server rejects unexpected/credential keys, `ide`+`auto`, and banned prose via `spec.py` + `linter.py` before minting `approval_id`. |
| **UI bundle grows past `245,760 B` (`240 KiB`)** | `pytest` soft-ceiling assertion and `ui/build.mjs --check` (`256,000 B` hard cap) fail the build before release. |

### Abort Criteria & Rollback
- **Abort Criteria:** Halt `v1.1.0` release if `< 178` tests pass, if `mcp_server.py` exposes `!= 7` tools, if `dashboard.html > 245,760 B` or `build.mjs --check` / `tsc --noEmit` fails, if any UI secret input or `innerHTML` exists, or if `uv sync --locked --check` / `bcb doctor --repo .` fails.
- **Rollback:** Rebuild `dashboard.html` from the prior `v1.0.1` UI sources (`git checkout v1.0.1 -- ui/ src/better_call_bot/static/dashboard.html`) and restore prior `.bots/*.md` / `.bcb/config.yaml` copies from `.bcb/spec-history/old/`.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P5C-01` | Stage transition & `120 s` dead-lease auto-heal test | `uv run --python 3.12 pytest tests/test_fleet_ui_and_settings.py -k stage` | All 7 stages persist atomically; stale dead-PID transient stage heals after `120 s`. |
| `FR-P5C-02` | SVG/CSS track, `prefers-reduced-motion`, & bundle scan | `npm --prefix ui run typecheck && node ui/build.mjs --check` | `0` TS errors, `0` `innerHTML`/`eval`/`localStorage`, SHA-256 parity exit `0`. |
| `FR-P5C-03` | Exact `7`-tool MCP lock & `app_preview_action` payload test | `uv run --python 3.12 pytest tests/test_fleet_ui_and_settings.py -k mcp_surface` | `len(tools) == 7` (`1` model-visible + `6` `APP_ONLY`); `upsert_bot` & `update_repo_config` preview/confirm pass. |
| `FR-P5C-04` | `upsert_bot` security, TOCTOU, & `old/` archive test | `uv run --python 3.12 pytest tests/test_fleet_ui_and_settings.py -k upsert_bot` | Credential keys, `ide`+`auto`, banned prose, & TOCTOU drift rejected; edits archive to `.bcb/spec-history/old/`. |
| `FR-P5C-05` | `update_repo_config` validation & confirmation test | `uv run --python 3.12 pytest tests/test_fleet_ui_and_settings.py -k repo_config` | Unsafe `test_command`, bad `min_oracle_score`, & secrets blocked; confirmed edits persist atomically. |
| `FR-P5C-06` | `v1.1.0` full release gate (`>= 178` tests + `<= 240 KiB` bundle) | `uv sync --python 3.12 --locked --check && node ui/build.mjs --check && uv run --python 3.12 pytest -v && uv run --python 3.12 bcb doctor --repo .` | `dashboard.html <= 245,760 B`, `bcb 1.1.0`, `doctor ok: true`, `>= 178` cumulative tests pass. |

*(Verification coverage: **6 of 6 requirements** (`5` P0, `1` P1) have explicit executable proofs totaling **>= 14** new tests, **>= 178** cumulative.)*

---

## 9. Bottlenecks & Trade-offs

1. **`20.70 KiB` Remaining Bundle Headroom (`234,804 B` -> `256,000 B`):** Adding rich third-party charting or modal libraries would blow past the `250 KiB` single-file limit. **Mitigation:** Implement the 6-node track, SVG status glyphs, and drawers in vanilla TypeScript DOM calls + CSS keyframes (`~+5.5 KiB` total, leaving `>= 10 KiB` headroom under `240 KiB`).
2. **Active-Only `4 s` Polling vs. Push Sockets:** Opening an HTTP/SSE or WebSocket port would violate BCB's `stdio`-only zero-open-port security invariant (`G2`). **Mitigation:** Poll `app_get_dashboard_state` (`run_conflict_tagger=False`) every `4,000 ms` strictly while the Fleet tab is visible and a bot is actively executing.
3. **Extending `app_preview_action` vs. Adding New MCP Tools:** Adding dedicated `app_upsert_bot` / `app_update_config` tools would break `test_ecosystem_adapter.py`'s strict 7-tool surface lock and widen host approval schemas. **Mitigation:** Reuse `app_preview_action` (with optional `payload`) + `app_confirm_action` so every workspace mutation passes the exact same `300 s` `approval_id` and `audit.jsonl` gate.
