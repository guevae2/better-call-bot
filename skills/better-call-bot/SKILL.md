---
name: better-call-bot
description: >-
  Author declarative .bots/*.md workers, enforce semi vs. auto safety rules,
  and triage verified .bot-proposals bundles in the Better Call Bot Morning
  Review workflow.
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
  `scoring` -> `ready`/`stuck`) with active-only `4 s` polling. Transient
  stages without a live PID lease after `120 s` auto-heal to `idle` or `stuck`.
- **Workshop Tab (`v1.3.0`):** Switch to **Workshop** (`tab="workshop"`) to view a
  `320×180` 2:1 dimetric pixel-art canvas showing workers walking between
  stations (`Inbox Bench`, `Work Terminal`, `Test Rig`, `Judge Desk`,
  `Ready Shelf`, `Waiting Couch`) + a pulsing `stuck_alarm` beacon when any
  worker is `STUCK`, with hover tooltips, worker inspector links,
  Dark/Light palettes, and `Motion: Auto | Static` CPU gating (`0%` when paused).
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
