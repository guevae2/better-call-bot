# Better Call Bot (`BCB`) — `v1.12.1` Architecture Guide

Better Call Bot (`BCB`) is a standalone, `$0.00/mo`-capable Git repository worker engine with deterministic 3-gate governance, a 2-layer Watchdog with bounded 1-shot Auto-Rescue, proactive concurrent squad orchestration, locked `git worktree` sandboxes, a native Sample C Guided Command Rail MCP App UI, and an optional `GoogleEcosystemAdapter`.

---

## 1. Standalone Layout & Boundaries

`better-call-bot` targets Python `>=3.12,<3.14` (`uv`), Git `>=2.35`, and strictly two runtime Python dependencies (`fastmcp>=2.12.0` and `pyyaml>=6.0`). End users require **zero Node.js runtime**, **zero resident daemons**, **zero open TCP ports**, and **zero cloud/auth SDK packages**.

```text
better-call-bot/
├── .bots/                         # 7 declarative worker manifests (all enabled: false by default)
│   └── retired/                   # Zero-delete archive for retired ephemeral sprint specialists
├── .bcb/                          # Per-repo atomic state, locks, worktrees, and queues
│   ├── config.yaml                # Optional repo defaults, worker overrides, oracle/judge/intelligence settings
│   ├── bot-ledger.json            # Per-bot status, stage telemetry, stage_log (25-entry ring), caps, STUCK lock
│   ├── sprint.json                # Active sprint state, participants, active_bots, sprint_owned_globs
│   ├── runs/<sprint_id>/          # Redacted 0o600 full_file handoff & audit_round_N_findings.json artifacts
│   ├── approvals.json             # Single-use 300s approval_id tokens (bound to SHA-256 digests)
│   ├── leases.json                # ProcessLeaseRegistry (pid, process_start_time)
│   ├── audit.jsonl                # Recursively secret-redacted append-only action log
│   ├── etag-cache.json            # Private-hub ETag 304 cache for bcb watch
│   ├── wake-ledger.jsonl          # Idempotent Mode 2 agentapi wake receipts
│   ├── wake-thread.json           # Active per-repo rolling conversation pointer
│   ├── wake-thread-history.jsonl  # Zero-delete archive of rotated/reset wake threads
│   ├── spec-history/old/          # Zero-delete archive of prior .bots/*.md and config.yaml revisions
│   ├── worktrees/<task-id>/       # Locked temporary sandboxes (mode: auto / sprints)
│   ├── quarantine/<task-id>/      # Below-threshold (Q < 0.75) rejected runs
│   ├── approval-queue/            # Staged status: draft proposals (mode: semi / fallback)
│   └── pr-drafts/                 # Offline markdown Draft PR fallback artifacts
├── .bot-proposals/<id>/           # Ranked proposals (state-packet.v1.json, patch.diff, oracle.json, judge.json, summary.md)
│   ├── applied/                   # Applied bundles (zero-delete)
│   └── old/                       # Dismissed/superseded bundles (zero-delete)
├── src/better_call_bot/
│   ├── action_gate.py             # Single-authority ActionVerdict + HMAC/SHA-256 alignment check
│   ├── orchestrator.py            # Proactive wave orchestrator, Contract Freeze, full_file handoff, delta Wave 2 audit
│   ├── sprint.py                  # Atomic .bcb/sprint.json lifecycle, fanout/checkin, --auto-stage
│   ├── spec.py                    # .bots/*.md & .bcb/config.yaml parser, 4-tier mode, 6-level effort clamping, ToS guard
│   ├── skills.py                  # Progressive SKILL.md scanner & --ephemeral retirement
│   ├── intelligence.py            # Opt-in stdlib decision routing/alignment & SQLite vector memory (disabled by default)
│   ├── linter.py                  # Two-pass ANSI/OSC/DCS escape-stripped redaction, banned-prose check, archive_to_old()
│   ├── dispatcher.py              # Async inbox task parser, 2-layer local + Git CAS claim, snapshot loop-back
│   ├── watcher.py                 # Zero-token ETag hub watcher & opt-in Mode 2 agentapi wake bridge
│   ├── cli.py                     # bcb CLI (init, run, orchestrate, sprint, watchdog, skills, decide, memory, review, doctor)
│   ├── scheduler.py               # Non-destructive $0 templates (systemd, launchd, agy-schedule, GHA, sidecar, windows-task)
│   ├── mcp_server.py              # stdio FastMCP App server (bcb-mcp, locked at 7 tools)
│   ├── actions.py                 # For Review state, stage auto-heal, 2-step preview/confirm, upsert_bot/update_repo_config
│   ├── static/dashboard.html      # Pre-built single-file UI (441,373 B / 431.03 KiB; <= 480 KiB soft / 500 KiB hard)
│   ├── storage/                   # locking.py, worktree.py, bundler.py
│   ├── gates/                     # dispatch.py, oracle.py, judge.py, stop_policy.py, github_trigger.py, watchdog.py
│   ├── workers/                   # llm_bridge.py, base.py, bug_hunter.py, security_hunter.py, project_researcher.py, recursive_improver.py
│   └── adapters/                  # base.py (WorkspaceAdapter + StandaloneAdapter), ecosystem.py (GoogleEcosystemAdapter)
├── plugin/better-call-bot/        # Self-contained Antigravity plugin bundle (10-key plugin.json, bin/{bcb,bcb-mcp}, skills/)
├── skills/                        # Companion skills (better-call-bot/SKILL.md + bcb/SKILL.md)
├── tests/                         # conftest.py (hermetic CI env isolation), 452 pytest tests incl. AST invariant gate
└── ui/                            # Vite + TypeScript source for static/dashboard.html (incl. src/workshop/, src/departments.ts)
```

