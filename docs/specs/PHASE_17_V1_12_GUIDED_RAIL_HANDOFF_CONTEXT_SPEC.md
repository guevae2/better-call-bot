# Phase 17 (`v1.12.0`) Specification — Guided Command Rail UI, File-Backed Handoff Context, Watchdog Settings & Invariant Gate

**Status:** Approved — In Implementation · **Base:** `feat/v1.11.0` (`8ab0c72`) · **Target Branch:** `feat/v1.12.0` · **Visual Reference:** `bcb_v1_12_ui_samples.html` (Sample C · Guided Command Rail)

---

## 1. Assumptions

- Repository baseline is `better-call-bot` commit `8ab0c72` (`origin/feat/v1.11.0`): `414/414` pytest passing, `18/18` `ui/test.mjs` passing, `0` `SyntaxWarning`s under `-W error::SyntaxWarning`, `uv lock --check` clean.
- Current single-file UI bundle [dashboard.html](file:///home/ed/Dev/better-call-bot/src/better_call_bot/static/dashboard.html) is `427,374 B` (`417.36 KiB`), leaving `64,146 B` (`62.64 KiB`) of headroom under the hard `491,520 B` (`480 KiB`) cap.
- Exact locked contracts MUST remain unchanged: **`7` MCP tools** in `mcp_server.py` and **`5` `ui_state` keys** (`selected_repo`, `active_tab`, `expanded_id`, `filter_role`, `workshop_theme`) in `actions.py`.
- Zero new mandatory runtime dependencies are permitted. Optional headless browser execution for `bcb watchdog visual-check` degrades fail-open when Playwright/Chromium is absent.
- Ed approved **Sample C · Guided Command Rail** as the `v1.12.0` visual layout (preserving the `8×8` Open-Plan Workshop, Team Pods, Dark/Light themes, and existing `4` tab IDs: `workshop`, `morning_review`, `fleet`, `history`).
- `/home/ed/Dev/pet-shelter-3d-sandbox` is outside scope and MUST NOT be modified.
- Target OS support remains Linux/macOS (POSIX `O_NOFOLLOW | O_NONBLOCK`, `fcntl`) and Windows (`msvcrt.locking`).

---

## 2. Context & Scope

- **Problem:** Four friction points remain after `v1.11.0` (`8ab0c72`):
  1. The dashboard stacks 4–5 horizontal chrome bars above the `8×8` Workshop, repeats counts, hides orphan worktree cleanup in the CLI, and crowds `For Review` and `Bots-Profile` cards.
  2. Inter-bot handoff text limits (`4,000` goal chars, `4,096` contract bytes, `12,000`/`8,000` finding chars, `8,500` rescue chars) are hardcoded constants with no user-configurable mode or disk-backed uncut handoff path.
  3. Watchdog churn caps (`max_diff_loc_per_submit=3000`, `max_changed_files_per_submit=50`) cannot be tuned from Workspace Settings, and web/UI Wave 2 audits lack a deterministic DOM overlap/clipping check.
  4. Manual `/loop-audit` cycles caught sibling drift repeatedly (raw `_redact_text(...)[:N]` slices, non-strict `.bcb/*.json` loaders, unsanitized stdout fields) instead of failing automatically in CI.
- **Outcome:**
  - Single-rail **Sample C** dashboard keeping `>= 50%` more vertical room for the `8×8` Workshop on desktop, auto-collapsing cleanly at `<= 639px` / `420px`, with one-click preview-confirmed orphan cleanup.
  - User-selectable `handoff.mode` (`compact` | `balanced` | `full_file`) with `full_file` writing 100% secret-redacted uncut handoff files (capped `<= 512 KiB` per file) under `.bcb/runs/<sprint_id>/`.
  - Editable `watchdog` caps in Workspace Settings (`max_diff_loc_per_submit`, `max_changed_files_per_submit`).
  - Zero-audit-cycle automated AST + property-based invariant test gate and closure of all remaining Cycle 6 Low items.
  - Optional deterministic `bcb watchdog visual-check` detecting DOM overlap, clipping, and horizontal overflow on desktop (`1280×800`) and mobile (`390×844`).
- **In-scope:**
  - Sample C Guided Command Rail UI (`ui/src/app.ts`, `ui/src/styles.css`, `ui/src/types.ts`, `ui/test.mjs`, rebuilt `dashboard.html`).
  - `orphan_summary` in `get_dashboard_state` + `clean_orphans` preview/confirm action in `actions.py` + `.bcb/runs/*` pruning in `worktree.py`.
  - `HandoffConfig` dataclass + YAML parsing in `spec.py`, Settings UI wiring, and `.bcb/runs/<sprint_id>/` file-backed writer/reader in `orchestrator.py` and `sprint.py`.
  - `watchdog` UI fields (`max_diff_loc_per_submit`, `max_changed_files_per_submit`) wired through `ALLOWED_REPO_CONFIG_KEYS`.
  - `tests/test_invariants_v112.py` (AST + property-based security/boundary CI gate).
  - Cycle 6 residual sweep: `_cmd_doctor` strict zero-write reads, workflow `report` stdout sanitization, `_recommend_ephemeral_bots` safe clipping, `LeaseRecord.from_dict` `pid >= 1`, Windows `lock_io_error` mapping.
  - `bcb watchdog visual-check` CLI subcommand + optional Wave 2 hook in `orchestrator.py`.
- **Out-of-scope:**
  - Adding an 8th MCP tool or a 6th `ui_state` key.
  - Mandatory browser/Playwright dependency in `pyproject.toml`.
  - Modifying `/home/ed/Dev/pet-shelter-3d-sandbox` or pushing to `main`/`master`/`trunk`.
  - Redesigning the `8×8` pixel-art sprite decoder or changing the 4 Workshop color themes.
  - Multi-repo simultaneous sprint execution.

---

## 3. Flows

### Flow A — Guided Command Rail Navigation & Workshop Monitoring
1. User opens dashboard; `app_get_dashboard_state` returns state (`sprint_state`, `bots`, `proposals`, `orphan_summary`, `repo_config`, `ui_state`).
2. Desktop (`> 639px`) renders a `196px` left rail containing: Brand, Workspace switcher, 4 nav buttons (`Workshop`, `For Review` + count, `Bots` + count, `History`), bottom `Settings` and `User Guide` buttons.
   - **Branch A1 (Narrow Pane `<= 639px` / `420px`):** Left rail collapses into a wrapped horizontal top strip with zero horizontal scrollbar (`scrollWidth <= clientWidth`).
   - **Branch A2 (Empty Repo / Uninitialized `.bcb`):** Rail renders normally; Workshop displays the existing setup/init banner (`0` errors, `0` disk writes).
3. On `Workshop`, top **Sprint Stepper** shows `1. Plan → 2. Build → 3. Audit → 4. Merge` with a `View Full Goal ▾` toggle (persisting open state across `2.5s–6s` polls via closure state keyed by `sprint_id`, without mutating `ui_state`).
4. Full-bleed `8×8` Open-Plan Workshop displays a floating bottom-center pill dock (`Squad (N) | All (M)`, `Spotlight`, `Simulate`, `Live Log`, `Theme`).
   - **Branch A3 (Bot Clicked):** Slide-over Bot Inspector (`290px` desktop, `<= 92%` narrow) opens on the right showing role, plain tier/effort chip, current stage, `Run Task`, and `Pause`/`Enable`. Pressing `Escape` or `✕` closes it and returns focus to the triggering element.
   - **Branch A4 (`Live Log` Toggled):** Collapsible stream drawer renders directly below the canvas without shrinking the left rail.

### Flow B — One-Click Orphan Sandbox Cleanup (`Clean Now`)
1. `get_dashboard_state` calls `worktree.clean_sprint_artifacts(..., dry_run=True)` inside a `50 ms` read-only budget and populates `orphan_summary`.
2. If `worktree_count + cache_count + run_dir_count > 0`, a subtle top cleanup bar renders: `"{N} abandoned sandbox artifact(s) from stopped runs. [Clean Now]"`.
   - **Branch B1 (No Orphans):** Cleanup bar is omitted (`0` pixels used).
   - **Branch B2 (Corrupt or Symlinked `.bcb` State During State Load):** `orphan_summary` returns `{"worktree_count": 0, "cache_count": 0, "run_dir_count": 0, "degraded": true, "error_code": "..."}` (never crashes `get_dashboard_state`).
3. User clicks `Clean Now` → UI calls `app_preview_action(action="clean_orphans", payload={})`, minting a `300s` single-use `approval_id` containing the dry-run snapshot.
   - **Branch B3 (Dry-run Finds Corrupt/Symlinked State):** Preview fails closed with `{ok: false, error: <code: symlink_rejected|lease_state_corrupt|sprint_state_corrupt|ledger_corrupt>}` and displays the plain-English error notice.
4. User confirms in Confirm Bar → UI calls `app_confirm_action(approval_id=...)` → invokes `clean_sprint_artifacts(..., dry_run=False)` under `_strict_lease_lock`, re-checks live PIDs, `sprint.json`, and `bot-ledger.json`, prunes orphans + `.bcb/runs/<orphan_id>`, appends a redacted `sprint_clean` audit event (with `audit_warning` fallback on failure), and refreshes dashboard state.
   - **Branch B4 (Concurrent Sprint Activated Between Preview & Confirm):** Lock re-check protects the newly active worktree, cache, and run directory; returns `ok: true` with only remaining safe orphans pruned.

### Flow C — Configurable `handoff_context` & File-Backed Unlimited Handoffs
1. User opens `Settings` → selects `Handoff Context Mode` (`compact` | `balanced` | `full_file`) → clicks `Save Settings` → `app_preview_action` + `app_confirm_action("update_repo_config")` persists `handoff.mode` to `.bcb/config.yaml`.
2. `bcb orchestrate ... --activate` reads `RepoConfig.handoff`.
   - **Branch C1 (`compact` or `balanced`):** Inline prompt envelopes use preset caps (Table 5.1); no `.bcb/runs/` files are required.
   - **Branch C2 (`full_file`):** Before launching Wave 1 / Wave 2 / Fix / Rescue, runner writes secret-redacted artifacts atomically (`0o600`, `O_NOFOLLOW`, `<= 512 KiB` per file) to `.bcb/runs/<sprint_id>/` (`goal.md`, `contract.json`, `audit_round_<N>_findings.json`, `rescue_<bot>.md`), embeds a concise inline summary/index (`<= balanced` cap) + exact absolute file path inside the worker prompt so workers read 100% uncut content on demand.
   - **Branch C3 (`.bcb/runs` Symlinked / Unwritable / Exceeds `512 KiB`):** Symlinked `.bcb/runs` or `.bcb/runs/<sprint_id>` raises fail-closed `symlink_rejected` (exit `2`). Write/IO errors fall back to `balanced` inline caps and record `handoff_warning` in `report`. Oversized payloads (`> 512 KiB`) are safely clipped at line/UTF-8 boundary without splitting `[REDACTED...]` tags, setting `truncated_at_bytes: true` inside the metadata header.
3. On `bcb sprint abort` / `complete`, `.bcb/runs/<sprint_id>/` stays intact for inspection until `bcb sprint clean` (or dashboard `Clean Now`) removes run dirs whose `sprint_id` is NOT the active sprint.

### Flow D — Decision-First `For Review` Inbox/Detail & Watchdog Settings
1. User opens `For Review`; desktop renders a `240px` left Inbox list + right Detail card (`<= 639px` stacks vertically).
2. Each Detail card leads with verdict badge (`Ready to Merge` or `Needs Quick Check`), `Quality {pct}%`, `Tests: {summary}`, up to 3 plain change bullets, `Approve & Merge` / `Discard` actions, and collapsed `View Changes ▾` + `Quality Breakdown ▾` disclosures.
3. User opens `Settings` → expands `Tests & Checks` → updates `Max Diff Size per Submit (lines)` (`200..20000`, default `3000`) and `Max Changed Files per Submit` (`5..500`, default `50`) → saves via preview/confirm flow.
   - **Branch D1 (Out-of-Range Value):** Client and `spec.py` reject values outside bounds with inline validation message; `.bcb/config.yaml` remains unchanged.

### Flow E — Optional Wave 2 Visual/DOM Overlap Check
1. During Wave 2 of a web/UI sprint (when `intelligence.visual_qa_enabled` or repo HTML/UI files are modified), the workflow invokes `bcb watchdog visual-check --repo <repo> --html <worktree_rel_path> --json`.
2. Command validates path containment inside `<worktree>` (rejecting traversal, symlinks, non-`.html`/`.htm` files, and non-loopback `--url` hosts).
3. Launches local headless Chromium/Playwright with a `30s` hard timeout, tests `1280×800` (desktop) and `390×844` (mobile), checks sibling visible box overlap (`> 4px` intersection area ratio `> 0.15`), horizontal overflow (`scrollWidth > clientWidth + 2`), clipped text (`scrollHeight > clientHeight + 4` on `overflow: hidden`), and console/page errors.
   - **Branch E1 (Browser Binary Missing):** Returns exit `0` with `{"ok": true, "skipped": true, "reason": "headless_browser_unavailable"}` (fail-open; never breaks CI or headless dev boxes).
   - **Branch E2 (Overlap/Overflow Detected):** Returns exit `0` with `{"ok": true, "passed": false, "issues": [...]}`; Wave 2 converts each issue into a `high` finding with exact selector, viewport, and pixel overlap for the Fix Loop.
   - **Branch E3 (Disallowed URL or Path Traversal):** Fails closed with exit `2`, `{"ok": false, "error": "containment_rejected"}`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| `FR-P17-01` | P0 | The dashboard MUST render the **Sample C** `196px` left navigation rail on viewports `> 639px` with Brand, Workspace switcher, `Workshop`, `For Review`, `Bots`, `History`, `Settings`, and `User Guide`. | Desktop DOM renders `.bcb-c-rail` containing all 8 controls; `tabindex` & arrow-key navigation pass; `Settings` & `User Guide` accessible from every tab. |
| `FR-P17-02` | P0 | At viewports `<= 639px` (including `420px`), the navigation rail MUST collapse into a compact wrapped top strip with zero horizontal overflow. | Computed layout switches to single-column grid at `<= 639px`; no fixed pixel width forces horizontal overflow at `420px`. |
| `FR-P17-03` | P0 | The `Workshop` view MUST render a visual 4-step **Sprint Stepper** (`1. Plan`, `2. Build`, `3. Audit`, `4. Merge`) above the `8×8` canvas mapped deterministically from `sprint_state.phase`, with an expandable `View Full Goal ▾` disclosure that persists open state across polls. | Phase mapping matches Table 5.4; expanding goal survives `pollFleetOnce()` and tab switches; `ui_state` remains 5 keys. |
| `FR-P17-04` | P0 | The `Workshop` canvas MUST render a floating bottom-center pill dock (`Squad (N) \| All (M)`, `Spotlight`, `Simulate`, `Live Log`, `Theme`) and open a slide-over Bot Inspector on bot click (`Escape`/close restores focus). | Dock controls update canvas state; clicking bot opens `.bcb-slide-inspector`; `Escape` closes it and restores focus. |
| `FR-P17-05` | P0 | The `For Review` tab MUST render an Inbox/Detail split (`240px` list + Detail card on `> 639px`, stacked on `<= 639px`) leading with verdict badge, `Quality {pct}%`, test summary, up to 3 change bullets, and collapsed `View Changes ▾` / `Quality Breakdown ▾`. | Default card shows verdict, quality %, tests, and bullets without scrolling diff; both disclosures start closed. |
| `FR-P17-06` | P0 | The `Bots` tab MUST group bot cards into collapsible department pod accordions (`Command`, `Build`, `Audit`, `Research`) with 3-item cards (status dot + name, 1-line purpose, toggle + plain tier/effort chip + `Configure`). | All bots remain visible unfiltered across pods; toggling pod header collapses/expands only that pod; zero raw `tier_*` IDs on card face. |
| `FR-P17-07` | P0 | `get_dashboard_state` MUST include a read-only `orphan_summary` (zero disk writes, zero `.lock` creation) and fail safe (`degraded: true`) on corrupt/symlinked `.bcb` state. | Dry-run against repo with `leases.json` and no `.lock` creates 0 files; corrupt `sprint.json` returns `degraded: true` without throwing. |
| `FR-P17-08` | P0 | `actions.py` MUST support `"clean_orphans"` via the 2-step `app_preview_action` → `app_confirm_action` flow (`300s` single-use token), and the dashboard MUST show the `Clean Now` banner ONLY when `orphan_summary` total `> 0`. | Banner hidden at `0` orphans; clicking `Clean Now` previews dry-run counts and confirms removal under `_strict_lease_lock`, emitting `sprint_clean` audit event. |
| `FR-P17-09` | P0 | `spec.py` MUST define `HandoffConfig` (`mode`: `"compact" \| "balanced" \| "full_file"`, default `"full_file"`, plus validated optional numeric overrides) on `RepoConfig`, persisted via `.bcb/config.yaml` and `ALLOWED_REPO_CONFIG_KEYS`. | Invalid modes/negative/out-of-range overrides raise `BotSpecError`; existing configs without `handoff:` default cleanly to `"full_file"`. |
| `FR-P17-10` | P0 | Settings UI MUST expose `Handoff Context Mode` (`Compact`, `Balanced`, `Full File`) and `Watchdog` limits (`max_diff_loc_per_submit`: `200..20000`, `max_changed_files_per_submit`: `5..500`) using plain-English labels. | Saving persists `handoff.mode` and `watchdog.*` to `.bcb/config.yaml` via preview/confirm; out-of-range values rejected before write. |
| `FR-P17-11` | P0 | When `handoff.mode == "full_file"`, `orchestrator.py` MUST write secret-redacted uncut handoff files (`goal.md`, `contract.json`, `audit_round_<N>_findings.json`, `rescue_<bot>.md`) to `.bcb/runs/<sprint_id>/` (`0o600`, `O_NOFOLLOW`, `<= 512 KiB` each) and embed their paths + concise index in worker prompts. | `6000`-char goal and `25`-finding audit report appear 100% intact on disk inside `.bcb/runs/<sprint_id>/`, with secrets redacted and symlinked `.bcb/runs` rejected (exit `2`). |
| `FR-P17-12` | P0 | `worktree.clean_sprint_artifacts` (and `bcb sprint clean`) MUST also detect and prune orphaned `.bcb/runs/<id>` directories whose `<id>` is not the active `sprint_id`, skipping symlinks and keeping exact `--dry-run` vs real parity. | Active sprint's run dir preserved; aborted/unreferenced run dir reported in `--dry-run` and deleted on real clean; symlinked run child skipped. |
| `FR-P17-13` | P0 | A new `tests/test_invariants_v112.py` CI gate MUST statically enforce: (a) `0` raw `_redact_text(...)[:N]` slices in `src/`, (b) `0` unapproved direct `json.loads(...read_text...)` loaders for protected `.bcb/` state files (`sprint.json`, `leases.json`, `bot-ledger.json`), and (c) property-based fuzz checks verifying ECMA-48 CSI + control-char-padded secrets are redacted across all 4 sanitizers. | `pytest tests/test_invariants_v112.py` passes `100%` and catches injected violations in negative unit checks. |
| `FR-P17-14` | P0 | `_cmd_doctor` MUST read `sprint.json`, `leases.json`, and `bot-ledger.json` via strict non-locking readers (`read_regular_json_strict` / `list_active_strict(acquire_lock=False)`), detecting broken symlinks and creating `0` `.lock` files. | Running `bcb doctor --repo <r> --json` on a repo with `leases.json` and no `.lock` creates `0` files and reports broken symlink `sprint.json` as an issue. |
| `FR-P17-15` | P1 | Workflow `report` stdout fields (`res.summary`, `remaining_findings`, `bad_paths`, `bad_after`) and `_recommend_ephemeral_bots` `goal[:120]` in `orchestrator.py` MUST use `_clean_field` / `sprint._clip_safe_text` with zero raw slicing of redacted strings. | Injecting `AIza...` or `[REDACTED:google_api_key]` at clip boundary produces zero leaked secrets and zero split `[RED` tags. |
| `FR-P17-16` | P1 | `LeaseRecord.from_dict` in `locking.py` MUST reject `pid <= 0` with `ValueError` (mapped to `lease_state_corrupt`), and `_acquire_windows(blocking_windows=True)` MUST map non-contention `OSError` to `LockError(..., code="lock_io_error")`. | `pid: 0` and `pid: -5` fail closed with `lease_state_corrupt`; mocked Windows non-contention `OSError` raises `code="lock_io_error"`. |
| `FR-P17-17` | P1 | `bcb watchdog visual-check --repo <r> (--html <rel_path> \| --url <loopback_url>) --json` MUST enforce worktree path / loopback URL containment, run desktop (`1280×800`) + mobile (`390×844`) overlap/overflow/clipping checks with `30s` timeout, and fail open (`skipped: true`, exit `0`) when no headless browser is installed. | Traversal/external URL exits `2` (`containment_rejected`); missing browser returns `skipped: true` exit `0`; overlapping fixture HTML detects overlap when browser is available. |
| `FR-P17-18` | P1 | `orchestrator.py` Wave 2 workflow for web/UI projects SHOULD invoke `bcb watchdog visual-check` on modified `.html` entrypoints and feed `passed == false` issues into the Fix Loop as `high` findings. | Rendered workflow contains bounded `visual-check` invocation gated on HTML edits / `visual_qa_enabled` and handles `skipped: true` cleanly. |
| `FR-P17-19` | P1 | `ui/src/app.ts` MUST preserve exact `7` MCP tools, `5` `ui_state` keys, zero `innerHTML` usage, and `dashboard.html <= 491,520 B` (`480 KiB`). | Automated build + AST/invariant tests verify `7` tools, `5` keys, `0` unsafe sinks, and byte size `<= 491,520`. |
| `FR-P17-20` | P1 | All `P0`/`P1` Python files MUST compile cleanly under `python3 -W error::SyntaxWarning` and pass `uv run pytest -q` with `0` failures and `0` warnings. | Command exits `0` with `0` warnings and `100%` passing suite. |
| `FR-P17-21` | P2 | `Clean Now` and `Settings` Watchdog controls MAY display estimated savings (`"Saves ~{MB} MB"` / `"Recommended: 3000 for multi-file apps"`). | Non-blocking polish; omitted if bundle exceeds `465 KiB` warning threshold. |
| `FR-P17-22` | P2 | `For Review` Inbox MAY support `j` / `k` keyboard shortcuts to step between proposals while focus is outside inputs. | Non-blocking polish; must never hijack typing in inputs/textareas/selects. |

---

## 5. Technical Contracts

### 5.1 `HandoffConfig` Dataclass & Preset Table (`src/better_call_bot/spec.py`)

```python
VALID_HANDOFF_MODES: tuple[str, ...] = ("compact", "balanced", "full_file")

@dataclass(frozen=True)
class HandoffConfig:
    mode: str = "full_file"  # "compact" | "balanced" | "full_file"
    goal_max_chars: int | None = None            # override: 240..16000
    contract_max_bytes: int | None = None        # override: 1024..16384
    findings_max_chars: int | None = None        # override: 1500..48000
    rescue_extra_max_chars: int | None = None    # override: 1500..32000
    artifact_max_bytes: int = 524_288            # 512 KiB hard cap per .bcb/runs/<id>/* file
```

| Preset (`handoff.mode`) | `goal_max_chars` | `contract_max_bytes` | `findings_max_chars` (Fix / Rescue) | `rescue_extra_max_chars` | Writes `.bcb/runs/<sprint_id>/`? |
|---|---:|---:|---:|---:|---|
| `compact` | `1,000` | `2,048` | `4,000` / `3,000` | `3,500` | No |
| `balanced` | `4,000` | `4,096` | `12,000` / `8,000` | `8,500` | No |
| `full_file` *(default)* | `16,000` *(inline `4,000` + `goal.md`)* | `4,096` *(inline index + `contract.json`)* | `12,000` *(inline index + `audit_round_N_findings.json`)* | `8,500` *(+ `rescue_<bot>.md`)* | **Yes** (`0o600`, `<= 512 KiB`/file) |

`RepoConfig` adds `handoff: HandoffConfig = field(default_factory=HandoffConfig)`. Existing `WatchdogConfig` adds validation bounds when loaded or updated: `max_diff_loc_per_submit` in `200..20000` (default `3000`) and `max_changed_files_per_submit` in `5..500` (default `50`).

```yaml
# .bcb/config.yaml excerpt
handoff:
  mode: full_file          # compact | balanced | full_file
  # Optional power-user numeric overrides:
  # goal_max_chars: 8000
  # contract_max_bytes: 8192
  # findings_max_chars: 24000
  # rescue_extra_max_chars: 16000
watchdog:
  max_diff_loc_per_submit: 3000
  max_changed_files_per_submit: 50
```

### 5.2 MCP / Actions Contracts (`src/better_call_bot/actions.py`, **7 tools locked**)

- **`VALID_ACTIONS`:** adds `"clean_orphans"` (`ALLOWED_CLEAN_ORPHANS_KEYS = frozenset()`).
- **`ALLOWED_REPO_CONFIG_KEYS`:** adds `"handoff"` and `"watchdog"`.
- **`get_dashboard_state` addition:**
  ```json
  {
    "orphan_summary": {
      "worktree_count": 1,
      "cache_count": 1,
      "run_dir_count": 1,
      "worktrees": ["ide-builder-20261221-abc123"],
      "caches": ["ide-builder-20261221-abc123"],
      "run_dirs": ["sp-old-run-20261221"],
      "degraded": false,
      "error_code": null
    },
    "repo_config": {
      "handoff_mode": "balanced",
      "max_diff_loc_per_submit": 3000,
      "max_changed_files_per_submit": 50
    }
  }
  ```
- **`app_preview_action("clean_orphans", {})`** → `200`/ok payload with single-use `300s` `approval_id`, `preview: {worktree_count, cache_count, run_dir_count, dry_run_ok: true, detail}`; error schema `{"error": "...", "code": "symlink_rejected|lease_state_corrupt|sprint_state_corrupt|ledger_corrupt"}`.
- **`app_confirm_action(approval_id)` for `"clean_orphans"`** → `{"outcome": "ok", "action": "clean_orphans", "reclaimed_worktrees": [...], "removed_caches": [...], "removed_run_dirs": [...], "audit_warning": optional str}`.
- **`ui_state`:** locked at **5 keys** (`selected_repo`, `active_tab`, `expanded_id`, `filter_role`, `workshop_theme`).

### 5.3 CLI Contracts (`src/better_call_bot/cli.py`)

- **`bcb sprint clean [--repo <path>] [--dry-run] [--json]`:** extends response object with `"removed_run_dirs": list[str]`. Exits `0` (ok), `1` (corrupt/IO), `2` (`symlink_rejected`).
- **`bcb watchdog visual-check --repo <path> (--html <rel_path> | --url <loopback_url>) [--worktree <path>] [--timeout 30] [--json]`:**
  - Exit `0` (check ran or skipped fail-open):
    ```json
    {
      "ok": true,
      "passed": false,
      "skipped": false,
      "reason": null,
      "viewports_checked": ["1280x800", "390x844"],
      "issues": [
        {
          "severity": "high",
          "viewport": "390x844",
          "kind": "overlap",
          "detail": "Element '.cta-bar' overlaps '.hero-card' by 32px."
        }
      ]
    }
    ```
  - Exit `2` (containment rejected — path traversal, symlink, non-`.html`/`.htm`, non-loopback host):
    ```json
    {"ok": false, "error": "containment_rejected", "detail": "..."}
    ```

### 5.4 Sprint Stepper State Transitions (`ui/src/app.ts`)

| `sprint_state.phase` / `status` | Active Stepper Step | Completed Steps | Visual State |
|---|---|---|---|
| `INIT`, `PLAN`, `RESEARCH` | `1. Plan` | — | Step 1 active |
| `BUILD`, `FIX` | `2. Build` | `1. Plan` | Step 2 active |
| `AUDIT`, `TEST`, `VALIDATE` | `3. Audit` | `1. Plan`, `2. Build` | Step 3 active |
| `SUBMIT` | `4. Merge` | `1. Plan`, `2. Build`, `3. Audit` | Step 4 active |
| `status == "completed"` | — | Steps `1–4` | All green `✓` |
| `status == "aborted"` / `ABORT` | — | prior completed | Aborted pill badge |

### 5.5 `.bcb/runs/<sprint_id>/` Artifact Lifecycle

- Directory created with mode `0o700`, files written atomically (`tmp + fsync + os.replace`, mode `0o600`, rejecting symlinks on `.bcb`, `.bcb/runs`, and `.bcb/runs/<sprint_id>`).
- Allowed filenames: `goal.md`, `contract.json`, `audit_round_<1..99>_findings.json`, `rescue_<bot_name>.md`.
- Every string written to disk passes ECMA-48 CSI/control normalization + secret redaction BEFORE write, and byte size is capped at `artifact_max_bytes` (`524,288 B`).

---

## 6. Non-Functional Requirements

- **Bundle Budget:** Compiled `src/better_call_bot/static/dashboard.html` MUST be `<= 491,520 B` (`480 KiB`); target `<= 465 KiB` (`>= 15 KiB` safety margin).
- **Dashboard Latency:** `orphan_summary` dry-run snapshot MUST complete in `<= 50 ms` on repos with `<= 25` worktrees/run dirs and perform **`0` disk writes** (no `.lock` creation). Polling overhead per tick MUST remain `<= 1 ms` incremental over `v1.11.0`.
- **Responsive Layout:** Zero horizontal overflow (`scrollWidth <= clientWidth`) at desktop (`1280px`), tablet (`768px`), and Antigravity side pane (`420px`, `380px`).
- **Accessibility:** Every interactive element MUST have visible `:focus-visible` outline (`2px solid var(--rg)`), keyboard operation (`Tab`, `Enter`, `Space`, `Escape`, arrow keys on nav rail), and explicit `aria-label` / `aria-pressed` / `aria-expanded` attributes.
- **Security:**
  - `0` `innerHTML` / `outerHTML` / `eval` / `new Function` / inline external CDN refs in `ui/`.
  - `0` unredacted secrets written to `.bcb/runs/`, `report` stdout, or `audit.jsonl`.
  - `visual-check` hard timeout `<= 30s`, strictly loopback (`127.0.0.1`, `::1`, `localhost`) or worktree-contained `file://` HTML, `0` external network requests permitted in test fixtures.
  - `0` `SyntaxWarning`s under `python3 -W error::SyntaxWarning`.
- **Concurrency:** All `clean_orphans` mutations run under `_strict_lease_lock`, re-checking live PIDs, `sprint.json`, and `bot-ledger.json` per entry; `handoff` writes use atomic temp-file rename inside `.bcb/runs/<sprint_id>/`.

---

## 7. Failure Modes & Rollback

| Failure Scenario | Handling |
|---|---|
| Symlinked `.bcb/runs`, `.bcb/worktrees`, `.bcb/caches`, `sprint.json`, `leases.json`, or `bot-ledger.json` | Fail closed with exit `2` (`symlink_rejected`), delete `0` files, leave active state untouched. |
| Corrupt/non-regular/`NaN`/`Infinity` JSON during `orphan_summary` poll | `get_dashboard_state` sets `orphan_summary.degraded = true` and hides `Clean Now` banner (no UI crash); manual `clean_orphans` preview fails closed with structured code. |
| `.bcb/runs/<sprint_id>/` unwritable or full during `full_file` run | Fall back cleanly to `balanced` inline caps and append `handoff_warning` to `report` (never drops the sprint mid-build). |
| Artifact exceeds `512 KiB` in `full_file` mode | Clip safely at UTF-8/line boundary via `_clip_utf8_bytes_no_split_tag`, set `truncated_at_bytes: true` header, record warning. |
| Headless Chromium/Playwright absent for `visual-check` | Exit `0` with `{"ok": true, "skipped": true, "reason": "headless_browser_unavailable"}`. |
| `visual-check` hangs or target HTML loops infinitely | Terminate browser subprocess at `timeout` (`<= 30s`), return `{"ok": true, "passed": false, "issues": [{"kind": "timeout", ...}]}` or `skipped: true` on launch timeout. |
| Audit-append failure after `clean_orphans` completes | Do not mask success; return `ok: true` with redacted `audit_warning`. |
| `dashboard.html` approaches `480 KiB` cap | Drop `P2` items first (`FR-P17-21`, `FR-P17-22`), minify CSS/comments in `build.mjs` (never strip a11y or security guards). |

**Abort Criteria (STOP build/merge immediately, revert to `8ab0c72`):**
1. MCP tool count != `7`, or `ui_state` key count != `5`.
2. `dashboard.html` exceeds `491,520 B` (`480 KiB`) after dropping `P2` items.
3. Any secret leaks in `.bcb/runs/<sprint_id>/`, workflow `report` stdout, or `audit.jsonl` in fuzz/CI checks.
4. Any existing `v1.11.0` test (`414` pytest / `18` UI tests) regresses without an approved contract change.

---

## 8. Verification Plan

| Requirement ID | Test / Proof Method | Command or Step | Expected Result |
|---|---|---|---|
| `FR-P17-01` | Runtime DOM test (`ui/test.mjs`) | `cd ui && node test.mjs` | `.bcb-c-rail` renders Brand, switcher, 4 tabs, `Settings`, `User Guide`; arrow-key nav works. |
| `FR-P17-02` | CSS + Playwright narrow-pane screenshot check | `cd ui && node test.mjs` + headless check at `420px` | Rail collapses to top strip; `scrollWidth <= clientWidth` at `420px`. |
| `FR-P17-03` | Runtime DOM + poll persistence test | `cd ui && node test.mjs` | All phases in Table 5.4 light the right step; expanded goal stays open across polls; `ui_state` has `5` keys. |
| `FR-P17-04` | Runtime DOM interaction test | `cd ui && node test.mjs` | Pill dock toggles `Squad/All`, `Spotlight`, `Simulate`, `Live Log`, `Theme`; bot click opens inspector; `Escape` restores focus. |
| `FR-P17-05` | Runtime DOM test | `cd ui && node test.mjs` | `For Review` renders split inbox/detail with verdict, quality %, tests, 3 bullets, collapsed diff/Q disclosures. |
| `FR-P17-06` | Runtime DOM test | `cd ui && node test.mjs` | `Bots` groups all bots in 4 collapsible pod accordions; zero raw `tier_*` labels on card faces. |
| `FR-P17-07` | Pytest unit + zero-write check | `uv run pytest -q tests/test_phase17_v112.py -k orphan_summary` | Zero `.lock` files created on dry-run; corrupt `sprint.json` sets `degraded: true`. |
| `FR-P17-08` | Pytest preview/confirm + race test + UI DOM | `uv run pytest -q tests/test_phase17_v112.py -k clean_orphans` + `node test.mjs` | Banner hidden at `0` orphans; preview mints token; confirm prunes orphans & logs `sprint_clean`; concurrent active sprint protected. |
| `FR-P17-09` | Pytest schema/validation matrix | `uv run pytest -q tests/test_phase17_v112.py -k handoff_config` | `compact`, `balanced`, `full_file` load exact Table 5.1 caps; invalid values raise `BotSpecError`. |
| `FR-P17-10` | Pytest actions + UI Settings DOM | `uv run pytest -q tests/test_phase17_v112.py -k settings_handoff_watchdog` + `node test.mjs` | Saves `handoff.mode` & `watchdog.*` via preview/confirm; out-of-range rejected cleanly. |
| `FR-P17-11` | Pytest `full_file` end-to-end + symlink/cap tests | `uv run pytest -q tests/test_phase17_v112.py -k full_file` | `6000`-char goal & `25`-finding report stored uncut & redacted at `0o600`; symlink exits `2`; `> 512 KiB` sets `truncated_at_bytes: true`. |
| `FR-P17-12` | Pytest `sprint clean` run-dir parity | `uv run pytest -q tests/test_phase17_v112.py -k clean_runs` | Active sprint run dir kept; orphan run dir listed in `--dry-run` and removed on real clean; symlink skipped. |
| `FR-P17-13` | Dedicated AST + property fuzz CI test | `uv run pytest -q tests/test_invariants_v112.py` | Passes cleanly; negative meta-tests confirm raw slices, non-strict loaders, and ANSI-padded secrets fail. |
| `FR-P17-14` | Pytest `doctor --json` strict read test | `uv run pytest -q tests/test_phase17_v112.py -k doctor_strict` | Zero `.lock` created when `leases.json` exists; broken symlink `sprint.json` flagged. |
| `FR-P17-15` | Pytest rendered stdout & ephemeral goal clip | `uv run pytest -q tests/test_phase17_v112.py -k report_sanitization` | Zero leaked secrets and zero split `[RED` tags in `report` stdout and `_recommend_ephemeral_bots`. |
| `FR-P17-16` | Pytest `locking.py` edge-case test | `uv run pytest -q tests/test_phase17_v112.py -k lock_residual` | `pid: 0` / `-5` -> `lease_state_corrupt`; mocked Windows non-contention `OSError` -> `code="lock_io_error"`. |
| `FR-P17-17` | Pytest CLI containment + fail-open + fixture | `uv run pytest -q tests/test_phase17_v112.py -k visual_check` | Traversal/external URL exits `2`; absent browser exits `0` (`skipped: true`); overlap fixture caught when browser present. |
| `FR-P17-18` | Pytest rendered Wave 2 workflow AST check | `uv run pytest -q tests/test_phase17_v112.py -k wave2_visual_hook` | Rendered script calls `watchdog visual-check`, feeds `issues` to Fix Loop, handles `skipped: true`. |
| `FR-P17-19` | Build + invariant script | `cd ui && npx tsc --noEmit && node build.mjs && cd .. && uv run pytest -q tests/test_ecosystem_adapter.py` | `7` MCP tools, `5` `ui_state` keys, `dashboard.html <= 491,520 B`, `0` unsafe sinks. |
| `FR-P17-20` | Full compile + pytest gate | `python3 -W error::SyntaxWarning -m compileall -q src/better_call_bot && uv run pytest -q` | Exit `0`, `0` warnings, `100%` passing tests. |

*Coverage:* **20/20 `P0` + `P1` requirements** have explicit executable verification proofs (`14` `P0`, `6` `P1`, `2` `P2`).

---

## 9. Bottlenecks & Trade-offs

1. **Single-file bundle headroom (`62.64 KiB` remaining under `480 KiB`):** Sample C adds rail layout CSS, Sprint Stepper, Inbox/Detail split, and accordion logic on top of the existing pixel Workshop. **Mitigation:** Refactor/replace old top-bar/KPI/pulse CSS instead of duplicating it, gate `P2` items behind `<= 465 KiB`, and measure exact byte size after every UI milestone.
2. **Disk growth & stale sensitivity of `.bcb/runs/<sprint_id>/`:** Uncut `full_file` artifacts keep full requirements and audit reports on disk, risking accumulation or accidental secret retention. **Mitigation:** Hard `512 KiB`/file cap, `0o600` perms, mandatory redaction BEFORE write, and automatic pruning via both `bcb sprint clean` and the dashboard `Clean Now` banner.
3. **Optional headless browser variance in `visual-check`:** Different machines may lack Playwright/Chromium, or launch slower under load. **Mitigation:** Zero mandatory install; clean fail-open `skipped: true` result when absent; strict `30s` timeout and containment rules prevent hangs or external network access.

---

## Locked Decisions (Resolved 2026-12-23)

1. **Decision 1B — Default `handoff.mode = "full_file"`:** New and default repos write 100% uncut secret-redacted handoff artifacts (`<= 512 KiB`/file, `0o600`) to `.bcb/runs/<sprint_id>/` and pass exact file paths + concise summaries inline; old run dirs clear automatically via `Clean Now` or `bcb sprint clean`.
2. **Decision 2A — Auto `visual-check` on `.html`:** Wave 2 automatically invokes `bcb watchdog visual-check` whenever `.html`/`.htm` files are modified (and whenever `intelligence.visual_qa_enabled` is true), failing open (`skipped: true`, exit `0`) when no headless browser is available.
