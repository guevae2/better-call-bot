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

1. **Open Workshop / For Review UI:** Call MCP tool `open_bcb_dashboard` (`tab="workshop"`, `"morning_review"` for **For Review**, `"fleet"` for **Bots-Profile**, or `"history"`). Fresh workspaces default to **Workshop** (`v1.11.0` Option A `8x8` Open-Plan Studio with `0` interior walls, `3` department **Team Pods**, dynamic desks, **Auto-Squad** + **Spotlight** toggles, clickable **Alert** beacon with **Retry Stronger**, global **`? Guide`**, and **`⚙ Settings`**).
2. **Proactive Concurrent Wave Orchestration (`v1.10.0` — Default for Every `/bcb` Task!):**
   - **Anti-Linear Rule (Mandatory):** When a wave has `2+` active bots, **NEVER** role-play them serially one after another in a single chat turn. **ALWAYS** launch all bots in each wave concurrently using Antigravity `run_workflow` (`parallel(...)`) OR simultaneous same-turn `invoke_subagent` calls so every bot drafts its own owned files, runs its own tests, and moves live in **Workshop** at the same time.
   - **1-Command Proactive Bootstrap + Native Concurrent Workflow:**
     - `bcb orchestrate "<goal>" --repo . --activate --auto-stage [--spawn-ephemeral] [--bot-owns "<bot>=<glob>"] [--no-contract-freeze] [--no-auto-rescue] --render-workflow <scratch_dir>/bcb_wave.py --json`
       - In ONE command, this runs Smart Routing, Project Memory, strict Skill Discovery (`>= 0.75` relevance floor + explicit `skill_gap` signal), initializes `.bcb/sprint.json`, optionally spawns ephemeral specialists, provisions & attaches the isolated worktree, partitions disjoint file ownership (respecting G4 test immutability; explicit `--bot-owns` scopes Wave 1 strictly to the named bots), fans out **Wave 1** onto the Workshop floor immediately, and renders a syntax-verified Antigravity `run_workflow` script (including a fast read-only **Wave 0.5 Interface Contract Freeze** before `2+` parallel builders to prevent split-brain code, plus `parallel_subagent_calls[]` for exact model pinning).
     - Execute the rendered workflow immediately via **`run_workflow(ScriptPath="<scratch_dir>/bcb_wave.py", Cwd="<repo>", Description="<goal>")`** — OR launch every entry in `parallel_subagent_calls[]` simultaneously in one turn via `invoke_subagent`!
   - **Inspect For Review Queue (Machine-Readable JSON):**
     - `bcb review --repo . --list --json`
3. **Discover Skills & Manual Department Sprint Controls (Advanced / Custom Overrides):**
   - **Progressive Skill Discovery (strict `>= 0.75` cutoff + `skill_gap` signal):**
     - `bcb skills list --repo . --match "<goal>" --json` *(scans metadata frontmatter only; filters low-confidence noise and flags `skill_gap: true` when no skill clears `0.75`)*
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
4. **2 Ways to Create a Bot (`Bots-Profile -> + Create New Bot` or Chat `/bcb create`):**
   - **Guided or Temporary Sprint Specialist:** Discover matching skills with `bcb skills list`, pick clean base model + 6-level `--thinking-effort` (`off|low|mid|high|xhigh|max`), and run:
     - `bcb bot create <name> --repo . --department <command|research|build|audit> --thinking-effort high [--ephemeral --sprint-id <sprint-id>] [--skill <name>] --goal "<goal>" --instructions "<rules>" --json`
   - **Zero-Delete Retirement:** Move temporary specialists safely to `.bots/retired/` with:
     - `bcb bot retire <name> --repo . --reason "<reason>" --json`
5. **2-Layer Watchdog, Alignment Gate & Opt-In Cloud Helpers (`$0.00/mo` offline baseline):**
   - `bcb watchdog check [<bot>] --repo . --worktree <wt> [--sprint <id>] [--department build|audit|research] [--since-snapshot <hash>] --json` *(hard `$0` file-scope, read-only, and diff-churn fence)*
   - `bcb watchdog sweep --repo . [--stall-seconds 900] [--auto-trip-stuck] --json` *(detect or trip `STUCK` on stalled active bots)*
   - `bcb decide --repo . --kind route|rank|visual|align [--phase AUDIT --department audit] [--prompt "..."] [--goal "..." --summary "..." --worktree <wt>] [--screenshot <png>] --json`
   - `bcb memory index --repo . [--all-repos] --json` and `bcb memory query "<query>" --repo . --top-k 5 --json`
   - Use **⚙ Settings → 3. Smart Features → Test Connection** / **Index Memory** in the UI to verify live connectivity (`BCB_GEMINI_API_KEY` or `GEMINI_API_KEY` env fallback).
6. **Full Safety & Authoring Reference:** Follow all `mode: semi` vs `mode: auto` guardrails, 3-gate scoring, and **For Review** approval rules in the `better-call-bot` skill.
