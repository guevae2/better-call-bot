# Phase 16 (`v1.11.0`) Specification — Open-Plan Workshop, 2-Layer Watchdog & Alignment Gate, and 1-Shot Auto-Rescue

- **Version Target:** `1.11.0` (Branch: `feat/v1.11.0`, branched from `feat/v1.10.0` @ `72a502a` upon approval)
- **Status:** Draft for Review (`/spec` + `/open-system-loop` Gen 1 Pre-Gate 1)
- **Governing Invariants:** `7` MCP tools · `5` `ui_state` keys · `dashboard.html <= 480 KiB` · `0` UI secrets · `main`/`master`/`trunk` untouched

---

## 1. Assumptions

- **Baseline Repo State:** `better-call-bot` `v1.10.0` (`feat/v1.10.0` @ `72a502a`) passes `388/388` `pytest`, `16/16` `ui/test.mjs`, `tsc --noEmit` (`0` errors), and builds `src/better_call_bot/static/dashboard.html` at `408,709 B` (`399.13 KiB`, leaving `80.87 KiB` headroom under the `491,520 B` / `480 KiB` cap).
- **MCP & UI State Invariants:** The MCP server exposes exactly `7` tools and `ui_state` persists exactly `5` keys (`active_tab`, `selected_repo`, `expanded_id`, `role_filter`, `workshop_theme`). New Workshop floor toggles (`floorFilter`, `spotlightEnabled`) live strictly in client-side session state.
- **Existing Sprint Payload:** `src/better_call_bot/actions.py` (`get_dashboard_state`) already returns `sprint_state` (`participants`, `active_bots`, `status`, `proposal_id`, `shared_worktree`), and `ui/src/app.ts` already stores it on `AppStore.sprintState`.
- **Existing Decisions Transport:** `src/better_call_bot/intelligence.py` (`decide_action`) already authenticates and posts to `POST /v1beta/decisions` (`gemini-decision-1`, `0` output tokens) with fail-open deterministic fallbacks when `intelligence.decision.enabled == false`, offline, or missing an API key.
- **Additive Schema Evolution:** Any new fields added to `.bcb/config.yaml`, `.bcb/sprint_state.json`, `.bcb/bot-ledger.json`, or `state-packet.v1.json` MUST be strictly additive with backward-compatible defaults so existing repositories upgrade without migration scripts.
- **Isolation & Ownership:** Concurrent `BUILD` workers execute inside a sprint's isolated `shared_worktree` on branch `bot/<role>/<slug>` with disjoint `owns` patterns validated by `sprint.check_ownership_disjoint()`.

---

## 2. Context & Scope

### Problem
1. **Crowded Workshop Floor:** The current `7×7` Workshop (`ui/src/workshop/geometry.ts`, `renderer.ts`) renders `14` interior `27px` walls (`60%` of bot sprite height), packs `8` fixed desks into one corner at `0.60`-tile vertical spacing (`16.2px` HD vs `44px` sprite height = `~63%` vertical overlap, overflowing into the corridor at `9–11` bots), and displays disabled and non-sprint bots alongside active workers.
2. **Unenforced Live Scope & Missing Goal-Alignment Gate:** Disjoint `owns` patterns validated during `bcb sprint fanout` are cleared when `active_bots` transitions to `AUDIT`, leaving `bcb submit` without a persistent file-scope fence, read-only audit guard, diff-churn cap, or semantic goal-vs-diff alignment check prior to Wave 2 Audit / **For Review**.
3. **Brittle Single-Strike Sprint Aborts:** In `orchestrator.py`, a single Wave 1 or Fix Loop builder failure aborts the sprint immediately with `0` automatic escalation, and a `STUCK` bot in Workshop offers only `Clear STUCK` with no 1-click escalated retry.

### Outcome
- **Workshop Floor:** `0` interior walls, `8×8` back-wall cutaway studio with `4` colored floor zone rugs, `3` department Team Desk Pods (`12` slots, `>= 1.15`-tile pairwise separation, `0%` sprite overlap up to `12` bots), dynamic desks drawn only for visible bots, Active Spotlight (`alpha = 0.58` on parked idle bots), Auto-Squad visibility during sprints (`participants ∪ active_bots` + `STUCK` safety override), and `STUCK` bots stationed at clickable `Alert` (`stuck_alarm`).
- **2-Layer Watchdog + Alignment Gate:** `100%` deterministic file-scope, read-only, diff-churn, and stall enforcement at `$0` (`<= 50 ms`) via `gates/watchdog.py`, paired with a `~150–400 ms` `0`-output-token semantic goal check (`decide_action(kind="align")`, fail-open offline) that bounces `SCOPE_DRIFT` / `INCOMPLETE` drafts before Wave 2 Audit / **For Review** with `0` extra watcher bots.
- **1-Shot Auto-Rescue:** Strictly bounded (`max_auto_rescues_per_bot = 1`) deterministic escalation pass (effort bump → `gemini-4-neon` → `bug_hunter` handoff) before tripping `STUCK` or aborting a sprint, plus a 1-click **`Retry Stronger`** flow on Workshop `Alert`.

### In-Scope
- **Pillar 1 (Workshop UX):** `ui/src/workshop/geometry.ts`, `types.ts`, `router.ts`, `hitTest.ts`, `renderer.ts`, `engine.ts`, `controller.ts`, `ui/src/app.ts`, `ui/src/types.ts`, `ui/src/styles.css`, `ui/test.mjs`.
- **Pillar 2 (Watchdog + Alignment):** `src/better_call_bot/gates/watchdog.py` (new), `src/better_call_bot/spec.py`, `src/better_call_bot/sprint.py`, `src/better_call_bot/intelligence.py`, `src/better_call_bot/cli.py`, `src/better_call_bot/actions.py`.
- **Pillar 3 (1-Shot Auto-Rescue):** `src/better_call_bot/orchestrator.py`, `src/better_call_bot/gates/stop_policy.py`, `src/better_call_bot/actions.py`, `ui/src/workshop/controller.ts`, `ui/src/app.ts`.
- **Tests & Docs:** New unit/integration tests under `tests/`, updated `ui/test.mjs`, updated `skills/bcb/SKILL.md` and `skills/better-call-bot/SKILL.md`.

