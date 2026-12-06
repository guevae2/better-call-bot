# Phase 8 (`v1.4.0`) Spec — Command Center Honesty & Antigravity Chat Swarm Orchestration

**Status:** Implemented (`v1.4.0`)
**Scope:** Option A (Part 1: Runtime & Command Center Honesty; Part 2: Antigravity Chat Swarm Bridge)
**Supersedes bundle cap in:** `PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md` (`305 KiB / 320 KiB` -> `480 KiB / 500 KiB`)

---

## 1. Assumptions

- Host runtime has `Python 3.12+` (`uv`), `Node 26+` (`npm` / Vite singlefile), `git`, and an MCP App host supporting `open_bcb_dashboard` (`ui://bcb/dashboard.html`, `10 MiB` host payload ceiling, zero LLM context tokens consumed by HTML resource).
- Adding `.bots/*.md` manifests at runtime loads JSON via `app_get_dashboard_state` and **does not** increase `src/better_call_bot/static/dashboard.html` byte size; raising the bundle cap to `480 KiB` (`491,520` B) soft / `500 KiB` (`512,000` B) hard only expands compile-time headroom for new UI drawers, controls, and status widgets.
- Baseline test suite is green at commit `843ad3f`: `330` pytest tests, `10` Node UI tests, `tsc --noEmit` (`0` errors), and `311,615 B` bundle size.
- The 7-tool MCP contract (`1` model-visible `open_bcb_dashboard` + `6` `APP_ONLY` tools in `src/better_call_bot/mcp_server.py`) stays locked at `7` tools so model context bloat stays `0`.
- `official_api` credentials remain strictly in host environment variable `BCB_API_KEY`; UI and repo files never store secrets (`G13`).

---

## 2. Context & Scope

- **Problem:** Four controls in the Fleet & Workspace Settings drawers (`model_tier`, `llm_endpoint`, `trigger.cron`, `trigger.type=event` / `watch_globs`) write YAML without full runtime wiring or live status feedback (`llm_bridge.py:313` sends literal `"model": spec.model_tier`, `llm_bridge.py:320-366` does not normalize bare `/v1` URLs, `cli.py:1992` ignores per-bot `cron`, and `watch_globs` has no matcher). Meanwhile, Antigravity project chat windows and the Command Center UI cannot dispatch a `.bots/*.md` worker on demand or clear a `STUCK` lock.
- **Outcome:** Every control in the Fleet Command Center works end-to-end; unattended `auto` bots resolve real model IDs and normalized `/v1/chat/completions` URLs; `bcb schedule` honors per-bot `cron` and the UI displays live schedule status; `bcb run --on-event` matches repo changes against `watch_globs` with cooldown and `TriggerHash` dedup; and Antigravity project chats orchestrate `.bots/*.md` workers on demand via `skills/better-call-bot/SKILL.md` and UI `Summon / Run Task` (`target: "new"`).

### In-Scope
- **Part 1 — Runtime & Command Center Honesty:**
  1. Raise `dashboard.html` cap to `480 KiB` soft (`491,520 B`) / `500 KiB` hard (`512,000 B`).
  2. Add per-bot `model_name` (optional) and per-repo `model_tier_map` (`tier_1_local`, `tier_2_balanced`, `tier_3_deep` -> real model ID) with `resolve_model_id()` precedence and targeted prose-lint exemption.
  3. Add transport-time `normalize_chat_completions_url()` (`.../v1` -> `.../v1/chat/completions`) before DNS pinning.
  4. Expose `watch_globs` in `actions.py` + Fleet Configure UI, validate strictly in `spec.py`, and add `bcb run --on-event` POSIX `**` matcher locked per-bot via `AtomicFileLock`.
  5. Validate `trigger.cron` in `load_bot_spec`, read per-bot `cron` in `bcb schedule` when `--cron` is omitted, and surface read-only `schedule_status` in `get_dashboard_state()` + Fleet UI.
  6. Add on-demand `Summon / Run Task` (`ide` via `target: "new"` chat handoff; HTTP backends via 2-step `queue_task` inbox writer + optional detached leased subprocess) and 2-step `clear_stuck` action.
