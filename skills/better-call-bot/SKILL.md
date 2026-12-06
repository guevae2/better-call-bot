---
name: better-call-bot
description: >-
  Trigger Better Call Bot (BCB) multi-bot sprints, run `.bots/*.md` workers in
  isolated git worktrees, open the BCB Workshop / Morning Review dashboard,
  enforce semi vs. auto safety rules, and triage verified `.bot-proposals`
  bundles from any workspace window.
---

# Better Call Bot (`BCB`)

Better Call Bot is a standalone repository worker engine with 3-gate
governance, isolated `git worktree` sandboxes, and a Morning Review UI.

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

## Morning Review Workflow

1. Open **BCB Morning Review** (side pane) or **BCB Command Center** (global)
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

## Fleet Telemetry, Pixel Workshop, `+ Add Bot` & Workspace Settings (`v1.3.0`)

- **Stage Progress & Auto-Heal:** Each Fleet card displays the 6-node
  lifecycle track (`pulling_inbox` -> `worktree` -> `running_tests` ->
  `scoring` -> `ready`/`stuck`) with live `stage_note`, elapsed active timer,
  and focus-safe `2.5 s` active / `6 s` idle polling on Fleet & Workshop.
  Transient stages without a live PID lease after `300 s` auto-heal to
  `idle` or `stuck`.
- **Workshop Tab (`v1.6.0`):** Switch to **Workshop** (`tab="workshop"`) to view a
  4-theme (`studio`, `skyship`, `island`, `cyber`) HiDPI 2.5D isometric canvas
  showing workers walking between stations (`Inbox Bench`, `Work Terminal`,
  `Test Rig`, `Judge Desk`, `Ready Shelf`, `Waiting Couch`) + a pulsing
  `stuck_alarm` beacon when any worker is `STUCK`. Overhead pills show compact
  `<name> · <1-word status>` (capped at 6 + clickable `+N more`); clicking any
  worker or `Stream` opens the collapsible Left Live Stream Panel, with
  `Motion: Auto | Static` CPU gating (`0%` when paused).
- **Zero-Secret Bot & Config Authoring (`G13`):**
  - Use **+ Add Bot** or **Configure** in the Fleet tab (`upsert_bot`) and
    **Workspace Settings** (`update_repo_config`) via `app_preview_action` +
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
    Fleet. `.bcb/config.yaml` supports `model_tier_map` (`tier_1_local`,
    `tier_2_balanced`, `tier_3_deep`) edited via **Workspace Settings**.
  - Precedence: `bot.model_name` -> `repo_config.model_tier_map[model_tier]` ->
    `model_tier` fallback. Trailing `/v1` or `/v1/` endpoints on
    `local_http` / `official_api` automatically normalize to
    `/v1/chat/completions` before SSRF/loopback resolution.
- **Event Watchers (`watch_globs`) & Scheduled Truthfulness:**
  - `trigger.type: event` requires non-empty POSIX `watch_globs` (no `..` or
    leading `/`). Trigger matching event bots deterministically via:
    `bcb run --on-event` (`--base-ref`, `--files`, `--include-working-tree`),
    enforcing per-bot `AtomicFileLock`, cooldowns, and `TriggerHash` dedup.
  - `bcb schedule` resolves `--cron` from the target bot's `trigger.cron` when
    omitted; Fleet displays a read-only `Sched` badge powered by
    `inspect_schedule_status`.
- **On-Demand Dispatch (`Run` / `Summon`) & `Clear STUCK` Recovery:**
  - **IDE bots (`llm_backend: ide`):** Click **Summon** in Fleet or Workshop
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
  - **STUCK recovery:** Use **Clear STUCK** on Fleet cards, Workshop Inspector,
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
  `enabled: true` for 1-click diff approval; applying a Morning Review proposal
  reports the created short commit SHA and `git reset --hard HEAD~1` undo hint.
- **Antigravity Project Chat Swarm Orchestration:**
  - Treat the Antigravity chat window as coordinator: read `.bots/*.md` specs
    to pick specialist personas, delegate isolated research/fixes to subagents
    or dispatch `bcb run <name> --repo .` / `bcb run --on-event`, and route all
    resulting patch bundles back through Morning Review.

## Clean Workshop Stream, Lifecycle Honesty & Shared Sprint CLI (`v1.6.0`)