### Out-of-Scope
- Gen 2 standalone headless `mode: auto` daemon (`v1.12.0`).
- Adding new MCP tools (must remain `7`) or new persisted `ui_state` keys (must remain `5`).
- Spawning separate per-department LLM "police" watcher bots.
- Automatic direct merges to `main`/`master`/`trunk`.
- Filtering the **Bots-Profile** tab (it always displays `100%` of `.bots/*.md`).

---

## 3. Flows

### Flow A — Workshop Rendering, Team Pods & Auto-Squad Visibility
1. `ui/src/app.ts` receives `DashboardStateResponse` (`bots`, `proposals`, `exceptions`, `sprint_state`) and calls `workshop.syncSnapshot({ bots, proposals, exceptions, sprintState, bootingBotKeys, summonedThreads })`.
2. `WorkshopController` determines `isSprintFocus`:
   - `true` if `sprintState.status === "active"`, OR if `sprintState.status === "completed"` and `sprintState.proposal_id` matches an item in `proposals`.
   - `false` otherwise (Idle).
3. `WorkshopController` filters visible bots according to local `floorFilter` (`"auto"` default vs `"all"`):
   - **Branch A1 (`floorFilter === "auto"` + Safety Override):** Any bot with `stage === "stuck"`, `status === "STUCK"|"ERROR"`, `Boolean(blocked_reason)`, `bootingBotKeys.has(bot_key)`, or active non-idle stage (`pulling_inbox | worktree | running_tests | scoring | ready`) is **ALWAYS** visible.
   - **Branch A2 (`floorFilter === "auto"` + `isSprintFocus === true`):** Visible if bot leaf name is in `sprintState.participants` OR `sprintState.active_bots`, OR passes Safety Override. Hidden non-squad bots and their desks are omitted from the canvas.
   - **Branch A3 (`floorFilter === "auto"` + Idle):** Visible if `bot.enabled === true` OR passes Safety Override. If `0` enabled bots exist (e.g., all starter bots disabled), display the empty-floor hint with a 1-click button to switch to `All Bots`.
   - **Branch A4 (`floorFilter === "all"`):** All bots in `bots` render on the floor; disabled bots show a muted `"Off"` pill.
4. `router.ts` resolves each visible bot's `department` (`command | research | build | audit`) and assigns a deterministic Team Pod home desk `(homeDeskGx, homeDeskGy)` from that department's `4`-slot pod (`Command & Research`, `Build`, `Audit`).
   - **Branch A5 (`stage === "stuck"`):** Bot routes to station `stuck_alarm` (`Alert`, clickable) with pulsing red halo and X-eyes.
   - **Branch A6 (`pod_size > 4`):** Bots `5+` in a single department overflow deterministically to unused slots in neighboring pods, then `OUTER_CHEVRON_OFFSETS`, clamped strictly inside `[0.45, 7.45]`.
5. `renderer.ts` renders the `8×8` studio floor, outer cutaway back walls on `x=0` and `y=0` (`0` interior walls), `4` colored floor zone rugs, **only** the home desks belonging to visible workers, station props, and bots. When `spotlightEnabled === true`, parked idle bots and desks render at `globalAlpha = 0.58`; active, stuck, hovered, or selected bots render at `1.0`.

### Flow B — 2-Layer Watchdog & Task Alignment Gate during Sprint
1. `bcb sprint fanout` (`BUILD` phase) validates disjoint `bot_owns`, persists `sprint_owned_globs[bot] = owns` into `.bcb/sprint_state.json` (merging across waves without overwriting prior build waves), and activates workers.
2. Wave 1 builders execute concurrently inside `shared_worktree`.
3. Immediately after Wave 1 (and after Fix Loop waves), the rendered workflow runs `bcb watchdog check --sprint <id> --repo <repo> --worktree <wt> --json`:
   - Computes `changed_files` (`git diff` committed + uncommitted + untracked vs `base_sha`).
   - Verifies every changed file (excluding net-new test-tree files under G4 rules) matches `union(sprint_owned_globs)` AND cross-checks each worker's reported `files_touched` against its own `owns`.
   - **Failure Branch B1 (Scope Violation):** Returns exit code `2`, `{"ok": false, "gate": "watchdog_scope", "error": "scope_fence_violation", "offending_paths": [...], "allowed_patterns": [...]}`. Workflow routes offending bot to Flow C (1-Shot Auto-Rescue) or aborts if rescue already spent.
   - **Failure Branch B2 (Read-Only Violation on `AUDIT`/`RESEARCH` wave):** Post-wave `bcb watchdog check --department audit --worktree <wt> --since-snapshot <hash>` detects `> 0` modified/untracked files vs pre-wave snapshot → exit code `2`, `{"ok": false, "gate": "watchdog_readonly", "error": "readonly_violation", "offending_paths": [...]}` → aborts sprint cleanly.
   - **Failure Branch B3 (Stall Timeout):** `bcb watchdog sweep --repo <repo> --auto-trip-stuck --json` detects any active bot whose `stage_updated_at` exceeds `stage_stall_seconds` (`900s`) → atomically marks bot `STUCK` with `last_failure_sig = "watchdog_stall_timeout"`. Read-only dashboard polling (`get_dashboard_state`) surfaces `stale_stage_seconds` as a warning without writing to disk.