- **Part 2 — Antigravity Chat Swarm Bridge:**
  7. Upgrade `skills/better-call-bot/SKILL.md` with clear chat-window swarm dispatch triggers, read-only vs. worktree boundaries, `bcb run --on-event --dry-run` preflight, and Morning Review handoff.

### Out-of-Scope
- Silent mutation of `<config_dir>/config.json` or any external agent settings file.
- Synchronous execution of `bcb run` inside stdio `bcb-mcp` RPC handlers.
- Background filesystem daemon firing automatically on unsaved keystrokes while editing.
- Storing API keys, tokens, or `<input type="password">` fields in UI drawers, `.bots/*.md`, or `.bcb/config.yaml`.
- Changing `VALID_TABS` (`{"morning_review", "fleet", "workshop", "history"}`).

---

## 3. Flows (Happy Path & Branches)

### Flow A — On-Demand `Summon / Run Task` from Fleet Card or Workshop Inspector
1. User clicks **Run / Summon** on a bot card (or Workshop Inspector), enters an optional task prompt and comma-separated `target_files`, and submits.
2. **Branch — `bot.enabled == false` or `bot.status == "STUCK"`:** Action is disabled or rejected with an inline banner naming the block and offering **Enable** or **Clear STUCK** first.
3. **Branch — `bot.llm_backend == "ide"` (`mode: semi` only):**
   - If host `capabilities.hasMessage` is `true`, UI calls `app.updateModelContext(...)` (when `hasUpdateModelContext`) and `app.sendMessage({ role: "user", content: [bounded task prompt], _meta: { "com.google.antigravity/message": { target: "new" } } })`.
   - If `hasMessage` is `false` or host returns `isError`, UI displays a copyable `uv run bcb run <name> --repo .` CLI command without losing focus.
4. **Branch — `bot.llm_backend in {"local_http", "official_api"}`:**
   - Step 1: UI calls `app_preview_action(action="queue_task", repo_path=..., payload={bot_name, goal, body, target_files, run_now})`. Backend computes `ActionVerdict` first, validates task + `target_files` against `dispatcher.validate_task_against_verdict` + `ALWAYS_FORBIDDEN_TASK_PATHS`, runs `stop_policy.check_pre_run_guards`, resolves inbox directory via `resolve_adapter(repo_root).resolve_inbox_dir(target)`, shows unified diff of `<inbox>/<bot[:58]>-<4hex>-YYYYMMDD-HHMM.md`, and mints a `300 s` single-use `approval_id` bound to `task_sha256`, `manifest_sha256`, and `verdict_sha256`.
   - Step 2: User clicks **Confirm**; `app_confirm_action(approval_id)` re-verifies hashes and symlink safety, atomically writes the inbox file, logs to `.bcb/audit.jsonl`, and (if `run_now=true` and `locked` pre-check passes) spawns a detached non-interactive `bcb run <bot> --from-inbox --repo <repo>` subprocess (`start_new_session=True`, `ProcessLeaseRegistry` + `managed_worktree` active-stage tracking polled every `4 s`).
   - Failure branches: expired `approval_id` disables **Confirm**; manifest modified between preview and confirm rejects with TOCTOU error; invalid/forbidden `target_files` returns `ActionError` on preview.

### Flow B — Unattended Model & Endpoint Resolution
1. `_dispatch_worker` computes `gate1.model_tier` and passes `repo_cfg` + `tier_override=gate1.model_tier` to `invoke_llm`.
2. `resolve_model_id(spec, repo_cfg, tier_override=...)` returns: `spec.model_name` if set -> else `repo_cfg.model_tier_map.get(effective_tier)` if set -> else `effective_tier`.
3. `normalize_chat_completions_url(raw_endpoint)` strips trailing `/` from URL path and appends `/chat/completions` **only** when path ends with `/v1` or equals `/v1`; all other paths (`/v1/chat/completions`, `/api/chat`, `/`) pass through unchanged.
4. Failure branches: invalid model ID syntax or leaked secret raises `BotSpecError`/`ActionError` on load/save; normalized URL still runs `_resolve_pinned_ips` (`loopback` for `local_http`, `public` HTTPS for `official_api`) and fails closed on DNS/scheme/IP policy violations.

