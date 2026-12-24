# Phase 13 (`v1.8.0`) Specification — Departments, Parallel Squads, Model Delegation, Bot Factory & Opt-In Cloud Intelligence

**Status:** Draft Specification for Owner Review (targets `feat/v1.8.0` atop `feat/v1.7.0` @ `40f4c3b`)
**Evidence Sources:** Live `sprint-iso-dungeon-01` field run on `v1.7.0` (`builder-d37427eb`, `Q=0.9458`, `26/26` tests), `v1.7.0` Cycle 2 audit log, and Owner architectural decisions.
**Hard Invariants Preserved:** Exact `7`-tool MCP lock (`open_bcb_dashboard` + `6` `APP_ONLY`), exact `5`-key `ui_state`, `$0.00/mo` offline default baseline, G4 test immutability locked by default, zero secrets in `.bots/*.md` / `.bcb/config.yaml` / UI, `dashboard.html <= 480 KiB` soft / `500 KiB` hard cap.

---

## 1. Assumptions

- Base branch is `feat/v1.7.0` (`40f4c3b`), with `359/359` Python tests and `13/13` UI tests passing and `src/better_call_bot/static/dashboard.html` at `338.81 KiB` (`141.19 KiB` headroom under the `480 KiB` soft cap).
- Existing Workshop geometry (`ui/src/workshop/geometry.ts`, `ui/src/workshop/router.ts`) already supports `8` deterministic collision-ring slots (`slotIndex: 0..7`) per station; no station coordinate redesign is required to seat `2–3` concurrent workers at a station.
- Existing repositories have `.bots/*.md` files without a `department:` field and `.bcb/sprint.json` `version: 1` files without `active_bots`; backward-compatible read/migration without manual user edits is mandatory.
- Exact per-worker Antigravity model pinning (`gemini-4-neon-high`, `gemini-4-hydrogen-high`) executes natively when running through `/swarm` (`swarm{action:"add", model:"..."}`) or `local_http`/`official_api`; inside a non-`/swarm` solo chat, `invoke_subagent` only accepts coarse tiers (`inherit | flash_lite | flash | pro`) and must fall back cleanly while displaying the configured model.
- Public BCB users may have zero API keys and zero outbound network access; all cloud features (`gemini-decision-1`, `gemini-embedding-2`) MUST stay disabled by default and degrade deterministically to local logic when disabled, unconfigured, or unreachable.
- `tests/test_phase8_command_center_swarm.py` enforces `validate_markdown_note` (`MODEL_RE`) on `skills/better-call-bot/SKILL.md` (and prose digests/notes), whereas `.bots/*.md` `model_name:` frontmatter and `.bcb/config.yaml` structured keys are explicitly exempted (`spec.py:854`).

---

## 2. Context & Scope

- **Problem:** Live `v1.7.0` testing revealed three bottlenecks: (1) sprints are strictly linear (`1` active `current_bot` at a time), making both wall-clock execution slower and the Workshop canvas mostly idle; (2) flat `.bots/*.md` lists do not scale cleanly once task-specific specialists (`ui-designer`, `game-designer`, lens auditors) are added, and read-only sprint bots linger on the Ready Shelf for `60 s` after `sprint complete`; (3) Fleet Settings uses a raw text box for `model_name` instead of Antigravity Gemini presets, and users with `10+` workspaces have no opt-in cross-project memory or smart PM triage/visual QA gate.
- **Outcome:** BCB `v1.8.0` runs multi-bot **Parallel Department Squads** (`command`, `research`, `build`, `audit`) up to `3` concurrent workers per department with disjoint file-ownership locks, defaults role-appropriate Antigravity Gemini models (`gemini-4-neon-high` for PM/Planner/Tester; `gemini-4-hydrogen-high` for all other & newly created bots) via a Fleet UI dropdown, adds a Guided (`/grill-me`) / Full-Auto **Specialist Bot Factory**, fixes all `3` `v1.7.0` polish findings, and provides strictly opt-in `gemini-decision-1` + `gemini-embedding-2` integrations while keeping the default runtime at `$0.00/mo` offline.

