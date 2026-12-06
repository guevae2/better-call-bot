# Phase 10 Specification — `v1.5.0` Live Agile PM Stress Test & `v1.6.0` Empirical Input

- **Status:** Draft (Awaiting User Approval & Target Project Selection)
- **Target Scope:** `v1.5.0` Live Stress Test (Phases 10A–10C) -> `v1.6.0` Backlog Input (Phase 10D Gate)
- **Date:** 2026-12-06

Running the full agile pipeline (`research -> plan -> validate -> build -> audit -> test -> submit`) on unmodified `v1.5.0` reveals the exact coupling points between declarative `.bots/*.md` job specs, CLI stage/worktree transitions (`300s` freshness window, per-bot cooldowns, `bot-ledger.json`), and live Workshop/Fleet polling (`2500ms`/`6000ms`) under real multi-step delegation. Those feedback loops—especially background chat startup latency, shared unmerged worktree handoff, single-worktree `Gate 2A`/`2B` coupling, and duplicate-summon guards—cannot be reliably guessed on paper without introducing premature complexity. Observing one complete end-to-end agile sprint first and logging every CLI exit code, gate rejection, and UI blind spot into structured telemetry is the highest-leverage path to earning an accurate, bloat-free `v1.6.0` design.

---

### 1. Assumptions
- **BCB `v1.5.0` Engine Unmodified Baseline:** `/home/ed/Dev/better-call-bot` runs verified `v1.5.0` (`344/344` `pytest`, `11/11` `ui/test.mjs`, `bcb 1.5.0` global CLI wrapper, `7`-tool MCP contract intact).
- **Host Execution Mode (`llm_backend: ide`):** Because BCB's headless `--from-inbox` dispatcher skips tasks containing `bot_execution_id` to prevent runaway autonomous loops, Phases 10A–10C execute via an IDE Swarm orchestrator (`project-manager`) calling `bcb stage`, `bcb worktree`, `bcb submit`, and `bcb status` against an initialized target Git repository.
- **Git & Test Prerequisites:** The target repository has a clean `main` branch (`HEAD` commit exists, zero uncommitted edits outside `.bcb/` and `.bots/`), and its `.bcb/config.yaml` specifies an executable `oracle.test_command` (`["node", "--test"]`, `["pytest", "-q"]`, etc.).
- **No Unapproved BCB Edits:** Zero runtime Python or UI code under `/home/ed/Dev/better-call-bot` is modified during Phases 10A–10C; `/home/ed/Dev/better-call-bot` receives only documentation/spec artifacts until Phase 10D is approved.
- **Open Inputs Required Before Run:** The exact target workspace path, target build feature, and trigger surface (`UI Summon` vs active IDE chat) remain pending user confirmation (see **Open Questions**).

---

### 2. Context & Scope
- **Problem:** Multi-role autonomous software delivery (`research -> plan -> validate -> build -> audit -> test -> loop`) is currently unproven on BCB `v1.5.0`, and designing `v1.6.0` orchestration features before measuring actual cooldown clashes, worktree handoff friction, gate rejections, and UI blind spots risks solving the wrong problems.
- **Outcome:** A complete 6-bot agile team executes one real software deliverable inside a target repository on unmodified `v1.5.0` while recording structured friction events into `.bcb/sprint/<sprint-id>/v1_5_friction_log.jsonl`, yielding both a merge-ready verified proposal (`q_score >= 0.75`) for human testing and a ranked `docs/specs/V1_5_FIELD_STUDY_REPORT.md` feeding `v1.6.0`.

