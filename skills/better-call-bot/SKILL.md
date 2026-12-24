---
name: better-call-bot
description: >-
  Trigger Better Call Bot (BCB) multi-bot sprints, run `.bots/*.md` workers in
  isolated git worktrees, open the BCB Workshop / For Review dashboard, enforce
  semi vs. auto safety rules, and triage verified `.bot-proposals` bundles from
  any workspace window.
---

# Better Call Bot (`BCB`)

Better Call Bot is a standalone repository worker engine with 3-gate
governance, isolated `git worktree` sandboxes, and the Workshop / For Review UI.

## Authoring `.bots/<name>.md` Workers

Create declarative bot manifests under `.bots/<name>.md` using YAML
frontmatter and Markdown instructions:

```yaml
---
name: bug-hunter
role: bug_hunter
mode: semi
enabled: true
version: "1.0.0"
model_tier: tier_2_balanced
llm_backend: ide
goal: Investigate failing tests and propose minimal verified patches.
trigger:
  type: manual
  cooldown_seconds: 300
allowed_tools:
  - read_file
  - search_ast
  - git_diff_readonly
  - run_oracle_suite
forbidden_paths:
  - ".git/"
  - "auth/"
gate_thresholds:
  min_oracle_score: 0.75
  max_blast_radius: 0.20
  delivery: local_bundle
resource_limits:
  max_retries: 2
  max_turns: 12
  max_runs_per_day: 6
  max_tokens_per_execution: 16384
  hourly_token_cap: 65536
  max_daily_proposals: 10
  cost_cap_usd: 2.00
  watchdog_timeout_seconds: 1800
---

Inspect failing tests in the repository and stage a concise summary and patch
proposal without mutating the primary branch.
```

### Valid Roles and Tools

- **Roles:** `bug_hunter`, `security_hunter`, `project_researcher`,
  `recursive_improver`, `custom`.
- **Read-only tools:** `read_file`, `search_ast`, `git_diff_readonly`,
  `git_blame_context`, `run_oracle_suite`, `fetch_https_doc_safe`,
  `list_hub_index`, `read_project_snapshot`, `read_recent_runs`,
  `stage_notebook_source`, `draft_inbox_plan`.
- **Worktree write tool:** `write_worktree_file` (only permitted in
  `mode: auto`, and never permitted for `project_researcher`).

## `mode: semi` vs. `mode: auto` Safety Rules

- **`mode: semi` (default safe co-pilot):**
  - Strictly read-only on repository branches and worktrees.
  - `write_worktree_file` is forbidden by both `spec.py` and `ActionVerdict`.
  - Compatible with `llm_backend: ide` or `local_http`.
  - Stages drafts into `.bcb/approval-queue/` for human review.
- **`mode: auto` (unattended sandbox):**
  - Provisions a locked temporary `.bcb/worktrees/<task-id>` sandbox.
  - `llm_backend: ide` is forbidden; use loopback `local_http` (`127.0.0.1`,
    `::1`, or `localhost`) or a public `https://` `official_api` endpoint.
  - Cloud notebook interactive runners, tunnel hosts, and consumer OAuth
    credential paths are blocked fail-closed.
  - Gate 2A enforces `S_test == 1`, zero unapproved file deletions, secret
    scanning, and G4 test immutability before Gate 2B promotes `Q >= 0.75`.
  - Gate 3 trips `STUCK` after 2 consecutive identical failure signatures.

## For Review Workflow

1. Open **BCB For Review** (side pane) or **BCB Command Center** (global)
   via `open_bcb_dashboard`, or inspect from the terminal with
   `bcb status --repo .` and `bcb review --list`.
2. Verify each proposal shows `MERGE_READY` (`s_test == 1`, `CLEAN` rebase,
   and verified `patch_sha256` + `verdict_sha256` integrity). Any `STUCK` bot
   or `source_unavailable` / `integrity` warning appears in the Exceptions
   banner.
3. Choose an action (**Apply**, **Draft PR**, **Ask to Revise**, or
   **Dismiss**):
   - Step 1 calls `app_preview_action` to run non-destructive checks and mint a
     single-use `300 s` `approval_id`.
   - Step 2 calls `app_confirm_action(approval_id)` only after explicit
     confirmation, executing `git am --3way` (`applied/`), `gh pr create` /
     `.bcb/pr-drafts/` fallback, or `.bot-proposals/old/` zero-delete
     archiving, and appending an entry to `.bcb/audit.jsonl`.