### Flow C — Local Event Trigger Matching (`bcb run --on-event`)
1. Caller (user CLI or chat swarm) invokes `bcb run --on-event --repo . [--base-ref main] [--files a.py,b.py] [--include-working-tree] [--dry-run]`.
2. Backend collects relative changed file paths via NUL-delimited `git diff --name-only -z` (or explicit `--files`), normalizes POSIX paths, strips leading `./`, and drops NUL/`..`/absolute/`.git/`, `.bcb/`, `.github/`, `.env*`, `secrets/` paths.
3. For each `.bots/*.md` where `spec.enabled` and `spec.trigger.type == "event"`: match normalized paths against `spec.trigger.watch_globs` with `**`-aware POSIX globbing.
4. **Branch — `--dry-run`:** Return matched bots, matched files, and pre-run eligibility without writing ledger/worktree.
5. **Live run:** Acquire `locking.AtomicFileLock(bcb_dir / f".bot-{spec.name}", timeout_seconds=1.0)` **before** reading `bot-ledger.json`; run `check_pre_run_guards` (cooldown, `STUCK`, caps) and `evaluate_gate1` (`TriggerHash` including uncommitted diff digest when `--include-working-tree` is set); execute worker and record terminal `last_run_at` + `last_trigger_hash` inside lock.
   - Failure branch: cooldown active, `STUCK` locked, or duplicate `TriggerHash` skips that bot cleanly and reports `skipped_reason`.

### Flow D — Per-Bot Cron & Read-Only Schedule Status
1. `load_bot_spec` validates non-empty `trigger.cron` using `scheduler.validate_cron_expression`.
2. `bcb schedule` sets `--cron` CLI default to `None`: uses `--cron` if explicitly passed -> else `spec.trigger.cron` if `--bot` resolves to a valid `.bots/<bot>.md` with `cron` set -> else `"30 1 * * *"`.
3. `get_dashboard_state()` calls read-only `inspect_schedule_status(repo_root)` (inspecting `<config_dir>/sidecars/*/sidecar.json` + `<config_dir>/config.json`, `~/.config/systemd/user/bcb-*.timer`, `~/Library/LaunchAgents/dev.better-call-bot.*.plist`, and `<repo>/.github/workflows/*.yml|yaml`, zero network/subprocesses, symlink-safe) and attaches compact `schedule_status` summary rendered in the Fleet tab.

### Flow E — Clear `STUCK` Bot
1. User clicks **Clear STUCK** on a `STUCK` Fleet card, Exceptions item, or Workshop Inspector.
2. `app_preview_action(action="clear_stuck", payload={bot_key})` validates the target bot exists and emits a `300 s` single-use `approval_id`.
3. `app_confirm_action(approval_id)` acquires `AtomicFileLock(ledger_path)`, resets `status="idle"`, `consecutive_failures=0`, `last_failure_sig=None`, `stage="idle"`, appends `.bcb/audit.jsonl`, and returns refreshed state.