- **In-Scope:**
  - **Phase 10A (Roster & Workspace Bootstrap):** Author and lint `.bots/{project-manager,researcher,planner,builder,auditor,tester}.md` (`mode: semi`, `llm_backend: ide`, `enabled: true`) in the target workspace and initialize `.bcb/` if missing.
  - **Phase 10B (Live Agile PM Loop & Friction Telemetry):** Execute the 6-phase agile workflow using the IDE Swarm CLI bridge with shared single-worktree handoff, bounded loops (`MAX_SPEC_LOOPS = 2`, `MAX_AUDIT_LOOPS = 3`), live Workshop/Fleet telemetry, single Morning Review proposal submission, and JSONL friction logging.
  - **Phase 10C (Field Study Synthesis):** Aggregate telemetry into `docs/specs/V1_5_FIELD_STUDY_REPORT.md`, separating live-observed `v1.5.0` weaknesses from pre-existing UX findings and proposing quantified `v1.6.0` requirements.
- **Out-of-Scope:**
  - **Phase 10D (`v1.6.0` Implementation):** Any code edits inside `/home/ed/Dev/better-call-bot/src/` or `/home/ed/Dev/better-call-bot/ui/` (deferred behind explicit user approval after Phase 10C).
  - **Headless Autonomous Bot-to-Bot Chaining:** Running `bcb run --from-inbox` between bots in `auto` mode.
  - **Git Commits/Pushes in BCB Repo:** Committing or pushing `/home/ed/Dev/better-call-bot` without explicit user approval.

---

### 3. Flows (Happy Path + Branches in ONE Section)

#### Phase 10A — Roster & Workspace Bootstrap
1. Confirm target repo root `<TARGET_REPO>` has an initialized Git `main` branch and clean working tree outside `.bcb/` and `.bots/`.
   - **Branch 10A-Dirty:** If untracked/modified project files exist on `main`, stop bootstrap and ask the user whether to commit/stash before starting (`0` worktree risk).
2. Run `bcb init --repo <TARGET_REPO>` (if `.bcb/config.yaml` is absent) to auto-detect `oracle.test_command`. Scaffold the 6 declarative manifests under `<TARGET_REPO>/.bots/` (`project-manager.md`, `researcher.md`, `planner.md`, `builder.md`, `auditor.md`, `tester.md`), preserving any pre-existing project bots.
   - **Branch 10A-LintFail:** If `spec.py` parsing or `validate_markdown_note()` raises `BotSpecError` / `LintError`, log the failure to telemetry, fix the manifest field, and re-validate before proceeding.
3. Verify `actions.get_dashboard_state(repo_path=<TARGET_REPO>)` returns all 6 agile bots with `enabled: true` and `manifest_enabled: true`.

#### Phase 10B — Live `v1.5.0` Agile PM Loop
4. **Sprint Init & Dynamic Discovery:** Create sprint directory `<TARGET_REPO>/.bcb/sprint/<sprint-id>/` and empty `v1_5_friction_log.jsonl`. `project-manager` emits `bcb stage project-manager pulling_inbox --repo <TARGET_REPO> --note "Discovering .bots roster and sprint scope"`, reads every `<TARGET_REPO>/.bots/*.md` file dynamically, and maps `enabled: true` bots to phases by frontmatter `name`, `role`, and `goal`.
   - **Branch 10B-MissingRole:** If a required pipeline role has no `enabled: true` manifest, log a `P0` blocker to `v1_5_friction_log.jsonl` and stop cleanly.
5. **Research (`researcher`):** `researcher` emits `bcb stage researcher pulling_inbox`, inspects workspace source/tests read-only, writes `.bcb/sprint/<sprint-id>/01-research.md`, and emits `bcb stage researcher ready`. Log any UI/CLI stage friction (e.g., `researcher` lacks a worktree so `running_tests` stage is skipped).
6. **Plan (`planner`) & Spec Validation (`auditor`):** `planner` emits `bcb stage planner pulling_inbox` and writes `.bcb/sprint/<sprint-id>/02-plan.md`. `auditor` emits `bcb stage auditor pulling_inbox`, validates architecture, edge cases, file boundaries, and test immutability (`G4`), and writes `.bcb/sprint/<sprint-id>/03-validation.md`.
   - **Branch 10B-SpecReject (`spec_loop <= 2`):** If `03-validation.md` flags any `P0` spec defect, increment `spec_loop`; while `spec_loop <= 2`, route back to `planner` -> `auditor`. If `P0` defects remain after `2` cycles, emit `bcb stage` `stuck`/`idle`, log to `v1_5_friction_log.jsonl`, and halt cleanly before any code edits.