---

## 2. 4-Tier Mode Precedence & `ActionVerdict`

Execution mode (`semi` vs `auto`) is resolved once by `spec.resolve_mode()` in strict descending precedence:

1. `--mode` CLI flag (`cli`)
2. `BCB_MODE` environment variable (`env`)
3. `.bcb/config.yaml` (`worker_overrides.<bot>` then `default_mode`)
4. `.bots/<name>.md` manifest (`bot_manifest`)

Model and thinking effort resolve independently across `1) Bot-Profile > 2) Workspace 1. Defaults > 3) Role Fallback`, clamping standardized 6-level effort (`off`, `low`, `mid`, `high`, `xhigh`, `max`) to supported model ceilings.

`action_gate.evaluate_action_verdict()` freezes the resolved state — `bot_name`, `role`, `resolved_mode`, `mode_source`, `llm_backend`, `allowed_tools`, `forbidden_paths`, `requires_pre_approval`, `delivery`, `allow_test_edit`, and canonical `verdict_sha256` (plus runtime `verdict_hmac`) — into an immutable `ActionVerdict`. Downstream execution calls `verify_verdict_alignment()` and fails closed (`ActionVerdictMismatchError`) on any mismatch:

- **`mode: semi` (co-pilot default):** Strictly read-only on repository branches; `write_worktree_file` is rejected by both `spec.py` and `ActionVerdict`. Compatible with `ide` or loopback `local_http` backends; stages `status: draft` artifacts into `.bcb/approval-queue/` (or `inbox/`).
- **`mode: auto` (unattended sandbox):** Runs in a locked temporary `.bcb/worktrees/<task-id>` sandbox. `llm_backend: ide` is forbidden; only loopback `local_http` (`127.0.0.1`, `::1`, `localhost`) or public HTTPS `official_api` is permitted. `project_researcher` remains strictly read-only in both modes.

---

## 3. 3-Gate Governance Pipeline

1. **Gate 1 — `< 100 ms` Dispatch & Pre-Filter (`gates/dispatch.py`):**
   - Drops loop events carrying `X-Bot-Execution-ID` / `bot_execution_id`.
   - Computes `TriggerHash = SHA256(TargetBranch || CommitSHA || EventPayload || BotManifestHash)`. Unchanged hashes or active unreviewed states exit in `< 100 ms` with `0` inference calls.
   - Deterministically classifies novel triggers into `IGNORE`, `DETERMINISTIC_FIX`, or `WORKER_DISPATCH` and routes to `tier_1_local`, `tier_2_balanced`, or `tier_3_deep`.
2. **Gate 2A — Shell-Free Oracle & G4 Test Immutability (`gates/oracle.py`):**
   - Executes configured `test_command` / `lint_command` (`pytest`, `node --test`, etc.) with `shell=False`.
   - Enforces `git diff --diff-filter=D` (`0` unapproved file deletions), `linter.py` secret/note validation, and **G4 Test Immutability Lock** (SHA-256 verification of pre-existing test files/assertions unless owner-approved `--allow-test-edit` is audited to `.bcb/audit.jsonl`). Any failure forces `S_test = 0`.