### Flow F — Antigravity Project Chat Swarm Orchestration (`SKILL.md`)
1. Antigravity project chat detects a swarm opportunity (explicit user request, failing test run, PR/feature completion, or security/refactor checkpoint) and checks `bcb run --on-event --dry-run --include-working-tree --json` or `bcb status --repo . --json`.
2. Read-only `mode: semi` / `ide` specialists review diffs safely or draft plans into `.bcb/approval-queue/`; unattended `mode: auto` HTTP specialists execute in isolated `.bcb/worktrees/<task-id>` sandboxes.
3. All verified outputs land in `.bot-proposals/` for Morning Review (`Apply` / `Draft PR` / `Ask to Revise` / `Dismiss`), never bypassing 3-gate scoring (`S_test == 1`, `Q >= min_oracle_score`, digest integrity).

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
|---|---|---|---|
| `FR-P8-01` | P0 | The build script and test suite MUST enforce a `480 KiB` (`491,520 B`) soft cap and `500 KiB` (`512,000 B`) hard cap for `src/better_call_bot/static/dashboard.html`. | `npm run build` exits `0` with `0` warnings and all bundle-size pytests pass when `dashboard.html <= 491,520 B`; > `512,000 B` fails. |
| `FR-P8-02` | P0 | `.bots/*.md` frontmatter, `BotSpec`, `actions.py` (`upsert_bot`), and the Fleet Configure drawer MUST support optional `model_name` while exempting ONLY the structured `model_name` key from `linter.py:MODEL_RE` prose rejection. | Saving `model_name: local-coder:32b` or vendor model ID succeeds, persists canonically, rejects invalid chars/secrets/`..`/`://`, and still fails if a vendor model name appears in `goal` or Markdown body. |
| `FR-P8-03` | P0 | `.bcb/config.yaml`, `RepoConfig`, `actions.py` (`update_repo_config`), and Workspace Settings UI MUST support optional `model_tier_map` (`tier_1_local`, `tier_2_balanced`, `tier_3_deep`), and `resolve_model_id()` MUST apply precedence `spec.model_name` -> `repo_config.model_tier_map[effective_tier]` -> `effective_tier` inside `invoke_llm()`. | Mocked HTTP requests receive `"model": "<mapped_id>"` when `model_name` or `model_tier_map` is set, and `"model": "<tier>"` when omitted. |
| `FR-P8-04` | P0 | `llm_bridge.invoke_llm()` MUST normalize `llm_endpoint` paths ending in `/v1` or `/v1/` to `.../v1/chat/completions` before calling `_resolve_pinned_ips()`, leaving `/v1/chat/completions`, `/api/chat`, and `/` unchanged. | Both `http://127.0.0.1:11434/v1` and `https://api.example.com/v1/` dispatch POST to `.../v1/chat/completions` with DNS pinning and SSRF checks intact. |
| `FR-P8-05` | P0 | `spec.py` MUST validate `trigger.watch_globs` (required non-empty for `trigger.type == "event"`, rejecting NUL/control/absolute/`..`), `actions.py` + Configure drawer MUST expose `watch_globs`, and `bcb run --on-event` MUST match repo paths using lock-protected cooldown and `TriggerHash` dedup. | `trigger.type == "event"` without `watch_globs` fails validation; `bcb run --on-event` matches `src/**/*.py` reliably, skips non-matching bots, and enforces `cooldown_seconds` + `TriggerHash` inside `AtomicFileLock`. |
| `FR-P8-06` | P0 | `load_bot_spec` MUST validate non-empty `trigger.cron` via `validate_cron_expression`, `bcb schedule` MUST default to `spec.trigger.cron` when `--cron` is omitted for `--bot <name>`, and `get_dashboard_state()` + Fleet UI MUST expose read-only `schedule_status`. | Invalid `cron` in `.bots/<name>.md` is rejected on load/save; `bcb schedule --bot bug-hunter` picks up `spec.trigger.cron`; Fleet displays live `schedule_status` (`Sched: <N> active` / `needs setup` / `paused` / `manual`) with zero subprocess/network calls. |
| `FR-P8-07` | P0 | Fleet cards and Workshop Inspector MUST provide a `Summon / Run Task` control dispatching `ide` bots via `app.sendMessage(..., target: "new")` (with CLI fallback) and HTTP bots via 2-step `app_preview_action(action="queue_task")` -> `app_confirm_action` into `resolve_adapter(repo).resolve_inbox_dir(target)`. | Clicking **Run** stages `<bot[:58]>-<4hex>-YYYYMMDD-HHMM.md` only after confirm, rejects disabled/`STUCK`/forbidden-path inputs, respects standalone vs. ecosystem inbox paths, and never blocks `bcb-mcp`. |
| `FR-P8-08` | P1 | `actions.py`, `stop_policy.py`, Fleet cards, Exceptions banner, and Workshop Inspector MUST support 2-step `action="clear_stuck"` resetting `STUCK` locks atomically with audit logging. | Preview mints a `300 s` `approval_id`; confirm clears `status`, `consecutive_failures`, and `last_failure_sig` under `ledger_path` lock and writes `.bcb/audit.jsonl`. |
| `FR-P8-09` | P0 | `mcp_server.py` MUST preserve the exact 7-tool contract (`1` model-visible `open_bcb_dashboard` + `6` `APP_ONLY` tools). | Existing 7-tool MCP visibility assertions pass without adding extra model-visible tools (`queue_task` and `clear_stuck` use `app_preview_action` / `app_confirm_action`). |
| `FR-P8-10` | P0 | `skills/better-call-bot/SKILL.md` MUST document Antigravity chat-window swarm triggering, `bcb run --on-event --dry-run` preflight, `semi` vs `auto` boundaries, and Morning Review flow with zero host-config dotdir literals or banned model prose. | Doc/lint tests pass and skill instructions cleanly cover daytime chat swarm + overnight scheduled runs. |
| `FR-P8-11` | P1 | If bumping package version to `1.4.0`, all 6 version files (`pyproject.toml`, `__init__.py`, `plugin.json`, `ui/package.json`, `ui/package-lock.json`, `ui/src/app.ts`) and 3 version parity tests MUST stay synchronized. | Version parity checks pass with zero mismatch. |