7. **Shared Worktree Provision (`builder`):** `builder` emits `bcb stage builder worktree`, runs `bcb worktree builder --repo <TARGET_REPO> --slug <sprint-id> --json` to create 1 isolated branch/worktree `<WT>`, writes `.bcb/sprint/<sprint-id>/04-build-r1.md`, and implements source edits + **net-new** regression tests strictly inside `<WT>` without altering existing test files (`G4`).
   - **Branch 10B-WorktreeGuard:** If `bcb worktree` returns non-zero (`cooldown_active`, `dirty_main_tree`, `STUCK`), log exact JSON error + stderr into `v1_5_friction_log.jsonl`; wait out cooldown only if `<= 60s` and explicitly allowed, otherwise abort (`ABORTED`).
8. **Code & Security Audit on `<WT>` (`auditor`):** `auditor` emits `bcb stage auditor pulling_inbox` -> `running_tests` (`--note "Auditing builder worktree r<N>"`), inspects `git -C <WT> diff main` across correctness, security, and blast-radius lenses, and writes `.bcb/sprint/<sprint-id>/05-audit-r<N>.md`.
   - **Branch 10B-FreshnessSlip:** If any phase exceeds `300s` between `bcb stage` calls and BCB's Dashboard expires the active state back to `idle`, record a `telemetry_staleness` event in `v1_5_friction_log.jsonl` and refresh `bcb stage`.
9. **Independent Execution Verification (`tester`):** `tester` emits `bcb stage tester running_tests`, runs the repository `oracle.test_command` plus any applicable end-to-end check inside `<WT>`, and writes `.bcb/sprint/<sprint-id>/06-test-r<N>.md`.
10. **Bounded Audit/Test Loop (`audit_loop <= 3`):**
    - **Branch 10B-FixLoop:** If `05-audit-r<N>.md` reports any `Critical`, `High`, or `Medium` finding OR `06-test-r<N>.md` reports any test failure AND `audit_loop < 3`, increment `audit_loop`, log the cycle transition to `v1_5_friction_log.jsonl`, hand `<WT>` back to `builder` to fix findings, and re-run **Step 8 (`auditor`) -> Step 9 (`tester`)**.
    - **Branch 10B-LoopExhausted:** If findings or test failures persist after `audit_loop == 3`, teardown `<WT>` safely (`git worktree remove` or preserve branch diagnostic summary without touching `main`), emit `bcb stage project-manager stuck`, record failure in `v1_5_friction_log.jsonl`, and stop with exact failure diagnosis.
11. **Single Verified Submission (`builder`):** When `audit` reports `0` Critical/High/Medium findings AND `tester` reports `100%` pass, `builder` stages/commits inside `<WT>` and executes `bcb submit builder --repo <TARGET_REPO> --worktree <WT> --regression-test <new_test_path> --summary "<sprint_summary>" --json`.
    - **Branch 10B-GateReject:** If Gate 2A (`s_test == 0` / G4 violation) or Gate 2B (`q_score < 0.75`) rejects submission (`exit 2` or `exit 3`), log the exact Gate output into `v1_5_friction_log.jsonl`, route 1 remediation fix to `builder` (if within `audit_loop <= 3` and worktree intact), or stop (`ABORTED`) reporting the Gate blocker.
12. **Human-Test Ping (`project-manager`):** `project-manager` emits `bcb stage project-manager ready --note "Sprint ready in Morning Review"`, verifies `bcb status --repo <TARGET_REPO> --json` shows the promoted `proposal_id`, and outputs the completion report in chat with `proposal_id`, `q_score`, test summary, and step-by-step instructions to Apply + human-test.