- **Compact Overhead Tags & Collapsible Left Live Stream Panel:**
  - Workshop overhead tags show only `<name> · <1-word status>` (`coding`, `auditing`, `testing`, `researching`, `planning`, `delegating`, `ready`, `stuck`) with idle bots quiet on the Waiting Couch (`<= 6` visible non-selected pills + `+N more`).
  - Click any bot sprite or the **Stream** toolbar button to expand the collapsible left Live Stream panel (stacked automatically below `< 640px`), backed by a `25`-entry FIFO redacted `stage_log` ring buffer in `.bcb/bot-ledger.json`.
- **Automatic Waiting Couch Return & Summon Single-Flight Lock:**
  - Confirming **Apply**, **Draft PR**, **Ask to Revise**, or **Dismiss** automatically returns the owning bot from `ready` -> `idle` under lock once `0` pending proposals remain for that bot (without interrupting a bot already working on another task).
  - Read-only pipeline bots (`researcher`, `planner`, `auditor`, `tester`) with `0` pending proposals decay cleanly from `ready` -> `idle` after `60 s` while preserving their `stage_log` stream history.
  - Clicking **Run / Summon** from Workshop opens inline inside Workshop (no Fleet redirect), immediately activates optimistic `booting` (`Working...`) locking duplicate clicks for `90 s` or until server `stage_updated_at` advances, and offers **Copy Summon Prompt** in Global Sidebar views.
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
- **Linked Winning Proposals (`complete --proposal-id`):** Record the verified Morning Review bundle on sprint completion via `bcb sprint complete <sprint-id> --repo . --proposal-id <proposal_id> --auto-stage --json` (validated against `.bot-proposals/` or `.bot-proposals/applied/` and displayed in the Workshop Sprint Strip).
- **Fair `S_blast` for Compiled Bundles & Worktree Key Alias:** Compiled/minified bundles (`*.bundle.js`, `*.min.js`, `*.min.css`, `*.js.map`, `*.css.map`) are excluded from `blast_radius_loc` and the `> 4 files` blast penalty while remaining fully scanned by `forbidden_paths`, secret redaction, and G4 (lockfiles stay protected at `+0.30`). `bcb worktree --json` emits both `worktree` and `worktree_path`.
- **Audited Owner-Approved Test Migration:** G4 locks existing tests by default on `bcb submit` (printing an actionable `recovery_hint` on rejection). Only when the repository owner explicitly approves migrating existing tests may a submit pass `--allow-test-edit`, which is recorded in `.bcb/audit.jsonl`.

## Departments, Parallel Squads, Bot Factory & Opt-In Cloud Intelligence (`v1.8.1`)

- **Departments & Model Delegation:** `.bots/*.md` supports optional `department:` (`command`, `research`, `build`, `audit`, auto-inferred for legacy manifests) and enforces read-only tool guardrails on explicit `research` and `audit` bots. Newly scaffolded bots automatically inherit delegated default `model_name` assignments (planning/PM/testing vs. execution/audit defaults), configurable via the simplified Fleet and Workspace Settings preset dropdown (with `Custom / Local model...` support).
- **Single-Team & Parallel Department Squads (`bcb sprint fanout` & `checkin`):** `.bcb/sprint.json` v2 tracks `active_department`, `active_bots[]`, `max_parallel` (default `3`, max `6`), and `participants[]`. Trigger a single team in one command with `bcb sprint fanout <sprint-id> --repo . --department <team> --auto-stage --json` (which auto-selects enabled bots in that department and sets the default phase). Concurrent `BUILD` bots MUST claim strictly disjoint `--bot-owns` path/glob patterns (overlapping patterns fail closed before touching disk). `bcb sprint complete --auto-stage` logs a terminal `COMPLETE` entry and immediately returns all non-proposal sprint bots to `idle` on the Waiting Couch.
- **Specialist Bot Factory (`bcb bot create`):** Create task-specific `.bots/<name>.md` workers in Guided (`/grill-me`) or Full-Auto mode with strict `spec.py` validation and zero-delete `.bcb/spec-history/old/` archiving on `--force`.
- **Strictly Opt-In Decision Router & Cross-Project Memory:** Disabled by default (`$0.00/mo` offline baseline, `0` outbound calls). When opted in via `.bcb/config.yaml` (`intelligence.decision.enabled` / `intelligence.memory.enabled`) with a host environment API key variable (never stored in files), `bcb decide` (`route|rank|visual`) and `bcb memory index|query` provide cloud-assisted triage, screenshot QA, and cross-workspace recall — always failing open cleanly to local deterministic heuristics and lexical search when disabled or offline.