---

## 5. Technical Contracts

### Data Model Additions
- **`BotSpec` (`src/better_call_bot/spec.py`):** add `model_name: str | None = None` (`^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$`, max 128 chars, `check_no_secrets`, `_check_tos_and_oauth`, no whitespace/`..`/`://`).
- **`RepoConfig` (`src/better_call_bot/spec.py`):** add `model_tier_map: dict[str, str] = field(default_factory=dict)` (keys subset of `VALID_TIERS`; values validated identically to `model_name`).
- **`ALLOWED_UPSERT_BOT_KEYS` (`actions.py`):** add `"model_name"`, `"watch_globs"`.
- **`ALLOWED_REPO_CONFIG_KEYS` (`actions.py`):** add `"model_tier_map"`.
- **`get_dashboard_state()` response (`actions.py`):**
  - Existing 6 top-level keys remain (`repo_path`, `proposals`, `exceptions`, `bots`, `ui_state`, `repo_config`), plus `schedule_status` (`{"sidecars": [...], "systemd_timers": [...], "launchd_agents": [...], "workflows": [...], "active_count": int, "installed_count": int, "summary": str}`).
  - Each `bots[]` item adds `"model_name": str | None`, `"watch_globs": list[str]`.
  - `repo_config` adds `"model_tier_map": dict[str, str]`.
  - *Test contracts to update intentionally during implementation:* `tests/test_mcp_app_and_plugin.py:366` (add `"schedule_status"` to top-level key set) and `tests/test_fleet_ui_and_settings.py:281-286,625-630` (include `"model_tier_map": {}` in exact `repo_config` dict assertion).
- **`app_preview_action` (`mcp_server.py`, `actions.py`):** extend `Literal` with `"queue_task"` and `"clear_stuck"`.
  - `queue_task` payload: `{"bot_name": str, "goal": str, "body": str (optional), "target_files": list[str] (optional), "run_now": bool (default True)}`.
  - `clear_stuck` payload: `{"bot_key": str}`.
  - Inbox filename format: `<safe_bot_prefix[:58]>-<4hex>-YYYYMMDD-HHMM.md` matching `dispatcher.TASK_FILENAME_RE` (`^[a-z0-9][a-z0-9-]{0,63}-\d{8}-\d{4}\.md$`), `status: approved`, `signal: manual_task`, omitting `bot_execution_id`.

### State Transitions
- `STUCK` -> (`clear_stuck` preview + confirm under `ledger_path` lock in `.bcb/bot-ledger.json`) -> `idle` (`consecutive_failures=0`, `last_failure_sig=None`, `stage="idle"`).
- Fleet card (`enabled=true`, non-`STUCK`) -> (`queue_task` preview + confirm) -> approved task written to `resolve_inbox_dir(target)` -> optional detached `bcb run <bot> --from-inbox` (`ProcessLeaseRegistry` active -> `pulling_inbox` -> `worktree` -> `running_tests` -> `scoring` -> `ready`/`stuck`).

---

## 6. Non-Functional Requirements