#### Phase 10C — Field Study Synthesis (`v1.5.0 -> v1.6.0`)
13. Read all entries in `.bcb/sprint/<sprint-id>/v1_5_friction_log.jsonl` plus actual git/ledger outcomes from `.bcb/audit.jsonl` and `.bcb/bot-ledger.json`.
14. Categorize each confirmed weakness by root cause (Workflow Orchestration, CLI/Gate Friction, Worktree Handoff, UI/Workshop Observability, Guard/Cooldown Coupling) and separate live-observed findings from pre-existing UX notes.
15. Author and lint-validate `docs/specs/V1_5_FIELD_STUDY_REPORT.md` inside `/home/ed/Dev/better-call-bot/docs/specs/` ranking concrete `v1.6.0` requirement candidates by severity (`P0`/`P1`/`P2`).

#### Phase 10D — Gate to `v1.6.0` Implementation
16. Present the Sprint Deliverable (ready for human test) AND `V1_5_FIELD_STUDY_REPORT.md` to the user. Stop until the user approves which `v1.6.0` items proceed to a `PHASE_11_V1_6_SPEC.md` implementation sprint.

---

### 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| `FR-P10-01` | P0 | Phases 10A–10C MUST execute against an unmodified `v1.5.0` `/home/ed/Dev/better-call-bot` codebase. | `git -C /home/ed/Dev/better-call-bot status --porcelain` shows zero modified source/UI/test files from pre-Phase-10A to post-Phase-10C (only `docs/specs/` files added). |
| `FR-P10-02` | P0 | Phase 10A MUST scaffold 6 valid declarative bot manifests (`project-manager`, `researcher`, `planner`, `builder`, `auditor`, `tester`) in `<TARGET_REPO>/.bots/*.md`. | Every manifest parses cleanly via `better_call_bot.spec.load_bot_spec()`, sets `mode: semi`, `llm_backend: ide`, `enabled: true`, and passes `validate_markdown_note()`. |
| `FR-P10-03` | P0 | `project-manager` MUST dynamically inspect all `<TARGET_REPO>/.bots/*.md` files before delegating any step. | `01-research.md` or sprint init note records exact discovered bot filenames, `role`, `enabled` state, and mapped phase; disabled (`enabled: false`) bots are excluded from execution. |
| `FR-P10-04` | P0 | The sprint MUST progress strictly through `research -> plan -> validate -> build -> audit -> test -> submit` writing numbered markdown records under `.bcb/sprint/<sprint-id>/`. | Files `01-research.md`, `02-plan.md`, `03-validation.md`, `04-build-r1.md`, `05-audit-r1.md`, `06-test-r1.md` exist with non-empty verified outputs before submission. |
| `FR-P10-05` | P0 | Spec validation (`03-validation.md`) MUST block progression to `build` while unresolved `P0` spec defects exist, retrying `plan -> validate` at most `2` times. | No `bcb worktree` call executes while `03-validation.md` contains open `P0` defects; sprint aborts cleanly if `spec_loop > 2`. |
| `FR-P10-06` | P0 | Code implementation (`builder`), audit (`auditor`), and testing (`tester`) MUST operate on 1 shared isolated `builder` worktree without editing `main` or pre-existing tests. | Exactly 1 worktree is provisioned per sprint under `<TARGET_REPO>/.bcb/worktrees/`; `git -C <TARGET_REPO> status --short` on `main` shows `0` edits outside `.bots/` and `.bcb/`; Gate 2A `verify_test_immutability` passes. |
| `FR-P10-07` | P0 | Any `Critical`, `High`, or `Medium` finding in `05-audit-r<N>.md` OR any failing test in `06-test-r<N>.md` MUST loop back to `builder -> auditor -> tester` up to `MAX_AUDIT_LOOPS = 3`. | Loop counter increments cleanly across files (`-r1`, `-r2`, `-r3`); submission only proceeds after `0` Critical/High/Medium findings and `100%` passing tests, or sprint aborts at cycle `3`. |
| `FR-P10-08` | P0 | Every active bot MUST report phase entry and completion via `bcb stage <bot> <stage> --repo <TARGET_REPO> --note "<msg>"`. | `<TARGET_REPO>/.bcb/bot-ledger.json` records timestamped `stage` and `stage_note` updates for every participating bot across the run. |
| `FR-P10-09` | P0 | Upon a clean `audit` + `test` pass, `builder` MUST submit exactly 1 verified proposal via `bcb submit --regression-test <path> --json`. | `bcb submit` exits `0` returning `"ok": true`, `"s_test": 1`, `"red_to_green_verified": true`, `"rebase_status": "CLEAN"`, and `"q_score" >= 0.75`; proposal appears in Morning Review. |
| `FR-P10-10` | P0 | Upon successful submission, `project-manager` MUST ping the user in chat with complete Morning Review and human-test details. | Final chat summary cites exact `proposal_id`, `q_score`, changed file list, test pass counts, and step-by-step Apply + human-test commands. |
| `FR-P10-11` | P0 | Every `v1.5.0` CLI error, cooldown block, Gate rejection, stage expiry, worktree handoff snag, or UI/Workshop blind spot MUST be logged to `.bcb/sprint/<sprint-id>/v1_5_friction_log.jsonl`. | Every non-zero command, workaround, or UI gap has a matching valid JSONL object with all required Section 5 schema fields (`>= 1` entry or explicit zero-friction proof). |
| `FR-P10-12` | P1 | Phase 10C MUST produce `/home/ed/Dev/better-call-bot/docs/specs/V1_5_FIELD_STUDY_REPORT.md` ranking empirical `v1.5.0` weaknesses and mapping each to a `v1.6.0` requirement candidate. | Report passes `validate_markdown_note()`, cites exact observed logs/exit codes from Phase 10B, and separates observed facts from pre-existing notes. |