4. When the lead bot invokes `bcb submit <bot> --repo <repo> --worktree <wt> --summary <summary> --json`:
   - Runs existing `forbidden_paths`, symlink, and G4 test-immutability checks.
   - Runs **Layer 1 Scope Fence + Diff Churn Check**:
     - If active sprint `shared_worktree` matches `wt` and `sprint_owned_globs` is non-empty, verifies `all_worktree_changed ⊆ union(sprint_owned_globs)` (excluding net-new test files).
     - Verifies `len(all_worktree_changed) <= max_changed_files_per_submit` (`50`) AND `diff_loc <= max_diff_loc_per_submit` (`3000`).
     - **Failure Branch B4 (Scope or Churn Violation):** Exit code `2` (`scope_fence_violation` or `diff_churn_exceeded`), worktree preserved unless `--cleanup-on-fail`. `--allow-large-diff` bypasses only the churn cap and writes an audit entry to `.bcb/audit.jsonl`.
   - Runs **Layer 2 Task Alignment Gate** (active when `--check-alignment` is set OR during an active sprint when `intelligence.decision.enabled == True`, unless `--skip-alignment` is passed):
     - Redacts secrets from `goal`, `contract`, `summary`, `files_touched`, and compact `git diff --stat` (`<= 4096 B`) and calls `decide_action(kind="align")`.
     - **Branch B5 (Offline / Disabled / Key Missing / HTTP Error):** Fails open to `claim_boundary: "local_fallback"`, `verdict: "ON_TRACK"` and continues to Gate 2A Oracle + Gate 2B Judge.
     - **Branch B6 (Low-Confidence Flag `< 0.70`):** Treated as advisory `ON_TRACK`, recorded in `state-packet.v1.json`, continues to Oracle + Judge.
     - **Failure Branch B7 (Alignment Rejected: `verdict in ("SCOPE_DRIFT", "INCOMPLETE")` and `confidence >= 0.70`):** Returns exit code `3`, `{"ok": false, "gate": "alignment", "error": "task_alignment_rejected", "verdict": ..., "confidence": ..., "recovery_hint": ...}`, preserves worktree without creating a **For Review** bundle, and triggers Flow C (1-Shot Auto-Rescue) if called from an orchestrated sprint.
5. On passing Layers 1 & 2, Gate 2A Oracle + Gate 2B Judge run normally, `state-packet.v1.json` records `alignment_check`, and the verified bundle lands in **For Review**.

### Flow C — 1-Shot Auto-Rescue & Workshop Alert Recovery
1. Inside the rendered `run_workflow` script, a builder fails (`status != "ok"` in Wave 1 or Fix Loop) OR `bcb submit` exits `3` (`task_alignment_rejected`) OR `bcb watchdog check` exits `2` (`scope_fence_violation`).
2. Workflow checks `auto_rescue_enabled` (default `true`, disabled via `--no-auto-rescue`) and `rescue_counts[bot] < 1`:
   - **Branch C1 (Rescue Budget Available, `rescue_counts[bot] == 0`):**
     1. Increment `rescue_counts[bot] = 1`.
     2. Look up precomputed deterministic `rescue_plan` from `compute_rescue_escalation(...)`:
        - Step 1: If `effective_effort` is below model ceiling (`off/low/mid -> high`, `high -> xhigh`), keep model and bump effort 1 tier.
        - Step 2: If already at ceiling on `hydrogen`/`argon`/`carbon`, escalate to `gemini-4-neon` (`high` or `xhigh`).
        - Step 3: If already at `gemini-4-neon (xhigh)` or custom model, delegate to an enabled non-STUCK `bug_hunter` bot (distinct from failing bot) if present, else run 1 fresh-context diagnostic retry.
     3. Launch 1 rescue subagent with redacted failure diagnostics, exact error/violation/alignment feedback, and the Wave 0.5 locked contract.
     4. Record rescue outcome in `report["auto_rescues"]`. If rescue returns `status == "ok"` (and passes post-wave watchdog), resume the sprint seamlessly.
   - **Failure Branch C2 (Rescue Also Fails, or `rescue_counts[bot] >= 1`, or `--no-auto-rescue`):**
     1. Mark failing bot `status="STUCK"`, `stage="stuck"`, `rescue_attempted=True`, with redacted `blocked_reason` in `.bcb/bot-ledger.json`.
     2. Settle non-stuck sprint peers cleanly to `idle` and abort the sprint (`ok: false`, `error: "auto_rescue_exhausted"` or `"wave1_builder_blocked"`).
     3. Workshop lights up the red `Alert` beacon with the `STUCK` bot stationed there (visible via Safety Override).
3. **Human Recovery in Workshop:** User clicks the `STUCK` bot or `Alert` station in Workshop Inspector → sees `blocked_reason`, `last_failure_sig`, and `Rescue attempted: Yes/No` → clicks:
   - **`Clear STUCK`:** Existing 2-step `preview_action("clear_stuck")` → `confirm_action`.
   - **`Retry Stronger`:** Runs the same 2-step `clear_stuck` confirmation; upon confirmation, automatically opens the existing **Run Task** drawer pre-populated with the escalated model/effort hint and redacted failure diagnostics so the user can summon a stronger pass in 1 click.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| `FR-01` | P0 | `ui/src/workshop/geometry.ts` and `renderer.ts` MUST implement the `8×8` Option A Open-Plan Studio (`GRID_SIZE = 8`, `FLOOR_MIN = 0.45`, `FLOOR_MAX = 7.45`, `OFFICE_WALLS = []`, `0` interior walls, outer cutaway back walls on `x=0` and `y=0`, and `4` colored recessed floor zone rugs). | `OFFICE_WALLS.length === 0`; `GRID_SIZE === 8`; all 4 floor corners and `52px` back wall tops project strictly within `x ∈ [10, 950]`, `y ∈ [10, 530]` on `960×540`. |
