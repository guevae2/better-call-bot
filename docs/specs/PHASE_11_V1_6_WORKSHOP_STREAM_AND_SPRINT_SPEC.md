# Phase 11 Specification — `v1.6.0` Clean Workshop Stream, Lifecycle Honesty & Shared Sprint Orchestration

- **Status:** Draft (Awaiting User Approval)
- **Target Version:** `v1.6.0` (Builds atop `v1.5.0` working tree + Phase 10 Field Study `sprint-voxel-01`)
- **Date:** 2026-12-06

The `v1.5.0` stress test revealed a tight coupling across three layers: `bot-ledger.json` currently stores only one mutable `stage` string per bot without history or post-resolution cleanup, `confirm_action()` archives proposals without returning the source bot to `idle`, and the Workshop DOM callout overlay renders raw `42`-character sentences for every bot that stays `ready`—which stacked 8 banners across the entire canvas when `10` bots ran. Fixing overhead pills purely in CSS without fixing Ready Shelf stickiness and read-only handoff decay treats the symptom while hiding active work inside a static pile. Pairing compact `<name> · <1-word status>` tags with an opt-in left Live Stream panel backed by a `25`-entry `stage_log` ring buffer, race-safe `ready -> idle` resolution, optimistic `booting` Summon feedback, and `.bcb/sprint.json` shared-worktree orchestration resolves every P0/P1 finding cleanly while keeping the exact `7`-tool MCP contract intact.

---