- **Bundle size:** `src/better_call_bot/static/dashboard.html` <= `491,520 B` (`480 KiB`) soft target with `0` build warnings, <= `512,000 B` (`500 KiB`) hard cap; `0` tokens loaded into LLM prompt context.
- **Security (`G13` / `G15`):** `0` secrets/API keys/`type="password"` inputs in UI or manifests; `0` `shell=True` subprocesses; `0` host `config.json` auto-writes; `300 s` single-use bound `approval_id` on every file/ledger mutation; `target: "new"` isolated chat threads for IDE handoffs.
- **Latency / Non-blocking:** `app_confirm_action(queue_task)` returns in `< 250 ms` (file write + detached spawn only, no synchronous LLM/pytest wait); `schedule_status` inspection performs `0` subprocesses and `0` network calls; active stage polling stays bounded at `4000 ms` only when visible and workers are active.
- **Responsive layout:** `overflowX: false` at `342px`, `520px`, and `680px` viewports in both dark and light modes; `prefers-reduced-motion` disables CSS animations.

---

## 7. Failure Modes & Rollback

| Failure scenario | Handling & recovery |
|---|---|
| `MODEL_RE` in `linter.py` rejects `model_name` in `.bots/*.md` | Validate `check_no_secrets` across full file, validate `model_name` separately via `_validate_model_id`, and apply `check_no_banned_prose` only to `goal` + Markdown body + non-`model_name` fields. |
| User enters `http://127.0.0.1:11434/v1` | Transport normalizes ONLY trailing `/v1` or `/v1/` to `/v1/chat/completions` prior to `_resolve_pinned_ips`; host/port/SSRF checks remain invariant. |
| Ecosystem vs. standalone inbox mismatch on `queue_task` | Always resolve target directory via `resolve_adapter(repo_root).resolve_inbox_dir(target)` and bind resolved `inbox_dir` inside `approval_id`. |
| Two tasks queued for same bot within 1 minute | `<4hex>` suffix keeps filenames unique under `TASK_FILENAME_RE` without overwrites. |
| Detached worker crashes before clearing stage | `ProcessLeaseRegistry` expires stale PID locks; `get_dashboard_state()` auto-heals stages `> 120 s` old back to `idle` and `worktree.reconcile_worktrees` cleans orphan sandboxes. |
| WIP edits trigger noisy `event` runs | `bcb run --on-event` runs on explicit `--on-event` invocation or clean commit diff by default (`--include-working-tree` opt-in), gated by `cooldown_seconds`, `TriggerHash`, and 2-strike `STUCK`. |
| **Abort criteria** | Abort and roll back uncommitted edits if any `G13` secret boundary weakens, `mcp_server.py` exceeds `7` tools without test contract alignment, or existing `330` core tests fail unexpectedly without an explicit contract update in Section 5. |

---

## 8. Verification Plan

| Requirement | Proof method | Command or step | Expected result |
|---|---|---|---|
| `FR-P8-01` | Build & pytest | `npm --prefix ui run build && uv run pytest -q tests/test_mcp_app_and_plugin.py tests/test_fleet_ui_and_settings.py tests/test_workshop_ui.py tests/test_rolling_thread_wake.py` | Exit `0`, `0` build warnings, `dashboard.html <= 491,520 B`. |
| `FR-P8-02` | Pytest unit & lint | `uv run pytest -q -k "model_name or banned_model"` | `model_name` saves & loads cleanly; `MODEL_RE` still rejects prose in `goal`/body. |
| `FR-P8-03` | Pytest + UI test | `uv run pytest -q -k "model_tier_map or resolve_model"` | Precedence `model_name > tier_map > tier` verified; `"model"` in HTTP payload matches mapped ID. |
| `FR-P8-04` | Pytest unit | `uv run pytest -q -k "normalize_chat_completions or endpoint"` | `/v1` and `/v1/` rewrite to `/v1/chat/completions`; `/api/chat` unchanged; SSRF checks pass. |
| `FR-P8-05` | Pytest CLI + spec | `uv run pytest -q -k "on_event or watch_globs"` | `**` glob match works, cooldown & `TriggerHash` lock-safe, empty `watch_globs` on `event` fails. |
| `FR-P8-06` | Pytest scheduler + actions | `uv run pytest -q -k "schedule_status or per_bot_cron"` | `bcb schedule` uses bot `cron`; `get_dashboard_state().schedule_status` reads disk safely. |
| `FR-P8-07` | Pytest + UI/CDP test | `uv run pytest -q -k "queue_task"` + headless Chrome click check | 2-step preview/confirm writes adapter inbox task; `ide` sends `target: "new"` message or CLI fallback. |
| `FR-P8-08` | Pytest actions + UI | `uv run pytest -q -k "clear_stuck"` | Locked `STUCK` resets to `idle` cleanly after confirm and writes audit log. |
| `FR-P8-09` | Pytest MCP contract | `uv run pytest -q -k "7_tool or model_visible_tool"` | Exactly `7` tools (`1` visible `open_bcb_dashboard`, `6` `APP_ONLY`). |
| `FR-P8-10` | Pytest doc-lint | `uv run pytest -q -k "zero or doc"` + inspect `SKILL.md` | Zero host-config dotdir literals, zero banned prose, swarm workflow verified. |
| `FR-P8-11` | Version & visual parity | `npm --prefix ui run typecheck && npm --prefix ui run test && uv run pytest -q` + CDP dark/light/`342px` screenshot check | Full suite passes, `CONSOLE_ERRORS: []`, `PAGE_ERRORS: []`, `overflowX: false`. |