3. **Gate 2B — Deterministic Composite Judge (`gates/judge.py`, `< 50 ms`):**
   - Computes `Q = S_test * (0.40 * S_strength + 0.20 * (1 - S_blast) + 0.25 * S_sev + 0.15 * S_diff)` without spending extra LLM tokens.
   - Excludes compiled/minified bundles (`*.bundle.js`, `*.min.js`, `*.min.css`, `*.js.map`, `*.css.map`) from `blast_radius_loc` while keeping them scanned by `forbidden_paths`, secret redaction, and G4 (lockfiles keep `+0.30`).
   - Auto-drops cosmetic/comment-only diffs (`S_diff = 0.0`) and forces `Q = 0.0` whenever `S_test == 0`.
   - Proposals with `Q < 0.75` are quarantined to `.bcb/quarantine/` (optionally kept with `--keep-worktree-on-quarantine`); promoted `Q >= 0.75` bundles are ranked deterministically by `(role_criticality, q_score, upstream_dep_order, verified_timestamp)`.
4. **Gate 3 — Anti-Thrash Stop Policy (`gates/stop_policy.py`):**
   - Enforces `enabled`, `cooldown_seconds >= 60`, `max_runs_per_day`, `hourly_token_cap`, `max_daily_proposals`, `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, and `watchdog_timeout_seconds <= 1800`.
   - Computes `Sig_failure = SHA256(Normalize(Stderr || Traceback))` after stripping transient paths, hex addresses, timestamps, and durations. Two consecutive matching signatures lock the bot as `STUCK` in `.bcb/bot-ledger.json` until operator intervention.

---

## 4. Locked Git Worktrees & Non-Destructive Conflict Tagging

- **Sandbox Isolation (`storage/worktree.py`):** Workers run inside `.bcb/worktrees/<task-id>` on `bot/<role>/<slug>-YYYYMMDD-HHMM`, protected by `git worktree lock`, `ProcessLeaseRegistry` (`(pid, process_start_time)`), isolated `.cache/` environment paths (`TMPDIR`, `PYTEST_CACHE_DIR`, `RUFF_CACHE_DIR`, `CARGO_TARGET_DIR`, `NODE_V8_COVERAGE`), and deterministic SHA-256 ephemeral ports (`3100..3199`). Startup reconciliation sweeps dead-PID orphan worktrees without deleting `.bot-proposals/`.
- **Non-Destructive Conflict Tagging:** `tag_proposal_conflicts()` runs `git apply --check --3way` across pending bundles in upstream-first order to mark each proposal `CLEAN` or `NEEDS_REBASE` in `state-packet.v1.json` without rewriting commits.
- **Verified Proposal Bundles (`storage/bundler.py`):** Each `.bot-proposals/<id>/` directory binds `state-packet.v1.json` (`patch_sha256`, `verdict_sha256`) to observed `oracle.json` (`s_test == 1`) and `judge.json`. Apply (`git am --3way`) moves bundles to `applied/`; dismiss moves bundles to `old/` (`0` deletes).

---

## 5. Sample C Guided Command Rail & Open-Plan Workshop (`ui://bcb/dashboard.html`)

- **Transport & Surface (`mcp_server.py`):** `bcb-mcp` communicates exclusively over `stdio` JSON-RPC (`0` open TCP ports). It exposes **1** model-visible tool (`open_bcb_dashboard`, returning `<= 512 B` text fallback plus dual `com.google.antigravity/ui` entrypoints: `aux_pane` `"BCB For Review"` and `global` `"BCB Command Center"`) and **6** `APP_ONLY` tools (`visibility: ["app"]`):
  - `app_get_dashboard_state`
  - `app_preview_action` (`12/12` `VALID_ACTIONS` parity enforced)
  - `app_confirm_action`
  - `app_toggle_bot`
  - `app_save_ui_state` (locked at exact **`5` `ui_state` keys**)
  - `app_get_audit_log` (capped at `<= 200` rows)
