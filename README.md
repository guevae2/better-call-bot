# better-call-bot (`BCB`)

Standalone, `$0`-friendly repository worker engine with an interactive Antigravity native UI and an optional plug-in adapter for `google-ecosystem`.

## Core Idea (Research Phase)
- **Works anywhere:** Runs on any Git repository (`git worktree` sandboxes, declarative `.bots/<name>.md` specs) without requiring Obsidian, NotebookLM, or cloud infrastructure.
- **Two user-selectable modes (`mode: semi | auto`):**
  - **`semi` (Semi-Autonomous):** Researches blockers, checks diffs, and writes verified `status: draft` proposals for your 1-click approval.
  - **`auto` (Fully Autonomous Proposal Workers):** 24/7 workers (`Bug Hunter`, `Security Hunter`, `Project Researcher`, `Recursive Improver`) run in isolated `git worktree` / `bot/*` sandboxes, pass your test oracle, and compile a ranked **Morning Review Bundle / Draft PR** so you (and Antigravity) evaluate and merge at your desk.
- **3-Gate Decision Model:** Deterministic-first filtering + small/fast scoring router so bots ignore unchanged code, match the right model tier, rank high-value patches, and stop on diminishing returns or thrashing.
- **Optional `google-ecosystem` Adapter:** Automatically unlocks `projects.json`, `agy-handoff-hub` snapshots/inbox plans, `ecosystem-check`, and NotebookLM staging when present.

See [`docs/RESEARCH_BRIEF.md`](docs/RESEARCH_BRIEF.md) and [`docs/SEED_SPEC_FROM_GE_V3.md`](docs/SEED_SPEC_FROM_GE_V3.md) for the active research agenda.