---

### 5. Technical Contracts

#### 5.1 `.bots/*.md` 6-Bot Agile Roster Schema
| File (`<TARGET_REPO>/.bots/<name>.md`) | `role` | `mode` / `llm_backend` | `trigger.cooldown_seconds` | Primary Phase(s) | Writes To |
|---|---|---|---|---|---|
| `project-manager.md` | `custom` | `semi` / `ide` | `60` | Init, Delegation, Ping | `.bcb/sprint/<id>/00-roster.md`, `v1_5_friction_log.jsonl` |
| `researcher.md` | `project_researcher` | `semi` / `ide` | `60` | Research (read-only repo) | `.bcb/sprint/<id>/01-research.md` |
| `planner.md` | `custom` | `semi` / `ide` | `60` | Plan (`02-plan.md`) | `.bcb/sprint/<id>/02-plan.md` |
| `auditor.md` | `custom` | `semi` / `ide` | `60` | Validate Spec & Audit Diff | `.bcb/sprint/<id>/03-validation.md`, `05-audit-r<N>.md` |
| `builder.md` | `custom` | `semi` / `ide` | `60` | Worktree Code + Submit | `<WT>` source + net-new test + `.bot-proposals/<id>` |
| `tester.md` | `custom` | `semi` / `ide` | `60` | Unit & E2E Test on `<WT>` | `.bcb/sprint/<id>/06-test-r<N>.md` |

*(Allowed tools in all 6 manifests: `project-manager`, `researcher`, `planner`, `auditor`, `tester` declare read-only tools `[read_file, search_ast, git_diff_readonly, run_oracle_suite]`; `builder` includes `write_worktree_file` with `gate_thresholds.min_oracle_score: 0.75`, `max_blast_radius: 0.20`, `delivery: local_bundle`.)*