## Bots-Profile Telemetry, Office Workshop, `+ Create New Bot` & `⚙ Settings` (`v1.3.0`)

- **Stage Progress & Auto-Heal:** Each **Bots-Profile** card displays the 6-node
  lifecycle track (`pulling_inbox` -> `worktree` -> `running_tests` ->
  `scoring` -> `ready`/`stuck`) with live `stage_note`, elapsed active timer,
  and focus-safe `2.5 s` active / `6 s` idle polling on **Bots-Profile** & **Workshop**.
  Transient stages without a live PID lease after `300 s` auto-heal to
  `idle` or `stuck`.
- **Workshop Tab (`v1.6.0`):** Switch to **Workshop** (`tab="workshop"`) to view a
  4-theme (`studio`, `skyship`, `island`, `cyber`) HiDPI 2.5D isometric canvas
  showing workers walking between stations (`Inbox Bench`, `Work Terminal`,
  `Test Rig`, `Judge Desk`, `Ready Shelf`, `Bot Desks`) + a pulsing
  `stuck_alarm` beacon when any worker is `STUCK`. Overhead pills show compact
  `<name> · <1-word status>` (capped at 6 + clickable `+N more`); clicking any
  worker or `Stream` opens the collapsible Left Live Stream Panel, with
  `Motion: Auto | Static` CPU gating (`0%` when paused).
- **Zero-Secret Bot & Config Authoring (`G13`):**
  - Use **+ Create New Bot** or **Configure** in **Bots-Profile** (`upsert_bot`) and
    top-bar **`⚙ Settings`** (`update_repo_config`) via `app_preview_action` +
    `app_confirm_action` (`300 s` `approval_id`, unified diff preview,
    `prior_*_sha256` TOCTOU verification, `.bcb/spec-history/old/` archiving).
  - Never include API keys, tokens, or secrets in `.bots/*.md` or
    `.bcb/config.yaml`. Switching to `mode: auto` switches `ide` to
    `local_http` (`127.0.0.1` / `::1`); `official_api` reads strictly from the
    host `BCB_API_KEY` environment variable.
- **Rolling Watch Thread & Global Sidecar (`v1.2.0` / `G14`–`G15`):**
  - Run `bcb watch --all-repos --wake none` (or `--wake review --dry-run` to
    preview `planned_action` `new|append|rotate` and exact `agentapi` commands
    with zero disk writes). Remote `HTTP 304` still scans local
    `.bot-proposals/` and inbox tasks.
  - Default `--thread-mode rolling` maintains one active `conversation_id` per
    repository in `<repo>/.bcb/wake-thread.json`, checks liveness via
    `get-conversation-metadata`, appends via `send-message`, and rotates
    automatically (archiving to `<repo>/.bcb/wake-thread-history.jsonl`) at
    `--max-thread-turns 20`, `--max-thread-age-days 14`, or when archived/deleted
    (use `--thread-mode fresh` to opt out or `--reset-thread` to rotate manually).
  - Render or safely install the single global multi-repo sidecar via
    `bcb schedule --render antigravity-sidecar --wake review --thread-mode rolling --tz <IANA> --install`
    (archives prior `sidecar.json` to `old/`, emits strict read-only
    `agent_permissions` with `0` wildcards, and never writes
    `<config_dir>/config.json` or `user_config.json`; inspect anytime with
    `bcb doctor --repo .` and `bcb status --repo . --json`).

## Command Center Honesty & Antigravity Chat Swarm Bridge (`v1.4.0`)

- **Model Selection & Endpoint Auto-Normalization:**
  - Bots accept an optional structured `model_name` (validated strictly against
    safe identifier characters) in `.bots/<name>.md` or via **Configure** in
    **Bots-Profile**. `.bcb/config.yaml` supports `model_tier_map` (`tier_1_local`,
    `tier_2_balanced`, `tier_3_deep`) edited via **`⚙ Settings`**.
  - Precedence: `bot.model_name` -> `repo_config.default_model` ->
    `repo_config.model_tier_map[model_tier]` -> `model_tier` fallback. Trailing `/v1` or `/v1/` endpoints on
    `local_http` / `official_api` automatically normalize to
    `/v1/chat/completions` before SSRF/loopback resolution.