| `FR-02` | P0 | `geometry.ts` and `router.ts` MUST define `3` department Team Desk Pods (`12` primary desk slots: `4` Command/Research, `4` Build, `4` Audit) and assign each bot's home desk deterministically by `resolveBotDepartment(bot)`. | Pairwise Euclidean distance between any two primary desks is `>= 1.15` tiles; distance from any desk to any station center is `>= 1.10` tiles; `WorkshopWorkerState.department` is populated for every worker. |
| `FR-03` | P0 | `renderWorkshopFrame` MUST render home desks dynamically ONLY for currently visible workers and MUST NOT render empty placeholder desks for hidden or non-existent bots. | With `4` visible bots, exactly `4` home desks are enqueued; with `10` visible bots, exactly `10` home desks are enqueued; an active visible bot's home desk remains drawn in vacant state. |
| `FR-04` | P0 | `WorkshopController` MUST accept `sprintState` in `WorkshopSnapshotInput` and implement `floorFilter = "auto"` (default): during active sprints (or completed sprints with an unapplied proposal matching `sprintState.proposal_id`) show `participants ∪ active_bots`; when idle show `enabled === true` bots; ALWAYS show any bot matching the Safety Override (`stuck`/`STUCK`/`ERROR`/`blocked_reason`/booting/active non-idle stage). | Unit tests prove: (a) 11-bot fleet during 4-bot sprint renders 4 bots; (b) outside `STUCK` bot renders as 5th bot; (c) idle 11-bot fleet with 3 disabled renders 8 bots; (d) `All Bots` renders all 11. |
| `FR-05` | P0 | `ui/src/workshop/types.ts`, `geometry.ts`, `router.ts`, and `hitTest.ts` MUST add `"stuck_alarm"` to `StationId` (`clickable: true`, label `"Alert"`) and route bots with `stage === "stuck"` to `"stuck_alarm"`. | `mapBotToStation({ stage: "stuck" }).station === "stuck_alarm"`; clicking the Alert station or STUCK bot opens the inspector with blocked details. |
| `FR-06` | P1 | Workshop header MUST provide 1-click local toggles for `Squad (N)` / `Enabled (N)` vs `All Bots (M)` and `Spotlight: ON \| OFF` (default `ON`, dimming parked idle bots/desks to `globalAlpha = 0.58`), without adding any new `ui_state` keys. | Toggling switches visible worker count and spotlight dimming immediately; `Object.keys(uiState)` remains strictly the `5` canonical keys. |
| `FR-07` | P1 | The **Bots-Profile** tab MUST remain unfiltered by Workshop `floorFilter` and ALWAYS list `100%` of `.bots/*.md` bots. | With Workshop in `Squad (4)` mode, Bots-Profile renders all `11` bots with edit/toggle controls intact. |
| `FR-08` | P0 | `sprint.py` (`fanout_sprint` and `_sanitize_sprint_record`) MUST persist `sprint_owned_globs: dict[str, list[str]]` on `.bcb/sprint_state.json` whenever `BUILD` ownership is assigned and preserve it across subsequent `AUDIT` transitions. | After `BUILD` fanout (`builder=a.py`, `ui-designer=b.css`) followed by `AUDIT` fanout, `load_sprint_state()["sprint_owned_globs"]` still contains both entries. |
| `FR-09` | P0 | `src/better_call_bot/gates/watchdog.py` and `bcb watchdog check` MUST enforce deterministic file-scope fencing (`changed_files ⊆ allowed_owns`, excluding net-new test-tree files under G4) for `BUILD` and strict `0`-file-change enforcement for `AUDIT`/`RESEARCH`, exiting `0` on pass and `2` on violation. | Out-of-scope file modification exits `2` with `error: "scope_fence_violation"` and exact `offending_paths`; audit write exits `2` with `error: "readonly_violation"`; in-scope multi-builder union exits `0`. |
| `FR-10` | P0 | `_cmd_submit_locked` in `cli.py` MUST enforce the Layer 1 Scope Fence (against `union(sprint_owned_globs)` when submitting an active sprint's `shared_worktree`, or single-bot declared `owns`) AND Diff Churn caps (`max_changed_files_per_submit = 50`, `max_diff_loc_per_submit = 3000`), returning exit code `2` on violation unless `--allow-large-diff` is passed (churn cap only, audited in `.bcb/audit.jsonl`). | Out-of-scope file fails `bcb submit` with exit `2`; `51`-file diff fails with `diff_churn_exceeded`; `--allow-large-diff` permits churn override and appends `submit_allow_large_diff` audit event. |
| `FR-11` | P1 | `watchdog.py` (`check_stage_stalls`, `sweep_stalled_bots`) and `bcb watchdog sweep [--stall-seconds N] [--auto-trip-stuck] --json` MUST detect active bots exceeding `stage_stall_seconds` (`900s`); `get_dashboard_state` MUST expose `stale_stage_seconds` read-only (`0` disk writes), and `--auto-trip-stuck` MUST atomically trip `STUCK` with `last_failure_sig = "watchdog_stall_timeout"`. | Stale active bot (`950s`) is reported by `sweep` and `get_dashboard_state` (with `0` ledger writes during read), and transitions to `STUCK` when `--auto-trip-stuck` is passed. |
| `FR-12` | P0 | `intelligence.py` (`decide_action(kind="align", ...)`) and `bcb decide align --json` MUST call `POST /v1beta/decisions` (`gemini-decision-1`, `0` output tokens, secret-redacted `diff_stat <= 4096 B`) returning `verdict` (`ON_TRACK \| SCOPE_DRIFT \| INCOMPLETE`), `confidence`, and `matches_goal_prob`, and MUST fail open to `local_fallback` (`verdict: "ON_TRACK"`) when disabled, offline, or missing key. | Mocked Decisions API tests verify all 3 verdicts, secret redaction before payload build, `0` output tokens schema, and fail-open `local_fallback` on disabled/offline/500 error. |
| `FR-13` | P0 | `_cmd_submit_locked` MUST invoke Layer 2 Alignment Gate when `--check-alignment` is passed OR during an active sprint when `intelligence.decision.enabled == True` (unless `--skip-alignment` is passed); live `SCOPE_DRIFT` or `INCOMPLETE` with `confidence >= alignment_min_confidence` (`0.70`) MUST exit `3` (`task_alignment_rejected`), preserve worktree, and NOT publish to **For Review**; passing/bypassed submits MUST record `alignment_check` in `state-packet.v1.json`. | Mocked `SCOPE_DRIFT` (`0.85`) exits `3`, leaves worktree intact, creates `0` proposals; `SCOPE_DRIFT` (`0.55` < `0.70`) proceeds; `--skip-alignment` proceeds and records `skipped_reason` + audit entry. |
| `FR-14` | P0 | `orchestrator.py` (`compute_rescue_escalation`) MUST deterministically compute the escalated target `(base_model, effective_effort, rescue_bot, workflow_model, subagent_model, strategy)` following the 3-step ladder: (1) effort bump within model ceiling; (2) `hydrogen`/`argon`/`carbon` → `gemini-4-neon`; (3) `gemini-4-neon (xhigh)` / custom → distinct enabled non-STUCK `bug_hunter` if available else fresh diagnostic retry. | Unit tests cover every rung (`hydrogen/mid -> hydrogen/high`, `hydrogen/xhigh -> neon/xhigh`, `neon/xhigh + bug_hunter -> bug_hunter`, `neon/xhigh without bug_hunter -> diagnostic_retry`). |
| `FR-15` | P0 | `render_antigravity_workflow_script` MUST embed strictly bounded 1-Shot Auto-Rescue (`max_auto_rescues_per_bot = 1`) for Wave 1 failure, Fix Loop failure, post-wave `scope_fence_violation`, and `bcb submit` exit-code-3 alignment bounce, injecting redacted failure diagnostics + Wave 0.5 contract and recording `report["auto_rescues"]`. | Rendered script parses cleanly (`ast.parse`), triggers exactly 1 rescue on first failure, never triggers a 2nd rescue for the same bot, and skips rescue when `--no-auto-rescue` is set. |
| `FR-16` | P0 | When a bot's 1 Auto-Rescue attempt fails (or rescue budget is already spent), BCB MUST mark that bot `status="STUCK"`, `stage="stuck"`, `rescue_attempted=True`, and redacted `blocked_reason` in `.bcb/bot-ledger.json`, settle non-stuck peers to `idle`, and abort the sprint cleanly (`ok: false`). | Double-failure test leaves failing bot `STUCK` with `rescue_attempted == True`, peers at `idle`, sprint `aborted`, and `main` clean. |
| `FR-17` | P1 | Workshop Inspector (`controller.ts` + `app.ts`) MUST display `blocked_reason`, `last_failure_sig`, `rescue_attempted` status, `Clear STUCK`, and **`Retry Stronger`** on any `STUCK` bot or `Alert` selection; clicking `Retry Stronger` MUST run the existing 2-step `clear_stuck` confirmation and then open the Run Task drawer pre-filled with the escalated model/effort note and redacted failure summary. | UI interaction test verifies `Retry Stronger` triggers `preview_action("clear_stuck")` -> `confirm_action` -> opens Run Task drawer pre-filled with failure summary; `0` new MCP tools added. |
| `FR-18` | P1 | `spec.py` (`WatchdogConfig` under `watchdog:` in `.bcb/config.yaml`) and `cli.py` (`bcb orchestrate --no-auto-rescue`) MUST expose configurable defaults (`stage_stall_seconds = 900`, `max_changed_files_per_submit = 50`, `max_diff_loc_per_submit = 3000`, `alignment_min_confidence = 0.70`, `auto_rescue_enabled = true`) with strict range validation and backward-compatible loading when `watchdog:` is omitted. | Legacy `.bcb/config.yaml` without `watchdog:` loads defaults cleanly; out-of-range values (e.g. `alignment_min_confidence = 1.5` or `stage_stall_seconds = 10`) raise `BotSpecError`. |

---

## 5. Technical Contracts

### 5.1 Configuration Schema (`.bcb/config.yaml` — Additive `watchdog:` Mapping)
```yaml
watchdog:
  stage_stall_seconds: 900          # int, range [60, 86400]
  max_changed_files_per_submit: 50  # int, range [1, 500]
  max_diff_loc_per_submit: 3000     # int, range [50, 50000]
  alignment_min_confidence: 0.70    # float, range [0.50, 0.99]
  auto_rescue_enabled: true         # bool
```

### 5.2 Additive State Schemas
- **`.bcb/sprint_state.json`:**
  ```json
  {
    "sprint_owned_globs": {
      "builder": ["src/core/**"],
      "ui-designer": ["ui/src/**"]
    }
  }
  ```
- **`.bcb/bot-ledger.json` (per bot entry):**
  ```json
  {
    "rescue_attempted": false
  }
  ```
- **`.bot-proposals/<id>/state-packet.v1.json`:**
  ```json
  {
    "alignment_check": {
      "claim_boundary": "gemini_decision_api",
      "verdict": "ON_TRACK",
      "confidence": 0.91,
      "matches_goal_prob": 0.94,
      "skipped_reason": null
    }
  }
  ```

### 5.3 Python Interfaces & CLI Contracts
- **`src/better_call_bot/gates/watchdog.py` (new module):**
  ```python
  def check_scope_fence(
      changed_files: Sequence[str],
      allowed_patterns: Sequence[str],
      *,
      department: str = "build",
      allow_new_test_files: bool = True,
      new_test_files: Sequence[str] = (),
  ) -> dict[str, Any]: ...
  # Returns: {"ok": bool, "gate": "watchdog_scope"|"watchdog_readonly", "offending_paths": list[str], "allowed_patterns": list[str]}

  def check_diff_churn(
      changed_files: Sequence[str],
      diff_loc: int,
      *,
      max_files: int = 50,
      max_loc: int = 3000,
  ) -> dict[str, Any]: ...
  # Returns: {"ok": bool, "gate": "watchdog_churn", "files_count": int, "diff_loc": int, "max_files": int, "max_loc": int}

  def check_stage_stalls(
      ledger: Mapping[str, Any],
      *,
      stall_seconds: int = 900,
      now: datetime | None = None,
  ) -> list[dict[str, Any]]: ...
  # Returns list of {"bot_key": str, "stage": str, "stale_seconds": int, "stage_updated_at": str}

  def sweep_stalled_bots(
      ledger_path: str | Path,
      *,
      stall_seconds: int = 900,
      auto_trip_stuck: bool = False,
      now: datetime | None = None,
  ) -> dict[str, Any]: ...
  ```
- **CLI Commands:**
  - `bcb watchdog check [<bot_name>] --repo <path> --worktree <path> [--sprint <id>] [--department build|audit|research] [--since-sha <sha>] [--json]`
    - Exit `0`: `{"ok": true, "gate": "watchdog_scope", "checked_files": [...], "files_count": N, "diff_loc": M}`
    - Exit `2`: `{"ok": false, "gate": "watchdog_scope"|"watchdog_readonly"|"watchdog_churn", "error": "...", "offending_paths": [...]}`
  - `bcb watchdog sweep --repo <path> [--stall-seconds N] [--auto-trip-stuck] [--json]`
    - Exit `0`: `{"ok": true, "stalled": [...], "tripped_stuck": [...]}`
  - `bcb decide align --repo <path> --goal <str> --summary <str> [--worktree <path>] [--contract-file <path>] [--json]`
    - Exit `0`: `{"ok": true, "kind": "align", "claim_boundary": "gemini_decision_api"|"local_fallback", "decision": {"verdict": "ON_TRACK"|"SCOPE_DRIFT"|"INCOMPLETE", "confidence": 0.91, "matches_goal_prob": 0.94}}`
  - `bcb submit` new optional flags: `--check-alignment`, `--skip-alignment`, `--allow-large-diff` (exit `3` on `task_alignment_rejected`, exit `2` on `scope_fence_violation` / `diff_churn_exceeded`).
  - `bcb orchestrate` new optional flag: `--no-auto-rescue`.
- **`src/better_call_bot/intelligence.py`:**
  - Extend `decide_action(..., kind="align", summary: str = "", files_touched: Sequence[str] | None = None, diff_stat: str = "", contract: str = "")` using `POST /v1beta/decisions` (`questions.alignment.type = "choice"` with `ON_TRACK | SCOPE_DRIFT | INCOMPLETE`, `questions.matches_goal.type = "noul"`).
- **`src/better_call_bot/orchestrator.py`:**
  ```python
  def compute_rescue_escalation(
      *,
      failing_bot: str,
      base_model: str | None,
      effective_effort: str,
      available_bots: Sequence[Mapping[str, Any]],
  ) -> dict[str, Any]: ...
  # Returns: {"rescue_bot": str, "base_model": str, "effective_effort": str,
  #           "workflow_model": str, "subagent_model": str, "strategy": str}
  ```

### 5.4 TypeScript Contracts (`ui/src/workshop/` & `ui/src/types.ts`)
- `StationId = "inbox_bench" | "work_terminal" | "test_rig" | "judge_desk" | "ready_shelf" | "waiting_couch" | "stuck_alarm"`
- `WorkshopWorkerState` adds: `department: BotDepartment`, `homeDeskGx: number`, `homeDeskGy: number`, `visibilityReason: string`
- `WorkshopSnapshotInput` adds: `sprintState?: SprintStateSummary | null`
- `RenderFrameState` adds: `spotlightEnabled?: boolean`, `floorFilter?: "auto" | "all"`
- `BotFleetItem` adds optional: `rescue_attempted?: boolean`, `stale_stage_seconds?: number | null`
- `WorkshopControllerOptions` adds optional: `onRetryStronger?: (botKey: string) => void`

### 5.5 State Transitions

| Current State | Trigger | Guard | Next State |
|---|---|---|---|
| `idle` | Orchestrator / user dispatch | Enabled & not `STUCK` | `pulling_inbox` → `worktree` |
| `worktree` | Post-wave `watchdog check` fail (`exit 2`) or `submit` alignment bounce (`exit 3`) or worker error | `auto_rescue_enabled && rescue_count[bot] == 0` | `auto_rescue` (1 escalated pass, `rescue_count = 1`) |
| `auto_rescue` | Rescue succeeds + passes watchdog/alignment/oracle | `status == "ok"` | `ready` (For Review) |
| `auto_rescue` | Rescue fails OR `rescue_count[bot] >= 1` | Hard cap `1` reached | `stuck` (`status="STUCK"`, `rescue_attempted=true`, `Alert` beacon) |
| Active non-idle | `watchdog sweep --auto-trip-stuck` | `stale_seconds > stage_stall_seconds` | `stuck` (`last_failure_sig="watchdog_stall_timeout"`) |
| `stuck` | User clicks `Clear STUCK` | 2-step approval confirmed | `idle` (`consecutive_failures=0`, `rescue_attempted=false`) |
| `stuck` | User clicks `Retry Stronger` | 2-step `clear_stuck` confirmed | `idle` → Run Task drawer pre-filled with escalated tier & failure log |

---

## 6. Non-Functional Requirements

- **Layer 1 Watchdog Latency & Cost:** `<= 50 ms` execution time for `check_scope_fence` + `check_diff_churn` + `check_stage_stalls` on repos with `<= 10,000` tracked files; `$0` LLM cost.
- **Layer 2 Alignment Gate SLA:** HTTP timeout `<= 15 s` (`~150–400 ms` p50), `0` output tokens, max `1` retry on HTTP `429`/`5xx`, `diff_stat` truncated to `<= 4,096 B` after `redact_secrets()`, `100%` fail-open offline.
- **Dashboard Bundle Budget:** `src/better_call_bot/static/dashboard.html <= 491,520 B` (`480 KiB`; target `<= 440 KiB`).
- **Workshop Geometry Bounds:** `GRID_SIZE = 8`; `0` interior wall segments; `12` primary pod desks with pairwise distance `>= 1.15` tiles and station clearance `>= 1.10` tiles; every rendered floor corner, wall top, station, and bot stays within `x ∈ [10, 950]`, `y ∈ [10, 530]` on `960×540`.
- **Security & Secret Hygiene:** Recursive `redact_secrets()` MUST run before constructing every Decisions API payload, audit event, ledger `blocked_reason`, and rescue diagnostic prompt. Symlinks MUST be rejected on `--worktree` and `--contract-file`. All subprocess invocations MUST use list-form `locking.run_noninteractive_subprocess` (zero `shell=True`).
- **Locking & Read-Only Safety:** All writes to `.bcb/bot-ledger.json` and `.bcb/sprint_state.json` MUST use `locking.update_json_locked`. `get_dashboard_state` MUST perform `0` file writes.
- **Surface Invariants:** MCP tools count MUST remain exactly `7`; `ui_state` keys count MUST remain exactly `5`.

---

## 7. Failure Modes & Rollback

| Failure Scenario | Detection | Handling | Resulting State |
|---|---|---|---|
| Multi-builder shared worktree false-positive scope block at final `bcb submit` | Lead bot submits combined sprint diff containing another builder's files | Validate against `union(sprint_owned_globs)` at final submit + individual `files_touched` cross-check after Wave 1 | Legitimate concurrent multi-builder sprints pass; out-of-union files still hard-blocked |
| `gemini-decision-1` outage, timeout, 429, or missing API key | HTTP error / timeout / missing env in `decide_action(kind="align")` | `1` retry on `429`/`5xx`, then fail-open to `claim_boundary: "local_fallback"` (`verdict: "ON_TRACK"`) | Submit continues cleanly protected by Layer 1 + Wave 2 Audit |
| False-positive alignment bounce (`confidence < 0.70`) or intentional refactor | Confidence below `alignment_min_confidence` or operator passes `--skip-alignment` | Confidence `< 0.70` treated as advisory `ON_TRACK`; `--skip-alignment` bypasses and logs audit event | No spurious workflow stalls; full audit trail preserved |
| Auto-Rescue retry storm / infinite quota loop | `rescue_counts[bot] >= 1` or ledger `rescue_attempted == true` | Hard cap `max_auto_rescues_per_bot = 1`; second failure immediately trips `STUCK` and aborts sprint | Zero infinite loops; bounded worst-case cost (`<= 1` extra pass per bot) |
| Crashed subagent leaves bot permanently `worktree` / `running_tests` | `check_stage_stalls` sees `stale_seconds > stage_stall_seconds` | Dashboard surfaces stale warning; `bcb watchdog sweep --auto-trip-stuck` marks `STUCK` | Bot visible at `Alert` beacon for recovery; `main` untouched |
| Dashboard bundle exceeds `480 KiB` cap | `ui/build.mjs` byte-size check fails | Halt build; optimize/trim SVG/CSS/canvas helpers before packaging | Prevents bloated MCP app bundle from shipping |

### Abort Criteria & Rollback
- **Abort Criteria (STOP build/rollout immediately if any holds):**
  1. `dashboard.html > 491,520 B` (`480 KiB`) after optimization.
  2. Any regression in the `388` existing `pytest` tests, `7` MCP tools count, or `5` `ui_state` keys count.
  3. Any `STUCK` bot is hidden by `floorFilter = "auto"` in any state.
  4. Any out-of-scope file bypasses Layer 1 `bcb submit` in a sprint with `sprint_owned_globs`.
  5. Any secret pattern (`AIza...`, `AQ....`, `sk-...`, bearer tokens) appears unredacted in a mocked `decide_action(kind="align")` payload or rescue prompt.
- **Rollback Plan:** Because all `.bcb/` JSON and YAML additions are strictly additive with backward-compatible defaults, rolling back requires only `git checkout feat/v1.10.0` (and rebuilding `ui/build.mjs` if tested locally) — `0` data migration or state cleanup required.

---

## 8. Verification Plan

**Coverage:** `18 of 18` functional requirements (`100%`) + all NFR invariants have explicit automated or live proofs.

| Requirement ID | Test / Proof Method | Command or Step | Expected Result |
|---|---|---|---|
| `FR-01` | Unit + projection bounds test | `node ui/test.mjs` | `GRID_SIZE === 8`, `OFFICE_WALLS.length === 0`, all corners & back wall tops inside `[10..950] × [10..530]` |
| `FR-02` | Geometry pairwise distance + department routing test | `node ui/test.mjs` | `12` pod desks, min desk-to-desk `>= 1.15`, min desk-to-station `>= 1.10`, deterministic department pod assignment |
| `FR-03` | Renderer pass queue test | `node ui/test.mjs` | Dynamic desk count equals visible worker count (`4` for 4 visible, `10` for 10 visible); `0` orphan desks |
| `FR-04` | Visibility filter unit tests | `node ui/test.mjs` | Auto-Squad filters to `participants ∪ active_bots` during sprint, `enabled` when idle, and ALWAYS keeps `STUCK`/booting/active bots |
| `FR-05` | Router + hitTest unit tests | `node ui/test.mjs` | `stage === "stuck"` maps to `"stuck_alarm"` (`clickable: true`); hitTest resolves both Alert station and STUCK bot |
| `FR-06` | UI controller + `ui_state` invariant test | `node ui/test.mjs` + `uv run pytest -q tests/test_mcp_server.py` | Header toggles switch `floorFilter` and `spotlightEnabled` live; `ui_state` keys remain exact `5` |
| `FR-07` | UI tab isolation check + live Chrome QA | `node ui/test.mjs` + live Chrome verification | Bots-Profile renders all `.bots/` bots regardless of Workshop `Squad` filter |
| `FR-08` | Sprint persistence unit test | `uv run pytest -q tests/test_sprint.py` | `sprint_owned_globs` persists on `BUILD` fanout and survives `AUDIT` fanout |
| `FR-09` | Watchdog scope & read-only unit + CLI tests | `uv run pytest -q tests/test_watchdog.py` | `bcb watchdog check` exits `2` on out-of-scope write or audit write, `0` on in-scope union |
| `FR-10` | Submit scope fence + churn cap integration tests | `uv run pytest -q tests/test_watchdog.py tests/test_cli.py` | `bcb submit` exits `2` on `scope_fence_violation` or `diff_churn_exceeded`; `--allow-large-diff` succeeds and logs audit event |
| `FR-11` | Stall detection & sweep unit tests | `uv run pytest -q tests/test_watchdog.py` | `get_dashboard_state` reports `stale_stage_seconds` with `0` writes; `bcb watchdog sweep --auto-trip-stuck` marks `STUCK` |
| `FR-12` | Decisions API `align` unit tests (mocked HTTP + offline) | `uv run pytest -q tests/test_intelligence.py` | Verifies `ON_TRACK`/`SCOPE_DRIFT`/`INCOMPLETE`, secret redaction, `0` output tokens payload, and offline fail-open `local_fallback` |
| `FR-13` | Submit alignment bounce integration tests | `uv run pytest -q tests/test_watchdog.py tests/test_intelligence.py` | Live `SCOPE_DRIFT` (`>= 0.70`) exits `3` & preserves worktree; `< 0.70` or `--skip-alignment` proceeds & writes `alignment_check` in `state-packet.v1.json` |
| `FR-14` | Escalation ladder unit tests | `uv run pytest -q tests/test_orchestrator.py` | All 3 rungs (`effort bump`, `hydrogen -> neon`, `neon/xhigh -> bug_hunter` or diagnostic retry) return expected Antigravity models |
| `FR-15` | Rendered workflow AST + rescue-bound simulation tests | `uv run pytest -q tests/test_orchestrator.py` | Generated workflow passes `ast.parse`, caps auto-rescue at `1` per bot, respects `--no-auto-rescue`, records `auto_rescues` |
| `FR-16` | Double-failure fail-closed integration test | `uv run pytest -q tests/test_orchestrator.py tests/test_stop_policy.py` | Second failure marks `STUCK` with `rescue_attempted=True`, settles peers to `idle`, aborts sprint cleanly |
| `FR-17` | Workshop `Retry Stronger` UI test + live Chrome check | `node ui/test.mjs` + live Chrome verification | Alert inspector shows `blocked_reason`, `rescue_attempted`, `Clear STUCK`, and `Retry Stronger` (2-step confirm -> pre-filled Run Task drawer) |
| `FR-18` | Config schema & CLI flag validation tests | `uv run pytest -q tests/test_watchdog.py tests/test_orchestrator.py` | Missing `watchdog:` loads defaults; invalid bounds raise `BotSpecError`; `--no-auto-rescue` disables rescue in plan |
| `NFR-ALL` | Full regression, typecheck, bundle cap, & live sandbox E2E | `uv run pytest -q && cd ui && npx tsc --noEmit && node test.mjs && node build.mjs` | `100%` pytest + UI tests pass, `0` TS errors, `dashboard.html <= 480 KiB`, `7` MCP tools, `5` `ui_state` keys, live sandbox proves Option A + Watchdog + Alignment + 1-Shot Auto-Rescue |

---

## 9. Bottlenecks & Trade-offs

1. **Shared-Worktree Attribution Across Concurrent Builders:**
   - *Trade-off:* Git tracks the shared worktree diff as a union rather than OS-level per-agent file descriptors, so if two builders edit simultaneously and one touches the other's file, `git diff` alone only sees the combined union.
   - *Mitigation:* Enforce `union(sprint_owned_globs)` deterministically at `bcb submit` and post-Wave-1 `bcb watchdog check`, AND cross-check each worker's reported `files_touched` against its own `owns` and against the actual git diff.
2. **Task Alignment Gate Sensitivity vs. Developer Friction:**
   - *Trade-off:* A low confidence cutoff risks bouncing valid refactors; a high cutoff risks missing partial implementations.
   - *Mitigation:* Default `alignment_min_confidence = 0.70`, concise 3-class Decisions API rubric (`ON_TRACK` / `SCOPE_DRIFT` / `INCOMPLETE`), `100%` fail-open offline fallback, and an explicit audited `--skip-alignment` CLI flag.
3. **1-Shot Auto-Rescue Quota Overhead:**
   - *Trade-off:* Escalating a failing `gemini-4-hydrogen` worker to `gemini-4-neon` spends additional reasoning tokens on failures.
   - *Mitigation:* Strictly cap at `max_auto_rescues_per_bot = 1` per sprint (zero retry storms), inject exact failure diagnostics so the rescue pass does not repeat the same mistake, and expose `--no-auto-rescue` / `watchdog.auto_rescue_enabled: false`.
