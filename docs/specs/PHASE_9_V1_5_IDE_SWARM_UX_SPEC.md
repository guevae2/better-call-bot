# Phase 9 (`v1.5.0`) Spec — Live IDE Swarm Bridge, Workspace Switcher, 1-Click Repo Init & Node Oracle

**Status:** Executing (`v1.5.0`)
**Scope:** Option 2 — 1-command `bcb` CLI pathing, IDE Swarm Bridge (`bcb stage`, `bcb worktree`, `bcb submit`), `node --test` Gate 2A oracle support, focus-safe live Workshop auto-polling, header Workspace Switcher + `recent_repos.json` + cold-boot repo persistence, 1-click `init_repo`, smooth Fleet enable-from-Configure redirect, live `stage_note` + elapsed timer + copyable Thread ID chip, Apply commit SHA / Undo receipt, and standalone Three.js 3D Flappy Bird sandbox (`/home/ed/Dev/flappy-3d-sandbox`).

---

## 1. Assumptions

- Host runtime has `Python 3.12+` (`uv`), `Node 26.8.1+` (`node --test` built in, `npm`), `git`, and an MCP App host supporting `open_bcb_dashboard` (`ui://bcb/dashboard.html`).
- Installed plugin directory is symlinked to `<repo>/plugin/better-call-bot`, and its `bin/` directory is already on the host agent shell `PATH`.
- Existing baseline (`v1.4.0`) passes `338` pytest tests, `10` Node UI tests, `tsc --noEmit` (`0` errors), and compiles `src/better_call_bot/static/dashboard.html` at `321,958 B` (`169,562 B` below the `480 KiB` soft cap).
- The 7-tool MCP lock (`1` model-visible `open_bcb_dashboard` + `6` `APP_ONLY` tools) and exact 5-key `ui_state` schema MUST remain intact.
- Primary live execution path when no local `/v1` server is running uses IDE chat workers (`mode: semi`, `llm_backend: ide`).

---

## 2. Context & Scope

- **Problem:** Live sandbox testing exposed five compounding usability and verification failures: (1) `bcb` is missing from host `bin/` on `PATH`; (2) summoned IDE chat workers have no CLI bridge to report live stage transitions or package worktrees into `.bot-proposals/`, while `shouldPoll()` halts completely when all bots start `idle`, leaving Workshop sprites frozen; (3) the global Command Center defaults to the plugin cwd without a workspace switcher and shadows persisted `selected_repo` on cold boot; (4) clicking `Paused` on a manifest-disabled bot (`enabled: false`) stops at a dead-end red banner, and empty repos offer no UI initialization flow; (5) Gate 2A `oracle.py` parses only `pytest`/`unittest` summaries and fails Node `node --test` runs with `ZeroTestsPassed`, while `bcb init` hardcodes `pytest -q`.
- **Outcome:** A user can open the global Command Center, switch to any project (or enter an arbitrary local repo path) with cold-boot persistence, initialize BCB + starter workers in one preview/confirm flow, enable a bot seamlessly, summon an IDE chat worker, watch Workshop sprites move live with `stage_note`, elapsed time, and Thread ID, verify Python OR Node (`node --test`) fixes with full Gate 2A/2B rigor, and see the exact applied commit SHA + undo receipt in Morning Review.

### In-Scope
1. `plugin/better-call-bot/bin/bcb` symlink-safe executable CLI wrapper (`FR-P9-01`).
2. `bcb stage` (`--note`), `bcb worktree`, and `bcb submit` CLI bridge subcommands with isolated-branch auto-commit, real 3-way conflict check, and `300s` stage freshness (`FR-P9-02`..`FR-P9-04`).
3. `oracle.py` `node --test` & TAP summary parser + `verify_red_to_green` Node check + `bcb init` auto-detection (`FR-P9-05`, `FR-P9-13`).
4. Focus-safe `6s` idle / `2.5s` active Workshop & Fleet polling + post-Summon immediate poll (`FR-P9-06`).
5. `workspaces` discovery + `recent_repos.json` + header Workspace Switcher + `"Open path..."` drawer + cold-boot `selected_repo` follow (`FR-P9-07`, `FR-P9-08`).
6. `init_repo` 2-step preview/confirm action (`FR-P9-09`), smooth Fleet toggle-to-Configure redirect (`FR-P9-10`), Apply commit SHA receipt, live `stage_note` + timer + Thread ID chip (`FR-P9-11`).
7. Updated `SKILL.md` (`FR-P9-12`), `1.5.0` version parity (`FR-P9-14`), and standalone 3D Three.js Flappy Bird sandbox repo (`/home/ed/Dev/flappy-3d-sandbox`) (`FR-P9-15`).