- **Event Watchers (`watch_globs`) & Scheduled Truthfulness:**
  - `trigger.type: event` requires non-empty POSIX `watch_globs` (no `..` or
    leading `/`). Trigger matching event bots deterministically via:
    `bcb run --on-event` (`--base-ref`, `--files`, `--include-working-tree`),
    enforcing per-bot `AtomicFileLock`, cooldowns, and `TriggerHash` dedup.
  - `bcb schedule` resolves `--cron` from the target bot's `trigger.cron` when
    omitted; **Bots-Profile** displays a read-only `Sched` badge powered by
    `inspect_schedule_status`.
- **On-Demand Dispatch (`Run` / `Summon`) & `Clear STUCK` Recovery:**
  - **IDE bots (`llm_backend: ide`):** Click **Summon** in **Bots-Profile** or Workshop
    -> **Summon in New Chat** launches a fresh background chat thread directly
    via `sendMessage(..., target: "new")` without a blocking
    `updateModelContext` call (or copies the prompt / prints a
    `bcb run <name> --repo "<path>"` fallback), tracks the thread ID chip,
    and instructs the worker to drive the 3-step IDE Swarm Bridge CLI:
    1. `bcb stage <bot> pulling_inbox --repo . --note "<activity>"`
    2. `bcb worktree <bot> --repo . --json` (creates `.bcb/worktrees/<task_id>` + `bot/*` branch cleanly without touching `main`)
    3. Edit ONLY inside `<worktree_path>` (never `main` or existing test files), then run:
       `bcb submit <bot> --repo . --worktree "<worktree_path>" --summary "<summary>" [--regression-test <path>] --json`
       (auto-commits isolated worktree changes, enforces Gate 2A Oracle including `node --test` / `pytest`, runs Gate 2B Judge, tags real 3-way conflicts, increments `runs_today`, sets `stage="ready"`, and cleans up temporary worktree).
    For strictly read-only `project_researcher` workers, skip `bcb worktree` and submit via `bcb submit <bot> --repo . --digest-file <md> --summary "<summary>" --json`.
  - **HTTP bots (`local_http` / `official_api`):** Click **Run** ->
    `app_preview_action(action="queue_task")` -> `app_confirm_action` writes a
    validated addressed task under `.bcb/inbox/` (standalone) or
    `projects/<slug>/inbox/` (ecosystem) and can optionally spawn a detached
    background worker (`bcb run <name> --from-inbox`).
  - **STUCK recovery:** Use **Clear STUCK** on **Bots-Profile** cards, Workshop Inspector,
    or Exceptions (`clear_stuck` 2-step confirmation) to reset `STUCK` and
    `consecutive_failures` back to `idle` with an audit log entry.

## Workspace Switcher, 1-Click Repo Init & Node Oracle (`v1.5.0`)

- **Global `bcb` CLI on `PATH`:** Plugin `bin/bcb` sits alongside `bin/bcb-mcp`
  and resolves symlinks safely via `readlink`, so any project window or summoned
  chat thread can execute `bcb ...` directly.
- **Header Workspace Switcher:** Use the repository selector dropdown in the
  dashboard header to switch between active, Ecosystem-registered, and recent
  local repositories (or `Open path...` for any arbitrary local git repo).
  Saved `selected_repo` is respected on cold boot without adding an 8th MCP tool.
- **1-Click `init_repo` & Language Auto-Detection:** Switching to a git repo
  with `0` configured bots surfaces **Initialize BCB in this repo** (`init_repo`
  2-step preview/confirm), scaffolding `.bcb/config.yaml`, `.bcb/bot-ledger.json`,
  `.bot-proposals/`, and non-existing starter `.bots/*.md` files without
  overwriting existing manifests. Both `bcb init` and `init_repo` auto-detect
  `["node", "--test"]` vs `["pytest", "-q"]`.
- **Gate 2A Node / TAP Support:** `oracle.py` natively parses Node built-in
  `node --test` (`ℹ pass N` / `ℹ fail M`) and TAP (`# pass N`) output,
  including Red-to-Green verification, with the same G4 test-immutability lock.