### In-Scope
- `v1.7.0` field fixes: instant Waiting-Couch settlement on `sprint complete/abort --auto-stage`, terminal `COMPLETE`/`ABORT` sprint history phase label, green History badge for `outcome: "bundled"`.
- Departments (`department: command | research | build | audit`) in `spec.py`, `actions.py`, `ui/src/app.ts` Fleet badges/filter pills, and auto-inference for legacy `.bots/*.md`.
- Parallel Sprint Squads (`sprint.json` v2 with `active_department` + `active_bots[]` + `owns[]`), `bcb sprint fanout` and `bcb sprint checkin` CLI commands with `--auto-stage` and disjoint file-ownership conflict enforcement for `BUILD`.
- 3-way `/loop-audit` lens squad templates (`logic-auditor`, `security-auditor`, `ux-qa-auditor`) and 3-way `RESEARCH` fan-out convention.
- Role-based default `model_name` delegation (`gemini-4-neon-high` vs `gemini-4-hydrogen-high`) + Fleet Configure & Workspace Settings UI Gemini model selector dropdown (with `Custom / Local model...` fallback).
- Specialist Bot Factory (`bcb bot create` CLI + `/bcb` Guided `/grill-me` and Full-Auto modes).
- Opt-in `intelligence.decision` (`gemini-decision-1`, default `enabled: false`) for PM squad routing, Morning Review proposal ranking, and visual screenshot QA gate (`bcb judge --screenshot` / Gate 2B visual hook).
- Opt-in `intelligence.memory` (`gemini-embedding-2`, default `enabled: false`) for cross-workspace semantic & visual memory index (`bcb memory index`, `bcb memory query`) across registered projects.
- `1.8.0` cross-file version parity and `SKILL.md` updates (preserving `MODEL_RE` compliance in `SKILL.md` prose).

### Out-of-Scope
- Adding an 8th MCP tool or 6th `ui_state` key (hard-locked at `7` tools / `5` keys).
- Storing any API keys, tokens, or OAuth credentials inside `.bots/*.md`, `.bcb/config.yaml`, SQLite, or browser DOM.
- Mandatory cloud SDK dependencies (`google-genai`, `torch`, `faiss`) in base `pyproject.toml`; opt-in cloud calls use stdlib `urllib.request` HTTPS JSON + stdlib `sqlite3` (zero new mandatory PyPI deps).
- Allowing `2+` parallel `BUILD` bots to write to the *same* file simultaneously (explicitly prevented by disjoint `owns[]` enforcement).
- Automatic pushing to `main`, `master`, or `trunk`.

---

## 3. Flows (Happy Path + Alternate & Failure Branches)

### Flow A — Parallel Department Sprint (`Research -> Build -> Audit -> Morning Review`)
1. Coordinator initializes sprint: `bcb sprint init <id> --repo . --goal "<goal>" --max-loops 3 --auto-stage --json` (`project-manager` moves to `pulling_inbox`).
2. **Research Fan-Out (parallel, read-only):** Coordinator runs `bcb sprint fanout <id> --repo . --phase RESEARCH --department research --bots codebase-scout,memory-scout,spec-researcher --auto-stage --json`.
   - All `3` bots enter `pulling_inbox` simultaneously and occupy slots `0, 1, 2` at the Workshop Inbox Bench.
   - *Branch (memory disabled):* `memory-scout` runs local git/Obsidian grep or is omitted (`2` bots fan out); zero API calls.
   - *Branch (> `max_parallel` bots requested):* CLI fails closed with `SprintError(code="parallel_cap_exceeded")` (exit `2`), leaving state unchanged.
3. As each research bot finishes, it checks in: `bcb sprint checkin <id> --repo . --bot <name> --note "<summary>" --auto-stage --json` -> bot returns immediately to `idle` (read-only) and removes itself from `active_bots[]`.
4. **Plan & File Partition:** `planner` (`gemini-4-neon-high`) defines disjoint file ownership partitions (`owns[]`) for the Build squad.
5. **Build Fan-Out (parallel, disjoint write locks):** Coordinator provisions one shared worktree (`bcb worktree builder --repo . --json`), attaches it, and dispatches:
   `bcb sprint fanout <id> --repo . --phase BUILD --department build --bot-owns "core-builder=src/sim/**" --bot-owns "ui-builder=src/app/**,*.html" --bot-owns "test-builder=tests/new_*.test.mjs" --auto-stage --json`.
   - All `3` builders enter `worktree` simultaneously at Workshop Work Terminal slots `0, 1, 2`.
   - *Failure Branch (overlapping `owns[]` globs/paths, e.g., two bots both claim `src/app.js` or `src/**`):* CLI fails closed with `SprintError(code="ownership_conflict")` naming both bots and the overlapping pattern; zero files written, zero ledger mutation.
   - *Alternate Branch (small 1-file task):* Coordinator runs standard single-bot `attach-worktree` / `handoff` (`v1.7.0` flow remains 100% supported).