### Out-of-Scope
- Adding an 8th MCP tool or changing `state["ui_state"]`'s 5 keys.
- Persistent background WebSocket/HTTP push daemons inside the MCP stdio server.
- Bundling third-party 3D libraries inside `better-call-bot`'s `dashboard.html` artifact.
- Running `git commit` or `git push` on `/home/ed/Dev/better-call-bot`.

---

## 3. Flows (Happy Path & Branches)

### Flow A — Workspace Switch, 1-Click Init & Live IDE Worker Run
1. User opens BCB Command Center -> `loadDashboard()` checks `!explicitRepo && !s.hasLoadedOnce`: if server `ui_state.selected_repo` is set and differs from initial cwd repo, client automatically follows `selected_repo` once.
   - *Branch A1 (Custom or missing repo):* Selecting `Open path...` opens the Open Repository drawer; invalid or traversal paths return an error banner while preserving current loaded repo.
2. User switches to a repo lacking `.bots/*.md` -> Fleet/Workshop displays **Initialize BCB in this repo** -> clicking opens 2-step `init_repo` Preview -> Confirm -> creates `.bcb/config.yaml` (with auto-detected `test_command`), `.bcb/bot-ledger.json`, `.bot-proposals/`, and non-existing starter `.bots/*.md` (`semi` / `ide` / `enabled: true`).
   - *Branch A2 (Existing manifests):* `init_repo` never overwrites existing `.bots/*.md` or `.bcb/config.yaml`; non-git or symlinked directories fail closed.
3. User clicks `Paused` switch on a bot.
   - *Branch A3 (`manifest_enabled === false`):* UI skips failing `app_toggle_bot` call and opens **Configure** drawer pre-checked to `enabled: true` with an info banner (`"Flipped enabled to true in draft — click Preview Diff -> Confirm"`).
4. User clicks **Summon -> Summon Now** on `bug-hunter`. UI records returned `conversationId`, starts active polling + triggers immediate `pollFleetOnce()`.
   - *Branch A4 (Host denies `sendMessage` or lacks capability):* Banner displays manual prompt and `bcb run <name> --repo .` CLI fallback cleanly.
5. Summoned chat agent runs:
   - `bcb stage bug-hunter pulling_inbox --repo . --note "Inspecting scope"`
   - `bcb worktree bug-hunter --repo . --json` -> enforces `ActionVerdict`, provisions isolated `.bcb/worktrees/<task_id>`, sets `stage="worktree"`.
     - *Branch A5 (`STUCK` or verdict blocked):* Exits non-zero without creating worktree.
   - Edits code inside worktree only, then runs `bcb submit bug-hunter --worktree <path> --summary "..." [--regression-test <path>] --repo .`:
     - Auto-commits clean worktree changes onto isolated `bot/*` branch (`main` stays untouched; forbidden paths rejected exit `2`).
     - Runs Gate 2A Oracle (including G4 immutability & R2G) at `stage="running_tests"`. *Branch A6 (Gate 2A fail):* Resets `stage="idle"`, keeps worktree (unless `--cleanup-on-fail`), exits `2`.
     - Runs Gate 2B Judge at `stage="scoring"`. *Branch A7 (`Q < threshold` or dropped):* Resets `stage="idle"`, tears down worktree, exits `3`.
     - Writes verified `.bot-proposals/<id>/`, runs real `tag_proposal_conflicts()` against `main` `HEAD`, updates `runs_today`/`last_run_at`, sets `stage="ready"`, removes temporary worktree directory (keeping branch for Draft PR), exits `0`.
6. Dashboard polls (`6s` idle / `2.5s` active; skipping header replacement if user has focus inside header), sprite walks to Ready Pedestal, Morning Review shows `Merge-Ready` card; clicking **Apply** shows `Applied '<id>' as commit <sha> (undo: git reset --hard HEAD~1)`.

