# Research Brief: `better-call-bot` (`BCB`) — Semi & Autonomous Repo Workers + Decision Model

## 1. Strategic Goal
Build `better-call-bot` as a **standalone open-source repository worker engine** that runs cleanly on **any Git repository** (Antigravity, Cursor, VS Code, local `llama.cpp`/Ollama, or CI) while exposing an **optional plug-in adapter** for `google-ecosystem` (`projects.json`, `agy-handoff-hub`, Obsidian `_Handoff/`, and NotebookLM).

Users choose per bot or per repo between:
- **`mode: semi` (Semi-Autonomous):** Workers investigate issues, inspect diffs, or draft plans and stop cleanly in the **Approval Queue** before modifying code or branches.
- **`mode: auto` (24/7 Autonomous Proposal Workers):** Workers run continuously/on schedule inside disposable **`git worktree` / `bot/*` sandboxes**, must pass the repository's real test & lint oracle, and compile verified candidates into a ranked **Morning Review Bundle / Draft PR** so the user (and Antigravity at their desk) evaluates and merges winners without risking `main`.

---

## 2. The Decision Model ("Dispatcher + Oracle Judge + Stop Policy")
Without a decision layer, 24/7 workers waste tokens scanning idle files or spam noisy PRs. Research the exact hybrid deterministic + small-LLM design across **3 gates**:

1. **Gate 1 — Dispatch & Model Tier Router:**
   - Deterministic SHA-256 fingerprinting checks if anything changed since the last run (`< 100 ms`, `0` LLM calls when unchanged).
   - Scores whether a signal (diff, failing test, stale doc, CVE/dependency alert, open issue) justifies waking an LLM, assigns which worker role owns it, and picks model tier (local fast loopback LLM vs. stronger API tier).
2. **Gate 2 — Verification Oracle & Proposal Judge / Ranker:**
   - Every candidate patch from `mode: auto` MUST pass deterministic gates first (`pytest` / test command, secret scan, zero unintended deletes).
   - Judge model scores verified proposals on **severity/bug impact**, **diff blast radius (lines/files touched)**, **test strength**, and **novelty**, ranking the best proposals at the top of the **Morning Review Bundle** and auto-quarantining noisy/cosmetic churn.
3. **Gate 3 — Anti-Thrashing Stop & Budget Policy:**
   - Enforces `cooldown_seconds >= 60`, `max_runs_per_day`, `hourly_token_cap`, max retries per bug (`<= 2`), and repeating failure-signature detection (`X-Bot-Execution-ID` cascade drop) so workers halt rather than loop overnight.

---

## 3. The 4 Core Worker Roles (+ Custom User Bots)

| Worker Role | What It Does (`semi`) | What It Does (`auto` inside `bot/*` worktree) | Hard Guardrails |
| :--- | :--- | :--- | :--- |
| **Bug Hunter** | Traces failing tests, edge cases, and flaky paths; drafts targeted fix plans. | Reproduces bug, writes test + minimal fix in isolated worktree, proves red -> green, submits ranked Draft PR / proposal. | Cannot touch `main`; stops after 2 failed fix attempts. |
| **Security Hunter** | Audits diffs/deps for auth bypasses, SSRF, injection, path traversal, leaked secrets. | Writes regression test proving vulnerability, patches cleanly in worktree, submits high-priority security proposal. | Read-only external URL rules; redacts any secret string from logs. |
| **Project Researcher** | Gathers official docs & architectural trade-offs; stages clean sources (or NotebookLM notes if adapter active). | Monitors tracked dependencies/issues on schedule and compiles concise actionable research briefs. | SSRF IP/redirect blocking; read-only code tree. |
| **Recursive Improver** | Reviews dead code, duplicated logic, weak error handling, and missing tests; writes refactor plans. | Runs bounded single-change polish passes gated on strict test pass + non-trivial Judge score (never cosmetic churn). | Strictly capped daily runs; Judge auto-drops whitespace/style-only diffs. |

Users also author custom bots cleanly via declarative **`.bots/<name>.md`** manifests (`role`, `mode: semi|auto`, `goal`, `trigger`, `allowed_tools`, `approval_rules`, `llm_backend`, `resource_limits`).

---

## 4. Compute & Terms of Service Constraints
- **Valid `24/7 auto` Backends:**
  1. **Local inference server (`local_http` on `127.0.0.1`):** e.g., `llama.cpp`, Ollama, or vLLM on the user's workstation (`$0` API cost, private).
  2. **Official API keys** (e.g., Gemini API / GitHub Actions runner when workstation is off).
- **Valid `semi` Backend:** Antigravity IDE conversation delegation (`ide` / `target: "new"`), OS timers, or CLI triggers.
- **Explicitly Forbidden:** **No 24/7 Colab GPU servers/proxies** (Google Colab sessions disconnect on idle timeouts and persistent serving violates Colab ToS; Colab remains strictly for intentional batch training/eval runs) and **zero scraping/proxying of consumer IDE/Web OAuth tokens**.

---

## 5. Native UI, Delivery & Key Research Questions to Resolve
Before locking `SPEC.md`, use the **Better Call Bot** notebook and web planner to research and decide:
1. **Decision Model Scoring Rubric:** Exact feature vector + tie-breaker rules separating Gate 1 deterministic checks from Gate 2 LLM scoring so false-positive proposals stay `< 10%`.
2. **`git worktree` Sandbox Lifecycle:** Safe branch naming (`bot/<role>/<slug>-YYYYMMDD-HHMM`), stale worktree pruning without losing unreviewed proposals, and rebase/conflict handling when multiple workers run overnight.
3. **Morning Review Delivery Format:** Choosing between **GitHub Draft PRs**, local `.bot-proposals/<id>/` bundles (`patch.diff` + `oracle.json` + `judge.json`), or both, plus Antigravity MCP App actions (**Evaluate with Antigravity**, **Merge**, **Request Revision**, **Dismiss**).
4. **Cross-Platform Locking & Scheduling:** Unified atomic file lock across POSIX (`fcntl.flock`) and Windows (`msvcrt.locking`) for the ledger, plus `$0` `systemd --user` / `launchd` / `/schedule` / GitHub Actions runners (no resident heavy daemon).
5. **Clean Adapter Boundary for `google-ecosystem`:** Defining an optional `Adapter` interface so `better-call-bot` works standalone everywhere, yet automatically reads `projects.json` / `agy-handoff-hub` and writes/pulls `inbox/` plans & NotebookLM sources when installed alongside `google-ecosystem`.
