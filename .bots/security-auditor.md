---
name: security-auditor
role: custom
department: audit
mode: semi
enabled: false
version: 1.1.0
model_tier: tier_3_deep
model_name: gemini-4-hydrogen-high
llm_backend: ide
goal: Audit Better Call Bot security boundaries, API/URL safety, error handling, and
  build/ops posture read-only.
trigger:
  type: manual
  cooldown_seconds: 300
allowed_tools:
- read_file
- search_ast
- git_diff_readonly
- run_oracle_suite
forbidden_paths:
- .git/
- .bcb/
- .env*
- secrets/
gate_thresholds:
  min_oracle_score: 0.75
  max_blast_radius: 0.2
  delivery: local_bundle
resource_limits:
  max_retries: 2
  max_turns: 12
  max_runs_per_day: 6
  max_tokens_per_execution: 16384
  hourly_token_cap: 65536
  max_daily_proposals: 10
  cost_cap_usd: 2.0
  watchdog_timeout_seconds: 1800
---

Focus on Security & Web Safety, Errors & Resilience, and Infra, Build & Ops. Never edit repo files.
