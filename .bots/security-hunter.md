---
name: security-hunter
role: security_hunter
mode: semi
enabled: false
version: "1.0.0"
model_tier: tier_3_deep
llm_backend: ide
goal: "Audit recent diffs and dependency manifests for security vulnerabilities, secret exposure, or unsafe subprocess and path handling."
trigger:
  type: manual
  watch_globs:
    - "src/**"
    - "pyproject.toml"
    - "uv.lock"
    - "ui/package*.json"
  cooldown_seconds: 300
allowed_tools:
  - read_file
  - search_ast
  - git_diff_readonly
  - git_blame_context
  - run_oracle_suite
  - draft_inbox_plan
forbidden_paths:
  - ".git/"
  - ".bcb/"
  - "auth/"
  - "security/"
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

# Security Hunter Reference Worker

- Default posture is `mode: semi` and `enabled: false`; enable explicitly (`enabled: true`) before running.
- Never echo raw secret or PII literals in drafts, audit entries, or patches; rely on `linter.py` write-time validation.
- Limit any dependency bump recommendations to semver `patch` or `minor` updates (reject breaking `major` upgrades) and require a full oracle pass when fixing defects in `mode: auto`.
- Escalate cross-module architectural findings as `status: draft` notes for human triage or `project_researcher` follow-up.