#### 5.2 Sprint State & Directory Layout (`<TARGET_REPO>/.bcb/sprint/<sprint-id>/`)
All intermediate sprint notes and telemetry live under `.bcb/` so they remain untracked by Git and never trigger `dirty_main_tree` on `bcb submit`:
```text
.bcb/sprint/<sprint-id>/
  00-roster.md
  01-research.md
  02-plan.md
  03-validation.md
  04-build-r1.md         (and -r2, -r3 if looped)
  05-audit-r1.md         (and -r2, -r3 if looped)
  06-test-r1.md          (and -r2, -r3 if looped)
  v1_5_friction_log.jsonl
```

#### 5.3 Friction Telemetry JSONL Record Contract (`v1_5_friction_log.jsonl`)
Each line MUST be a single JSON object (UTF-8, `<= 4,096` bytes):
```json
{
  "ts_utc": "2026-12-06T07:15:00Z",
  "sprint_id": "sprint-20261206-01",
  "phase": "BUILD | AUDIT | TEST | SUBMIT | UI",
  "bot": "builder",
  "category": "worktree_handoff | gate_2b | stage_ttl | cooldown | ui_blindspot | cli_error | other",
  "severity": "P0 | P1 | P2",
  "command_or_surface": "bcb submit builder ...",
  "exit_code": 3,
  "duration_s": 12.4,
  "symptom": "Single-line factual description of what failed or surprised the operator.",
  "v1_6_candidate": "Concrete v1.6.0 requirement idea (e.g. shared sprint worktree primitive)."
}
```

#### 5.4 Sprint State Transitions
```text
INIT
  ├──(missing enabled role / dirty main)──► ABORTED
  └──► RESEARCH (`researcher`: pulling_inbox -> ready)
         └──► PLAN (`planner`: pulling_inbox -> ready)
                └──► VALIDATE (`auditor`: pulling_inbox -> ready)
                       ├──(P0 defect & spec_loop <= 2)──► PLAN
                       ├──(P0 defect & spec_loop > 2)───► ABORTED
                       └──► BUILD (`builder`: worktree)
                              └──► AUDIT (`auditor`: running_tests)
                                     └──► TEST (`tester`: running_tests)
                                            ├──((audit C/H/M > 0 || test fail) & audit_loop < 3)──► BUILD
                                            ├──((audit C/H/M > 0 || test fail) & audit_loop == 3)─► ABORTED
                                            └──► SUBMIT (`builder`: scoring -> ready)
                                                   ├──(Gate 2A/2B fail & retry exhausted)──► ABORTED
                                                   └──► READY_FOR_HUMAN (`project-manager`: ready -> ping user)
```

---

### 6. Non-Functional Requirements
- **Bounded Loop Limits:** `MAX_SPEC_LOOPS = 2`, `MAX_AUDIT_LOOPS = 3` (hard abort above ceiling).
- **Telemetry Size & Safety:** Each `stage_note <= 140` characters, single-line, redacted; each sprint markdown artifact `<= 65,536` bytes (`64 KiB`); each JSONL record `<= 4,096` bytes; zero secrets, zero banned vendor/model identifiers, and zero internal host-auth directory literals across specs, vault notes, and sprint artifacts.
- **Stage Freshness Awareness:** BCB `v1.5.0` expires un-leased IDE bot stages to `idle` after `300s`; bots MUST emit heartbeats (`bcb stage`) at sub-phase boundaries `< 240s` when feasible, and log any `300s` expiry observed.
- **Bot Cooldown Spacing:** `.bots/*.md` manifests configure `cooldown_seconds: 60` (`>= 60s` floor if required by schema validation); sequential retries for the same bot MUST wait at least `cooldown_seconds` when prior `record_ledger_run` recorded `last_run_at`.
- **Execution Timeouts:** Every non-interactive `bcb` CLI invocation finishes in `<= 120s`; Chrome headless E2E suite per run finishes in `<= 45s`.
- **Workspace Safety:** `0` direct file modifications on `main` (outside `.bots/` and `.bcb/`); `0` edits/deletes on pre-existing test files (`Gate 2A` `G4` invariant).