6. **Audit Fan-Out (parallel across `/loop-audit` 10 lenses):** Once builders check in, Coordinator dispatches `3` read-only auditors:
   `bcb sprint fanout <id> --repo . --phase AUDIT --department audit --bots logic-auditor,security-auditor,ux-qa-auditor --auto-stage --json`.
   - All `3` move to `scoring` at Workshop Judge Desk slots `0, 1, 2`.
   - *Branch (findings >= Medium):* Coordinator hands off `AUDIT -> BUILD` (`audit_loop += 1`, bounded by `max_audit_loops=3`); if `audit_loop >= max_audit_loops`, CLI rejects with `SprintError(code="audit_loop_cap")`.
7. **Submit & Clean Settlement:** Lead builder runs `bcb submit ...` -> Morning Review bundle created -> Coordinator runs `bcb sprint complete <id> --repo . --proposal-id <pid> --auto-stage --json`.
   - `.bcb/sprint.json` records `status="completed"`, `proposal_id=<pid>`, and appends one terminal `phase: "COMPLETE"` history row.
   - All read-only sprint participants (`command`, `research`, `audit` with `0` pending proposals) settle immediately to `stage: "idle"` (Waiting Couch); only the proposal-owning `builder` stays at `stage: "ready"` (Ready Shelf).

### Flow B — Specialist Bot Factory (`Guided /grill-me` vs `Full-Auto`)
1. User or PM detects a missing specialist (e.g., `ui-designer`, `game-designer`, `perf-tuner`).
2. **Branch 1 (Guided Mode):** `/bcb` asks `3` targeted questions via `ask_question` (role/department, owned file scope & forbidden paths, acceptance rules & mode) -> executes `bcb bot create <name> --repo . --department <dept> --role <role> --goal "<goal>" --instructions "<rules>" --json`.
3. **Branch 2 (Full-Auto Mode):** `/bcb` (or opt-in `gemini-decision-1` PM router) infers `<name>`, `<department>`, `<goal>`, and `<instructions>` directly from the prompt and executes `bcb bot create ... --json`.
4. `bcb bot create` defaults `model_name` via role delegation (`gemini-4-neon-high` for PM/Planner/Tester; `gemini-4-hydrogen-high` for all other bots), validates through `spec.load_bot_spec`, rejects overwrite unless `--force` (archiving prior spec to `.bcb/spec-history/old/` first — zero deletes), and returns the created spec path + SHA-256.
   - *Failure Branch (invalid name, secret in text, forbidden `write_worktree_file` in `semi` mode, or `MODEL_RE` violation in prose):* Fails closed before writing `.bots/<name>.md` (exit `2`).

### Flow C — Opt-In Cloud Intelligence (`gemini-decision-1` & `gemini-embedding-2`)
1. **Default State (`enabled: false`):** Both modules are bypassed with `0` network calls and `0 ms` overhead.
2. **Opt-In Decision Router (`intelligence.decision.enabled: true`):**
   - Reads API key strictly from host env `BCB_GEMINI_API_KEY`.
   - Calls `https://generativelanguage.googleapis.com/v1beta/models/gemini-decision-1:generateContent` (timeout `8 s`, `1` retry on `429`/`5xx`) with structured binary/choice/score questions for: (a) PM department & squad selection, (b) Morning Review proposal priority ranking, or (c) screenshot visual QA checklist (overlap/clipping/contrast/blank screen).
   - *Failure Branch (missing key, HTTP error, timeout, malformed response):* Logs structured warning (`decision_fallback`), emits `claim_boundary: "local_fallback"`, and continues seamlessly with deterministic local scoring/routing. Never blocks a sprint or crashes Morning Review.