- **Sample C Layout & Safety:** `ui/build.mjs` compiles `ui/src/**` into a self-contained `static/dashboard.html` (`441,373 B` / `431.03 KiB`, `<= 480 KiB` soft / `500 KiB` hard ceiling, `text/html;profile=mcp-app`) with omitted `_meta.ui.csp` (`default-src 'none'`), `0` `innerHTML`/`eval`/`localStorage`, `prefers-reduced-motion`, sticky left command rail (`overflow-x: clip`), sprint stepper (`PLAN / BUILD / AUDIT / SUBMIT / Completed / Aborted`), orphan sandbox `Clean Now` 2-step banner, **For Review** inbox/detail split (`j`/`k` navigation), **Bots-Profile** pod accordions (empty pods disabled), global `? Guide` & `⚙ Settings`, shared `isBlockingOverlayOpen()` `Escape` guard, and `escapeSelectorValue()` focus restoration.
- **`8×8` Open-Plan Workshop (`ui/src/workshop/`):** Opens by default with `0` interior walls, `4` recessed zone rugs, `3` department **Team Desk Pods** (`12` primary desks, `>= 1.25`-tile spacing), `4` live-switchable Dark/Light HiDPI themes (`studio`, `skyship`, `island`, `cyber`), Auto-Squad visibility with `STUCK` Safety Override, `Squad / All Bots` & `Spotlight` header pills, collapsible Live Stream Panel (`25`-entry redacted `stage_log` ring buffer), clickable `Alert` station with vendor-neutral `Retry Stronger`, and a non-overlapping slide-over inspector (`line-height: 1.45`) with static dock below `stageEl`.
- **Stage Telemetry & 2-Step Mutations (`stop_policy.py`, `actions.py`):** Tracks active lifecycle stages with `120 s` dead-lease auto-heal and `60 s` read-only `ready -> idle` decay. Every mutation routes through `app_preview_action` -> single-use `300 s` `approval_id` -> `app_confirm_action` with TOCTOU SHA-256 verification, zero-delete `.bcb/spec-history/old/` archival, and `0` credential fields in UI payloads (**G13**).

---

## 6. Concurrent Orchestration, 2-Layer Watchdog, Auto-Rescue & Visual Check (`v1.10.0`–`v1.12.0`)

- **Proactive Wave Orchestrator (`orchestrator.py`, `sprint.py`):** `bcb orchestrate` combines opt-in routing, memory lookup, strict skill-gap cutoff (`min_score=0.75`), G4-safe disjoint file-ownership partitioning (`--bot-owns`), sprint + worktree provisioning, Wave 0.5 Interface Contract Freeze (for multi-builder sprints), and concurrent workflow rendering (`parallel(items, fn)`). `bcb sprint` persists `active_department`, `active_bots[]`, `participants[]`, and `sprint_owned_globs` in `.bcb/sprint.json` with atomic `--auto-stage` transitions.
- **`full_file` Handoff Artifacts & Pre-Abort Persistence (`orchestrator.py`, `linter.py`):** Default `HandoffConfig.mode = "full_file"` writes uncut secret-redacted artifacts (`<= 512 KiB`, `0o600`, `dir_fd` + `O_NOFOLLOW` + `os.stat(..., follow_symlinks=False)` + `os.fchmod` + atomic rename) under `.bcb/runs/<sprint_id>/` strictly after `init_sprint` (with rollback cleanup). `audit_round_N_findings.json` persists strictly before `MAX_AUDIT_LOOPS` abort; `audit_rounds_run` updates strictly after `pre_audit_snap`; `final_audit_findings_file` is set on every post-audit abort path.
- **Delta-Aware Wave 2 Re-Audits & Auditor Dedup (`orchestrator.py`):** Wave 2 delta focus uses exclusively git-verified `checked_files` validated by fail-closed `_safe_rel_audit_paths` (falling back to full audit if any entry is invalid, traversal/absolute, whitespace/control/delimiter-bearing, `>200` chars / redacted, or `>50` items — never trusting worker self-reported `files_modified`). Wave 2 ingest whitelists schema keys (`severity`, `file`, `detail`, optional `fix_hint`) and sets `auditor` server-side (stripping spoofed `auditors`). `_dedup_file_key`, `_normalize_and_dedup_findings`, and `_format_fix_findings` clean at `max_len=1024` before prefix stripping, preserve `:line[:col]` and POSIX case, align `240`-char display caps, and merge auditors with O(N) sets; shared `_merge_run_files` and `_safe_rel_audit_paths` sit at top level before all callers.
- **2-Layer Watchdog, 1-Shot Auto-Rescue & Auto `.html` Visual Check (`gates/watchdog.py`, `intelligence.py`):** Enforces `$0` `scope_fence_violation`, `readonly_violation` (noise-free index + binary SHA-256 snapshot), `diff_churn_exceeded` (`--allow-large-diff` audited bypass), and `stale_stage_seconds` / `sweep --auto-trip-stuck`, plus opt-in `0`-output-token `decide --kind align` (`exit 3` bounce). Rendered workflows embed `max_auto_rescues_per_bot = 1` preserving immutable `owner_bot`. When `.html`/`.htm` files change, Wave 2 runs `bcb watchdog visual-check` in an isolated child process (`start_new_session` + `os.killpg` on timeout, shared `_ALLOWED_VISUAL_*` allowlists, `file://` blocked under `--url`, untouched fallback HTML routed to `visual_check_warnings`), failing open when no browser runtime exists and falling back to non-worktree system Chromium safely (OS install dirs first, absolute non-worktree `PATH` scan preserving Snap wrapper symlinks, narrow missing-binary catch excluding `install-deps` / `missing dependencies`, `TimeoutError` classification, and `try/finally` close guards).
- **Progressive Skills & Ephemeral Retirement (`skills.py`):** Scans frontmatter before loading full `SKILL.md` bodies (`bcb skills list|show`), supports `--ephemeral --sprint-id <id>`, and archives finished specialists safely to `.bots/retired/`.

