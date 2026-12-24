# Phase 14 (`v1.9.0`) Specification — Sample A Office Floor UI, Bots-Profile & For Review, Standardized Thinking Effort, Skill-Aware PM & Ephemeral Bots, Live Cloud Intelligence & Self-Audit Hardening

**Status:** Finalized Specification Ready for Implementation (targets `feat/v1.9.0` atop `feat/v1.8.1` @ `992cc65`, retaining `.bots/{logic,security,ux-qa}-auditor.md`)
**Evidence Sources:** Owner `v1.8.1` UX playtest, 5 `/grill-me` decisions, approved interactive UI prototype (`Sample A` — [bcb_v1_9_ui_samples.html](file:///home/ed/.gemini/antigravity/brain/7b425c5b-e503-4d31-8234-29c40db1ee4e/bcb_v1_9_ui_samples.html)), live `AQ.` Gemini API verification (`HTTP 200` on `POST /v1beta/decisions` & `gemini-embedding-2`), and live 3-bot self-audit sprint (`sprint-bcb-self-audit-01`: `1` Critical, `19` High, `13` Medium, `4` Low).
**Hard Invariants Preserved:** Exact `7`-tool MCP lock (`open_bcb_dashboard` + `6` `APP_ONLY`), exact `5`-key `ui_state` lock, `$0.00/mo` offline default baseline, G4 test immutability locked by default, zero secrets in `.bots/*.md` / `.bcb/config.yaml` / UI / logs, zero permanent deletes of bot specs (archive to `old/` / `.bots/retired/`), `0.0px` `hitTestWorkshop` geometry parity, and `dashboard.html <= 480 KiB` soft / `500 KiB` hard cap.

---

## 1. Assumptions

- Base branch is `feat/v1.8.1` (`992cc65`) with the 3 retained dogfood manifests (`.bots/logic-auditor.md`, `.bots/security-auditor.md`, `.bots/ux-qa-auditor.md`) alongside the 4 reference manifests (`bug-hunter.md`, `security-hunter.md`, `researcher.md`, `improver.md`, all `enabled: false`). Baseline suite stands at `369/369` pytest, `15/15` UI tests, and `src/better_call_bot/static/dashboard.html` at `378,195 B` (`369.33 KiB`, leaving `110.67 KiB` headroom under the `480 KiB` soft cap).
- Internal `ui_state.active_tab` persists exact internal keys (`"workshop" | "morning_review" | "fleet" | "history"`, defaulting to `"workshop"` on fresh workspaces so **Workshop** opens as the primary Sample A visual hero) for backward compatibility with existing `~/.config/better-call-bot/ui_state.json` files and MCP/CLI callers, while every user-visible UI label displays **`Workshop`**, **`For Review`**, **`Bots-Profile`**, and **`History`**.
- Internal Workshop station identifier `StationId` keeps `"waiting_couch"` in internal payloads/tests for backward compatibility, while every user-visible station label, room legend, and bot standby status renders **`Bot Desks`** (*Idle at own station* / *At Desk*).
- Existing `.bots/*.md` manifests with legacy combined `model_name` suffixes (`gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh`, `gemini-4-neon-high`, `gemini-4-carbon-high`) and/or `model_tier` (`tier_1_local`, `tier_2_balanced`, `tier_3_deep`) MUST parse and map losslessly with zero manual user edits.
- Google AI Studio `AQ.` keys (`53` chars) and legacy `AIza` keys (`39` chars) both authenticate to `generativelanguage.googleapis.com`; `gemini-decision-1` uses `POST https://generativelanguage.googleapis.com/v1beta/decisions` (`createDecision`, `0` output tokens), whereas `gemini-embedding-2` uses `POST https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:embedContent` (`768` dims).
- `pyproject.toml` remains stdlib-only for network/SQLite operations (`urllib.request`, `sqlite3`, `struct`) with zero new mandatory PyPI dependencies; runtime DOM/controller UI tests run via a lightweight Node DOM shim in `ui/test.mjs` adding `0 B` to `dashboard.html`.
- `skills/bcb/SKILL.md`, `skills/better-call-bot/SKILL.md`, `README.md`, and `docs/ARCHITECTURE.md` MUST continue passing `linter.validate_markdown_note` (`0` `.gemini` path literals and `0` banned `MODEL_RE` strings in prose).

---

## 2. Context & Scope

- **Problem:** Owner playtesting of `v1.8.1`, interactive Sample A review, and our live 3-bot self-audit (`sprint-bcb-self-audit-01`) exposed five systemic gaps: (1) UI chrome is still too dense (`Morning Review` and `Fleet` naming, Workshop lacks office walls & individual bot desks, Executive Metrics and details cannot collapse cleanly, Workspace Settings is buried inside Fleet and uses developer jargon like `(Base Name)` without a clear defaults hierarchy or built-in `? Guide`); (2) bots and the PM cannot progressively discover installed/workspace skills or create/retire temporary specialist bots cleanly; (3) `intelligence.decide_action()` hits `:generateContent` (`HTTP 404`) instead of `POST /v1beta/decisions`, misses `GEMINI_API_KEY` fallback, holds SQLite write locks during remote HTTP calls, and lacks Settings live `Test Connection` / `Index Memory` controls; (4) `linter.py` misses `AQ.` keys, `python -m` / `bin/bcb*` wrappers lack `-P`/`--no-sync`/`.venv` checks, `memory.index_path` containment is over-broad, and ToS URL checks miss dot-segments; and (5) sprint/ledger settlement has `STUCK` split-brain and `--auto-stage` edge cases, while tab switching can trap dirty form edits.
- **Outcome:** Better Call Bot `v1.9.0` delivers the approved **Sample A (Workshop-First Hero)** minimalist UI featuring **Architectural Office Partition Walls + 8 Individual Bot Desks**, **Collapsible Executive Metrics**, top-bar **`? Guide`** + **`⚙ Settings`** with explicit 3-tier hierarchy (`Bot-Profile` → `Workspace 1. Defaults` → `Role Fallback`), **`For Review`** + **`Bots-Profile`** (with **`+ Create New Bot`** & **2 Ways to Create a Bot**), **Skill-Aware PM & zero-delete Ephemeral Retirement**, live verified **`POST /v1beta/decisions`** + **`gemini-embedding-2`**, and resolves `100%` of the Critical/High self-audit findings with runtime DOM tests.

### In-Scope
- **Sample A UI Architecture & Naming:** Make **Workshop** the primary hero tab (`Workshop`, `For Review`, `Bots-Profile`, `History`), rename visible `Morning Review` → **`For Review`**, `Fleet` → **`Bots-Profile`**, and `Waiting Couch` → **`Bot Desks`** everywhere, make **Executive Metrics** collapsible (down to a 1-line summary bar), and make secondary panels (Room Guide, Live Feed, Settings sections, Trigger/Advanced options, proposal details, history rows) cleanly collapsible.
- **Office Floorplan Upgrade:** Keep the exact `7` room positions (`Inbox`, `Test Rig`, `Stuck Alarm`, `Work Terminal`, `Judge Desk`, `Ready Shelf`, `Bot Desks`), render cutaway frosted-glass + framed partition walls per room with clear corridor doorways into `(3.0, 3.0)`, and replace the lounge couch with a `2×4` bay of **8 Individual Bot Home Desks** with standby monitor indicators across all 4 themes (`studio`, `skyship`, `island`, `cyber`).
- **Clear Model + Hermes Effort & 3-Tier Defaults Hierarchy:** Purpose-first **AI Model** labels (`Fast & Everyday — Gemini 4 Hydrogen`, `Deep Planning & QA — Gemini 4 Neon`, `Heavyweight / Complex — Gemini 4 Carbon`, `Ultra-Light — Gemini 4 Argon`, `Custom / Local Server...`), standardized **Thinking Effort** (`off=0`, `low=2048`, `mid=8192`, `high=16384`, `xhigh=32768`, `max=65536`) with ceiling auto-clamping, `(Use Workspace Default)` on bot configs, explicit priority notice in `1. Defaults` (`1) Bot-Profile` → `2) Workspace 1. Defaults` → `3) Role Fallback` — Defaults never override explicit bot settings), and plain `Approval Style` / `Minimum Pass Score` controls.
- **Global Top Bar (`? Guide` + `⚙ Settings`) & `Bots-Profile` Creation:** Move **`? Guide`** (4-section collapsible offline user guide covering *2 Ways to Create a Bot*, Hierarchy, Teams/Skills/Auto-Retire, and Office Rooms) and **`⚙ Settings`** (3 collapsible sections) to the global top header bar (mutually exclusive), move **`All roles`** inside **For Review**, keep **`+ Create New Bot`** prominent in **Bots-Profile** with 4 Quick-Start Templates, and enforce unified dirty-drawer guards + focus retention across all tabs.
- **UX/A11y Audit Fixes:** `switchWorkspace` reload of `prevSelected` on missing repo, clear hidden `llm_endpoint` when switching to `ide`, prevent invalid `auto` + read-only template combinations, preserve `data-focus-key` across 2.5s/6s polls & Workshop panels, JS-controlled `?` tooltips (`>= 24×24px`, `"Help for <field>"`, no `.blur()`), roving tablist arrows, `activeWorkers` memo fix, WCAG AA `>= 4.5:1` contrast, and Node DOM runtime tests in `ui/test.mjs`.
- **Skill-Aware PM & Ephemeral Specialist Lifecycle:** `skills.py` progressive discovery + `bcb skills list`, `ephemeral` + `skills[]` on `BotSpec` / `bcb bot create`, and zero-delete `bcb bot retire` / auto-archive to `.bots/retired/` + `retire_bot` audit entries on `sprint complete`/`abort`.
- **Live Cloud Intelligence (`POST /v1beta/decisions` & `gemini-embedding-2`):** Fix endpoint URL & protocol (`0` output tokens), add `BCB_GEMINI_API_KEY -> GEMINI_API_KEY` fallback, wire Settings `Test Connection` + `Index Memory`, add opt-in sprint auto-hooks, compute embeddings outside SQLite locks, add 3-error circuit breaker, prune stale chunks, and enforce `?mode=ro` queries.
- **Security & Sprint Hardening:** `AQ.` / header / JSON / JWT secret redaction in `linter.py` + `actions.py`, `-P` / `PYTHONSAFEPATH=1` & `bin/bcb*` `.venv` / `--no-sync` / 40-hop symlink guards, tight `memory.index_path` containment, ToS URL `posixpath.normpath` normalization, punycode `Host` & socket timeout tightening, unified `STUCK` lock, `sprint_id` settlement preservation, `audit_loop` fix, `submit --digest-file` fix, `bcb review` ledger/audit/`--draft-pr` parity, `O_NOFOLLOW`/pre-read caps, and `mcp_server.py` schema/error tightening.
- **Version `1.9.0` Parity:** `7` manifests/lockfiles + compliant `SKILL.md` updates.

### Out-of-Scope
- Adding an `8th` MCP tool or `6th` `ui_state` key (hard-locked at `7` tools and `5` keys).
- Persisting API keys, tokens, or OAuth credentials in `.bots/*.md`, `.bcb/config.yaml`, SQLite, or browser DOM.
- Adding external cloud SDKs (`google-genai`, `anthropic`, `openai`) or heavy Node browser frameworks to production dependencies.
- Permanently deleting retired `.bots/*.md` files (always archive to `.bots/retired/` with timestamp suffix).
- Auto-pushing any commit directly to `main`, `master`, or `trunk`.

---

## 3. Flows (Happy Path + Alternate & Failure Branches)

### Flow A — 3-Tier Settings Hierarchy, Plain Model Picker & Thinking Effort Clamping
1. Every bot's runtime `(model, thinking_effort)` resolves via strict 3-tier fallback (`spec.resolve_effective_bot_config`):
   - **Priority 1 (Bot-Profile explicit):** Non-empty `model_name` / `thinking_effort` saved in `.bots/<name>.md` (and selected directly in `Bots-Profile → Configure`). Overrides `1. Defaults` and built-in role defaults.
   - **Priority 2 (Workspace `1. Defaults`):** Applied automatically when a bot field is unset (`null` in `.bots/*.md` / **`Use Workspace Default`** in UI) and `.bcb/config.yaml` defines `default_model` / `default_thinking_effort`. Never overwrites Priority 1.
   - **Priority 3 (Built-in BCB Role Fallback):** Used when both Bot-Profile and Workspace Defaults leave a value unset (`gemini-4-neon` + `high` for PM/Planner/Tester; `gemini-4-hydrogen` + `mid` for others).
2. Both `⚙ Settings → 1. Defaults` and `Bots-Profile → Configure / + Create New Bot` show purpose-first model labels (`Fast & Everyday — Gemini 4 Hydrogen`, `Deep Planning & QA — Gemini 4 Neon`, `Heavyweight / Complex — Gemini 4 Carbon`, `Ultra-Light — Gemini 4 Argon`, `Custom / Local Server...`) and the 6-level **Thinking Effort** bar (`Off 0 | Low 2k | Mid 8k | High 16k | XHigh 32k | Max 64k`).
3. *Clamping branch:* Selecting `Max` (`65,536`) on `Gemini 4 Hydrogen` (ceiling `XHigh` `32,768`) keeps the saved preference `"max"`, resolves runtime to `xhigh` (`32,768`), and shows an inline routing pill (`Auto-routed: Max → XHigh (Hydrogen limit: XHigh 32k)`).
4. *Legacy manifest branch:* Reading legacy `.bots/*.md` with `model_name: gemini-4-hydrogen-xhigh` and no `thinking_effort` extracts `(base_model="gemini-4-hydrogen", thinking_effort="xhigh")` losslessly.

### Flow B — 2 Ways to Create a Bot, Skill-Aware PM & Zero-Delete Retirement
1. **Way 1 — Bots-Profile UI (`+ Create New Bot`):** User clicks **`+ Create New Bot`** in **Bots-Profile**, picks a Quick-Start Template (`UI Designer`, `Code Auditor`, `Researcher`, `Bug Fixer`) or fills fields directly (with **`Use Workspace Default`** preselected where appropriate and optional **Temporary Specialist (`ephemeral`)** toggle), previews changes, and confirms. BCB validates `.bots/<name>.md` and assigns the bot its next Home Desk slot (`0..7`) in the Office Workshop.
2. **Way 2 — Antigravity Chat (`/bcb create` / PM Skill Discovery):** User asks `/bcb create a ... bot` or kicks off a sprint. PM runs `bcb skills list --repo . --match "<goal>" --json`:
   - `skills.discover_skills()` scans `./skills` and `./.agents/skills` first, then `~/.agents/skills` and `~/.gemini/config/skills`, reading YAML `name` and `description` frontmatter only (`<= 4 KiB`), with repo skills overriding identical user skill names.
   - Full `SKILL.md` (`<= 32 KiB`, symlink-rejected) loads **only** for matched top skills and attaches to sprint dispatch.
   - If a needed skill lacks an active bot, `bcb bot create <name> --ephemeral --sprint-id <id> --skill <skill-name> ...` creates the specialist.
   - *Collision / Failure branch:* Overwriting a permanent bot (`ephemeral: false`) via `--ephemeral` fails closed (`exit 2`) without touching `.bots/<name>.md`.
3. **Retirement on Sprint End:** When `bcb sprint complete <id>` or `abort` runs with `--auto-stage`, matching `ephemeral: true` sprint bots with `0` pending unapplied proposals move automatically from `.bots/<name>.md` → `.bots/retired/<name>-<ts>.md`, settle stage to `idle`, log `retire_bot` in `.bcb/audit.jsonl`, and leave all permanent bots untouched.

### Flow C — Live Cloud Intelligence (`/v1beta/decisions` & `gemini-embedding-2`) + Settings Probes
1. User toggles **Smart Routing**, **Visual Screenshot QA**, or **Project Memory** ON in **⚙ Settings → 3. Smart Features** and confirms.
2. Key resolver reads `BCB_GEMINI_API_KEY` first, then automatically falls back to `GEMINI_API_KEY` (rejecting `\r`/`\n`/control chars, never exposing keys).
3. In **⚙ Settings → 3. Smart Features**:
   - **Test Connection** calls `app_preview_action(action="test_intelligence")` (`0` disk mutations, live HTTP probe of `POST /v1beta/decisions` and `embedContent`) and displays exact live status (`Connected: Decisions HTTP 200 · Embeddings 768d OK` or exact `fallback_reason`).
   - **Index Memory** calls `app_preview_action(action="index_memory")` → `app_confirm_action` to build `~/.config/better-call-bot/memory-index.sqlite` (`0o600`), computing remote HTTP embeddings outside SQLite write transactions and pruning deleted/archived chunks.
4. When enabled, sprints (`init` / `fanout` / `complete`) automatically pull top-3 relevant memory hints and optional Decisions routing advice fail-open.
   - *Offline / Failure branch:* Unconfigured key, HTTP error, malformed JSON, or `> 8 s` timeout falls back cleanly (`local_fallback` / `lexical_fallback`, `$0`, exit `0`); `3` consecutive embedding errors trip the per-run batch circuit breaker and save remaining chunks lexically.

### Flow D — Sample A Minimalist UI, Office Floorplan, `? Guide`, Dirty-Drawer & Recovery
1. Global top header across all 4 tabs shows only: `Better Call Bot` · `[Workspace Switcher]` · **`? Guide`** · **`⚙ Settings`** · `Refresh` · *(Pop Out)*. Opening **`? Guide`** closes `⚙ Settings` (and vice versa) so top drawers never stack.
2. Directly below sits the **Collapsible Executive Metrics** card (**For Review**, **Bots-Profile**, **Alerts**, **Runs Today**), collapsing cleanly into a 1-line summary bar (`Expand Metrics ▾`).
3. **Sample A Primary Tab Bar:** **`Workshop`** (first/default hero tab) · **`For Review (N)`** *(housing relocated `All roles` filter + collapsible proposal cards)* · **`Bots-Profile (N)`** *(team pills, `Trigger <Team> Team`, `+ Create New Bot`, collapsible bot details)* · **`History`** *(collapsible run/audit rows)*.
4. Inside **Workshop**, the 2.5D floorplan renders all `7` partitioned office rooms (`Inbox`, `Lab`, `Ops Alert`, `Work Desk`, `Scoring`, `Counter`, and **`Bot Desks`** `2×4` bay). Idle bots sit at their assigned Home Desks (`#1..#8`) and walk smoothly through the central corridor `(3.0, 3.0)` when summoned (`Trigger <Team> Team`), leaving their home desk vacant until checkin settles them back cleanly.
5. Trying to switch tabs (`switchTab`), switch repos (`switchWorkspace`), open another form (`openDrawer`), or process host tool updates with unsaved drawer edits displays visible `Keep Editing` / `Discard Changes` buttons in place (never hiding dirty edits or losing them on `Escape`). Switching to a missing repo directory restores `s.uiState.selected_repo = prevSelected` AND reloads `prevSelected`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
|---|---|---|---|
| **FR-P14-01** | **P0** | Every user-visible UI string across [ui/src/](file:///home/ed/Dev/better-call-bot/ui/src) and [mcp_server.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/mcp_server.py) titles MUST use **`For Review`** (instead of `"Morning Review"`), **`Bots-Profile`** (instead of `"Fleet"`), and **`Bot Desks`** (instead of `"Waiting Couch"`), while preserving internal keys `"morning_review"`, `"fleet"`, and `"waiting_couch"` for config/test backward compatibility. | Zero visible `"Morning Review"`, `"Fleet"`, or `"Waiting Couch"` strings appear anywhere in rendered DOM, Canvas room guide, empty states, or KPI cards; internal `ui_state` keys round-trip without regression. |
| **FR-P14-02** | **P0** | [spec.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/spec.py), [departments.ts](file:///home/ed/Dev/better-call-bot/ui/src/departments.ts), and [app.ts](file:///home/ed/Dev/better-call-bot/ui/src/app.ts) MUST separate purpose-first **AI Model** options (`Fast & Everyday — Gemini 4 Hydrogen`, `Deep Planning & QA — Gemini 4 Neon`, `Heavyweight / Complex — Gemini 4 Carbon`, `Ultra-Light — Gemini 4 Argon`, `Custom / Local Server...`) from standardized 6-level **Thinking Effort** (`off=0`, `low=2048`, `mid=8192`, `high=16384`, `xhigh=32768`, `max=65536`), apply deterministic model ceiling auto-clamping (`max -> xhigh` on Hydrogen/Neon, `xhigh/max -> high` on Argon), enforce strict 3-tier precedence (`1) Bot-Profile` → `2) Workspace 1. Defaults` → `3) Role Fallback`), and parse legacy `.bots/*.md` manifests losslessly. | Bots with `(Use Workspace Default)` inherit `1. Defaults` dynamically, while bots with explicit model/effort never get overwritten by `1. Defaults`; choosing `Hydrogen + Max` resolves effective `xhigh` (`32,768` tokens) with an inline routing badge; legacy manifests load cleanly. |
| **FR-P14-03** | **P0** | [app.ts](file:///home/ed/Dev/better-call-bot/ui/src/app.ts) MUST implement the **Sample A (Workshop-First Hero)** layout: primary tab order (`Workshop`, `For Review`, `Bots-Profile`, `History`), **Collapsible Executive Metrics** card (collapsing to a 1-line bar), global top-bar **`⚙ Settings`** (3 collapsible sections with plain `Approval Style` & `Minimum Pass Score` labels), relocated **`All roles`** inside **For Review**, prominent **`+ Create New Bot`** button in **Bots-Profile** (with 4 Quick-Start Templates + `(Use Workspace Default)` options), collapsible proposal/history/bot secondary sections, and a unified dirty-drawer guard across `switchTab`, `openDrawer`, `switchWorkspace`, `ontoolinput`/`ontoolresult`, and `Escape`. | Fresh workspace opens on `Workshop`; Executive Metrics collapses cleanly to 1 row; `⚙ Settings` opens from all 4 tabs; switching tabs or pressing `Escape` with dirty edits always prompts visible `Keep Editing` / `Discard Changes`. |
| **FR-P14-04** | **P1** | [app.ts](file:///home/ed/Dev/better-call-bot/ui/src/app.ts), [controller.ts](file:///home/ed/Dev/better-call-bot/ui/src/workshop/controller.ts), [styles.css](file:///home/ed/Dev/better-call-bot/ui/src/styles.css), and [ui/test.mjs](file:///home/ed/Dev/better-call-bot/ui/test.mjs) MUST resolve all High/Medium UX/a11y self-audit bugs: reload `prevSelected` on `repoUnavailable` switch failure, clear `d.llm_endpoint` on switch to `ide`, prevent invalid `auto` + read-only template submits client-side, preserve `data-focus-key` across polls & Workshop panels, use JS-state `?` tooltips (`>= 24×24px`, `"Help for <field>"`, no `.blur()`), add roving arrow-key navigation on `renderTabs`, fix Overview `activeWorkers` walk memoization, meet WCAG AA `>= 4.5:1` contrast, and add Node DOM runtime tests exercising `startDashboard` & `createWorkshopController`. | `npm --prefix ui run test` executes real DOM interactions across Sample A tabs/drawers/polls; failed workspace switch reloads prior working repo; live Chrome reports `0` console errors and `0` `overflowX` at `1280px` and `342px`. |
| **FR-P14-05** | **P0** | New module [skills.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/skills.py) and CLI `bcb skills list [--repo .] [--match "<query>"] --json` MUST implement progressive skill discovery scanning `./skills`, `./.agents/skills`, `~/.agents/skills`, and `~/.gemini/config/skills` (repo overrides user names, reading YAML frontmatter metadata `<= 4 KiB` on scan, loading full `SKILL.md` `<= 32 KiB` only when matched/requested, rejecting symlinks & `..` traversal). | `bcb skills list --match "audit" --json` returns matched skill metadata without reading unmatched bodies; symlinks escaping skill roots are rejected safely. |
| **FR-P14-06** | **P0** | [spec.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/spec.py), [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py), and [cli.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/cli.py) MUST add `ephemeral: bool = False`, `ephemeral_sprint_id: str \| None = None`, and `skills: tuple[str, ...] = ()` to `BotSpec` + `bcb bot create --ephemeral --sprint-id <id> --skill <name>`, and attach matched skill paths during `sprint fanout` / dispatch. | `bcb bot create` creates valid ephemeral manifests with assigned skills and fails closed (`exit 2`) if attempting to overwrite an existing `ephemeral: false` permanent bot. |
| **FR-P14-07** | **P0** | [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py), [sprint.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/sprint.py), and [cli.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/cli.py) MUST implement zero-delete `bcb bot retire <name>` and automatically retire matching `ephemeral: true` sprint bots on `bcb sprint complete`/`abort`, moving `.bots/<name>.md` → `.bots/retired/<name>-<ts>.md`, resetting stage to `idle`, logging `retire_bot` in `.bcb/audit.jsonl`, and never touching permanent bots. | Completing a sprint with an ephemeral specialist moves only that specialist to `.bots/retired/`, logs `retire_bot` in history, settles stage to `idle`, and leaves all permanent bots untouched. |
| **FR-P14-08** | **P0** | [intelligence.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/intelligence.py) MUST fix `decide_action()` to call `POST https://generativelanguage.googleapis.com/v1beta/decisions` (`createDecision` `choice`/`noul`/`score` questions with multimodal inline `input` and `total_output_tokens == 0`), update `_validate_gemini_url()` to allow `/v1beta/decisions` and `/v1beta/models/...` while blocking `;` params, `%2e%2e`, CRLF, and ambient proxies (`ProxyHandler({})`), and guard malformed JSON shapes safely. | Mocked & live `AQ.` probe of `bcb decide --kind route\|rank\|visual` returns HTTP `200` `claim_boundary: "gemini_decision_1"` with calibrated probabilities; upstream errors fall back cleanly to `local_fallback`. |
| **FR-P14-09** | **P0** | [intelligence.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/intelligence.py) and [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py) MUST resolve the Gemini API key from `config.api_key_env` (`BCB_GEMINI_API_KEY`) first and fall back to `GEMINI_API_KEY` when unset, rejecting control/CRLF characters and reporting only which variable name was detected (`0` key values exposed). | Exporting only `GEMINI_API_KEY` enables Decisions & Embeddings + sets `api_key_detected: true` in Settings; when `BCB_GEMINI_API_KEY` is also present, it takes priority. |
| **FR-P14-10** | **P0** | [intelligence.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/intelligence.py) and [spec.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/spec.py) MUST compute remote embeddings outside SQLite write transactions, open a circuit breaker after `3` consecutive `401`/`403`/`429`/timeout failures, prune stale/deleted chunks, filter excluded `.bot-proposals/{applied,old,quarantine}` subdirs before `[:40]`, open `query_workspace_memory` read-only (`?mode=ro`), tokenize redacted excerpts only, normalize `repo_filter` via `derive_repo_slug`, tighten `memory.index_path` containment strictly to `<repo>/.bcb/*.sqlite\|.db` or `~/.config/better-call-bot/*.sqlite\|.db` (removing `BCB_ALLOWED_ROOT` wildcards & base-dir equality), and exempt OS root symlinks (`/tmp`, `/var`, `/etc`, `/home`). | Concurrent `index_workspace_memory` + `query_workspace_memory` succeeds with `0` SQLite lock errors; `query` performs `0` writes; `.bcb/config.yaml` cannot escape repo `.bcb/` or clobber `~/.config/better-call-bot/ui_state.json`. |
| **FR-P14-11** | **P1** | [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py), [mcp_server.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/mcp_server.py), and [app.ts](file:///home/ed/Dev/better-call-bot/ui/src/app.ts) MUST add **`test_intelligence`** (read-only live Decisions + Embeddings probe) and **`index_memory`** (confirmed SQLite indexing) inside the existing `app_preview_action` / `app_confirm_action` contract, wired to **Test Connection** and **Index Memory** in **⚙ Settings → 3. Smart Features**. | MCP tool count remains `== 7`; **Test Connection** displays live Decisions & Embeddings verdict (`0` config mutations); **Index Memory** indexes sanitized chunks cleanly. |
| **FR-P14-12** | **P1** | [sprint.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/sprint.py) and [cli.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/cli.py) SHOULD auto-hook enabled Smart Routing and Project Memory into sprints (`fanout` attaches top-3 memory hints & optional routing advice; `complete` refreshes repo memory index fail-open), making `0` HTTP calls when OFF. | When OFF, `0` outbound requests occur; when ON, `fanout` attaches `memory_hints` / `decision_advice` fail-open even if offline. |
| **FR-P14-13** | **P0** | [linter.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/linter.py) MUST detect/redact `AQ.` Gemini keys (`\bAQ\.[0-9A-Za-z._-]{24,}`), `x-goog-api-key` / `x-api-key` headers, JSON-quoted secret values, `Authorization: (Bearer\|Token\|ApiKey)`, and standalone JWTs (`eyJ...`), and [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py) MUST apply `redact_secrets()` to exception details, `confirm_action` return text, and unverified proposal `summary`/`patch_diff`. | Test `AQ.` keys, `x-goog-api-key`, JSON secrets, and JWTs are caught/redacted across proposals, Draft PRs, SQLite excerpts, and dashboard exception banners. |
| **FR-P14-14** | **P0** | [plugin/better-call-bot/bin/bcb](file:///home/ed/Dev/better-call-bot/plugin/better-call-bot/bin/bcb), [plugin/better-call-bot/bin/bcb-mcp](file:///home/ed/Dev/better-call-bot/plugin/better-call-bot/bin/bcb-mcp), and [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py) `_spawn_detached_inbox_worker` MUST pass `-P` / `PYTHONSAFEPATH=1` on every `python -m` call, validate `.venv` against `pyproject.toml`, pass `--no-sync` on `uv run`, enforce a `40`-hop symlink limit in `resolve_real()`, and skip `.`/empty `$PATH` entries. | Running `bcb` or `queue_task(run_now=True)` in a repo containing `./better_call_bot/__init__.py` ignores the rogue directory and executes the authentic package cleanly. |
| **FR-P14-15** | **P0** | [spec.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/spec.py) and [llm_bridge.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/workers/llm_bridge.py) MUST normalize `parsed.path` with `posixpath.normpath(unquote(...))` before ToS/OAuth checks, redact outbound `official_api` messages, use punycode `Host` headers, reject non-ASCII URL path/query & `idna` `UnicodeError`, enforce remaining deadline on socket ops, and block all `3xx` responses before reading body. | `/./`, `/../`, non-ASCII hosts, and `300`/`305` redirects fail closed deterministically with structured errors. |
| **FR-P14-16** | **P0** | [gates/stop_policy.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/gates/stop_policy.py), [sprint.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/sprint.py), and [cli.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/cli.py) MUST unify `STUCK` (`status == "STUCK" or stage == "stuck"`), prevent `record_bot_stage` from clearing `STUCK` without `clear_stuck_bot` & dedupe `"stuck"` `stage_log`, track `active_sprint_id` alongside `ide-*` `active_task_id` so `--auto-stage` reliably settles builders and scopes pending proposals per sprint, avoid phantom `project-manager` ledger rows when `.bots/project-manager.md` is absent, serialize sprint + ledger updates cleanly, and fix `audit_loop` double-counting on sequential `AUDIT -> AUDIT` / `TEST -> AUDIT`. | `bcb stage <bot> stuck` blocks `check_pre_run_guards`; `complete`/`abort --auto-stage` settles `worktree`/`submit` builders cleanly; `audit_loop` counts cycles accurately; `sprint init` writes `0` phantom ledger entries. |
| **FR-P14-17** | **P1** | [cli.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/cli.py), [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py), and [spec.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/spec.py) MUST fix remaining High logic/safety gaps: score `project_researcher` `bcb submit --digest-file` cleanly without `q_score=0.0` cosmetic quarantine, enforce `semi -> auto` read-only department guard in `preview_upsert_bot` even when `department` is omitted, update ledger (`ready -> idle`), log `.bcb/audit.jsonl`, & fall back to `.bcb/pr-drafts/` in `bcb review`, honor `spec.name` & legacy ledger keys in `bcb run`, check file size before full read (`load_bot_spec`, `preview_*`), pass `O_NOFOLLOW` where needed, and `mkdir` only inside locks after containment validation. | `--digest-file` scores reviewable without cosmetic drop; read-only `semi -> auto` escalation blocked; `bcb review` settles ledger + audits offline without `gh` or initial commits. |
| **FR-P14-18** | **P1** | [mcp_server.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/mcp_server.py) and [actions.py](file:///home/ed/Dev/better-call-bot/src/better_call_bot/actions.py) MUST add `Literal` enums on `open_bcb_dashboard(tab=...)` and `app_save_ui_state(active_tab=..., workshop_theme=...)`, return structured `{"error": ...}` payloads on `ActionError` in `APP_ONLY` tools, and reject symlinks in `get_audit_log`, while preserving exact `7` MCP tools and `5` `ui_state` keys. | FastMCP client tests verify schema literals, structured `ActionError` handling, symlink rejection on `audit.jsonl`, and exact `7`-tool / `5`-key invariants. |
| **FR-P14-19** | **P0** | Version MUST be synced to `1.9.0` across `pyproject.toml`, `__init__.py`, `plugin.json`, `ui/package.json`, `ui/package-lock.json`, `uv.lock`, and parity tests; `skills/bcb/SKILL.md` and `skills/better-call-bot/SKILL.md` MUST document `skills list`, `--ephemeral`, `retire`, and clean thinking effort while passing `validate_markdown_note` (`0` `.gemini` / `0` `MODEL_RE` matches). | `(cd /tmp && bcb --version)` prints `bcb 1.9.0`; `uv lock --check`, `npm --prefix ui run typecheck`, `node ui/build.mjs --check`, `npm --prefix ui run test`, and `uv run pytest -q` pass `100%`. |
| **FR-P14-20** | **P1** | [app.ts](file:///home/ed/Dev/better-call-bot/ui/src/app.ts) and [departments.ts](file:///home/ed/Dev/better-call-bot/ui/src/departments.ts) MUST add a top-bar **`? Guide`** button (mutually exclusive with `⚙ Settings`) opening an offline, 4-section collapsible **BCB User Guide** drawer accurately documenting: (1) Quick Start 3 steps, (2) 2 Ways to Create a Bot (`Bots-Profile` UI + Antigravity chat) & Auto-Retire, (3) 3-tier Settings Hierarchy (`1. Defaults` fallback vs Bot override), plain Models + Thinking Effort clamping & `$0` Smart Features, and (4) Office Floor 7 Rooms & Isolated Worktree Safety. | Clicking `? Guide` works from any tab with `0` network calls, toggles cleanly (`⚙ Settings` closes automatically), expands/collapses all 4 sections cleanly, and includes direct jump to `+ Create New Bot`. |
| **FR-P14-21** | **P0** | [geometry.ts](file:///home/ed/Dev/better-call-bot/ui/src/workshop/geometry.ts) and [renderer.ts](file:///home/ed/Dev/better-call-bot/ui/src/workshop/renderer.ts) MUST preserve all `7` room positions on the `7×7` floorplan, add depth-sorted cutaway frosted-glass + framed **interior partition walls** with clear open doorways connecting into corridor `(3.0, 3.0)` across all 4 themes (`studio`, `skyship`, `island`, `cyber`), and replace the Waiting Couch prop with a `2×4` (8-station) **Bot Desks** workstation bay where each idle bot sits at its own assigned desk (`slotIndex 0..7`) with standby monitor glow and leaves its desk visibly vacant while working in another room, maintaining `0.0px` `hitTestWorkshop` parity and `dashboard.html <= 480 KiB`. | Live Chrome + `ui/test.mjs` verify all 7 rooms & doorways render with `0` Z-clipping artifacts across all 4 themes & Dark/Light modes, `hitTestWorkshop` drift stays `0.0px`, `Bot Desks` seats up to `8` idle bots at individual desks with overflow support, and `dashboard.html <= 480 KiB`. |

---

## 5. Technical Contracts

### 5.1 Standardized Model Catalog, Hermes Thinking Effort & 3-Tier Precedence (`spec.py`, `departments.ts`)

```python
THINKING_EFFORT_LEVELS: tuple[str, ...] = ("off", "low", "mid", "high", "xhigh", "max")

THINKING_EFFORT_BUDGETS: dict[str, int] = {
    "off": 0,
    "low": 2048,
    "mid": 8192,
    "high": 16384,
    "xhigh": 32768,
    "max": 65536,
}

# Supported ceiling per canonical base model (low -> max)
MODEL_EFFORT_SUPPORT: dict[str, tuple[str, ...]] = {
    "gemini-4-hydrogen": ("off", "low", "mid", "high", "xhigh"),   # max -> xhigh
    "gemini-4-neon":     ("off", "low", "mid", "high", "xhigh"),   # max -> xhigh
    "gemini-4-carbon":   ("off", "low", "mid", "high", "xhigh", "max"),
    "gemini-4-argon":    ("off", "low", "mid", "high"),            # xhigh/max -> high
}
```

- **Purpose-First UI Model Labels:**
  - `gemini-4-hydrogen` → **`Fast & Everyday — Gemini 4 Hydrogen (Default)`**
  - `gemini-4-neon` → **`Deep Planning & QA — Gemini 4 Neon`**
  - `gemini-4-carbon` → **`Heavyweight / Complex — Gemini 4 Carbon`**
  - `gemini-4-argon` → **`Ultra-Light — Gemini 4 Argon`**
  - `__custom__` → **`Custom / Local Server...`** (passthrough thinking effort)
- **3-Tier Precedence Table (`resolve_effective_bot_config(bot_spec, repo_cfg)`):**
  | Field | Priority 1 (Bot-Profile) | Priority 2 (Workspace `1. Defaults`) | Priority 3 (Built-in Fallback) |
  |---|---|---|---|
  | `model_name` | Explicit `bot.model_name` (`!= null`) | `repo_cfg.default_model` (if bot unset / `(Use Workspace Default)`) | `default_model_for_bot(name, role)` (`gemini-4-neon` / `gemini-4-hydrogen`) |
  | `thinking_effort` | Explicit `bot.thinking_effort` (`!= null`) | `repo_cfg.default_thinking_effort` (if bot unset / `(Use Workspace Default)`) | Legacy `model_tier` map (`tier_1_local->low`, `tier_2_balanced->mid`, `tier_3_deep->high`) |
  | `mode` (`Approval Style`) | Explicit `bot.mode` | `repo_cfg.default_mode` | `"semi"` (`Review First (For Review)`) |
- **Legacy Compatibility (`resolve_model_and_effort`):** Suffixed model IDs (`gemini-4-hydrogen-high`, `gemini-4-hydrogen-xhigh`, `gemini-4-neon-high`, `gemini-4-carbon-high`) decompose cleanly into `(base_model, effort)` when `thinking_effort` is omitted; runtime returns `(base_model, requested_effort, effective_effort, thinking_budget_tokens, clamped)`.

### 5.2 `.bots/<name>.md` & `.bcb/config.yaml` Schemas

```yaml
# .bots/<name>.md frontmatter additions (v1.9.0, 100% backward-compatible)
model_name: gemini-4-hydrogen      # null / omitted means "(Use Workspace Default)"
thinking_effort: high              # off | low | mid | high | xhigh | max (null = use Workspace Default)
ephemeral: false                   # true for sprint-scoped specialists auto-archived to .bots/retired/
ephemeral_sprint_id: null          # optional binding to sprint_id
skills:                            # optional skill names assigned by UI or PM discovery
  - frontend-design
```

```yaml
# .bcb/config.yaml additions (v1.9.0)
version: 1
default_mode: semi                 # "Review First (For Review)" | "auto"
default_model: gemini-4-hydrogen   # Workspace 1. Defaults fallback (never overrides explicit bot config)
default_thinking_effort: mid       # Workspace 1. Defaults effort fallback (off..max)
intelligence:
  decision:
    enabled: false
    model: gemini-decision-1
    api_key_env: BCB_GEMINI_API_KEY   # Automatically falls back to GEMINI_API_KEY
    timeout_seconds: 8.0
    visual_qa_enabled: false
  memory:
    enabled: false
    model: gemini-embedding-2
    api_key_env: BCB_GEMINI_API_KEY   # Automatically falls back to GEMINI_API_KEY
    dimensions: 768
    index_path: null                  # Restricted strictly to <repo>/.bcb/*.sqlite|.db or ~/.config/better-call-bot/*.sqlite|.db
```

### 5.3 Skill Discovery & Ephemeral Retirement Interfaces (`skills.py`, `actions.py`, `cli.py`)

| Function / Command | Input / Flags | Return / Lifecycle Rule |
|---|---|---|
| `skills.discover_skills(repo_root)` | `Path` → `list[SkillMetadata]` | Scans `[repo/skills, repo/.agents/skills, ~/.agents/skills, ~/.gemini/config/skills]`. Reads frontmatter only (`<= 4 KiB`), repo shadows user duplicate `name`. Skips symlinks & traversal paths. |
| `skills.match_skills(repo_root, query, top_k=5)` | `Path, str, int` → `list[SkillMetadata]` | Tokenizes query + `name`/`description`; ranks descending. Full `SKILL.md` (`<= 32 KiB`) loads **only** on `skills.read_skill_body(meta)`. |
| `bcb skills list` | `[--repo .] [--match "<goal>"] [--json]` | Exit `0`: `{ok, skills: [{name, description, scope, path, matched_score}]}`. Read-only. |
| `bcb bot create <name>` | Existing args + `[--ephemeral] [--sprint-id <id>] [--skill <name>]...` | Exit `0`: scaffolds `.bots/<name>.md`; refuses clobbering `ephemeral: false` permanent bot (`exit 2`). |
| `bcb bot retire <name>` | `--repo . [--reason "..."] [--json]` | Exit `0`: archives `.bots/<name>.md` → `.bots/retired/<name>-<ts>.md`, settles stage `idle`, logs `retire_bot` to `.bcb/audit.jsonl`. Fails closed (`exit 2`) if pending unapplied proposals exist without `--force`. |

### 5.4 Gemini Decisions API (`POST /v1beta/decisions`) & `APP_ONLY` UI Extensions

- **Endpoint:** `POST https://generativelanguage.googleapis.com/v1beta/decisions` (`x-goog-api-key: <key>`, `ProxyHandler({})`, `_NoRedirectHandler()`).
- **`route`:** `{"model": "gemini-decision-1", "input": <sanitized prompt + bots>, "questions": {"department": {"type": "choice", ...}, "parallel_recommended": {"type": "noul", ...}, "needs_ui_specialist": {"type": "noul", ...}}}` (`total_output_tokens == 0`).
- **`rank`:** Batch rubric scoring (`type: "score"`) across pending proposals (`<= 12`) in 1 single forward pass (`0` output tokens).
- **`visual`:** Multimodal `"input"` (sanitized prompt + inline image) + binary `noul` checks (`passed`, `has_hud_overlap`, `has_clipped_text`, `has_blank_canvas`); `passed = (noul >= 0.5)`.
- **`APP_ONLY` Preview/Confirm Extensions (`7` MCP Tools Locked):**
  - `app_preview_action(action="test_intelligence", repo_path=...)` → live read-only probe reporting Decisions HTTP status, Embeddings dim check, and detected API key env var name (`0` secret values, `0` config writes).
  - `app_preview_action(action="index_memory", repo_path=...)` + `app_confirm_action` → refreshes `memory-index.sqlite` safely outside write locks.

### 5.5 Architectural Office Floorplan & Bot Desks Geometry Contract (`geometry.ts`, `renderer.ts`)

- **Preserved Room Anchor Coordinates (`7×7` grid):** `inbox_bench (1.2, 1.2)`, `test_rig (3.5, 1.2)`, `stuck_alarm (5.8, 1.2)`, `work_terminal (1.2, 3.4)`, `waiting_couch / Bot Desks (5.2, 3.4)`, `judge_desk (2.2, 5.6)`, `ready_shelf (5.0, 5.6)`.
- **Interior Cutaway Glass Partition Walls & Doorways:** Depth-sorted line wall segments along zone boundaries (`gy = 2.35`, `gx = 2.45`, `gx = 4.85`, `gx = 2.55`, `gx = 3.85`, `gy = 4.65`, `gx = 3.60`) broken by open doorways facing `(3.0, 3.0)` (`<= 14 px` logical interior height so bots & desks remain unobstructed across all 4 themes).
- **8 Individual Bot Home Desks:** `2×4` grid inside the `Bot Desks` room (`gx ∈ [4.15, 6.55]`, `gy ∈ [2.65, 4.45]`) aligned with `STATION_SLOT_OFFSETS` / `computeSlotPosition("waiting_couch", slotIndex)` so each bot (`slot 0..7`) sits cleanly at its dedicated desk & chair with monitor status indicator (`idle` dimmed green vs `vacant` when bot walks to another room); bot `8+` maps gracefully into ring-1 slots inside `[FLOOR_MIN, FLOOR_MAX]`.

---

## 6. Non-Functional Requirements

| Category | Quantified Requirement |
|---|---|
| **Offline Baseline Cost** | `0` outbound HTTP requests and `$0.00/mo` spend when `intelligence.decision.enabled == false` and `intelligence.memory.enabled == false`. |
| **Bundle & MCP Locks** | `src/better_call_bot/static/dashboard.html <= 480 KiB` soft (`491,520 B`), `<= 500 KiB` hard (`512,000 B`); MCP tools `== 7`; `ui_state` keys `== 5`. |
| **Cloud Timeouts & Breaker** | `gemini-decision-1` timeout `<= 8.0 s` (`1` retry on `429`/`5xx`, `0` output tokens); `gemini-embedding-2` timeout `<= 10.0 s`; `index_workspace_memory` circuit breaker trips after `3` consecutive upstream failures. |
| **SQLite Lock Safety** | HTTP embedding calls run strictly outside SQLite write transactions (`commit < 15 ms`); `query_workspace_memory` uses `?mode=ro` URI (`0` lock acquisition / `0` WAL writes). |
| **Security & Redaction** | Detects `AQ.` (`>= 24` suffix chars), `AIza`, `x-goog-api-key`, `x-api-key`, JSON-quoted secrets, `Bearer`/`Token`/`ApiKey`, and JWTs; `python -m` runs with `-P` / `PYTHONSAFEPATH=1`; zero ambient proxy usage in `intelligence.py`; zero `innerHTML`/`eval` in `ui/src/`. |
| **Skill Scan Bounds** | Progressive metadata scan reads `<= 4,096 B` per `SKILL.md` (`<= 200` skills, `<= 150 ms` p95); full body load capped at `32,768 B`. |
| **Geometry & Accessibility** | `hitTestWorkshop` `0.0px` coordinate drift across all `7` stations; WCAG AA contrast `>= 4.5:1`; `?` buttons `>= 24×24px`; `0` console/page errors and `0` `overflowX` at `1280px` and `342px`. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Handling |
|---|---|
| Decision model returns `HTTP 4xx/5xx`, non-JSON, or timeout `> 8 s` | Retries at most `1` time on `429`/`5xx`; falls back cleanly to `local_fallback` with exact `fallback_reason` so sprints & For Review never stall. |
| Embedding API fails `3` times consecutively during indexing | Opens per-run circuit breaker; saves remaining sanitized chunks with `vector = NULL` (lexical searchable) instead of burning `20 s * N` chunks or rolling back earlier embeddings. |
| User clicks tabs, switches repo, or triggers host override with dirty edits | Intercepted by unified dirty-drawer guard rendering inline `Keep Editing` / `Discard Changes`; never hides a dirty drawer or discards edits invisibly on `Escape`. |
| Switching workspaces to an inaccessible/missing directory | Restores `s.uiState.selected_repo = prevSelected` AND reloads `prevSelected` immediately so stale empty state never sticks. |
| More than `8` bots idle simultaneously at `Bot Desks` | First `8` bots sit at their numbered Home Desks (`#1..#8`); bots `9+` occupy outer deterministic office floor slots inside `[FLOOR_MIN, FLOOR_MAX]` with zero wall/prop overlap. |
| User opens both `? Guide` and `⚙ Settings` | Top-bar drawer slot is mutually exclusive — opening one closes the other automatically so chrome never stacks vertically. |
| Permanent bot targeted by `bcb bot retire` while pending proposals exist | Fails closed (`exit 2`); zero-delete archive to `.bots/retired/` only proceeds when unsettled queue is clear or `--force` is explicit. |
| **Abort Criteria (STOP build completely)** | Stop immediately and reset cleanly to `feat/v1.8.1` (`992cc65`) if: (1) an `8th` MCP tool or `6th` `ui_state` key is introduced; (2) `dashboard.html > 500 KiB`; (3) any outbound HTTP call runs when `intelligence.*.enabled == false`; or (4) existing `369` pytest / `15` UI tests regress unresolvably after 2 cycles. |

---

## 8. Verification Plan

| Req ID | Proof Method | Command / Step | Expected Result |
|---|---|---|---|
| **FR-P14-01** | UI DOM runtime + Chrome E2E | `npm --prefix ui run test` + headless Chrome check | Zero visible `"Morning Review"`, `"Fleet"`, or `"Waiting Couch"`; **`For Review`**, **`Bots-Profile`**, and **`Bot Desks`** render everywhere with internal key parity. |
| **FR-P14-02** | Pytest + UI unit tests | `uv run pytest tests/test_phase14_v1_9_0.py -k thinking_effort && npm --prefix ui run test` | `6` Hermes levels (`0..65536`), ceiling clamping, 3-tier hierarchy (`Bot > Defaults > Fallback`), purpose-first labels, and legacy `.bots/*.md` parsing all pass. |
| **FR-P14-03** | UI DOM runtime + Chrome E2E | Node DOM tests (`ui/test.mjs`) + Chrome `1280px`/`342px` check | `Workshop` opens first; Collapsible Executive Metrics collapses to 1 line; `⚙ Settings` opens on all 4 tabs; `All roles` inside `For Review`; `+ Create New Bot` works; unified dirty-drawer guard blocks silent loss. |
| **FR-P14-04** | UI DOM runtime + Chrome a11y/layout | `npm --prefix ui run test` + headless Chrome live check | Failed `switchWorkspace` reloads `prevSelected`; `ide` clears `llm_endpoint`; `data-focus-key` survives poll; `?` buttons `>= 24×24px`; WCAG contrast `>= 4.5:1`; `0` errors & `0` `overflowX`. |
| **FR-P14-05** | Pytest unit + CLI | `uv run pytest tests/test_phase14_v1_9_0.py -k skill_discovery` | Progressive scan reads metadata only until matched; repo shadows user skills; symlinks rejected. |
| **FR-P14-06** | Pytest CLI + spec | `uv run pytest tests/test_phase14_v1_9_0.py -k ephemeral_bot_create` | `bcb bot create --ephemeral --sprint-id ... --skill ...` writes valid manifest; permanent overwrite refused (`exit 2`). |
| **FR-P14-07** | Pytest sprint + CLI | `uv run pytest tests/test_phase14_v1_9_0.py -k retire_ephemeral` | `complete`/`abort` archives ephemeral bot to `.bots/retired/`, leaves permanent bots intact, logs `retire_bot`, settles stage `idle`. |
| **FR-P14-08** | Pytest mocked HTTP + live `AQ.` probe | `uv run pytest tests/test_phase14_v1_9_0.py -k decisions_api` + live `bcb decide` | Hits `/v1beta/decisions` (`0` output tokens); validates `choice`/`noul`/`score`; live `AQ.` call returns `HTTP 200` `claim_boundary: "gemini_decision_1"`. |
| **FR-P14-09** | Pytest env fallback | `uv run pytest tests/test_phase14_v1_9_0.py -k api_key_fallback` | `BCB_GEMINI_API_KEY` prioritized; unset falls back cleanly to `GEMINI_API_KEY`; CRLF keys rejected. |
| **FR-P14-10** | Pytest concurrency + containment | `uv run pytest tests/test_phase14_v1_9_0.py -k memory_hardening` | HTTP runs outside SQLite lock; `?mode=ro` query performs `0` writes; circuit breaker trips on `3` errors; tight `index_path` containment enforced. |
| **FR-P14-11** | Pytest actions + UI DOM | `uv run pytest tests/test_phase14_v1_9_0.py -k settings_actions` + `ui/test.mjs` | `test_intelligence` & `index_memory` work inside `app_preview_action` / `app_confirm_action`; `7` MCP tools preserved. |
| **FR-P14-12** | Pytest sprint auto-hooks | `uv run pytest tests/test_phase14_v1_9_0.py -k sprint_intelligence_hooks` | `0` HTTP calls when OFF; attaches `memory_hints` / `decision_advice` fail-open when ON. |
| **FR-P14-13** | Pytest security linter | `uv run pytest tests/test_phase14_v1_9_0.py -k redaction_aq_jwt` | `AQ.` keys, `x-goog-api-key`, JSON secrets, JWTs, exception details, and invalid proposals all redacted. |
| **FR-P14-14** | Pytest subprocess + bash wrapper | `uv run pytest tests/test_phase14_v1_9_0.py -k pythonpath_wrapper_hardening` | `-P` / `PYTHONSAFEPATH=1` ignores CWD `./better_call_bot/`; `bin/bcb` & `bin/bcb-mcp` pass `bash -n` and reject rogue `.venv`. |
| **FR-P14-15** | Pytest ToS + `llm_bridge` | `uv run pytest tests/test_phase14_v1_9_0.py -k url_and_bridge_hardening` | `/./` and `/../` ToS URLs blocked; outbound `official_api` redacted; `idna`/ASCII/`3xx` guards pass. |
| **FR-P14-16** | Pytest sprint + ledger state | `uv run pytest tests/test_phase14_v1_9_0.py -k stuck_and_settlement` | `stage == "stuck"` blocks pre-run guards; `complete --auto-stage` settles `worktree`/`submit` builders; `audit_loop` & phantom PM ledger fixed. |
| **FR-P14-17** | Pytest CLI + actions hardening | `uv run pytest tests/test_phase14_v1_9_0.py -k review_digest_and_upsert` | `--digest-file` scores clean; `semi -> auto` read-only escalation blocked; `bcb review` settles ledger + audits offline without `gh`/commits. |
| **FR-P14-18** | FastMCP Client integration | `uv run pytest tests/test_mcp_app_and_plugin.py tests/test_phase14_v1_9_0.py -k mcp_contracts` | Exact `7` tools, `5` `ui_state` keys, `Literal` schemas, structured `ActionError` handling, symlink rejection on `audit.jsonl`. |
| **FR-P14-19** | Full parity & multi-cycle `/loop-audit` | `uv lock --check && npm --prefix ui run typecheck && node ui/build.mjs --check && npm --prefix ui run test && uv run pytest -q && (cd /tmp && bcb --version)` + `/loop-audit` + Chrome E2E | `0` errors across all suites, `bcb 1.9.0`, `dashboard.html <= 480 KiB`, `SKILL.md` lint `0` issues, `/loop-audit` `VERDICT: CLEAN`. |
| **FR-P14-20** | UI DOM runtime + offline check | `npm --prefix ui run test` + Chrome `? Guide` test | `? Guide` opens offline from any tab, closes `⚙ Settings`, toggles all 4 sections cleanly, accurately explains UI + Chat bot creation & hierarchy. |
| **FR-P14-21** | Workshop geometry + 4-theme Chrome visual | `npm --prefix ui run test` + headless Chrome across Studio/Skyship/Island/Cyber | Partition walls + doorways + 8 Home Desks depth-sort with `0` clipping, `0.0px` `hitTestWorkshop` drift, active bots leave desks vacant & settle back cleanly, `dashboard.html <= 480 KiB`. |

---

## 9. Bottlenecks & Trade-offs

1. **Separated Model + Hermes Effort Clamping vs. Combined Model IDs:**
   - *Trade-off:* Separating `model_name` from `thinking_effort` across a 3-tier hierarchy requires deterministic precedence & clamping (`resolve_effective_bot_config`) so legacy manifests keep working and users always see when a model hits its ceiling.
   - *Mitigation:* Keep `resolve_model_and_effort` and `resolve_effective_bot_config` as pure shared functions mirrored identically in `spec.py` and `departments.ts`, locked by parity tests across every cell of `MODEL_EFFORT_SUPPORT`.
2. **Office Partition Walls + `? Guide` + Sample A UX vs. `480 KiB` Single-File Bundle Budget:**
   - *Trade-off:* Adding architectural partition wall geometry, `2×4` individual home desks across 4 Workshop themes, and a rich offline 4-section `? Guide` adds canvas + copy weight inside `dashboard.html` (`369.33 KiB` baseline, `110.67 KiB` headroom to `480 KiB` soft cap).
   - *Mitigation:* Compacting Settings sections, eliminating redundant tier-model fields and verbose jargon, and data-driving wall/desk geometry arrays keeps total bundle size comfortably around `~390–410 KiB`, verified continuously by `node ui/build.mjs --check` with zero hit-test coordinate changes.
3. **Node DOM Shim Tests vs. Installing Heavy Browser Frameworks:**
   - *Trade-off:* Installing JSDOM or bundling Playwright into runtime dependencies bloats installs, yet static regex assertions missed the `v1.8.1` tab-switch drawer trap and poll focus drops.
   - *Mitigation:* Extending `ui/test.mjs` with a lightweight zero-dep Node DOM shim exercises real event handlers in `< 1 s`, complemented by our live headless Chrome verification suites across `1280px` & `342px` and all 4 Workshop themes.