---

## 9. Bottlenecks & Trade-offs

1. **Skill + CLI Swarm (`7` MCP tools locked) vs. New Model-Visible Dispatch Tool:**
   Keeping `mcp_server.py` at 1 visible tool (`open_bcb_dashboard`) + 6 `APP_ONLY` tools preserves 6 strict MCP contract tests and adds `0` permanent tool-schema bloat to Antigravity chat windows; `SKILL.md` drives CLI `bcb run --on-event` / `bcb run <bot>` smoothly when needed.
2. **Detached Lease-Tracked Subprocess vs. Inbox-Only Wait on `queue_task`:**
   Spawning a detached `bcb run --from-inbox` after `confirm_action` makes clicking **Run** feel immediate and animates Workshop/Fleet live via `4 s` polling, without blocking stdio `bcb-mcp`. Risk: requires careful PID lease & `AtomicFileLock` handling (already proven in `locking.py`).
3. **Targeted `MODEL_RE` Exemption for Frontmatter `model_name` Only:**
   Allowing real model IDs in structured `model_name` / `model_tier_map` is required for `local_http` / `official_api` execution while keeping repo Markdown/prose clean of hardcoded vendor prose.

---

## Appendix: `/discovery-loop` Red-Team Summary (Verified at Source)

| Red-Team Trap Found | Source Location | Spec Resolution |
|---|---|---|
| `load_bot_spec` & `preview_upsert_bot` run `MODEL_RE` banned prose check over full YAML frontmatter | `linter.py:19-24`, `spec.py:539`, `actions.py:1463,2031` | Exempt ONLY structured `model_name` field from `MODEL_RE` while keeping `check_no_secrets` + strict ID regex |
| `_dispatch_worker` skips forwarding `gate1.model_tier` and `repo_cfg` to `invoke_llm` | `cli.py:296-304`, `workers/llm_bridge.py:313` | Add `resolve_model_id()` and pass optional `model_name` / `repo_cfg` cleanly into `invoke_llm` |
| Python `fnmatch("src/a.py", "src/**/*.py")` returns `False` on nested `**` globs | `spec.py:642-650` | Implement explicit POSIX `**` segment matcher + strict path containment check |
| `get_dashboard_state()` exact-key assertions break if keys added silently | `test_mcp_app_and_plugin.py:366`, `test_fleet_ui_and_settings.py:281-286,625-630` | Document exact intentional test updates in Section 5 Technical Contracts |
| `TASK_FILENAME_RE` (`HHMM` resolution) collides if two tasks queued in same minute | `dispatcher.py:50,544-545` | Insert `<4hex>` inside `<bot[:58]>-<4hex>-YYYYMMDD-HHMM.md` |
| Ecosystem mode reads `<hub>/projects/<slug>/inbox/` while standalone reads `.bcb/inbox/` | `adapters/base.py:544-567` | Resolve destination strictly via `resolve_adapter(repo_root).resolve_inbox_dir(target)` |
