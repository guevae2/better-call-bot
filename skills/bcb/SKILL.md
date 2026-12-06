---
name: bcb
description: >-
  Quick trigger alias for Better Call Bot (BCB): run a multi-bot agile sprint,
  summon a `.bots/*.md` worker, open the BCB Workshop / Morning Review
  dashboard, or inspect pending `.bot-proposals` bundles in any workspace.
---

# BCB Quick Trigger

This is the short alias for the **Better Call Bot (`better-call-bot`)** skill.

## Fast Window Actions

1. **Open Workshop / Morning Review UI:** Call MCP tool `open_bcb_dashboard` (`tab="workshop"` or `tab="morning_review"`).
2. **Run a Multi-Bot Agile Sprint (`v1.7.0`):**
   - Inspect `.bots/*.md` manifests and start a bounded sprint with `--auto-stage`:
     - `bcb sprint init <sprint-id> --repo . --goal "<goal>" --max-loops 3 --auto-stage --json`
   - Provision one isolated worktree and attach it:
     - `bcb worktree builder --repo . --json` (exposes both `worktree` and `worktree_path`)
     - `bcb sprint attach-worktree <sprint-id> --repo . --worktree "<wt>" --owner builder --auto-stage --json`
   - Handoff phases in one command (`RESEARCH` -> `PLAN` -> `BUILD` -> `AUDIT` -> `TEST` -> `SUBMIT`):
     - `bcb sprint handoff <sprint-id> --repo . --phase AUDIT --to auditor --note "<msg>" --auto-stage --json`
   - Verify & submit inside the isolated worktree (never edit main directly or existing tests without explicit owner approval):
     - `bcb submit builder --repo . --worktree "<wt>" --regression-test <test> --keep-worktree-on-quarantine --summary "<summary>" --json`
   - Link the verified proposal and complete the sprint:
     - `bcb sprint complete <sprint-id> --repo . --proposal-id <proposal_id> --auto-stage --json`
3. **Full Safety & Authoring Reference:** Follow all `mode: semi` vs `mode: auto` guardrails, 3-gate scoring, and Morning Review approval rules in the `better-call-bot` skill.
