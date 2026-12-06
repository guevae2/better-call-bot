---
name: bcb
description: >-
  Quick trigger alias for Better Call Bot (BCB): run parallel department squads,
  summon or create specialist `.bots/*.md` workers, open the BCB Workshop /
  Morning Review dashboard, or inspect pending `.bot-proposals` bundles in any
  workspace.
---

# BCB Quick Trigger

This is the short alias for the **Better Call Bot (`better-call-bot`)** skill.

## Fast Window Actions

1. **Open Workshop / Morning Review UI:** Call MCP tool `open_bcb_dashboard` (`tab="workshop"` or `tab="morning_review"`).
2. **Run a Parallel Department Sprint (`v1.8.1`):**
   - **Single-Team Trigger shortcut** (e.g. `"/bcb trigger the audit team"`):
     - `bcb sprint init <sprint-id> --repo . --goal "<goal>" --max-loops 3 --auto-stage --json`
     - `bcb sprint fanout <sprint-id> --repo . --department <command|research|build|audit> --auto-stage --json` *(automatically selects up to `max_parallel` enabled bots from that team and defaults `--phase`; concurrent `BUILD` with 2+ bots still requires disjoint `--bot-owns` globs)*
   - Or fan out explicit bots inside a 3-way **Audit** squad (`logic-auditor`, `security-auditor`, `ux-qa-auditor`):
     - `bcb sprint fanout <sprint-id> --repo . --phase AUDIT --department audit --bots logic-auditor,security-auditor,ux-qa-auditor --auto-stage --json`
   - Fan out a parallel **Build** squad inside one shared worktree using strictly disjoint `--bot-owns` globs:
     - `bcb worktree builder --repo . --json` (exposes both `worktree` and `worktree_path`)
     - `bcb sprint attach-worktree <sprint-id> --repo . --worktree "<wt>" --owner builder --auto-stage --json`
     - `bcb sprint fanout <sprint-id> --repo . --phase BUILD --department build --bot-owns "core-builder=src/sim/**" --bot-owns "ui-builder=src/app/**,*.html" --auto-stage --json`
   - Check in each worker as it finishes (read-only departments return immediately to `idle`):
     - `bcb sprint checkin <sprint-id> --repo . --bot <name> --note "<summary>" --auto-stage --json`
   - Verify & submit inside the isolated worktree (never edit main directly or existing tests without explicit owner approval):
     - `bcb submit builder --repo . --worktree "<wt>" --regression-test <test> --keep-worktree-on-quarantine --summary "<summary>" --json`
   - Link the verified proposal and settle all non-proposal sprint bots immediately back to the Waiting Couch:
     - `bcb sprint complete <sprint-id> --repo . --proposal-id <proposal_id> --auto-stage --json`
3. **Specialist Bot Factory (`Guided /grill-me` or `Full-Auto`):**
   - **Guided:** Ask up to 3 focused questions (department, file/tool boundaries, acceptance rules), then scaffold via `bcb bot create`.
   - **Full-Auto:** Infer the needed specialist from the user's prompt and run:
     - `bcb bot create <name> --repo . --department <command|research|build|audit> --goal "<goal>" --instructions "<rules>" --json`
4. **Opt-In Cloud Helpers (off by default, `$0.00/mo` offline baseline):**
   - `bcb decide --repo . --kind route|rank|visual [--prompt "..."] [--screenshot <png>] --json`
   - `bcb memory index --repo . [--all-repos] --json` and `bcb memory query "<query>" --repo . --top-k 5 --json`
5. **Full Safety & Authoring Reference:** Follow all `mode: semi` vs `mode: auto` guardrails, 3-gate scoring, and Morning Review approval rules in the `better-call-bot` skill.
