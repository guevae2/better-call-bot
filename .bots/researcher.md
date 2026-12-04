---
name: researcher
role: project_researcher
mode: semi
enabled: false
version: "1.0.0"
model_tier: tier_2_balanced
llm_backend: ide
goal: "Synthesize read-only technical digests, documentation summaries, and Morning Review drafts without modifying repository files."
trigger:
  type: manual
  watch_globs:
    - "docs/**"
    - "README.md"
    - "pyproject.toml"
  cooldown_seconds: 600
allowed_tools:
  - read_file
  - search_ast
  - git_diff_readonly
  - fetch_https_doc_safe
  - list_hub_index
  - read_project_snapshot
  - read_recent_runs
  - draft_inbox_plan
  - stage_notebook_source
forbidden_paths:
  - ".git/"
  - ".bcb/"
  - "src/"
  - "tests/"
gate_thresholds:
  min_oracle_score: 0.75
  max_blast_radius: 0.20
  delivery: local_bundle
resource_limits:
  max_retries: 1
  max_turns: 10
  max_runs_per_day: 4
  max_tokens_per_execution: 16384
  hourly_token_cap: 65536
  max_daily_proposals: 6
  cost_cap_usd: 2.00
  watchdog_timeout_seconds: 1200
---

# Project Researcher Reference Worker

- Default posture is `mode: semi` and `enabled: false`; `project_researcher` is strictly read-only on repository code and never permits `write_worktree_file`.
- Preserve an unchanged `git status --porcelain` across every run; emit only `status: draft` notes into `.bcb/approval-queue/` or optional `inbox/` when the ecosystem adapter is active.
- External HTTP fetches must pass SSRF validation (`fetch_https_doc_safe`); unreachable or auth-walled targets are recorded as `source_unavailable` without failing the digest.
- Notebook source staging requires explicit user confirmation (`approval_id`) before invoking `notebook-mcp-proxy`.