3. **Opt-In Cross-Project Memory (`intelligence.memory.enabled: true`):**
   - `bcb memory index --all-repos` indexes sanitized project snapshots, verified proposal summaries (`summary.md`), and optional reference screenshots into a local SQLite index (`~/.config/better-call-bot/memory-index.sqlite`, `0600` perms) using `gemini-embedding-2` (`outputDimensionality: 768` MRL default to minimize disk & RAM).
   - `bcb memory query "<query>" --top-k 5 [--image <png>] --json` returns top cross-project matches with `repo`, `kind`, `path`, `score`, and `excerpt` (redacted via `linter.redact_secrets`).
   - *Failure Branch (missing key, network outage, corrupt/missing index):* Returns `{"ok": true, "mode": "lexical_fallback", "results": [...]}` using SQLite FTS5 / keyword overlap over locally cached text entries (never fails the caller).

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| **FR-P13-01** | **P0** | `bcb sprint complete --auto-stage` and `bcb sprint abort --auto-stage` MUST immediately transition all sprint participant bots with `0` pending proposals (excluding `STUCK`/`ERROR` bots) to `stage: "idle"` in `.bcb/bot-ledger.json`, keeping only proposal-owning bots at `stage: "ready"`. | After `complete --proposal-id <pid> --auto-stage`, `project-manager`, `researcher`, `planner`, `auditor`, and `tester` all have `stage == "idle"` immediately (`0 s` wait), while `builder` remains `stage == "ready"`. |
| **FR-P13-02** | **P1** | `sprint.finish_sprint` MUST record terminal history entries with `phase: "COMPLETE"` (for `completed`) or `phase: "ABORT"` (for `aborted`) instead of appending a duplicate `"SUBMIT"` row. | `sprint.json` history ends with a single `"COMPLETE"` (or `"ABORT"`) entry; prior `"SUBMIT"` entry is preserved without duplication. |
| **FR-P13-03** | **P1** | `ui/src/app.ts:renderHistory()` MUST classify `outcome === "bundled"` as a positive/success outcome (`bcb-history-ok` + `bcb-badge-success`). | History tab renders `submit_allow_test_edit` (`outcome: "bundled"`) with green success badge in unit test & live Chrome. |
| **FR-P13-04** | **P0** | `spec.BotSpec` MUST support optional `department: str` validated against `VALID_DEPARTMENTS = ("command", "research", "build", "audit")`, auto-inferring department from `name`/`role` when omitted, and enforcing that `research` and `audit` bots MUST NOT declare `write_worktree_file`. | Legacy `.bots/*.md` without `department:` loads with deterministic inferred department; manifest with `department: audit` + `write_worktree_file` raises `BotSpecError`. |
| **FR-P13-05** | **P0** | `sprint.py` MUST upgrade `.bcb/sprint.json` to `version: 2` (reading `version: 1` seamlessly) adding `active_department: str \| None`, `active_bots: list[ActiveBotSlot]` (`bot`, `department`, `phase`, `stage`, `owns`, `started_at`), and `max_parallel: int` (default `3`, range `1..6`) while keeping `current_bot` synced to the lead bot. | Existing `v1` `sprint.json` parses cleanly with `active_bots=[]`; `v2` serializes and reloads round-trip cleanly with all fields validated. |
| **FR-P13-06** | **P0** | `cli.py` and `sprint.py` MUST provide `bcb sprint fanout` and `bcb sprint checkin` with `--auto-stage`, rejecting `> max_parallel` concurrent bots (`parallel_cap_exceeded`) and rejecting overlapping `owns[]` path patterns across concurrent `BUILD` bots (`ownership_conflict`) before mutating disk state. | Fanning out `3` `AUDIT` bots stages all `3` concurrently in `.bcb/bot-ledger.json`; fanning out `2` `BUILD` bots with overlapping `src/**` vs `src/a.py` fails closed (exit `2`) with `0` disk writes; `checkin` settles each bot individually. |
| **FR-P13-07** | **P1** | Fleet UI (`ui/src/app.ts`) MUST display each bot's department badge and provide department filter pills (`All`, `Command`, `Research`, `Build`, `Audit`), and Workshop Sprint Strip MUST display `active_bots.length` concurrent workers (e.g., `AUDIT · 3 active`) without adding an 8th MCP tool or exceeding `dashboard.html <= 480 KiB`. | Fleet filters accurately by department; Workshop seats `3` concurrent active bots across slots `0..2` with `0` overlap and `0` console errors; `dashboard.html <= 480 KiB`. |
| **FR-P13-08** | **P0** | BCB's single source of truth (`spec.default_model_for_bot(name, role)`) MUST delegate `gemini-4-neon-high` for `project-manager`, `planner`, `tester`, and `game-tester`, and `gemini-4-hydrogen-high` for all other bots and all newly created bots (`init`, `init_repo`, `bot create`, UI `+ Add Bot`), while allowing explicit `model_name` overrides. | Fresh `bcb init`, `init_repo`, `bcb bot create ui-designer`, and `+ Add Bot` produce exact delegated `model_name` values; user override always wins. |
| **FR-P13-09** | **P0** | Fleet Configure / `+ Add Bot` and Workspace Settings (`model_tier_map`) in `ui/src/app.ts` MUST replace raw text-only model inputs with a preset dropdown (`gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh`, `gemini-4-neon-high`, `gemini-4-carbon-high`, `gemini-decision-1`, plus `Custom / Local model...` revealing a validated free-text input). | Selecting a preset or typing a custom local model round-trips through `app_preview_action` -> `app_confirm_action` -> `.bots/<name>.md` / `.bcb/config.yaml` with `0` `innerHTML`. |
| **FR-P13-10** | **P1** | `bcb bot create <name>` MUST scaffold validated `.bots/<name>.md` files (with `--department`, `--role`, `--mode`, `--goal`, `--instructions`, `--model-name`, `--force` zero-delete archive to `.bcb/spec-history/old/`), and `/bcb` skill MUST document both Guided (`/grill-me`) and Full-Auto Specialist Bot Factory workflows plus 3-way `/loop-audit` squad templates. | `bcb bot create ui-designer --repo . --department build --goal "..." --json` creates a valid manifest with `model_name: gemini-4-hydrogen-high`; re-running without `--force` fails closed; with `--force` archives prior file to `old/`. |
| **FR-P13-11** | **P1** | BCB MUST support strictly opt-in `intelligence.decision` (`enabled: false` default, `model: "gemini-decision-1"`, env `BCB_GEMINI_API_KEY`) exposing `bcb decide` (PM department/squad routing, Morning Review proposal ranking, and optional `--screenshot <png>` visual QA check) with fail-open local fallback on disabled/missing-key/error/timeout. | With `enabled: false`, `0` outbound HTTP calls occur. With `enabled: true` and mocked HTTPS responder, `bcb decide` returns structured JSON decisions (`department`, `squad`, `visual_issues[]`, `ranking[]`); on HTTP `500`/timeout, returns `claim_boundary: "local_fallback"` and exit `0`. |
| **FR-P13-12** | **P2** | BCB MUST support strictly opt-in `intelligence.memory` (`enabled: false` default, `model: "gemini-embedding-2"`, `dimensions: 768`, SQLite index `~/.config/better-call-bot/memory-index.sqlite` `0600`) exposing `bcb memory index` and `bcb memory query` across registered workspaces, with secret redaction before indexing and lexical SQLite FTS5 fallback when offline. | With `enabled: false`, `0` network calls occur. Indexed secrets are redacted before storage; `bcb memory query` returns ranked cross-repo matches (vector when enabled + online, lexical fallback when offline) with `0600` file permissions. |
| **FR-P13-13** | **P0** | Version MUST be synced to `1.8.0` across `pyproject.toml`, `src/better_call_bot/__init__.py`, `plugin/better-call-bot/plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, and `src/better_call_bot/static/dashboard.html`; `skills/better-call-bot/SKILL.md` and `skills/bcb/SKILL.md` MUST pass `validate_markdown_note` (`0` `.gemini`, `0` `MODEL_RE` prose matches). | `bcb --version` prints `bcb 1.8.0`; `uv lock --check`, `npm --prefix ui run typecheck`, `node ui/build.mjs --check`, `npm --prefix ui run test`, and `uv run pytest -q` all pass `100%`. |

---

## 5. Technical Contracts

### 5.1 Data Model & Schemas

#### A. `.bots/<name>.md` Frontmatter Additions (`spec.py`)
```yaml
name: ui-designer
role: custom
department: build             # NEW optional: command | research | build | audit
mode: semi
model_tier: tier_2_balanced
model_name: gemini-4-hydrogen-high  # Delegated default (exempt from prose MODEL_RE)
llm_backend: ide
```
**Department Auto-Inference Table (when `department:` omitted):**
| Match Condition | Inferred `department` |
|---|---|
| `name in {"project-manager", "planner"}` | `command` |
| `role == "project_researcher"` or `"research"` / `"scout"` in `name` | `research` |
| `role == "security_hunter"` or `"audit"` / `"test"` / `"qa"` / `"review"` in `name` | `audit` |
| All other roles (`bug_hunter`, `recursive_improver`, `custom`) | `build` |

**Default `model_name` Delegation Table (`spec.default_model_for_bot`):**
| Bot Name / Role | Default `model_name` |
|---|---|
| `name in {"project-manager", "planner", "tester", "game-tester"}` | `gemini-4-neon-high` |
| All other bots & newly created specialist bots | `gemini-4-hydrogen-high` |

#### B. `.bcb/sprint.json` Schema (`version: 2`, backward-compatible with `version: 1`)
```json
{
  "version": 2,
  "sprint_id": "sprint-iso-dungeon-01",
  "status": "active",
  "goal": "...",
  "phase": "AUDIT",
  "current_bot": "logic-auditor",
  "active_department": "audit",
  "max_parallel": 3,
  "active_bots": [
    {
      "bot": "logic-auditor",
      "department": "audit",
      "phase": "AUDIT",
      "stage": "scoring",
      "owns": [],
      "started_at": "2026-12-06T12:00:00Z"
    }
  ],
  "participants": ["project-manager", "researcher", "planner", "builder", "logic-auditor"],
  "shared_worktree": ".bcb/worktrees/ide-builder-...",
  "shared_branch": "bot/custom/builder-...",
  "proposal_id": null,
  "audit_loop": 0,
  "max_audit_loops": 3,
  "audit_seen_in_cycle": true,
  "started_at": "2026-12-06T12:00:00Z",
  "updated_at": "2026-12-06T12:00:00Z",
  "history": [
    { "ts": "...", "phase": "COMPLETE", "bot": "builder", "note": "..." }
  ]
}
```

#### C. `.bcb/config.yaml` Optional `intelligence:` Block (`spec.RepoConfig`)
```yaml
intelligence:
  decision:
    enabled: false                    # Strictly opt-in (default false)
    model: gemini-decision-1          # Validated via validate_model_id
    api_key_env: BCB_GEMINI_API_KEY   # Env var NAME only; raw secrets rejected
    timeout_seconds: 8.0              # Clamped [2.0, 20.0]
    visual_qa_enabled: false          # Opt-in screenshot QA check
  memory:
    enabled: false                    # Strictly opt-in (default false)
    model: gemini-embedding-2         # Validated via validate_model_id
    api_key_env: BCB_GEMINI_API_KEY   # Env var NAME only
    dimensions: 768                   # Allowed: 256 | 768 | 1536 | 3072
    index_path: null                  # Defaults to ~/.config/better-call-bot/memory-index.sqlite
