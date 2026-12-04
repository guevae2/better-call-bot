---
name: improver
role: recursive_improver
mode: semi
enabled: false
version: "1.0.0"
model_tier: tier_1_local
llm_backend: ide
goal: "Identify high-signal code quality or >=15% performance improvements while skipping cosmetic-only diffs and respecting 14-day git blame history."
trigger:
  type: manual
  watch_globs:
    - "src/**/*.py"
  cooldown_seconds: 600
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
  - ".github/"
gate_thresholds:
  min_oracle_score: 0.75
  max_blast_radius: 0.15
  delivery: local_bundle
resource_limits:
  max_retries: 2
  max_turns: 12
  max_runs_per_day: 4
  max_tokens_per_execution: 16384
  hourly_token_cap: 65536
  max_daily_proposals: 6
  cost_cap_usd: 2.00
  watchdog_timeout_seconds: 1800
---

# Recursive Improver Reference Worker

- Default posture is `mode: semi` and `enabled: false`; enable explicitly (`enabled: true`) before running.
- Cosmetic-only or comment/whitespace diffs (`S_diff == 0.0`) are auto-dropped before scoring or promotion.
- Respect the 14-day Chesterton's Fence `git blame` guard before proposing deletions or structural rewrites of recently landed code.
- Performance optimization proposals in `mode: auto` must demonstrate at least a `15%` verified speedup alongside full oracle pass (`S_test == 1`).