- **Smooth Enable & Apply Receipt:** Clicking `Paused` on a manifest-disabled
  bot (`enabled: false` in `.bots/<name>.md`) opens **Configure** pre-checked
  `enabled: true` for 1-click diff approval; applying a **For Review** proposal
  reports the created short commit SHA and `git reset --hard HEAD~1` undo hint.
- **Antigravity Project Chat Swarm Orchestration:**
  - Treat the Antigravity chat window as coordinator: read `.bots/*.md` specs
    to pick specialist personas, delegate isolated research/fixes to subagents
    or dispatch `bcb run <name> --repo .` / `bcb run --on-event`, and route all
    resulting patch bundles back through **For Review**.

## Clean Workshop Stream, Lifecycle Honesty & Shared Sprint CLI (`v1.6.0`)

- **Compact Overhead Tags & Collapsible Left Live Stream Panel:**
  - Workshop overhead tags show only `<name> · <1-word status>` (`coding`, `auditing`, `testing`, `researching`, `planning`, `delegating`, `ready`, `stuck`) with idle bots quiet at their **Bot Desks** (`<= 6` visible non-selected pills + `+N more`).
  - Click any bot sprite or the **Stream** toolbar button to expand the collapsible left Live Stream panel (stacked automatically below `< 640px`), backed by a `25`-entry FIFO redacted `stage_log` ring buffer in `.bcb/bot-ledger.json`.
- **Automatic Bot Desks Return & Summon Single-Flight Lock:**
  - Confirming **Apply**, **Draft PR**, **Ask to Revise**, or **Dismiss** automatically returns the owning bot from `ready` -> `idle` under lock once `0` pending proposals remain for that bot (without interrupting a bot already working on another task).
  - Read-only pipeline bots (`researcher`, `planner`, `auditor`, `tester`) with `0` pending proposals decay cleanly from `ready` -> `idle` after `60 s` while preserving their `stage_log` stream history.
  - Clicking **Run / Summon** from Workshop opens inline inside Workshop (no tab redirect), immediately activates optimistic `booting` (`Working...`) locking duplicate clicks for `90 s` or until server `stage_updated_at` advances, and offers **Copy Summon Prompt** in Global Sidebar views.
- **Shared-Worktree Sprint Pipeline (`bcb sprint`) & Quarantine Recovery:**
  - Coordinate multi-bot agile loops cleanly via `.bcb/sprint.json`:
    - `bcb sprint init <sprint-id> --repo . --goal "<goal>" --max-loops 3 --json`
    - `bcb sprint attach-worktree <sprint-id> --repo . --worktree "<wt>" --owner builder --json`
    - `bcb sprint handoff <sprint-id> --repo . --phase AUDIT --to auditor --note "<msg>" --json`
    - `bcb sprint status --repo . --json` and `bcb sprint complete|abort <sprint-id> --repo . --json`
  - Pass `--keep-worktree-on-quarantine` to `bcb submit` when iterating interactively so Gate 2B `Q < threshold` (`exit 3`) preserves the worktree & branch alongside an actionable recovery hint.
  - `bcb status --repo . --json` merges `.bots/*.md` discovery cleanly with `.bcb/bot-ledger.json` and surfaces active `sprint_state`.

## Sprint Ergonomics, Fair Gate Scoring & Audited Test Migration (`v1.7.0`)

- **1-Command Sprint Handoffs (`--auto-stage`):** Pass `--auto-stage` to `bcb sprint init|attach-worktree|handoff|complete|abort` to update `.bcb/sprint.json` and `.bcb/bot-ledger.json` together (moving outgoing active bots to `ready`/`idle` without touching `STUCK`/`idle` bots, and moving the incoming bot to its phase-matched stage). Consecutive identical `(phase, bot)` transitions without an intervening audit coalesce cleanly without duplicate history entries.
- **Linked Winning Proposals (`complete --proposal-id`):** Record the verified **For Review** bundle on sprint completion via `bcb sprint complete <sprint-id> --repo . --proposal-id <proposal_id> --auto-stage --json` (validated against `.bot-proposals/` or `.bot-proposals/applied/` and displayed in the Workshop Sprint Strip).
- **Fair `S_blast` for Compiled Bundles & Worktree Key Alias:** Compiled/minified bundles (`*.bundle.js`, `*.min.js`, `*.min.css`, `*.js.map`, `*.css.map`) are excluded from `blast_radius_loc` and the `> 4 files` blast penalty while remaining fully scanned by `forbidden_paths`, secret redaction, and G4 (lockfiles stay protected at `+0.30`). `bcb worktree --json` emits both `worktree` and `worktree_path`.
- **Audited Owner-Approved Test Migration:** G4 locks existing tests by default on `bcb submit` (printing an actionable `recovery_hint` on rejection). Only when the repository owner explicitly approves migrating existing tests may a submit pass `--allow-test-edit`, which is recorded in `.bcb/audit.jsonl`.