### 1. Assumptions
- **Baseline:** `/home/ed/Dev/better-call-bot` runs verified `v1.5.0` (`344/344` `pytest`, `11/11` `ui/test.mjs`, `dashboard.html` at `329,143` bytes <= `480 KiB` soft cap).
- **Locked Public Contracts:** Exact `7`-tool MCP server (`open_bcb_dashboard` + `6` `APP_ONLY` tools) and exact `5`-key `ui_state` (`selected_repo`, `active_tab`, `expanded_id`, `filter_role`, `workshop_theme`) MUST remain unchanged.
- **Empirical Inputs:** Design addresses all `7` weaknesses logged in [V1_5_FIELD_STUDY_REPORT.md](file:///home/ed/Dev/better-call-bot/docs/specs/V1_5_FIELD_STUDY_REPORT.md) plus the Workshop overhead-noise + collapsible Live Stream Panel design.
- **Safety Boundaries Preserved:** Headless `dispatcher.py` continues skipping tasks carrying `bot_execution_id`; multi-bot pipelines operate explicitly via `bcb sprint` CLI + IDE Swarm orchestration with hard loop caps (`<= 5`, default `3`).
- **CSP & Zero-Secret Client Rules:** `ui/src/` remains strictly free of `innerHTML`, `outerHTML`, `eval`, `localStorage`, and external URLs in `workshop/`.

---

### 2. Context & Scope
- **Problem:** Multi-bot runs in Workshop stack `8+` verbose 42-character banners across the isometric room, post-Apply/Dismiss bots stay permanently parked on Ready Shelf (`stage="ready"`), background Summon chats exhibit a `15-45s` `idle` gap that causes duplicate clicks, and multi-bot teams lack a tracked shared-worktree sprint primitive in `.bcb/`.
- **Outcome:** Workshop displays quiet, readable `<name> · <1-word status>` overhead pills (`max-width: 148px`), an opt-in collapsible Left Live Stream Panel fed by a bounded `25`-entry `stage_log`, automatic race-safe return to Waiting Couch after proposal resolution or `60s` read-only decay, instant single-flight `booting` Summon inside Workshop or Fleet, and first-class `.bcb/sprint.json` shared-worktree tracking.

- **In-Scope:**
  - **Milestone 11A (Clean Workshop & Lifecycle Honesty):** Compact 1-word overhead pills (`<= 6` non-selected visible + `+N`), `stage_log` (`<= 25` entries) in `stop_policy.py` & `actions.py`, Collapsible Left Live Stream Panel (`controller.ts` + `styles.css`), race-safe `confirm_action` (`apply`/`draft_pr`/`revise`/`dismiss`) `ready -> idle`, `_READONLY_READY_TTL_SECONDS = 60.0` decay, optimistic `booting` (`90s` client TTL) + `Working...` Summon lock, inline Workshop Summon drawer, and Global Sidebar `Copy Summon Prompt`.
  - **Milestone 11B (Sprint Pipeline & Quarantine Recovery):** `.bcb/sprint.json` atomic state store + `bcb sprint` CLI (`init`, `attach-worktree`, `handoff`, `status`, `complete`, `abort`), Command Center read-only Sprint Pipeline Strip, and `--keep-worktree-on-quarantine` on `bcb submit`.
  - **Milestone 11C (Developer Ergonomics & `1.6.0` Parity):** Unified `.bots/*.md` + `bot-ledger.json` discovery in `bcb status`, Configure drawer inline bounds hints, `SKILL.md` update, `1.6.0` parity tests, `ui/test.mjs`, and headless Chrome verification.
- **Out-of-Scope:**
  - Adding new MCP tools beyond the locked `7` tools or new `ui_state` keys beyond `5`.
  - Allowing autonomous headless `from-inbox` chaining across `bot_execution_id` tasks.
  - External WebSocket/SSE telemetry servers (UI continues `2500ms`/`6000ms` bounded `app_get_dashboard_state` polling).

---

### 3. Flows (Happy Path + Branches in ONE Section)

#### Flow A — Clean Workshop Overhead Tags & Collapsible Live Stream Panel
1. Workshop loads with `Stream` panel **collapsed** by default (`>= 640px` full-width `16:9` canvas; `<= 220px` stacked below `< 640px` when opened).
2. Overhead pills render ONLY for non-idle active/ready/stuck bots (and hovered/selected idle bots) as `<dot> <name> · <1-word status>` (`max-width: 148px`, `MAX_VISIBLE_CALLOUTS = 6` + `+N` overflow badge). Idle bots on Waiting Couch remain silent.
   - **Branch A-Crowded:** If `> 6` non-selected active/ready/stuck bots exist simultaneously, show top `6` prioritized by `stuck > active > selected > ready` and render a single compact `+N more active` pill cleanly clear of sprites.
3. User clicks any bot sprite on the canvas (or clicks `Stream` toggle in the Workshop toolbar): panel expands (`260px` left rail when container `>= 640px`; stacked `<= 220px` panel above/below canvas when `< 640px`), highlights active/booting bots at top in a selector strip, and streams timestamped `stage_log` entries for the selected bot plus inline `Summon` / `Clear STUCK` / `Morning Review` actions.
   - **Branch A-Empty:** If the selected bot has empty `stage_log`, render `No stream activity recorded yet` without crashing or shifting canvas layout (`hitTestWorkshop` `0.0px` logical coordinate drift).

#### Flow B — Post-Apply / Post-Dismiss & Read-Only Handoff Return to Waiting Couch
4. User resolves a Morning Review proposal via `actions.confirm_action` (`action in {"apply", "draft_pr", "revise", "dismiss"}`).
5. On `outcome == "ok"`, `actions.confirm_action` inspects remaining pending bundles in `.bot-proposals/` referencing `bot_key` (or matching `bot_name`).
6. Under `.bcb/bot-ledger.json` lock:
   - **Happy Path:** If `0` pending proposals remain for that bot AND `entry.get("stage") == "ready"`, atomically transition `stage = "idle"`, `active_task_id = None`, `stage_note = None`, and append `"Returned to couch (<action> completed)"` to `stage_log`.
   - **Branch B-RaceGuard:** If `entry.get("stage") != "ready"` (e.g., the bot already started a new task in `worktree` / `running_tests`), leave `stage` untouched to avoid clobbering active work.
   - **Branch B-MorePending:** If `>= 1` pending proposals remain for that bot in `.bot-proposals/`, keep `stage = "ready"` updated with the remaining proposal ID.
7. During `actions.get_dashboard_state()`, if a bot has `stage == "ready"`, `0` pending proposals anywhere under `.bot-proposals/`, AND `(now - stage_updated_at) > _READONLY_READY_TTL_SECONDS (60.0)`, resolve effective `stage` to `"idle"` cleanly while keeping full `stage_log` history in the Stream Panel.

#### Flow C — Inline Workshop Summon + Optimistic `booting` + Single-Flight Lock
8. User clicks **Run / Summon** from Workshop Inspector OR Stream Panel OR **Summon** in Fleet:
   - **Happy Path (Workshop):** Drawer opens directly above/inside Workshop without calling `switchTab("fleet")` and scrolls smoothly into view (`scrollIntoView({ block: "nearest" })`).
9. User clicks **Summon in New Chat**:
   - **Branch C-GlobalSidebar (`!capabilities.hasMessage`):** Replace disabled silence with `"Copy Summon Prompt"` button copying the exact `bcb` CLI summon prompt + CLI fallback command to clipboard.
   - **Happy Path (`hasMessage == true`):** Client sets `optimisticBooting[botKey] = { startedAtMs, prevServerUpdatedAt }` **before** awaiting `sendMessage(...)`, locks all Summon buttons for that bot to `Working...` (`disabled = true`), closes the drawer cleanly on non-error host response, records `summonedThreads[botKey] = { conversationId, startedAtMs }`, and invokes `sendMessage({ role: "user", content: [...], _meta: { "com.google.antigravity/message": { target: "new" } } })` **without** calling blocking `updateModelContext` ahead of a `target: "new"` thread.
   - **Branch C-Reconcile:** Poll updates every `2500ms`. As soon as server `bot.stage_updated_at` advances strictly newer than `prevServerUpdatedAt` (or `stage` enters an active stage / `ready` / `stuck`), clear `optimisticBooting[botKey]` and yield cleanly to server telemetry; if `90_000ms` elapses with no stage change, expire `optimisticBooting[botKey]` cleanly and show a warning banner with the Thread ID + CLI check hint.

#### Flow D — Shared Sprint Pipeline & `--keep-worktree-on-quarantine`
10. Coordinator initializes a bounded sprint: `bcb sprint init <sprint-id> --repo <repo> --goal "<goal>" --max-loops 3` -> writes `.bcb/sprint.json` atomically (`O_NOFOLLOW`/symlink check, lock).
    - **Branch D-AlreadyActive:** Fail exit `2` unless prior sprint is `completed`/`aborted` (or `--force-abort` is passed explicitly).
11. `builder` provisions isolated worktree via `bcb worktree builder` and attaches it: `bcb sprint attach-worktree <sprint-id> --repo <repo> --worktree <path> --owner builder` (`path` MUST be an immediate child directory inside `.bcb/worktrees/`, never symlinked).
12. `project-manager` hands ownership across bots on that shared worktree: `bcb sprint handoff <sprint-id> --repo <repo> --phase audit --to auditor --note "Round 1 diff audit"`. When looping back to `builder`, `audit_loop` increments; if `audit_loop > max_audit_loops`, fail exit `2` (`max_audit_loops_exceeded`) so loops stay strictly bounded.
13. When `bcb submit` hits Gate 2B (`Q < min_oracle_score`) AND `--keep-worktree-on-quarantine` is set: exit `3` with JSON including `"preserved_worktree": true`, `"worktree_path"`, and actionable `"recovery_hint": "Pass --regression-test <path> for R2G S_strength=1.0 or reduce files_touched <= 4"` instead of destroying unsubmitted work.

---

### 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| `FR-P11-01` | P0 | Workshop canvas DOM callouts MUST render compact `<dot> <name> · <1-word status>` pills (`max-width: 148px`), hide pills for idle bots unless hovered or selected, and cap non-selected visible pills at `6` plus a `+N` badge. | Verified in `ui/test.mjs` and Chrome: `10` idle bots render `0` callouts; `2` active bots render e.g. `builder · coding`; `8` active bots cap at `6` pills + overflow badge with zero room occlusion. |
| `FR-P11-02` | P0 | `stop_policy.record_bot_stage()` MUST append redacted single-line entries (`<= 140` chars) to a FIFO `stage_log` list capped at `MAX_STAGE_LOG_ENTRIES = 25` on each bot entry, deduplicating consecutive identical `(stage, note)` writes, and `actions.get_dashboard_state()` MUST expose `stage_log` on `BotFleetItem`. | `pytest` confirms `26+` writes retain exact newest `25` entries, consecutive duplicates are ignored, secrets are redacted, corrupt non-list `stage_log` self-heals to `[]`, and `7`-tool MCP lock holds. |
| `FR-P11-03` | P0 | Workshop UI MUST include a Collapsible Left Live Stream Panel collapsed by default that opens on bot sprite click or toolbar `Stream` toggle, displays active-first bot switcher tabs, timestamped `stage_log` rows, and inline `Summon`/`Clear STUCK`/`Morning Review` actions at zero horizontal overflow. | `ui/test.mjs` + Chrome verify collapsed default, sprite-click auto-open, `260px` left rail (`>= 640px`), `<= 220px` stacked (`< 640px`), and `docOverflowX === false` at `342px` & `1280px`. |
| `FR-P11-04` | P0 | `actions.confirm_action()` (`apply`, `draft_pr`, `revise`, `dismiss`) MUST atomically transition the source bot from `stage="ready"` -> `"idle"` under ledger lock when `0` pending proposals remain for that bot, without clobbering a bot already executing another stage (`stage != "ready"`). | `pytest` verifies post-Apply/Dismiss sets `stage == "idle"` & `active_task_id is None`; multi-proposal bot stays `"ready"` until last proposal resolves; concurrent `"worktree"` bot is NOT overwritten. |
| `FR-P11-05` | P0 | `actions.get_dashboard_state()` MUST decay `stage="ready"` bots with `0` pending proposals to effective `stage="idle"` after `_READONLY_READY_TTL_SECONDS = 60.0` while preserving `stage_log` history. | `pytest` verifies read-only bot (`researcher`, `auditor`, `tester`) with `0` bundles shows `ready` at `59s` and `idle` at `61s`, retaining `stage_log`. |
| `FR-P11-06` | P0 | Clicking **Summon in New Chat** MUST immediately activate a `90_000ms` optimistic `booting` state (`Working...`), disable duplicate Summon clicks for that bot while active/booting, omit blocking `updateModelContext` prior to `target: "new"`, and clear optimistic state on newer server `stage_updated_at` or `90s` timeout. | `ui/test.mjs` verifies double-click fires exactly `1` `sendMessage`, optimistic status clears on fresher `stage_updated_at` poll, and `90s` stale boot expires with warning banner. |
| `FR-P11-07` | P0 | Clicking **Run / Summon** from Workshop MUST open the Summon drawer inline inside Workshop (never switching tab to Fleet) and smoothly scroll into view; when `!capabilities.hasMessage`, drawer MUST expose `"Copy Summon Prompt"` button. | `ui/test.mjs` verifies Workshop stays active (`active_tab === "workshop"`) when Summon opens, and `!hasMessage` copies full CLI command + prompt. |
| `FR-P11-08` | P0 | Engine MUST provide `.bcb/sprint.json` (locked, non-symlink JSON) and `bcb sprint` CLI (`init`, `attach-worktree`, `handoff`, `status`, `complete`, `abort`) enforcing `.bcb/worktrees/` immediate-subdir containment and `max_audit_loops` in `1..5` (default `3`). | `pytest` verifies full lifecycle, symlink rejection, containment error on escaped worktree paths, loop limit failure at `audit_loop > max_audit_loops`, and clean JSON output. |
| `FR-P11-09` | P1 | `actions.get_dashboard_state()` MAY expose read-only `sprint_state` from `.bcb/sprint.json`, and UI SHOULD render a compact Sprint Pipeline Strip when `status == "active"`. | Chrome + `ui/test.mjs` verify active sprint strip shows `sprint_id`, phase, current bot, loop `N/M`, and worktree basename, and hides cleanly when inactive/absent. |
| `FR-P11-10` | P1 | `bcb submit` MUST accept `--keep-worktree-on-quarantine` preserving the worktree & branch on Gate 2B `Q < threshold` (`exit 3`) and returning `"preserved_worktree": true`, `"worktree_path"`, and `"recovery_hint"`. | `pytest` verifies default `bcb submit` preserves legacy cleanup (`worktree` removed), while `--keep-worktree-on-quarantine` retains directory, branch, and actionable recovery hint. |
| `FR-P11-11` | P1 | `cli._cmd_status()` (`bcb status`) MUST merge `.bots/*.md` manifest discovery with `.bcb/bot-ledger.json` cleanly, matching `actions.get_dashboard_state()` bot visibility and effective stage rules. | `pytest` verifies newly created `.bots/custom-bot.md` with no prior `stage` call appears immediately in `bcb status --json`. |
| `FR-P11-12` | P2 | Fleet `Configure` drawer SHOULD display inline validation helper hints for `mode: semi` (`write_worktree_file` disallowed) and `resource_limits.max_turns` (`1..15`), and `SKILL.md` MUST document `bcb sprint`, `--keep-worktree-on-quarantine`, and Stream panel usage. | `validate_markdown_note()` passes `SKILL.md`; `ui/src/app.ts` renders non-error helper copy in Configure drawer. |
| `FR-P11-13` | P0 | Version MUST bump cleanly to `1.6.0` across `pyproject.toml`, `__init__.py`, `plugin.json`, `ui/package.json`, `ui/package-lock.json`, `ui/src/app.ts`, and `uv.lock`, keeping compiled `dashboard.html <= 491,520` B (`480 KiB`) soft / `512,000` B (`500 KiB`) hard. | Version parity test + `uv lock --check` + `node ui/build.mjs --check` exit `0` within size budget. |
| `FR-P11-14` | P0 | All Phase 11 additions MUST preserve the exact `7`-tool MCP server, `5`-key `ui_state`, zero `innerHTML`/`outerHTML`/`eval`/`localStorage` in `ui/src/`, zero internal host-auth directory literals, and symlink rejection on ledger & sprint files. | `pytest` security & MCP tests + `ui/test.mjs` security scan pass with `0` violations. |

---

### 5. Technical Contracts

#### 5.1 Compact Overhead Status Mapping (`formatCompactBotStatus` — UI helper)
| Input `stage` / `status` | `rawRole` Context | 1-Word Overhead Label | Canvas Visibility (Unselected & Unhovered) |
|---|---|---|---|
| `"booting"` (optimistic UI) | any | `booting` | Shown |
| `"stuck"` / `status === "STUCK"` | any | `stuck` | Shown (danger styling) |
| `"pulling_inbox"` | `project_researcher` | `researching` | Shown |
| `"pulling_inbox"` | `"planner"` / name contains `plan` | `planning` | Shown |
| `"pulling_inbox"` | `"project-manager"` / `"auditor"` | `reviewing` / `auditing` | Shown |
| `"pulling_inbox"` | other | `reading` | Shown |
| `"worktree"` | any | `coding` | Shown |
| `"running_tests"` | `"auditor"` / `security_hunter` | `auditing` | Shown |
| `"running_tests"` | other | `testing` | Shown |
| `"scoring"` | any | `scoring` | Shown |
| `"ready"` | any | `ready` | Shown (auto-returns via `FR-P11-04`/`05`) |
| `"idle"` | any | `idle` | **Hidden** (shown only if hovered or selected) |

#### 5.2 Ledger `stage_log` Ring Buffer & `BotFleetItem` Additive Fields
- Stored on each bot dict inside `.bcb/bot-ledger.json`:
```json
{
  "stage_log": [
    {
      "ts": "2026-12-06T06:40:12Z",
      "stage": "running_tests",
      "note": "Running node --test oracle",
      "task_id": "ide-builder-20261206063907-a08b8f"
    }
  ]
}
```
- Constants in `stop_policy.py`: `MAX_STAGE_LOG_ENTRIES = 25`. Appends only when `(stage, clean_note)` differs from `stage_log[-1]` (so repeated identical heartbeats don't flood the ring).
- Exposed on `BotFleetItem` (`actions.py` & `ui/src/types.ts`) as optional `stage_log?: BotStageLogEntry[]` (`[]` default if missing/corrupt).

#### 5.3 `.bcb/sprint.json` Schema & `bcb sprint` Subcommands
```json
{
  "version": 1,
  "sprint_id": "sprint-voxel-01",
  "status": "active",
  "goal": "Build Voxel Brawl 3D fighting game",
  "phase": "AUDIT",
  "current_bot": "auditor",
  "shared_worktree": ".bcb/worktrees/ide-builder-20261206063907-a08b8f",
  "shared_branch": "bot/custom/voxel-brawl-20261206-0639",
  "audit_loop": 1,
  "max_audit_loops": 3,
  "started_at": "2026-12-06T06:38:00Z",
  "updated_at": "2026-12-06T06:41:00Z",
  "history": [
    { "ts": "2026-12-06T06:40:10Z", "phase": "BUILD", "bot": "builder", "note": "Provisioned worktree" }
  ]
}
```
- **CLI Endpoints (`bcb sprint`):**
  - `bcb sprint init <sprint_id> --repo <path> --goal <text> [--max-loops 3] [--owner project-manager] [--json]`
  - `bcb sprint attach-worktree <sprint_id> --repo <path> --worktree <path> --owner <bot> [--json]`
  - `bcb sprint handoff <sprint_id> --repo <path> --phase <PHASE> --to <bot> [--note <text>] [--json]`
  - `bcb sprint status [--repo <path>] [--json]`
  - `bcb sprint complete <sprint_id> --repo <path> [--note <text>] [--json]`
  - `bcb sprint abort <sprint_id> --repo <path> [--note <text>] [--json]`
- **Allowed Sprint `status` Transitions:** `active -> completed`, `active -> aborted`; `handoff` requires `status == "active"`, valid phase in `{"INIT","RESEARCH","PLAN","VALIDATE","BUILD","AUDIT","TEST","SUBMIT"}`, and increments `audit_loop` only when transitioning from `AUDIT` or `TEST` back to `BUILD` (rejecting exit `2` if `audit_loop > max_audit_loops`).

#### 5.4 `actions.confirm_action` Post-Resolution Ledger Contract
- After `"apply"`, `"draft_pr"`, `"revise"`, or `"dismiss"` succeeds (`outcome == "ok"`):
  1. Resolve `source_bot_name` / `source_bot_key` from the resolved bundle (`state-packet.v1.json` / `proposal_id`).
  2. Scan remaining pending bundles under `.bot-proposals/` (excluding `applied/`, `rejected/`, `archive/`, `.proposals.lock`).
  3. Under `AtomicFileLock` / `update_json_locked` on `.bcb/bot-ledger.json`: inspect matching entry only if `isinstance(entry, dict) and entry.get("stage") == "ready"`. If zero pending bundles belong to that bot, set `stage = "idle"`, `active_task_id = None`, `stage_note = None`, `stage_updated_at = iso_now`, and append `stage_log` event `Returned to couch (<action>)`. If pending bundles remain, keep `stage = "ready"` updated with newest remaining `proposal_id`.

#### 5.5 Workshop Collapsible Stream Panel Layout Contract
- `controller.ts` renders `.bcb-workshop-shell`:
  - `toolbarEl`: adds `Stream` toggle button (`aria-expanded="true|false"`), theme buttons, `Motion`, status pill.
  - `workspaceBodyEl` (`display: flex; gap: 12px`):
    - `streamPanelEl` (`hidden` when collapsed; `flex: 0 0 260px` at container width `>= 640px`, stacked full-width `max-height: 220px` when `< 640px`): bot selector chips (active/booting/stuck bots first, then idle), live scrollable `stage_log` list (`ts`, compact status badge, note), and selected bot actions (`Summon`, `Clear STUCK`, `Morning Review`).
    - `stageWrapEl` (`flex: 1 1 auto; min-width: 0`): preserves exact `960x540` HiDPI canvas aspect ratio (`toLogicalCoords()` computes `canvas.getBoundingClientRect()` dynamically so `hitTestWorkshop` maintains `0.0px` coordinate drift when Stream Panel opens/closes).

---

### 6. Non-Functional Requirements
- **Storage & Payload Bounds:** `MAX_STAGE_LOG_ENTRIES = 25`, per-entry `note <= 140` chars, `sprint.history <= 50` entries, `dashboard.html <= 491,520 B` (`480 KiB`) soft / `512,000 B` (`500 KiB`) hard.
- **Latency & Polling:** `app_get_dashboard_state` payload addition (`stage_log` + `sprint_state`) MUST add `< 10ms` local read time; `2500ms` active / `6000ms` idle polling preserved.
- **TTL & Concurrency Bounds:** `_READONLY_READY_TTL_SECONDS = 60.0`; `OPTIMISTIC_BOOT_TTL_MS = 90_000`; `max_audit_loops` clamped `1..5`; all `.bcb/bot-ledger.json` and `.bcb/sprint.json` mutations serialized with `AtomicFileLock` / `update_json_locked`.
- **Responsive Viewport & Overflow:** `0` horizontal overflow (`documentElement.scrollWidth <= window.innerWidth`) at `342px`, `600px`, `825px`, and `1280px` width across Stream collapsed and expanded states.
- **Security & Linting:** `0` `innerHTML`/`outerHTML`/`eval`/`localStorage` in `ui/src/`; `0` symlinks accepted for `.bcb/sprint.json`, `.bcb/bot-ledger.json`, or `--worktree`; `0` secret matches or banned prose terms in logs/UI/docs.

---

### 7. Failure Modes & Rollback

| Failure Scenario | Handling Rule |
|---|---|
| Bot already started a new worktree run before user clicks Apply on an older bundle | `confirm_action` sees `entry["stage"] != "ready"` under lock -> refuses to overwrite active stage; logs no regression. |
| Corrupt/non-dict or symlinked `.bcb/sprint.json` or corrupted `stage_log` | Reject symlinks fail-closed with explicit error (`WorktreeError`/`ValueError`); treat malformed non-list `stage_log` as `[]` inside `actions.py`/`stop_policy.py` without crashing dashboard load. |
| Opening/closing Left Stream Panel shrinks canvas width and shifts click coordinates | `toLogicalCoords()` reads `canvas.getBoundingClientRect()` per pointer event; `updateCanvasScale()` resizes DPR cleanly without dropping `hitTestWorkshop` alignment (`0.0px` logical drift). |
| Optimistic `booting` never transitions because host background chat failed silently | At `90_000ms` (`Date.now() - startedAtMs >= 90_000`), client clears `optimisticBooting[botKey]`, re-enables `Summon`, and surfaces a warning banner with Thread ID + CLI fallback. |
| Quarantine worktree preserved via `--keep-worktree-on-quarantine` left behind | Subsequent `reconcile_worktrees` / explicit `git worktree remove -f -f` cleans unused worktrees; legacy callers omitting flag retain automatic teardown. |
| **Abort Criteria** | **Halt `v1.6.0` build immediately** if compiled `dashboard.html > 512,000 B` (`500 KiB`), `mcp_server.py` tool count deviates from `7`, `ui_state` keys deviate from `5`, or any existing `v1.5.0` safety gate regression occurs. Revert cleanly via `git checkout --` inside modified files if needed. |

---

### 8. Verification Plan

| Requirement ID | Test / Proof Method | Command / Step | Expected Result |
|---|---|---|---|
| `FR-P11-01` | UI unit tests + Chrome DOM inspection | `npm --prefix ui run test` + Chrome inspect `.bcb-workshop-callout` | Only `<name> · <1-word>` (`<= 148px`); `0` callouts when idle; cap at `6` + overflow badge. |
| `FR-P11-02` | Pytest ledger ring buffer test | `uv run pytest -q -k stage_log` | Caps at `25` entries, deduplicates identical consecutive `(stage, note)`, redacts secrets. |
| `FR-P11-03` | UI unit + Chrome responsive check | `npm --prefix ui run test` + Chrome at `342px` & `1280px` | Left rail collapsed initially; opens on click/toggle; active bot filter & live `stage_log` render; `0` `overflowX`. |
| `FR-P11-04` | Pytest post-Apply/Dismiss auto-idle tests | `uv run pytest -q -k confirm_resolution_idle` | Single-proposal resolve moves `ready -> idle`; multi-proposal stays `ready`; active `worktree` stage not overwritten. |
| `FR-P11-05` | Pytest read-only `ready` decay test | `uv run pytest -q -k readonly_ready_decay` | Read-only bot (`0` pending bundles) stays `ready` `< 60s`, resolves `idle` `> 60s`, preserves `stage_log`. |
| `FR-P11-06` | UI unit test mocking `app.sendMessage` & poll clock | `npm --prefix ui run test` | Immediate `booting` + `Working...` lock blocks 2nd click; newer server timestamp clears boot; `90s` expiry warns cleanly. |
| `FR-P11-07` | UI unit + Chrome Workshop test | `npm --prefix ui run test` + headless Chrome script | Clicking `Run / Summon` in Workshop opens drawer in Workshop (`active_tab === "workshop"`); `!hasMessage` shows Copy Prompt. |
| `FR-P11-08` | Pytest `bcb sprint` lifecycle & containment suite | `uv run pytest -q -k sprint` | `init -> attach-worktree -> handoff -> complete/abort` works; symlink/escape blocked; `audit_loop > max` exits `2`. |
| `FR-P11-09` | Chrome UI Sprint Strip live check | Headless Chrome with mocked/real active `.bcb/sprint.json` | Strip renders active phase, bot, loop `N/M`, worktree; absent when inactive. |
| `FR-P11-10` | Pytest `--keep-worktree-on-quarantine` test | `uv run pytest -q -k keep_worktree_on_quarantine` | Exit `3` preserves worktree path + branch and returns `"preserved_worktree": true` & `"recovery_hint"`. |
| `FR-P11-11` | Pytest `bcb status` unified roster test | `uv run pytest -q -k status_merges_manifests` | Un-run `.bots/custom.md` shows up in `bcb status --json`. |
| `FR-P11-12` | UI inspection + markdown lint | `uv run pytest -q` + `validate_markdown_note("skills/better-call-bot/SKILL.md")` | Configure drawer displays bounds/tool hints; `SKILL.md` lints cleanly with `0` errors. |
| `FR-P11-13` | Parity + bundle + lock checks | `uv lock --check && npm --prefix ui run typecheck && node ui/build.mjs --check && uv run pytest -q` | All files report `1.6.0`, `uv.lock` clean, `dashboard.html <= 491,520 B`, `0` test failures. |
| `FR-P11-14` | Security + MCP tool lock checks | `uv run pytest -q -k "mcp or security" && npm --prefix ui run test` | `7` MCP tools, `5` `ui_state` keys, `0` forbidden DOM/eval/symlink/prose hits. |

---

### 9. Bottlenecks & Trade-offs
1. **`2500ms` Polling `stage_log` Ring Buffer vs. Push SSE/WebSockets:** Keeping MCP App `app_get_dashboard_state` polling (`2500ms` when active) respects Antigravity's strict MCP iframe CSP (`default-src 'none'`) and avoids background server ports, trading sub-second token streaming for ~`2.5s` coarse activity lines. *Mitigation:* Bots emit concise `stage_note` updates at sub-phase milestones (`<= 25` ring buffer) with zero extra MCP tools.
2. **Client Optimistic `booting` State vs. Server-Side Summon Write:** Setting `booting` in client memory requires zero new MCP tool calls (`7`-tool lock preserved) and never pollutes `bot-ledger.json` if the host declines a chat. *Mitigation:* `90s` client TTL + strict server `stage_updated_at` supersession guarantees it self-heals cleanly.
3. **Single `.bcb/sprint.json` Per Repo vs. Parallel Multi-Sprint Store:** Tracking one active sprint per repository keeps `bcb sprint status` and the Workshop Sprint Strip deterministic and prevents competing writers on `main`. *Mitigation:* Completed/aborted sprints archive timestamped history, and `bcb sprint init` fails closed if another sprint is already `active`.

---

### Adversarial Self-Check Appendix (Reliability & Accuracy Trapped Before Coding)
1. **Verified `confirm_action` Action Identifiers & Apply Race:** Inspected `actions.py` lines `3136-3197` — the four proposal resolution verbs are `"apply"`, `"draft_pr"`, `"revise"`, and `"dismiss"` (there is no `"reject"` confirm verb). Moreover, checking `entry["stage"] == "ready"` under ledger lock prevents clobbering a bot that started a second task while Morning Review was open.
2. **Exact Cause of Workshop Bubble Overlap:** Inspected `ui/src/workshop/controller.ts` lines `647-697` — `updateDomCallouts()` currently concatenates `rawNote.slice(0, 42)` onto every non-idle worker, guaranteeing overlaps across `8+` bots. Compacting to `<= 148px` `<name> · <1-word>` tags and hiding idle tags solves it directly at the DOM source.
3. **Narrow IDE Pane Collapse (`< 640px`):** A fixed left sidebar would squeeze a `342px` IDE side pane into `82px` of unreadable canvas. Specifying a `640px` width breakpoint (left rail `260px` above `640px`; stacked `<= 220px` below `640px`) preserves zero horizontal overflow and clear canvas legibility.
4. **Proposal-Bearing `ready` vs. Read-Only Handoff `ready`:** Bots like `researcher`, `planner`, `auditor`, and `tester` stage `"ready"` without writing `.bot-proposals/` bundles, so `confirm_action` alone never clears them. Adding `_READONLY_READY_TTL_SECONDS = 60.0` (only when `0` pending proposals exist in `.bot-proposals/`) keeps active proposal-awaiting bots on Ready Shelf while returning completed read-only bots cleanly to Waiting Couch.
5. **Gate 2B Unconditional Worktree Cleanup:** Inspected `cli.py` lines `785-805` — `_cmd_submit` unconditionally calls `worktree.teardown_worktree(..., keep_branch=False)` on Gate 2B drop. Making preservation opt-in via `--keep-worktree-on-quarantine` preserves backwards compatibility for automated runners while protecting interactive developers from losing unsubmitted work.