### Flow B — Read-Only IDE Research Run
1. Summoned `researcher` runs `bcb stage researcher pulling_inbox --repo . --note "Analyzing modules"`, then `bcb submit researcher --digest-file <md> --summary "..." --repo .`.
2. `bcb submit` validates `ActionVerdict` & digest markdown (`validate_artifact("summary", ...)`), writes read-only digest bundle (`claim_boundary: "read_only_research_digest"`), increments `runs_today`, sets `stage="ready"`, exits `0`.

---

## 4. Functional Requirements (RFC 2119)

| ID | Pri | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| **FR-P9-01** | P0 | `plugin/better-call-bot/bin/bcb` MUST exist (`0755`), resolve symlinks via `readlink`, and exec `bcb` cleanly from any cwd. | `which bcb` points to plugin `bin/bcb`; `(cd /tmp && bcb --version)` prints `1.5.0`. |
| **FR-P9-02** | P0 | `bcb stage <bot> <stage> --repo <path> [--task-id <id>] [--note <text>] [--json]` and `stop_policy.record_bot_stage(..., stage_note=...)` MUST validate stage & single-line note (`<=140` chars), reject symlinks, and write `.bcb/bot-ledger.json` atomically; lease-less active stage freshness MUST be `300s`. | Stage, `stage_updated_at`, `active_task_id`, and `stage_note` persist atomically; stages < `300s` remain active; > `300s` decay to `idle`. |
| **FR-P9-03** | P0 | `bcb worktree <bot> --repo <path> [--slug <str>] [--base-ref HEAD] [--json]` MUST enforce `ActionVerdict`, reject `STUCK`/disabled/read-only bots, provision an isolated `.bcb/worktrees/<task_id>`, set `stage="worktree"`, and emit JSON metadata. | Exit `0` with `{task_id, worktree_path, branch_name, base_sha, bot_key}`; `main` stays untouched; blocked/`STUCK` exits non-zero. |
| **FR-P9-04** | P0 | `bcb submit <bot> --repo <path>` MUST verify worktree containment inside `.bcb/worktrees/`, enforce forbidden paths, auto-commit uncommitted worktree changes onto the `bot/*` branch only, run Gate 2A Oracle + Gate 2B Judge, probe real 3-way conflict status (`CLEAN`/`CONFLICT`), write a valid Morning Review bundle (or read-only digest via `--digest-file`), update ledger `runs_today` + `stage="ready"`, and remove temporary worktree on success. | Exit `0` for valid patch & digest; exit `2` on Gate 2A/G4/forbidden-path/dirty-main failure; exit `3` on Judge drop; `main` unchanged; bundle passes `_verify_proposal_for_ui()`. |
| **FR-P9-05** | P0 | `oracle.parse_pytest_output()` and `verify_red_to_green()` MUST parse Node `node --test` output (`ℹ pass N`, `ℹ fail M`, `✖ <name>`, `ERR_ASSERTION`/`Error`) and TAP (`# pass N`, `# fail M`) while preserving full `pytest`/`unittest` behavior. | Real `node --test` suite yields `s_test=1, passed_count=N` on pass, `s_test=0, failed_count=M` on fail, and valid `red_to_green_verified=True`. |
| **FR-P9-06** | P0 | UI polling MUST run on visible `fleet`/`workshop` tabs (`6000ms` idle, `2500ms` active), avoid tearing down focused header controls, and fire an immediate poll when `Summon` succeeds. | External `bcb stage` updates animate Workshop sprite within `<=6.5s` from idle without Refresh; active dropdowns never lose focus on poll tick. |
| **FR-P9-07** | P0 | `get_dashboard_state()` MUST return top-level `workspaces` (merging active repo, `WorkspaceAdapter`, and `recent_repos.json`) while locking MCP tools to `7` and `ui_state` to `5` exact keys. | Exact 7 MCP tools & 5 `ui_state` keys unchanged; `recent_repos.json` rejects symlinks and invalid paths cleanly. |
| **FR-P9-08** | P0 | Header MUST render a Workspace Switcher `<select>` plus `Open path...` drawer, and cold-boot MUST follow persisted `ui_state.selected_repo` once when no explicit `repo_path` was passed. | Switching repos reloads dashboard & persists `selected_repo`; reopening dashboard without args restores saved repo cleanly. |
| **FR-P9-09** | P0 | `preview_action`/`confirm_action` MUST support `"init_repo"` (scaffolding `.bcb/config.yaml`, ledger, `.bot-proposals/`, and non-existing starter `.bots/*.md`) without adding any MCP tool; UI MUST offer 1-click **Initialize BCB in this repo** when a valid git repo has `0` bots. | 2-step preview/confirm initializes repo & reloads starter fleet; existing `.bots/*.md` and configs are never overwritten. |
| **FR-P9-10** | P0 | `BotFleetItem` MUST expose `manifest_enabled`; toggling a manifest-disabled bot in Fleet MUST open **Configure** pre-checked `enabled: true` with an info banner instead of halting on a red error. | Clicking toggle when `manifest_enabled === false` opens Configure drawer checked & ready to save. |
| **FR-P9-11** | P1 | Bot cards & Workshop HUD MUST display `stage_note`, live active elapsed duration, and a copyable `conversationId` chip when summoned; `apply` confirmation detail MUST include the created short commit SHA and `git reset --hard HEAD~1` undo hint. | Summon badge shows copyable Thread ID; Apply banner reports commit SHA and undo command. |
| **FR-P9-12** | P1 | `handleSummonBotInChat()` prompt and `skills/better-call-bot/SKILL.md` MUST instruct the 3-step `bcb stage` / `bcb worktree` / `bcb submit` bridge and pass `validate_markdown_note()`. | Zero forbidden tokens in `SKILL.md`; Summon prompt emits exact 3 commands. |
| **FR-P9-13** | P1 | Shared `detect_default_test_command(repo)` MUST detect `node --test` vs `pytest -q` consistently for both `bcb init` and `init_repo`. | Node repo scaffolds `["node", "--test"]`; Python repo scaffolds `["pytest", "-q"]`. |
| **FR-P9-14** | P1 | Package, plugin, lockfile, UI, and spec parity tests MUST match version `1.5.0`. | `bcb --version == 1.5.0`; `uv lock --check` exits `0`. |
| **FR-P9-15** | P1 | Standalone sandbox `/home/ed/Dev/flappy-3d-sandbox` MUST contain a Three.js 3D Flappy Bird HTML game (`index.html`, `src/scene.js`, `src/game_logic.js`), `tests/game_logic.test.mjs` (`node --test` with 4 failing bug tests), XSS/JSON/perf targets for sibling bots, `.bcb/config.yaml`, and starter bots. | `node --test` baseline fails the 4 bug tests; headless Chrome renders 3D game with `0` console/page errors; BCB discovers and loads all 4 bots. |