## Sample A Office UI, 3-Tier Defaults, Skills & Ephemeral Specialists (`v1.9.0`)

- **Sample A Dashboard Layout:** Opens on **Workshop** with cutaway partitioned Office rooms, `2x4` **Bot Desks**, collapsible **Executive Metrics**, top-bar **`? Guide`** + **`⚙ Settings`** (available on all 4 tabs), **`For Review`** (housing the role filter), **`Bots-Profile`** (with **`+ Create New Bot`** and Quick-Start Templates), and **`History`**. (Internal `ui_state` keys stay compatible; exact `7` MCP tools & `5` `ui_state` keys preserved.)
- **3-Tier Precedence & Hermes Thinking Effort (`off..max`):** Each bot resolves `(model, thinking_effort)` cleanly via `1) Bot-Profile > 2) Workspace 1. Defaults > 3) Role Fallback` (`Defaults` never override explicit bot configurations). Standardized thinking budgets (`off=0`, `low=2048`, `mid=8192`, `high=16384`, `xhigh=32768`, `max=65536`) automatically clamp to supported model ceilings and show an inline routing badge.
- **2 Ways to Create Bots, Progressive Skill Discovery & Zero-Delete Retirement:**
  - Create bots from **Bots-Profile → + Create New Bot** or Antigravity chat (`/bcb create`).
  - Run `bcb skills list --repo . --match "<query>" --json` to scan installed skill frontmatter first and load matched `SKILL.md` instructions only when dispatched.
  - Pass `--thinking-effort`, `--ephemeral --sprint-id <id>`, and `--skill <name>` to `bcb bot create` (refuses overwriting permanent bots with `--ephemeral`).
  - Archive finished specialists safely to `.bots/retired/` via `bcb bot retire <name> --repo .` (and automatically on `bcb sprint complete|abort --auto-stage`).
- **Live Cloud Intelligence (`$0.00/mo` offline baseline):** Resolves `BCB_GEMINI_API_KEY` with fallback to `GEMINI_API_KEY`, uses `POST /v1beta/decisions` (`0` output tokens) + 768-dim vector memory with SQLite `?mode=ro` reads, out-of-lock embedding computation, 3-error circuit breaker, and **⚙ Settings → 3. Smart Features → Test Connection** / **Index Memory**.

## Proactive Concurrent Antigravity-Native Squads (`v1.10.0`)

- **1-Command Proactive Wave Orchestrator (`bcb orchestrate`):**
  - Run `bcb orchestrate "<goal>" --repo . --activate --auto-stage [--spawn-ephemeral] [--bot-owns "<bot>=<glob>"] [--no-contract-freeze] --render-workflow <path.py> --json` to run Smart Routing, Project Memory, strict skill-gap assessment (`min_score=0.75`), automatic disjoint file-ownership partitioning (protecting pre-existing tests per G4; explicit `--bot-owns` scopes Wave 1 strictly to the named bots), sprint + worktree provisioning, and immediate concurrent Wave 1 fanout in a single command. Multi-builder workflows automatically prepend a fast read-only **Wave 0.5 Interface Contract Freeze** so parallel builders share locked signatures and single-source-of-truth rules (`--no-contract-freeze` to opt out).