---

## 7. `WorkspaceAdapter` (`StandaloneAdapter` vs. `GoogleEcosystemAdapter`)

`adapters/base.py` defines the `WorkspaceAdapter` `Protocol` and `resolve_adapter(repo_root, mode="auto"|"standalone"|"ecosystem")`:

- **`StandaloneAdapter` (default):** Activates whenever `.ecosystem.json` and `<config_dir>/../google-ecosystem/projects.json` are absent (or `--adapter standalone` is passed). Scopes discovery strictly to the active Git repository with zero external lookups and writes `status: draft` artifacts to `.bcb/approval-queue/`.
- **`GoogleEcosystemAdapter` (`adapters/ecosystem.py`, opt-in):** Auto-detected when `.ecosystem.json` or `projects.json` exists (unless `--adapter standalone`):
  - **Multi-Repo Discovery:** Parses `projects.json`, deduplicates `alias_of` entries safely, skips missing repo directories as structured `source_unavailable` exceptions, and aggregates proposals and fleet status across registered repos.
  - **Inbox Draft Routing:** Validates drafts through `linter.validate_markdown_note()`, stamps `status: draft` and `bot_execution_id`, writes `<slug>-<role>-YYYYMMDD-HHMM.md` into `projects/<slug>/inbox/` (archiving superseded drafts to `inbox/old/`, `0` deletes), and falls back cleanly to `.bcb/approval-queue/` if the hub directory is unavailable.
  - **Subprocess Notebook Isolation:** `stage_notebook_source()` requires explicit confirmation (`confirmed=True` via single-use `300 s` `approval_id`), spawns `notebook-mcp-proxy` strictly via `stdio` JSON-RPC (`shell=False`, timeout `<= 30 s`), deduplicates via `list_sources`, and calls `create_source` (`mimeType: "text/markdown"`). `better-call-bot` keeps `0` Google Auth/Cloud SDK imports and leaves `ecosystem-hub-mcp` frozen at its 9-tool contract.

---

## 8. Security Matrix (`G1`–`G18`)