---

### 7. Failure Modes & Rollback

| Failure Scenario | Handling Rule |
|---|---|
| `cooldown_active` on sequential `builder` loop (`audit_loop` re-run within cooldown) | Log `cooldown` event in `v1_5_friction_log.jsonl`; wait remaining cooldown seconds via scheduler (never shell `sleep`) or document inability if blocked on `Gate 2B` cooldown. |
| `Gate 2B` drops proposal (`q_score < 0.75` due to missing `--regression-test` or large `blast_radius_loc`) | Log exact JSON `judge` breakdown to `v1_5_friction_log.jsonl`; ensure `builder` adds minimal net-new `--regression-test` and removes non-essential LOC if `audit_loop < 3`, else abort. |
| `300s` stage freshness resets UI avatar to `idle` mid-phase | Do NOT patch `v1.5.0`; log `stage_ttl` event with elapsed seconds in `v1_5_friction_log.jsonl` and re-emit `bcb stage` at next step. |
| Dirty `main` blocks `bcb submit` (`exit 2`, `dirty_main_tree`) | Inspect `git status --short`; if sprint accidentally touched `main`, revert `main` file (`git checkout --`) only if unintentional stray artifact, log `other` friction event, never force-bypass. |
| Leftover locked worktree on abort or failure | Run `git -C <TARGET_REPO> worktree remove -f -f <WT>` and `git branch -D <branch>` after capturing diff to `.bcb/sprint/<sprint-id>/aborted-diff.patch` so `main` stays pristine. |
| **Abort Criteria** | **STOP sprint immediately** if: (a) `spec_loop > 2` with open `P0` spec defects, (b) `audit_loop == 3` with unresolved `Critical`/`High` findings or failing tests, (c) `bcb submit` fails `Gate 2A` G4 immutability (`exit 2`) twice, or (d) any unintended write occurs on `main` outside `.bots/`/`.bcb/`. On abort: preserve `.bcb/sprint/<sprint-id>/`, set active bot stages to `stuck`/`idle`, remove leftover worktree after saving `aborted-diff.patch`, return `main` to pre-sprint `HEAD`, and report blocker + friction log to user. |

---

### 8. Verification Plan