---

## 5. Technical Contracts

- **MCP Surface:** `7` tools exact (`open_bcb_dashboard`, `app_get_dashboard_state`, `app_preview_action` [`Literal` adds `"init_repo"`], `app_confirm_action`, `app_toggle_bot`, `app_save_ui_state`, `app_get_audit_log`).
- **`get_dashboard_state()` keys (8):** `repo_path`, `proposals`, `exceptions`, `bots` (adds `manifest_enabled`, `stage_note`), `ui_state` (locked 5 keys), `repo_config`, `schedule_status`, `workspaces`.
- **`recent_repos.json`:** `{"version": 1, "repos": [...]}` stored in sibling file alongside `ui_state.json`, max `20`, locked atomically, symlinks forbidden.
- **Exit Codes for `bcb submit`:** `0` promoted bundle written; `2` Gate 2A/G4/forbidden-path/dirty-main failure; `3` Gate 2B Judge drop/quarantine; `1` CLI/config/verdict error.

---

## 6. Non-Functional Requirements

- Compiled `src/better_call_bot/static/dashboard.html`: `<= 491,520 B` (`480 KiB` soft / `512,000 B` hard).
- Polling intervals: `2,500 ms` active, `6,000 ms` idle (`0 ms`/idle stops immediately when `document.hidden` or tab is `morning_review` / `history`).
- Containment: zero `shell=True`, zero `innerHTML`/`outerHTML`/`eval`/`localStorage` in `ui/src/`, realpath containment checks on `.bcb/worktrees/`, `recent_repos.json`, and `init_repo`.
- Stage lease-less decay: `300 s`.