```

### 5.2 CLI & Internal Interfaces

| Command / Function | Arguments / Signature | Exit / Return Contract |
|---|---|---|
| `bcb sprint fanout <sprint_id>` | `--repo . --phase <P> --department <D> (--bots a,b,c \| --bot-owns "a=p1,p2" ...) [--note "..."] [--auto-stage] [--json]` | Exit `0`: `{ok, sprint_state, fanned_out[], auto_staged}`. Exit `2`: `SprintError` (`parallel_cap_exceeded`, `ownership_conflict`, `invalid_department`, `invalid_bot`). |
| `bcb sprint checkin <sprint_id>` | `--repo . --bot <name> [--note "..."] [--auto-stage] [--json]` | Exit `0`: `{ok, sprint_state, remaining_active_bots, auto_staged}`. Removes `<name>` from `active_bots[]`; settles read-only bot -> `idle`, build bot -> `ready`. |
| `bcb bot create <name>` | `--repo . --department <D> [--role custom] [--mode semi] [--model-name <id>] --goal "..." [--instructions "..."] [--force] [--json]` | Exit `0`: `{ok, bot_name, department, model_name, path, manifest_sha256, archived_path}`. Exit `2`: validation/overwrite error. |
| `bcb decide` | `--repo . --kind (route\|rank\|visual) [--prompt "..."] [--screenshot <png>] [--json]` | Exit `0`: `{ok, claim_boundary: "gemini_decision_1"\|"local_fallback", decision: {...}}`. Never fails sprint on network outage. |
| `bcb memory index` | `[--repo . \| --all-repos] [--include-screenshots] [--json]` | Exit `0`: `{ok, mode: "embedding"\|"lexical_only", indexed_count, skipped_count, index_path}`. |
| `bcb memory query <text>` | `[--image <png>] [--top-k 5] [--repo-filter <slug>] [--json]` | Exit `0`: `{ok, mode: "vector"\|"lexical_fallback", results: [{repo, kind, path, score, excerpt}]}`. |
| `sprint.check_ownership_disjoint(bot_owns)` | `dict[str, tuple[str, ...]] -> None` | Pure deterministic glob/prefix intersection check; raises `SprintError(code="ownership_conflict")` if any two `BUILD` bots can match a common path. |

### 5.3 State Transitions & Strict Lock Order
- **Sprint Phases:** `INIT -> RESEARCH -> PLAN -> BUILD <-> AUDIT -> TEST -> SUBMIT -> COMPLETE | ABORT`.
- **Single-Bot vs Squad Rules:**
  - `fanout` populates `active_bots[]` (`1..max_parallel`), updates `active_department`, records every bot in `participants[]`, and sets `current_bot = active_bots[0].bot`.
  - `handoff` clears prior `active_bots[]` (settling outgoing non-stuck bots) and sets a single-bot `active_bots = [slot]`.
  - `checkin` removes the checking-in bot from `active_bots[]`; when `active_bots` empties on a read-only phase, all checked-in bots are already `idle`.
  - `complete` / `abort` clears `active_bots[]`, writes terminal phase `COMPLETE` / `ABORT`, and settles all non-proposal `participants[]` to `idle` (never touching `STUCK`/`ERROR` bots).
- **Strict Lock Order (Deadlock-Free):** Always acquire -> mutate -> release `.bcb/sprint.json` lock **BEFORE** acquiring `.bcb/bot-ledger.json` lock. Zero nested locks across files. Memory SQLite uses its own short transaction (`WAL` mode, `busy_timeout=5000 ms`) strictly outside sprint/ledger locks.

---

## 6. Non-Functional Requirements

| Category | Quantified Requirement |
|---|---|
| **Offline Baseline Cost** | `0` outbound HTTP requests and `$0.00/mo` API spend when `intelligence.decision.enabled == false` and `intelligence.memory.enabled == false` (default). |
| **CLI Latency (Local)** | `bcb sprint fanout`, `checkin`, `complete`, and `bcb bot create` MUST complete in `<= 250 ms` p95 on local SSD. |
| **Cloud Call Bounds** | `gemini-decision-1` timeout `<= 8.0 s` (`max_retries = 1`, payload `<= 256 KiB` text + `<= 2 MiB` PNG); `gemini-embedding-2` timeout `<= 10.0 s` (`batch_size <= 16`). |
| **Concurrency Cap** | Default `max_parallel = 3`, hard maximum `6` concurrent bots per department; `<= 8` station slots in Workshop (`geometry.ts`). |
| **Bundle & MCP Locks** | `src/better_call_bot/static/dashboard.html <= 480 KiB` soft (`491,520 B`), `<= 500 KiB` hard (`512,000 B`); MCP tools `== 7`; `ui_state` keys `== 5`. |
| **Security & Secrets** | Zero raw secrets in `.bots/*.md`, `.bcb/config.yaml`, SQLite memory index, or UI (`linter.scan_secrets` + `redact_secrets` enforced before every write); outbound cloud endpoints pinned strictly to `https://generativelanguage.googleapis.com/v1beta/models/...` (fail-closed SSRF guard); `memory-index.sqlite` created with `0o600` permissions; zero `innerHTML`/`outerHTML`/`eval` in `ui/src/`. |
| **UI Responsiveness** | Department filter switch renders in `<= 16 ms`; Workshop renders `3–6` concurrent active workers with `0` console errors, `0` page errors, and `0` `overflowX` at `390px` and `1280px` viewports. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Handling |
|---|---|
| Two parallel `BUILD` bots declare overlapping `owns[]` paths (e.g., `src/**` and `src/sim.js`) | `check_ownership_disjoint` rejects `bcb sprint fanout` with exit `2` (`ownership_conflict`) BEFORE touching `.bcb/sprint.json` or `.bcb/bot-ledger.json`. |
| A worker crashes mid-fanout without running `bcb sprint checkin` | Existing `300 s` transient-stage auto-heal in `actions.py` moves stale bots to `idle`; Coordinator can run `bcb sprint checkin --bot <name>` or `bcb sprint abort --auto-stage` to settle cleanly. |
| `gemini-decision-1` or `gemini-embedding-2` returns HTTP `429`/`5xx`, times out (`> 8 s`), or `BCB_GEMINI_API_KEY` is unset | Retries at most `1` time on transient `429`/`5xx` with `0.5 s` backoff, then fails open to deterministic local routing/scoring or SQLite FTS5 lexical search (`claim_boundary: "local_fallback"`). |
| `bcb bot create --force` overwrites an existing `.bots/<name>.md` | Archives existing manifest first to `.bcb/spec-history/old/<name>-<ts>.md` (zero deletes) and rolls back atomically if `spec.load_bot_spec` validation fails. |
| `dashboard.html` grows near `480 KiB` cap after adding department filters + model dropdowns | `node ui/build.mjs --check` fails CI immediately if `> 480 KiB`; roll back verbose inline strings or dedupe CSS helper classes before shipping. |
| **Abort Criteria (STOP build entirely)** | Any test reveals: (1) an 8th MCP tool or 6th `ui_state` key; (2) any outbound network call when `intelligence.*.enabled == false`; (3) any secret written into `.bots/*.md`, `.bcb/config.yaml`, or SQLite; or (4) any regression in existing `359` Python / `13` UI tests. Stop immediately and revert to `feat/v1.7.0` (`40f4c3b`) before re-scoping. |

---

## 8. Verification Plan

| Req ID | Proof Method | Command / Step | Expected Result |
|---|---|---|---|
| **FR-P13-01** | Pytest unit + integration | `uv run pytest tests/test_phase13_v1_8.py -k complete_settles_readonly` | Read-only sprint participants transition to `idle` immediately on `complete --auto-stage`; `builder` stays `ready`; `STUCK` untouched. |
| **FR-P13-02** | Pytest unit | `uv run pytest tests/test_phase13_v1_8.py -k terminal_complete_phase` | `sprint.json` ends with single `phase == "COMPLETE"` / `"ABORT"` row, `0` duplicate `SUBMIT`. |
| **FR-P13-03** | UI unit test + Chrome E2E | `npm --prefix ui run test` + headless Chrome History check | `outcome: "bundled"` renders `.bcb-history-ok` and `.bcb-badge-success`. |
| **FR-P13-04** | Pytest unit | `uv run pytest tests/test_phase13_v1_8.py -k department_validation` | Auto-inference works on legacy manifests; `audit`/`research` + `write_worktree_file` fails closed. |
| **FR-P13-05** | Pytest unit | `uv run pytest tests/test_phase13_v1_8.py -k sprint_v2_migration` | `v1` `sprint.json` loads cleanly; `v2` round-trips `active_bots[]`, `active_department`, `participants[]`. |
| **FR-P13-06** | Pytest CLI integration | `uv run pytest tests/test_phase13_v1_8.py -k fanout_and_checkin` | `3`-bot fanout stages all `3` concurrently; `> max_parallel` fails `exit 2`; overlapping `BUILD` `owns[]` fails `exit 2` with `0` writes. |
| **FR-P13-07** | UI unit + Chrome E2E + bundle check | `npm --prefix ui run test && node ui/build.mjs --check` + Chrome live check | Department filter pills filter cards; `3` concurrent Workshop workers occupy distinct slots `0..2`; `0` errors; `dashboard.html <= 480 KiB`. |
| **FR-P13-08** | Pytest unit | `uv run pytest tests/test_phase13_v1_8.py -k default_model_delegation` | PM/Planner/Tester default to `gemini-4-neon-high`; all other & newly created bots default to `gemini-4-hydrogen-high`. |
| **FR-P13-09** | UI unit + Chrome E2E | `npm --prefix ui run test` + Chrome Configure/Settings preview-confirm | Dropdown lists Gemini presets + `Custom / Local model...`; preview diff & confirm persist exact `model_name` & `model_tier_map`. |
| **FR-P13-10** | Pytest CLI + policy check | `uv run pytest tests/test_phase13_v1_8.py -k bot_create` | Creates valid `.bots/<name>.md`; refuses clobber without `--force`; archives to `old/` with `--force`. |
| **FR-P13-11** | Pytest mocked HTTP + offline guard | `uv run pytest tests/test_phase13_v1_8.py -k decision_router` | `0` HTTP calls when disabled; structured JSON on mocked `200`; `local_fallback` on `500`/timeout/missing key. |
| **FR-P13-12** | Pytest mocked HTTP + secret redaction | `uv run pytest tests/test_phase13_v1_8.py -k cross_project_memory` | Secrets stripped before SQLite write; `0o600` perms; vector ranking online + FTS5 lexical fallback offline. |
| **FR-P13-13** | Full verification gate | `uv lock --check && npm --prefix ui run typecheck && node ui/build.mjs --check && npm --prefix ui run test && uv run pytest -q && bcb --version` | All checks `0` failures, `bcb 1.8.0`, `7` MCP tools, `5` `ui_state` keys, `SKILL.md` `MODEL_RE` clean. |

---

## 9. Bottlenecks & Trade-offs

1. **Disjoint File Ownership (`owns[]`) vs. True Git-Branch Merge per Builder:**
   - *Trade-off:* Giving each parallel `BUILD` bot its own separate git worktree would require automatic 3-way git merging before `bcb submit`, creating fragile merge-conflict failure modes. Sharing ONE worktree with strict disjoint `owns[]` enforcement is simpler, deterministic, and zero-conflict — at the cost of falling back to `1` builder when edits touch the same file.
   - *Mitigation:* Enforce `check_ownership_disjoint` fail-closed at `fanout` time, and let PM fall back cleanly to single-builder mode on tightly coupled 1-file edits.
2. **Solo Chat (`invoke_subagent`) vs. `/swarm` Exact Model Pinning:**
   - *Trade-off:* Antigravity pins exact model IDs (`gemini-4-neon-high`, `gemini-4-hydrogen-high`) natively in `/swarm`, whereas regular chat `invoke_subagent` only exposes `inherit | flash_lite | flash | pro`.
   - *Mitigation:* Store exact `model_name` in `.bots/*.md` everywhere so `/swarm` and HTTP/API runners pin exact models automatically, and document the transparent tier fallback for non-`/swarm` chats.
3. **Zero-Dependency Local Vector Search (`sqlite3` + pure Python cosine) vs. Native Vector DB (`sqlite-vec` / `faiss`):**
   - *Trade-off:* Storing `768`-dim `float32` embeddings in stdlib `sqlite3` (`3 KB/chunk`) and scanning cosine similarity in Python keeps `pyproject.toml` free of heavy native C++ wheels and guarantees instant installs everywhere. Across `10` workspaces (`~2,000–5,000` chunks = `6–15 MB`), a Python/array cosine scan runs in `~15–40 ms` — fast enough without external deps; if a user ever exceeds `50,000` chunks, we can introduce an optional `sqlite-vec` extra later.