| Requirement ID | Proof Method | Command / Step | Expected Result |
|---|---|---|---|
| `FR-P10-01` | Git cleanliness check on BCB repo | `git -C /home/ed/Dev/better-call-bot status --short` | Zero modified source/UI/test files across Phases 10A–10C (`?? docs/specs/...` only). |
| `FR-P10-02` | Spec parser + Markdown linter check | Python check calling `load_bot_spec()` and `validate_markdown_note()` on all 6 `.bots/*.md` files | All 6 specs return valid `BotSpec` with `mode == "semi"`, `llm_backend == "ide"`, `enabled is True`. |
| `FR-P10-03` | Dynamic roster artifact inspection | Read `.bcb/sprint/<sprint-id>/00-roster.md` | Lists exact `.bots/*.md` filenames, `role`, `enabled` flag, and assigned pipeline phases. |
| `FR-P10-04` | Sprint artifact completeness check | `ls -la <TARGET_REPO>/.bcb/sprint/<sprint-id>/` | `01-research.md`, `02-plan.md`, `03-validation.md`, `04-build-r1.md`, `05-audit-r*.md`, `06-test-r*.md` present and non-empty. |
| `FR-P10-05` | Spec validation gate assertion | Inspect `03-validation.md` vs worktree creation timestamp | No `bcb worktree` timestamp precedes clean `03-validation.md` sign-off (`0` open `P0` defects). |
| `FR-P10-06` | Single-worktree & `main` invariant check | `git -C <TARGET_REPO> status --short` + `ls <TARGET_REPO>/.bcb/worktrees` + Gate 2A output | Exactly 1 worktree used during sprint; `main` clean outside `.bots/`/`.bcb/`; G4 immutability passes. |
| `FR-P10-07` | Bounded loop trace check | Compare `05-audit-r*.md` / `06-test-r*.md` counts (`<= 3`) against final status | Final `05-audit-r<N>.md` has `0` Critical/High/Medium and `06-test-r<N>.md` passes `100%` with `N <= 3`. |
| `FR-P10-08` | Ledger stage telemetry check | Inspect `<TARGET_REPO>/.bcb/bot-ledger.json` & `bcb status --repo <TARGET_REPO> --json` | All participating bots show updated `stage`, `stage_note`, and `stage_updated_at` timestamps. |
| `FR-P10-09` | Gate 2A / 2B CLI proof | Capture stdout of `bcb submit builder ... --json` | JSON shows `"ok": true`, `"s_test": 1`, `"red_to_green_verified": true`, `"rebase_status": "CLEAN"`, `"q_score" >= 0.75`. |
| `FR-P10-10` | Final chat ping completeness check | Verify final response fields | Contains `proposal_id`, `q_score`, touched files, test summary, and Apply + human-test instructions. |
| `FR-P10-11` | Friction JSONL schema validation | Python `json.loads` over every line of `v1_5_friction_log.jsonl` | Every line parses as valid JSON with all 11 required schema keys (`<= 4,096 B`/line). |
| `FR-P10-12` | Field Study Report lint & traceability check | Run `validate_markdown_note()` on `docs/specs/V1_5_FIELD_STUDY_REPORT.md` | Linter exits `0`; every `v1.6.0` candidate links to observed Phase 10B telemetry or pre-existing verified note. |

---

### 9. Bottlenecks & Trade-offs
1. **IDE-Orchestrated Shared Worktree vs. Per-Bot `auto` Worktree Branches:** Sharing `builder`'s single unmerged worktree across `builder -> auditor -> tester` lets all 3 roles collaborate cleanly on `v1.5.0` without committing half-baked code to `main`, at the cost of requiring IDE coordination instead of autonomous background daemons. *Mitigation:* Record exact handoff friction in `v1_5_friction_log.jsonl` to inform whether `v1.6.0` needs a native `sprint_worktree` primitive.
2. **Per-Bot Cooldown (`>= 60s`) Inside Audit Remediation Loops:** Tight `builder -> audit -> fix` loops could hit `cooldown_active` if `builder` triggers two ledger-recorded submissions back to back. *Mitigation:* `builder` does NOT call `bcb submit` until `auditor` and `tester` both sign off inside the shared worktree, so `bcb submit` runs once per clean build rather than on every intermediate loop iteration.
3. **`300s` Un-Leased Stage Freshness Timeout vs. Deep Analysis Steps:** Because `v1.5.0` resets un-leased IDE bot stages to `idle` after `300s`, long `research`/`audit` passes can visually "disappear" from active Workshop stations. *Mitigation:* Emit `bcb stage` updates at sub-step transitions and explicitly log any `300s` UI timeout observed for `v1.6.0` evaluation.

---

### Open Questions (Required Before Phase 10A)
1. **Target Workspace:** Should we run Phases 10A–10B inside **`/home/ed/Dev/flappy-3d-sandbox`** (building a new feature on the 3D Flappy Bird game alongside its existing bots) OR inside a **brand-new repository** (please name the folder path)?
2. **Target Feature / App to Build:** What specific app or feature do you want `project-manager` + the agile team to research, plan, validate, build, audit, test, and deliver?
3. **Orchestration Trigger Surface:** Should **`project-manager` run directly from this Antigravity chat** (where every `bcb stage` update still animates Workshop live every `2.5s`), OR do you prefer launching it by clicking **Summon in New Chat** on `project-manager` in the BCB UI?