---

## 7. Failure Modes & Rollback

| Failure Scenario | Handling |
|---|---|
| Chat worker crashes mid-worktree | Stage auto-decays to `idle` after `300s`; `main` untouched; isolated `.bcb/worktrees/<task_id>` safe to inspect or prune. |
| Saved `selected_repo` was deleted from disk | Cold-boot follow triggers at most once (`bootFollowedSavedRepo`), surfaces banner cleanly without infinite loop. |
| `node --test` runs in worktree | Parsed via `ℹ pass`/`ℹ fail`; empty/zero-pass fails closed (`ZeroTestsPassed`). |
| **Abort Criteria** | Halt and inspect before continuing if MCP tool count `!= 7`, `dashboard.html > 491,520 B`, any baseline test fails, or headless Chrome reports runtime errors or `overflowX > 0`. |

---

## 8. Verification Plan (15 / 15 Coverage)

| Req ID | Verification Method | Expected Result |
|---|---|---|
| **FR-P9-01** | `which bcb && (cd /tmp && bcb --version)` | Plugin `bin/bcb`, `1.5.0` |
| **FR-P9-02** | `uv run pytest -q tests/test_phase9_ide_swarm_ux.py -k stage` | Ledger `stage`, `stage_note`, `300s` decay verified |
| **FR-P9-03** | `uv run pytest -q tests/test_phase9_ide_swarm_ux.py -k worktree` | Isolated worktree provisioned; `STUCK` rejected |
| **FR-P9-04** | `uv run pytest -q tests/test_phase9_ide_swarm_ux.py -k submit` | Patch & digest bundles verified; exit codes `0/2/3` proved |
| **FR-P9-05** | `uv run pytest -q tests/test_phase9_ide_swarm_ux.py -k node_oracle` | Real `node --test` Gate 2A & R2G green |
| **FR-P9-06** | `npm --prefix ui run test` | `shouldPoll()` idle/active/hidden & focus-safe poll pass |
| **FR-P9-07** | `uv run pytest -q tests/test_mcp_app_and_plugin.py tests/test_phase9_ide_swarm_ux.py -k workspace` | 7 tools, 5 `ui_state` keys, `recent_repos.json` safety pass |
| **FR-P9-08** | Chrome Playwright check + UI tests | Switcher & cold-boot follow verified |
| **FR-P9-09** | `uv run pytest -q tests/test_phase9_ide_swarm_ux.py -k init_repo` + Chrome check | 2-step `init_repo` creates starter suite without overwrite |
| **FR-P9-10** | UI test + Chrome Playwright click | Toggle on disabled bot opens Configure pre-checked |
| **FR-P9-11** | `tests/test_phase9_ide_swarm_ux.py` + UI test | Apply commit SHA receipt + Thread chip + timer pass |
| **FR-P9-12** | `test_skill_markdown_valid_frontmatter_and_linter` | `SKILL.md` valid & documents 3-step bridge |
| **FR-P9-13** | `tests/test_phase9_ide_swarm_ux.py -k detect` | Node vs Python test command auto-detected |
| **FR-P9-14** | `uv lock --check && uv run pytest -q` | All tests pass at `1.5.0` |
| **FR-P9-15** | `cd /home/ed/Dev/flappy-3d-sandbox && node --test` + headless Chrome screenshot | 4 bug tests fail cleanly; 3D canvas renders `0` errors |

---

## 9. Bottlenecks & Trade-offs

- **6s idle heartbeat vs zero polling:** Costs one lightweight local stdio read every `6s` only while viewing visible Fleet/Workshop tabs, eliminating manual Refresh friction for external IDE chat workers.
- **Separate Header & KPI slots:** Prevents `pollFleetOnce()` from recreating `<select>` dropdowns mid-interaction while keeping KPI counters real-time.
- **Local Three.js vendor / offline reliability in sandbox:** Sandbox will bundle or cleanly resolve Three.js so it works reliably even in isolated headless Chrome environments without flaking.
