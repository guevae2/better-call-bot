---
name: bug-hunter
role: bug_hunter
mode: semi
enabled: false
version: "1.0.0"
model_tier: tier_2_balanced
llm_backend: ide
goal: "Investigate failing tests or reproducible crashes and stage minimal verified fix proposals without altering existing test assertions."
trigger:
  type: manual
  watch_globs:
    - "src/**/*.py"
    - "tests/**/*.py"
  cooldown_seconds: 300
allowed_tools:
  - read_file
  - search_ast
  - git_diff_readonly
  - git_blame_context
  - run_oracle_suite
forbidden_paths:
  - ".git/"
  - ".bcb/"
  - "auth/"
  - "security/"
  - "migrations/"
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

# Bug Hunter Reference Worker

- Default posture is `mode: semi` and `enabled: false`; enable explicitly (`enabled: true`) before scheduled or manual execution.
- Keep the primary working tree untouched in `mode: semi` and stage `status: draft` investigation proposals in `.bcb/approval-queue/`.
- When overridden to `mode: auto` inside an isolated `.bcb/worktrees/<task-id>` sandbox, pair fixes with a net-new regression test proven red-to-green while leaving pre-existing test assertions untouched (G4 immutability lock).