| ID | Guardrail | Enforcement Mechanism |
| :--- | :--- | :--- |
| **G1** | Primary tree isolation | `mode: semi` asserts unchanged `git status --porcelain`; `mode: auto` runs in locked `.bcb/worktrees/<task-id>`. |
| **G2** | Tokenized UI mutations | Mutating handlers are `visibility: ["app"]` only; `confirm_action` requires a single-use `300 s` `approval_id` bound to `patch_sha256` & `verdict_sha256`. |
| **G3** | Strict MCP App CSP & DOM | `_meta.ui.csp` omitted (`default-src 'none'`); `0` `innerHTML`, `eval`, `localStorage`, or external script/stylesheet URLs. |
| **G4** | Test immutability lock | `gates/oracle.py` verifies SHA-256 of pre-existing test files/assertions unless audited `--allow-test-edit` is explicitly passed. |
| **G5** | Anti-thrashing & spend caps | Normalized `Sig_failure` 2-strike `STUCK` lock; `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, `watchdog <= 1800 s`. |
| **G6** | Path & command containment | `os.path.realpath` containment, `..`/`\x00`/symlink rejection, `shell=False` list invocations with `--` before refs/paths. |
| **G7** | Secret/prose lint & zero-delete | `linter.py` blocks secrets/PII/banned prose before writes, redacts audit logs recursively, and archives superseded files to `old/`. |
| **G8** | SSRF & loopback enforcement | `local_http` restricted to `127.0.0.1`/`::1`/`localhost` with DNS-pinning; `fetch_https_doc_safe` blocks RFC1918/CGNAT/link-local/cross-scheme redirects. |
| **G9** | Compute & OAuth ToS blocks | `spec.py` fails closed on interactive cloud notebooks, tunnel domains (`ngrok`, `trycloudflare`), and consumer OAuth credential paths. |
| **G10** | Task envelope immutability | Addressed `--task` / `inbox/` payloads may narrow `goal`/`target_files` only; `ActionVerdict` stays locked to `.bots/*.md` + `.bcb/config.yaml`. |
| **G11** | Single-claim CAS lock | `claim_inbox_task_atomic()` combines intra-host `AtomicFileLock` with non-force bare-remote Git fast-forward CAS (`0` duplicate runs). |
| **G12** | GitHub trigger & sidecar lock | `gates/github_trigger.py` restricts triggers to `OWNER`/`COLLABORATOR` same-repo non-bot events (`0` `pull_request_target`, `0` `${{` in `run:`). |
| **G13** | Zero-secret UI config & TOCTOU | `upsert_bot` / `update_repo_config` forbid credential keys, bind `prior_*_sha256` against TOCTOU, and archive to `.bcb/spec-history/old/`. |
| **G14** | Sidecar install & permission lock | `antigravity-sidecar` enforces strict read-only `agent_permissions` (`workspace_uris` + zero-wildcard `access_grants`), validates IANA `CRON_TZ`, archives prior `sidecar.json` to `old/`, and never writes `<config_dir>/config.json` or `user_config.json`. |
| **G15** | Rolling wake thread isolation & caps | `watcher.py` binds `<repo>/.bcb/wake-thread.json` to canonical `repo_path`, validates conversation IDs, probes `get-conversation-metadata` before `send-message`, caps auto-rotation (`1..100` turns / `1..90` days), archives to `wake-thread-history.jsonl`, and guarantees `0` disk writes under `--dry-run`. |
| **G16** | Watchdog fence & bounded Auto-Rescue | Persists `sprint_owned_globs`, enforces `scope_fence_violation`, noise-free index+binary `readonly_violation`, `diff_churn_exceeded`, `decide --kind align`, `max_auto_rescues_per_bot = 1`, and immutable `owner_bot`. |
| **G17** | Handoff containment & AST gates | `full_file` artifacts use `dir_fd`+`O_NOFOLLOW`+`os.fchmod(0o600)`; two-pass ANSI/C1/OSC/DCS/ISO-2022 escape-stripped redaction runs before clipping; zero-allowlist AST gates in `tests/test_invariants_v112.py` block unredacted slices & raw JSON loads; `AtomicFileLock` always receives target file paths. |
| **G18** | Delta-audit & browser-probe isolation | Fail-closed `_safe_rel_audit_paths` validates git-verified `checked_files`; Wave 2 ingest whitelists keys (stripping spoofed `auditors`); `visual-check` isolates child processes (`start_new_session` + `killpg`), blocks `file://` under `--url`, shares allowlists, and excludes worktree/CWD from system-Chrome lookup. |

---

## 9. `$0.00/mo` Cost Model

- **Zero-Cost Local Inference (`local_http`):** Runs against loopback `/v1/chat/completions` servers (`127.0.0.1` / `::1`, e.g., `llama.cpp` or Ollama) within `max_tokens_per_execution` and `hourly_token_cap` bounds.
- **Zero-Cost Co-Pilot (`mode: semi` + `ide`):** Stages read-only investigation drafts for IDE review without spawning unattended LLM loops.
- **Zero-Cost Scheduling (`bcb schedule`):** Emits opt-in `systemd --user`, `launchd`, `/schedule`, GitHub Actions (`permissions: contents: read`), Windows Task XML, or global `--all-repos` Antigravity sidecar templates without auto-enabling services or touching `<config_dir>/config.json`.
- **Zero-Write Watch (`bcb watch --all-repos`):** Shares `1` GitHub ETag check per tick across discovered workspaces while scanning local `.bot-proposals/` and inbox tasks under `HTTP 304`, enforces `0` disk writes under `--dry-run`, and maintains one bounded rolling thread per repository in `<repo>/.bcb/wake-thread.json`.
- **Opt-In Cloud Intelligence (`intelligence.py`):** Ships disabled (`enabled: false`) by default with zero outbound traffic unless enabled; uses SQLite `?mode=ro` reads, out-of-lock embeddings, a 3-error circuit breaker, and `0`-output-token routing/alignment checks.
- **Bounded Optional API (`official_api`):** Public `https://` API endpoints enforce `cost_cap_usd <= 2.00` per execution before every turn.