- **Anti-Linear Concurrent Dispatch Rule:**
  - When Wave 1 (`BUILD`, `AUDIT`, or `RESEARCH`) or Wave 2 (`AUDIT`) contains `2+` bots, **NEVER** execute them serially in one chat turn. Launch the rendered workflow via Antigravity `run_workflow(ScriptPath=...)` (`parallel(items, fn)` across all bots in the wave) OR dispatch every `parallel_subagent_calls[]` entry simultaneously in one turn via `invoke_subagent` (pinned to each bot's resolved 3-tier model).
- **Hardened Machine Contracts:**
  - `bcb review --list|--show|--apply|--draft-pr|--revise|--dismiss --json` emits uniform `{"ok": true|false, ...}` envelopes while keeping legacy non-`--json` output backward-compatible.
  - `bcb skills list --match` and `bcb sprint fanout` strip stop words, enforce `min_score >= 0.75`, and surface explicit `skill_gap` / `filtered_low_confidence` signals instead of injecting noisy weak skills.
  - `bcb decide --kind route --phase <PHASE> --department <DEPT>` and `bcb sprint fanout` keep `decision_advice` strictly phase-coherent (`phase_coherent: true`), and mid-sprint `bcb stage` preserves `active_task_id` when `--task-id` is omitted.

## Open-Plan Workshop, 2-Layer Watchdog & Alignment Gate, and 1-Shot Auto-Rescue (`v1.11.0`)

- **Option A `8×8` Open-Plan Studio & Auto-Squad Visibility:**
  - Workshop drops all `14` interior walls in favor of outer cutaway back walls (`x=0`, `y=0`), `4` colored recessed floor zone rugs, and `3` department **Team Desk Pods** (`12` primary desks, `>= 1.25`-tile spacing) rendered dynamically only for visible bots.
  - Default **Auto-Squad** filter displays `participants ∪ active_bots` during active sprints (or completed sprints with unapplied proposals) and `enabled: true` bots when idle, while **Safety Override** keeps any `STUCK`, booting, or active bot visible at all times (`STUCK` routes to the clickable **Alert** station). Toggle **`Squad / All Bots`** and **`Spotlight: ON | OFF`** locally in the Workshop header (`7` MCP tools & `5` `ui_state` keys preserved; **Bots-Profile** always stays unfiltered).
- **2-Layer Watchdog (`$0`) + Decisions API Alignment Gate (`0` Output Tokens):**
  - `bcb sprint fanout` (`BUILD`) persists `sprint_owned_globs` on `.bcb/sprint.json` so file ownership survives `AUDIT` transitions.
  - `bcb watchdog check` and `bcb submit` deterministically enforce `changed_files ⊆ allowed_owns` (`scope_fence_violation`, exit `2`), `0` writes for `audit`/`research` (`readonly_violation`, exit `2`), and diff-churn caps (`50` files / `3,000` LOC, `--allow-large-diff` audited bypass). `bcb watchdog sweep [--auto-trip-stuck]` detects stalled stages (`> 900 s`) while `get_dashboard_state` surfaces `stale_stage_seconds` read-only (`0` writes).
  - `bcb decide --kind align` (`POST /v1beta/decisions`, `0` output tokens, fail-open offline) gates `bcb submit` during sprints (`--check-alignment` / `--skip-alignment`), bouncing `SCOPE_DRIFT` or `INCOMPLETE` at confidence `>= 0.70` with exit code `3` while preserving the worktree for Auto-Rescue.
- **Strictly Bounded 1-Shot Auto-Rescue & Workshop Alert Recovery:**
  - Rendered concurrent workflows embed `max_auto_rescues_per_bot = 1` (`--no-auto-rescue` to opt out) using `compute_rescue_escalation` (effort bump → Tier 3 Deep model escalation → distinct `bug_hunter` handoff → fresh diagnostic retry), re-activating the rescued bot via `bcb sprint fanout`, and failing closed to `STUCK` (`rescue_attempted: true`) on a second failure.
  - Clicking a `STUCK` bot or the clickable **Alert** beacon in Workshop exposes `blocked_reason`, `rescue_attempted`, **Clear STUCK**, and 1-click **Retry Stronger** (reusing 2-step `clear_stuck` confirmation + pre-filled **Run Task** drawer).

### Engineering & Audit Invariants (`v1.11.0`)

- **Vendor-Neutral Prefills & Prose (`MODEL_RE` Contract):** Never inject AI vendor or model names into UI prefills, task templates, Obsidian vault notes, or `SKILL.md` prose validated by `linter.validate_markdown_note(..., check_banned_prose=True)`. Map model selections to vendor-neutral tier labels (`Deep Planning tier`, `Standard Build tier`, `Fast Balanced tier`, `Escalated tier`) and assert zero `MODEL_RE` matches across both preset and custom/third-party IDs.
- **Redact Secrets Before Truncation & Recursively in Audit Logs:** When bounding untrusted files or diagnostics (contracts, diffs, failure signatures, audit payloads), read up to a safe cap (`<= 64 KiB`), run `redact_secrets()` **before** truncating to the output budget (`4096 B` / `128 chars`), recursively redact nested dicts/lists in `.bcb/audit.jsonl`, and write non-vacuous tests confirming the persisted redacted value is non-empty (e.g., `stage="stuck"` for `last_failure_sig`).
- **Noise-Free Index + Binary Worktree Snapshots:** Read-only worktree snapshots must explicitly ignore ephemeral runtime/cache paths (`.bcb/`, `.bot-proposals/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `*.pyc`, `*.pyo`), force `PYTHONDONTWRITEBYTECODE=1` on auditor test commands, and hash `HEAD` + staged index (`git diff --cached --raw --no-abbrev HEAD`) + streaming SHA-256 bytes of modified/untracked files so binary edits and staged mutations are never missed.
- **Immutable `owner_bot` Across Rescue Handoffs & Post-Confirm Poll Drain:** Carry immutable `owner_bot` alongside `executed_by` on handoff/rescue runs so per-builder scope checks and culprit attribution key off `run.get("owner_bot") or run["bot"]`. In polling dashboards, drain `while (activeLoad) { await activeLoad; }` before calling `loadDashboard(true, true)` after any mutating `app_confirm_action`, and scroll newly minted `.bcb-confirm-bar` banners into view for `380px` side panes.

## Sample C Guided Command Rail, `full_file` Handoff & Auto Visual Check (`v1.12.0`)

- **Sample C · Guided Command Rail UI:** Sticky left rail (`overflow-x: clip`), sprint stepper (`PLAN / BUILD / AUDIT / SUBMIT / Completed / Aborted`), orphan sandbox `Clean Now` 2-step banner, **For Review** inbox/detail split (`j`/`k` navigation with modifier guard and collapsed disclosures), **Bots** pod accordions (empty pods disabled), and non-overlapping slide-over Workshop inspector inside `stageEl` with dock static below `stageEl`.
- **Full-File Handoff Artifacts (1B):** Default `HandoffConfig.mode = "full_file"` writes uncut secret-redacted artifacts (`<= 512 KiB`, `0o600`) under `.bcb/runs/<sprint_id>/` strictly after `sprint.init_sprint` (with rollback cleanup), injecting artifact pointers into both `worker_prompt` and `parallel_subagent_calls`.
- **Auto `.html` Visual Check (2A):** Wave 2 automatically triggers `bcb watchdog visual-check` when `.html`/`.htm` files change (or `visual_qa_enabled` is enabled), failing open (`skipped: true`, exit `0`) when no optional browser runtime is installed and routing untouched fallback HTML issues to advisory `visual_check_warnings` instead of `blocking`.

### Engineering & Audit Invariants (`v1.12.0`)

- **Zero-Allowlist AST Invariant Gates:** Keep AST redaction-slice and state-file loader gates allowlist-free — scope skips strictly to the canonical safe-clip helpers inside `linter.py` (`redact_and_clip`, `redact_and_tail_clip`, `redact_and_clip_utf8`), and include negative meta-tests covering local vars, reassignments (`r = r[:N]`), branches, binops, f-strings, generated workflow scripts, and `json.load` / `from json import loads` / intermediate variables.
- **Two-Pass Escape-Stripped Secret Redaction (Never Slice First):** Strip 7-bit/C1 CSI, OSC (including unterminated `\r?\n`), C1 OSC, DCS, and ISO-2022 escapes in an offset-mapped first pass inside the canonical redactor before space normalization. Always redact full input *before* slicing or bounding (`skills.py`, `orchestrator.py`), preserve benign trailing `[`, and verify `redact_and_tail_clip` validates the full `[REDACTED:...]` span at every cut position.
- **CPython 3.12 `dir_fd` + `O_NOFOLLOW` Feature Detection:** On Linux CPython 3.12, `os.replace` and `os.lstat` are omitted from `os.supports_dir_fd`. Gate `dir_fd` atomic writes on `os.open`, `os.rename`, and `os.stat` in `os.supports_dir_fd` plus `os.stat` in `os.supports_follow_symlinks`, call `os.stat(..., dir_fd=..., follow_symlinks=False)` and `os.fchmod(fh.fileno(), 0o600)`, and verify the branch evaluates `True` on the project `.venv`.
- **`AtomicFileLock` Suffix Discipline & Error Wrapping:** Always pass the **target** file path (`state / "sprint.json"`), never `*.lock`, to `AtomicFileLock` (avoiding double `.lock.lock`). Wrap lock acquisition in domain error translators (`_strict_sprint_lock`), preserve partial cleanup progress and `audit_warning` on `WorktreeError`/`OSError`/`LockError`, and test real audit timestamp helpers (`_iso_utc(_utc_now())`) by asserting call counts and error text.
- **Shared Allowlists & Process-Group Timeout Kill for Optional Probes:** Share single module-level allowlist constants (`_ALLOWED_VISUAL_SEVERITIES`, `_ALLOWED_VISUAL_KINDS`) across probe producer and parent sanitizer. Isolate optional subprocess probes via `subprocess.Popen(..., start_new_session=(os.name == "posix"))` with `os.killpg(..., signal.SIGKILL)` on timeout, block `file://` under `--url`, check control characters *before* `.strip()`, and route untouched fallback HTML visual findings to `visual_check_warnings`.
- **MCP Tool Enum Parity & Overlay CSS Discipline:** Assert `set(get_args(Literal)) == set(actions.VALID_ACTIONS)` and run a non-mocked `mcp.call_tool(...)` test so tool schemas never drift. In single-file dashboards, keep toolbars static below the stage, never cascade `line-height: 0` onto text overlays (set explicit `line-height: 1.45` on inspectors), guard every `Escape` handler with one shared `isBlockingOverlayOpen()` helper, and escape dynamic `data-focus-key` values in `querySelector`.
- **Multi-Cycle Fresh-Eyes `/loop-audit`:** After every bug-fix batch, run fresh read-only delta verifiers until every scope returns `VERDICT: CLEAN` (`0 Critical / 0 High / 0 Medium`).
- **Persist Audit Artifacts Before Cap Abort & Sync Report Counters:** Write `audit_round_N_findings.json` strictly before `if round_idx >= MAX_AUDIT_LOOPS:`, set `report["audit_rounds_run"]` strictly after `pre_audit_snap` succeeds, populate `report["final_audit_findings_file"]` on every post-audit abort path, and record `watchdog_rescue_runs` across all rescue sites (`rescue_pb`, `rescue_wd`) so `html_targets` scans them too.
- **Delta-Aware Wave 2 Re-Audits with Fail-Closed Git-Verified Scope:** Build Wave 2 delta focus exclusively from git-verified `checked_files` validated by a fail-closed `_safe_rel_audit_paths` helper (return `[]` and fall back to full audit if any entry is non-string, empty, absolute/traversal, whitespace/control/delimiter-bearing, `>200` chars / redacted, or `>50` items — never trust worker self-reported `files_modified`), and preserve blocking coverage for functional, security, crash, contract, data-integrity, performance, and newly introduced UX/accessibility regressions on the final round.
- **Cross-Auditor Dedup & Spoof-Resistant Finding Ingest:** Whitelist finding keys on Wave 2 ingest (`severity`, `file`, `detail`, optional `fix_hint`) and set `auditor` server-side (stripping spoofed `auditors`). Clean with `max_len=1024` before stripping `WORKTREE`/`REPO` + `realpath` prefixes, preserve `:line[:col]` and POSIX case, align clip budgets (`240`) across dedup & formatter, deduplicate auditor lists via O(N) sets, and place shared workflow helpers (`_merge_run_files`, `_safe_rel_audit_paths`) at top level before every caller.
- **Non-Hijackable System-Browser Fallback & Narrow Launch Recovery:** Never use `shutil.which()` (CWD/worktree hijack risk) to locate system Chromium; check OS system install paths first, then scan only absolute existing non-worktree `PATH` directories checking `os.path.isfile(real)` + `os.access(real, os.X_OK)` while preserving wrapper symlink paths for Snap multicall `argv[0]` dispatch. Catch missing-binary errors narrowly (`FileNotFoundError`, `"executable doesn't exist"`, or download prompt excluding `"install-deps"` / `"missing dependencies"`), classify timeouts with `isinstance(exc, TimeoutError) or "timeout" in low`, and wrap `context.close()` / `browser.close()` in `try/finally`.
