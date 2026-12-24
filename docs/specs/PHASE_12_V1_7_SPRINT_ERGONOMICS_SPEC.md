# Phase 12 (`v1.7.0`) Specification — Sprint Ergonomics, Fair Gate Scoring & Short Trigger

**Status:** Active Build Specification (`feat/v1.7.0` atop `release/v1.6.0` @ `1b46450`)
**Evidence Source:** Live `sprint-voxel-2d-01` field run on `v1.6.0` inside `/home/ed/Dev/flappy-3d-sandbox` (`builder-663df7df`, `Q=0.8674`)
**Hard Invariants Preserved:** Exact `7`-tool MCP lock (`open_bcb_dashboard` + `6` `APP_ONLY`), exact `5`-key `ui_state`, `$0.00/mo` baseline, G4 test immutability locked by default, `dashboard.html <= 480 KiB` soft / `500 KiB` hard cap.

---

## Systems View

Live orchestration on `v1.6.0` surfaced six small, compounding boundary frictions: sprint state (`sprint.json`) and bot telemetry (`bot-ledger.json`) moved separately (tripling CLI calls per handoff), `judge.py` treated compiled/minified output bundles (`dist/*.bundle.js`) as hand-authored source files (inflating `blast_radius_loc` and triggering the `> 4 files` `S_blast` penalty even when shrinking a bundle 16x), `bcb sprint complete` could not bind the winning `proposal_id`, `bcb worktree --json` used a different field name (`worktree_path`) than `sprint attach-worktree --worktree`, and legitimate owner-approved test refactors lacked an audited `bcb submit --allow-test-edit` path. Fixing each at its single shared boundary (`sprint.py`, `gates/judge.py`, `cli.py`, `skills/`) removes orchestration drag without adding any MCP tool or weakening any security gate.

---

## Requirements

### FR-P12-01 (P0) — 1-Command Sprint Handoff (`--auto-stage`)
- Add deterministic `PHASE_STAGE_MAP` in `src/better_call_bot/sprint.py`:
  - `INIT`, `RESEARCH` -> `pulling_inbox`
  - `PLAN`, `VALIDATE`, `AUDIT`, `SUBMIT` -> `scoring`
  - `BUILD` -> `worktree`
  - `TEST` -> `running_tests`
- Support `--auto-stage` on `bcb sprint init`, `bcb sprint attach-worktree`, `bcb sprint handoff`, `bcb sprint complete`, and `bcb sprint abort`.
- **Strict lock-order safety:** Update and release `.bcb/sprint.json` lock FIRST, then call `auto_stage_sprint_transition(...)` to update `.bcb/bot-ledger.json` (zero nested locks).
- **Non-destructive outgoing bot transition:** On `handoff` / `attach-worktree` with `prev_bot != next_bot`, transition `prev_bot` -> `"ready"` ONLY IF `prev_bot` is currently in an active work stage (`pulling_inbox`, `worktree`, `running_tests`, `scoring`) and status is NOT `STUCK` or `ERROR`. Never overwrite `STUCK` or pull an `idle` bot onto `Ready Shelf`.
- On `complete --auto-stage`, transition active `current_bot` -> `"ready"` (when non-stuck); on `abort --auto-stage`, transition active `current_bot` -> `"idle"` (when non-stuck).

### FR-P12-02 (P0) — Fair `S_blast` & `blast_radius_loc` for Compiled/Minified Build Bundles
- Add single-source-of-truth helpers in `src/better_call_bot/gates/judge.py`:
  - `is_generated_bundle_path(rel_path: str) -> bool`: matches compiled/minified build outputs (`*.bundle.js`, `*.bundle.mjs`, `*.bundle.cjs`, `*.min.js`, `*.min.css`, `*.js.map`, `*.css.map`), explicitly keeping supply-chain lockfiles in `PROTECTED_BASENAMES` untouched (`+0.30` security penalty preserved).
  - `count_effective_patch_loc(patch_text: str) -> int`: parses `diff --git` sections and excludes `+`/`-` LOC inside `is_generated_bundle_path(...)` files (falling back to raw LOC if a patch ONLY touches generated bundles so `blast_radius_loc` never falsely collapses to `0`).
- Delegate `workers/bug_hunter.py:_count_patch_loc()` directly to `judge.count_effective_patch_loc()` so `cli.py`, `bug_hunter.py`, `security_hunter.py`, and `recursive_improver.py` share one boundary.
- In `judge.compute_s_blast(...)`, evaluate the `> 4` file-count penalty on non-generated files while preserving full `files_touched` reporting, `forbidden_paths`, `linter.check_no_secrets`, and G4 test immutability across ALL touched files.

### FR-P12-03 (P0) — `bcb sprint complete --proposal-id` & Sprint Strip Display
- Extend `SprintState` (`sprint.py`) with optional `"proposal_id": str | None`, validated on both write and read via `bundler._validate_bundle_id` (rejecting traversal/symlinks/invalid IDs).
- Add `--proposal-id <id>` to `bcb sprint complete`; verify `.bot-proposals/<id>` or `.bot-proposals/applied/<id>` exists as a non-symlink directory (fail closed with `SprintError(code="invalid_proposal_id")` otherwise).
- Surface `proposal_id?: string | null` in `ui/src/types.ts` and render it as a compact badge inside `renderSprintStrip()` in `ui/src/app.ts` when present.

### FR-P12-04 (P1) — Coalesce Redundant `(phase, bot)` Transitions & Unify Worktree JSON Key
- In `sprint.py`: when `handoff_sprint` targets the same `(phase, bot)` as the current state AND `audit_seen_in_cycle` is `False` (e.g., `attach-worktree` -> `handoff --phase BUILD --to builder`), update the last history entry's `ts` & `note` in place instead of appending a duplicate consecutive entry. Preserve full loop-cap increments whenever `audit_seen_in_cycle` is `True` (`AUDIT -> AUDIT` or `TEST -> AUDIT` still increments `audit_loop`).
- In `cli.py:_cmd_worktree`: emit additive `"worktree": str(handle.path)` alongside `"worktree_path": str(handle.path)`.

### FR-P12-05 (P1) — Short Global Trigger Skill (`/bcb`) & Sharpened `SKILL.md`
- Sharpen `skills/better-call-bot/SKILL.md` frontmatter description to match triggering BCB sprints, running workers, and opening the Workshop/Morning Review dashboard in any window, and document all `v1.7.0` CLI flags.
- Add concise shortcut skill `skills/bcb/SKILL.md` (`name: bcb`) and sync both into global user skills.

### FR-P12-06 (P2) — Audited Owner-Approved Test Migration (`bcb submit --allow-test-edit`)
- Keep G4 test immutability strictly locked by default (`allow_test_edit=False`).
- On Gate 2A G4 rejection in `bcb submit`, emit an actionable `"recovery_hint"` explaining that existing tests are locked by default and only explicit owner-approved refactors may pass `--allow-test-edit`.
- Add opt-in `--allow-test-edit` to `bcb submit`; whenever `--allow-test-edit` is used on submit, append a structured `submit_allow_test_edit` record (including `bot_name`, `mutated_tests`, and `proposal_id` / `task_id`) to `.bcb/audit.jsonl`.

### FR-P12-07 (P0) — `1.7.0` Cross-File Version Parity
- Sync version `1.7.0` across `pyproject.toml`, `src/better_call_bot/__init__.py`, `plugin/better-call-bot/plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, and rebuilt `src/better_call_bot/static/dashboard.html`.
