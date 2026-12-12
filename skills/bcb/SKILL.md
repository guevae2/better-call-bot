---
name: bcb
description: >-
  Quick trigger alias for Better Call Bot (BCB): run parallel department squads,
  summon or create permanent or temporary `.bots/*.md` specialists, open the BCB
  Workshop / For Review dashboard, or inspect pending `.bot-proposals` bundles
  in any workspace.
---

# BCB Quick Trigger

This is the short alias for the **Better Call Bot (`better-call-bot`)** skill.

## Fast Window Actions

1. **Open Workshop / For Review UI:** Call MCP tool `open_bcb_dashboard` (`tab="workshop"`, `"morning_review"` for **For Review**, `"fleet"` for **Bots-Profile**, or `"history"`). Fresh workspaces default to **Workshop** with partitioned Office rooms, `2x4` **Bot Desks**, global **`? Guide`**, and **`⚙ Settings`** (3-tier hierarchy: `Bot-Profile > Workspace 1. Defaults > Role Fallback`).
2. **Discover Skills & Run a Parallel Department Sprint (`v1.9.0`):**
   - **Progressive Skill Discovery (PM / `/bcb create`):**
     - `bcb skills list --repo . --match "<goal>" --json` *(scans metadata frontmatter only; loads matched bodies cleanly)*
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
   - Link the verified proposal, settle non-proposal sprint bots to **Bot Desks**, and auto-retire matching `--ephemeral` specialists:
     - `bcb sprint complete <sprint-id> --repo . --proposal-id <proposal_id> --auto-stage --json`
3. **2 Ways to Create a Bot (`Bots-Profile -> + Create New Bot` or Chat `/bcb create`):**
   - **Guided or Temporary Sprint Specialist:** Discover matching skills with `bcb skills list`, pick clean base model + 6-level `--thinking-effort` (`off|low|mid|high|xhigh|max`), and run:
     - `bcb bot create <name> --repo . --department <command|research|build|audit> --thinking-effort high [--ephemeral --sprint-id <sprint-id>] [--skill <name>] --goal "<goal>" --instructions "<rules>" --json`
   - **Zero-Delete Retirement:** Move temporary specialists safely to `.bots/retired/` with:
     - `bcb bot retire <name> --repo . --reason "<reason>" --json`
4. **Opt-In Cloud Helpers (off by default, `$0.00/mo` offline baseline):**
   - `bcb decide --repo . --kind route|rank|visual [--prompt "..."] [--screenshot <png>] --json`
   - `bcb memory index --repo . [--all-repos] --json` and `bcb memory query "<query>" --repo . --top-k 5 --json`
   - Use **⚙ Settings → 3. Smart Features → Test Connection** / **Index Memory** in the UI to verify live connectivity (`BCB_GEMINI_API_KEY` or `GEMINI_API_KEY` env fallback).
5. **Full Safety & Authoring Reference:** Follow all `mode: semi` vs `mode: auto` guardrails, 3-gate scoring, and **For Review** approval rules in the `better-call-bot` skill.
