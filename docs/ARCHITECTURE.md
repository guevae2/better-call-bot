# Better Call Bot (`BCB`) — `v1.3.0` Architecture Guide

Better Call Bot (`BCB`) is a standalone, `$0.00/mo`-capable Git repository worker engine with deterministic 3-gate governance, locked `git worktree` sandboxes, a native MCP App Morning Review UI, and an optional `GoogleEcosystemAdapter`.

---

## 1. Standalone Layout & Boundaries

`better-call-bot` targets Python `>=3.12,<3.14` (`uv`), Git `>=2.35`, and strictly two runtime Python dependencies (`fastmcp>=2.12.0` and `pyyaml>=6.0`). End users require **zero Node.js runtime**, **zero resident daemons**, **zero open TCP ports**, and **zero cloud/auth SDK packages**.

```text
better-call-bot/
├── .bots/                         # Declarative worker manifests (enabled: false by default)
├── .bcb/                          # Per-repo atomic state, locks, worktrees, and queues
│   ├── config.yaml                # Optional repo defaults, worker overrides, oracle/judge settings
│   ├── bot-ledger.json            # Per-bot status, stage telemetry, daily caps, STUCK lock, TriggerHash
│   ├── approvals.json             # Single-use 300s approval_id tokens (bound to SHA-256 digests)
│   ├── leases.json                # ProcessLeaseRegistry (pid, process_start_time)
│   ├── audit.jsonl                # Secret-redacted append-only action log
│   ├── etag-cache.json            # Private-hub ETag 304 cache for bcb watch
│   ├── wake-ledger.jsonl          # Idempotent Mode 2 agentapi wake receipts
│   ├── wake-thread.json           # Active per-repo rolling conversation pointer (v1.2.0)
│   ├── wake-thread-history.jsonl  # Zero-delete archive of rotated/reset wake threads
│   ├── spec-history/old/          # Zero-delete archive of prior .bots/*.md and config.yaml revisions
│   ├── worktrees/<task-id>/       # Locked temporary sandboxes (mode: auto)
│   ├── quarantine/<task-id>/      # Below-threshold (Q < 0.75) rejected runs
│   ├── approval-queue/            # Staged status: draft proposals (mode: semi / fallback)
│   └── pr-drafts/                 # Offline markdown Draft PR fallback artifacts
├── .bot-proposals/<id>/           # Ranked proposals (state-packet.v1.json, patch.diff, oracle.json, judge.json, summary.md)
│   ├── applied/                   # Applied bundles (zero-delete)
│   └── old/                       # Dismissed/superseded bundles (zero-delete)
├── src/better_call_bot/
│   ├── action_gate.py             # Single-authority ActionVerdict + HMAC/SHA-256 alignment check
│   ├── spec.py                    # .bots/*.md & .bcb/config.yaml parser, 4-tier mode resolver, ToS guard
│   ├── linter.py                  # Secret/PII scanner, banned-prose check, 200 KiB cap, archive_to_old()
│   ├── dispatcher.py              # Async inbox task parser, 2-layer local + Git CAS claim, snapshot loop-back
│   ├── watcher.py                 # Zero-token ETag hub watcher & opt-in Mode 2 agentapi wake bridge
│   ├── cli.py                     # bcb CLI (init, run, status, review, schedule, watch, doctor)
│   ├── scheduler.py               # Non-destructive $0 templates (systemd, launchd, agy-schedule, GHA, sidecar, windows-task)
│   ├── mcp_server.py              # stdio FastMCP App server (bcb-mcp, locked at 7 tools)
│   ├── actions.py                 # Morning Review state, stage auto-heal, 2-step preview/confirm, upsert_bot/update_repo_config
│   ├── static/dashboard.html      # Pre-built single-file UI (<= 320 KiB)
│   ├── storage/                   # locking.py, worktree.py, bundler.py
│   ├── gates/                     # dispatch.py, oracle.py, judge.py, stop_policy.py, github_trigger.py
│   ├── workers/                   # llm_bridge.py, base.py, bug_hunter.py, security_hunter.py, project_researcher.py, recursive_improver.py
│   └── adapters/                  # base.py (WorkspaceAdapter + StandaloneAdapter), ecosystem.py (GoogleEcosystemAdapter)
├── plugin/better-call-bot/        # Portable Antigravity plugin bundle (10-key plugin.json + bin/bcb-mcp)
├── skills/better-call-bot/        # Companion authoring & Morning Review skill
└── ui/                            # Vite + TypeScript source for static/dashboard.html (incl. src/workshop/)
```

---

## 2. 4-Tier Mode Precedence & `ActionVerdict`

Execution mode (`semi` vs `auto`) is resolved once by `spec.resolve_mode()` in strict descending precedence:

1. `--mode` CLI flag (`cli`)
2. `BCB_MODE` environment variable (`env`)
3. `.bcb/config.yaml` (`worker_overrides.<bot>` then `default_mode`)
4. `.bots/<name>.md` manifest (`bot_manifest`)

`action_gate.evaluate_action_verdict()` freezes the resolved state—`bot_name`, `role`, `resolved_mode`, `mode_source`, `llm_backend`, `allowed_tools`, `forbidden_paths`, `requires_pre_approval`, `delivery`, `allow_test_edit`, and canonical `verdict_sha256` (plus runtime `verdict_hmac`)—into an immutable `ActionVerdict`. Downstream execution calls `verify_verdict_alignment()` and fails closed (`ActionVerdictMismatchError`) on any mismatch:

- **`mode: semi` (co-pilot default):** Strictly read-only on repository branches; `write_worktree_file` is rejected by both `spec.py` and `ActionVerdict`. Compatible with `ide` or loopback `local_http` backends; stages `status: draft` artifacts into `.bcb/approval-queue/` (or `inbox/`).
- **`mode: auto` (unattended sandbox):** Runs in a locked temporary `.bcb/worktrees/<task-id>` sandbox. `llm_backend: ide` is forbidden; only loopback `local_http` (`127.0.0.1`, `::1`, `localhost`) or public HTTPS `official_api` is permitted. `project_researcher` remains strictly read-only in both modes.

---

## 3. 3-Gate Governance Pipeline

1. **Gate 1 — `< 100 ms` Dispatch & Pre-Filter (`gates/dispatch.py`):**
   - Drops loop events carrying `X-Bot-Execution-ID` / `bot_execution_id`.
   - Computes `TriggerHash = SHA256(TargetBranch || CommitSHA || EventPayload || BotManifestHash)`. Unchanged hashes or active unreviewed states exit in `< 100 ms` with `0` inference calls.
   - Deterministically classifies novel triggers into `IGNORE`, `DETERMINISTIC_FIX`, or `WORKER_DISPATCH` and routes to `tier_1_local`, `tier_2_balanced`, or `tier_3_deep`.
2. **Gate 2A — Shell-Free Oracle & G4 Test Immutability (`gates/oracle.py`):**
   - Executes configured `test_command` / `lint_command` with `shell=False`.
   - Enforces `git diff --diff-filter=D` (`0` unapproved file deletions), `linter.py` secret/note validation, and **G4 Test Immutability Lock** (SHA-256 verification of pre-existing test files/assertions unless `allow_test_edit=True`). Any failure forces `S_test = 0`.
3. **Gate 2B — Deterministic Composite Judge (`gates/judge.py`, `< 50 ms`):**
   - Computes `Q = S_test * (0.40 * S_strength + 0.20 * (1 - S_blast) + 0.25 * S_sev + 0.15 * S_diff)` without spending extra LLM tokens.
   - Auto-drops cosmetic/comment-only diffs (`S_diff = 0.0`) and forces `Q = 0.0` whenever `S_test == 0`.
   - Optional borderline critique is restricted to `0.70 <= Q < 0.80` (clamped to `+/- 0.08`).
   - Proposals with `Q < 0.75` are quarantined to `.bcb/quarantine/`; promoted `Q >= 0.75` bundles are ranked deterministically by `(role_criticality, q_score, upstream_dep_order, verified_timestamp)`.
4. **Gate 3 — Anti-Thrash Stop Policy (`gates/stop_policy.py`):**
   - Enforces `enabled`, `cooldown_seconds >= 60`, `max_runs_per_day`, `hourly_token_cap`, `max_daily_proposals`, `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, and `watchdog_timeout_seconds <= 1800`.
   - Computes `Sig_failure = SHA256(Normalize(Stderr || Traceback))` after stripping transient worktree paths, `/tmp`/`$TMPDIR` directories, hex addresses, timestamps, and durations. Two consecutive matching signatures lock the bot as `STUCK` in `.bcb/bot-ledger.json` until operator intervention.

---

## 4. Locked Git Worktrees & Non-Destructive Conflict Tagging

- **Sandbox Isolation (`storage/worktree.py`):** `mode: auto` workers run inside `.bcb/worktrees/<task-id>` on `bot/<role>/<slug>-YYYYMMDD-HHMM`, protected by `git worktree lock`, `ProcessLeaseRegistry` (`(pid, process_start_time)`), isolated `.cache/` environment paths (`TMPDIR`, `PYTEST_CACHE_DIR`, `RUFF_CACHE_DIR`, `CARGO_TARGET_DIR`, `NODE_V8_COVERAGE`), and deterministic SHA-256 ephemeral ports (`3100..3199`). Startup reconciliation sweeps dead-PID orphan worktrees without deleting `.bot-proposals/`.
- **Non-Destructive Conflict Tagging:** `tag_proposal_conflicts()` runs `git apply --check --3way` across pending bundles in upstream-first order to mark each proposal `CLEAN` or `NEEDS_REBASE` in `state-packet.v1.json` without rewriting overnight commits.
- **Verified Proposal Bundles (`storage/bundler.py`):** Each `.bot-proposals/<id>/` directory binds `state-packet.v1.json` (`patch_sha256`, `verdict_sha256`) to observed `oracle.json` (`s_test == 1`) and `judge.json`. Apply (`git am --3way`) moves bundles to `applied/`; dismiss moves bundles to `old/` (`0` deletes).

---

## 5. Morning Review MCP App (`ui://bcb/dashboard.html`)

- **Transport & Surface (`mcp_server.py`):** `bcb-mcp` communicates exclusively over `stdio` JSON-RPC (`0` open TCP ports). It exposes **1** model-visible tool (`open_bcb_dashboard`, returning `<= 512 B` text fallback plus dual `com.google.antigravity/ui` entrypoints: `aux_pane` `"BCB Morning Review"` and `global` `"BCB Command Center"`) and **6** `APP_ONLY` tools (`visibility: ["app"]`):
  - `app_get_dashboard_state`
  - `app_preview_action`
  - `app_confirm_action`
  - `app_toggle_bot`
  - `app_save_ui_state`
  - `app_get_audit_log` (capped at `<= 200` rows)
- **Sandbox & Integrity:** `ui/build.mjs` recursively scans `ui/src/**` and compiles `ui/src/*` into a self-contained `static/dashboard.html` (`<= 320 KiB` / `327,680 B` hard ceiling, `305 KiB` warn, `text/html;profile=mcp-app`) with omitted `_meta.ui.csp` (`default-src 'none'`), `0` `innerHTML`/`eval`/`localStorage`, `prefers-reduced-motion` CSS + canvas transitions, active-only `4 s` Fleet/Workshop polling (`run_conflict_tagger=False`), and host-capability gating (`app.getHostCapabilities()`). `MERGE_READY` renders only when `oracle.json` (`s_test == 1`) matches `patch_sha256` and `verdict_sha256`.
- **2D Pixel Workshop (`v1.3.0`, `ui/src/workshop/`):** 4th `Workshop` tab (`[data-tab="workshop"]`) rendering a `320×180` logical 2:1 dimetric `<canvas>` (`S ∈ {1, 2, 3}`, `image-rendering: pixelated`) with `6` clickable stations + non-clickable `stuck_alarm` beacon, 3-pass Z-sorting, `5` `16×20` 1-byte RLE role sprites (`<= 4,096 B` raw), `8-slot` offset ring (`>= 7.8 px` separation inside `[0.45, 6.25]`), `2,400 ms` corridor smoothstep walks, adaptive `rAF` gating (`60 fps` transit / `12 fps` idle / `0%` hidden or static), `DARK_PALETTE` + `LIGHT_PALETTE`, hover tooltip + inspector deep links, and additive read-only telemetry (`last_updated`, `last_title`, `blocked_reason` in `actions.py`).
- **Stage Telemetry & Auto-Heal (`stop_policy.py`, `actions.py`):** `record_bot_stage()` atomically records `VALID_BOT_STAGES` (`idle`, `pulling_inbox`, `worktree`, `running_tests`, `scoring`, `ready`, `stuck`), `stage_updated_at`, and `active_task_id` in `.bcb/bot-ledger.json`. `_scan_bots_and_exceptions()` checks `ProcessLeaseRegistry` and auto-heals any transient stage without a live PID lease and `age > 120 s` to `stuck` or `idle`, plus attaches read-only `last_updated`, `last_title`, and `blocked_reason` metadata.
- **2-Step Tokenized Mutations (`actions.py`):** `app_preview_action` runs dry-run validation, binds `patch_sha256`/`verdict_sha256` (or `prior_manifest_sha256`/`prior_config_sha256` for `upsert_bot` and `update_repo_config`), and mints a single-use `300 s` `approval_id` in `.bcb/approvals.json` under `AtomicFileLock`. `app_confirm_action(approval_id)` atomically consumes the token, verifies no TOCTOU drift, executes `git am --3way` / `gh pr create --draft` (or `.bcb/pr-drafts/` fallback) / `old/` archive / `.bcb/spec-history/old/` zero-delete config archival, and logs to `.bcb/audit.jsonl`. Zero credential fields exist anywhere in UI payloads (`G13`).

---

## 6. `WorkspaceAdapter` (`StandaloneAdapter` vs. `GoogleEcosystemAdapter`)

`adapters/base.py` defines the `WorkspaceAdapter` `Protocol` and `resolve_adapter(repo_root, mode="auto"|"standalone"|"ecosystem")`:

- **`StandaloneAdapter` (default):** Activates whenever `.ecosystem.json` and `~/.config/google-ecosystem/projects.json` are absent (or `--adapter standalone` is passed). Scopes discovery strictly to the active Git repository with zero external lookups and writes `status: draft` artifacts to `.bcb/approval-queue/`.
- **`GoogleEcosystemAdapter` (`adapters/ecosystem.py`, opt-in):** Auto-detected when `.ecosystem.json` or `projects.json` exists (unless `--adapter standalone`):
  - **Multi-Repo Discovery:** Parses `projects.json`, deduplicates `alias_of` entries safely, skips missing repo directories as structured `source_unavailable` exceptions, and aggregates proposals and fleet status across registered repos.
  - **Inbox Draft Routing:** Validates drafts through `linter.validate_markdown_note()`, stamps `status: draft` and `bot_execution_id`, writes `<slug>-<role>-YYYYMMDD-HHMM.md` into `projects/<slug>/inbox/` (archiving superseded drafts to `inbox/old/`, `0` deletes), and falls back cleanly to `.bcb/approval-queue/` if the hub directory is unavailable.
  - **Subprocess Notebook Isolation:** `stage_notebook_source()` requires explicit confirmation (`confirmed=True` via single-use `300 s` `approval_id`), spawns `notebook-mcp-proxy` strictly via `stdio` JSON-RPC (`shell=False`, timeout `<= 30 s`), deduplicates via `list_sources`, and calls `create_source` (`mimeType: "text/markdown"`). `better-call-bot` keeps `0` Google Auth/Cloud SDK imports and leaves `ecosystem-hub-mcp` frozen at its 9-tool contract.

---

## 7. Security Matrix (`G1`–`G15`)

| ID | Guardrail | Enforcement Mechanism |
| :--- | :--- | :--- |
| **G1** | Primary tree isolation | `mode: semi` asserts unchanged `git status --porcelain`; `mode: auto` runs in locked `.bcb/worktrees/<task-id>`. |
| **G2** | Tokenized UI mutations | Mutating handlers are `visibility: ["app"]` only; `confirm_action` requires a single-use `300 s` `approval_id` bound to `patch_sha256` & `verdict_sha256`. |
| **G3** | Strict MCP App CSP & DOM | `_meta.ui.csp` omitted (`default-src 'none'`); `0` `innerHTML`, `eval`, `localStorage`, or external script/stylesheet URLs. |
| **G4** | Test immutability lock | `gates/oracle.py` verifies SHA-256 of pre-existing test files/assertions unless `allow_test_edit=True`. |
| **G5** | Anti-thrashing & spend caps | Normalized `Sig_failure` 2-strike `STUCK` lock; `max_retries <= 2`, `max_turns <= 15`, `cost_cap_usd <= 2.00`, `watchdog <= 1800 s`. |
| **G6** | Path & command containment | `os.path.realpath` containment, `..`/`\x00`/symlink rejection, `shell=False` list invocations with `--` before refs/paths. |
| **G7** | Secret/prose lint & zero-delete | `linter.py` blocks secrets/PII/banned prose before writes, redacts audit logs, and archives superseded files to `old/`. |
| **G8** | SSRF & loopback enforcement | `local_http` restricted to `127.0.0.1`/`::1`/`localhost` with DNS-pinning; `fetch_https_doc_safe` blocks RFC1918/CGNAT/link-local/cross-scheme redirects. |
| **G9** | Compute & OAuth ToS blocks | `spec.py` fails closed on interactive cloud notebooks, tunnel domains (`ngrok`, `trycloudflare`), and consumer OAuth credential paths. |
| **G10** | Task envelope immutability | Addressed `--task` / `inbox/` payloads may narrow `goal`/`target_files` only; `ActionVerdict` stays locked to `.bots/*.md` + `.bcb/config.yaml`. |
| **G11** | Single-claim CAS lock | `claim_inbox_task_atomic()` combines intra-host `AtomicFileLock` with non-force bare-remote Git fast-forward CAS (`0` duplicate runs). |
| **G12** | GitHub trigger & sidecar lock | `gates/github_trigger.py` restricts triggers to `OWNER`/`COLLABORATOR` same-repo non-bot events (`0` `pull_request_target`, `0` `${{` in `run:`). |
| **G13** | Zero-secret UI config & TOCTOU | `upsert_bot` / `update_repo_config` forbid credential keys, bind `prior_*_sha256` against TOCTOU, and archive to `.bcb/spec-history/old/`. |
| **G14** | Sidecar install & permission lock | `antigravity-sidecar` enforces strict read-only `agent_permissions` (`workspace_uris` + zero-wildcard `access_grants`), validates IANA `CRON_TZ`, archives prior `sidecar.json` to `old/`, and never writes `<config_dir>/config.json` or `user_config.json`. |
| **G15** | Rolling wake thread isolation & caps | `watcher.py` binds `<repo>/.bcb/wake-thread.json` to canonical `repo_path`, enforces `^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$` IDs, probes `get-conversation-metadata` (`workspaceUris` + archived check) before `send-message`, caps auto-rotation (`max_thread_turns` `1..100`, `max_thread_age_days` `1..90`), limits fallback to `1` `new-conversation`, archives prior threads to `wake-thread-history.jsonl`, and guarantees `0` disk writes under `--dry-run`. |

---

## 8. `$0.00/mo` Cost Model

- **Zero-Cost Local Inference (`local_http`):** Runs against loopback `/v1/chat/completions` servers (`127.0.0.1` / `::1`, e.g., `llama.cpp` or Ollama) within `max_tokens_per_execution` and `hourly_token_cap` bounds.
- **Zero-Cost Co-Pilot (`mode: semi` + `ide`):** Stages read-only investigation drafts for IDE review without spawning unattended LLM loops.
- **Zero-Cost Scheduling (`bcb schedule`):** Emits opt-in `systemd --user`, `launchd`, `/schedule`, GitHub Actions (`permissions: contents: read`), Windows Task XML, or global `--all-repos` Antigravity sidecar (`bcb schedule --render antigravity-sidecar --wake review --tz <IANA> --install`) templates without auto-enabling services or touching `<config_dir>/config.json`.
- **Zero-Write Watch (`bcb watch --all-repos`):** Shares `1` GitHub ETag check per tick across discovered workspaces while still scanning local `.bot-proposals/` and inbox tasks under `HTTP 304`, isolates per-repo locks/errors, enforces `0` disk writes under `--dry-run`, maintains one bounded rolling thread per repository in `<repo>/.bcb/wake-thread.json` (`--thread-mode rolling` default, `--max-thread-turns 20`, `--max-thread-age-days 14`, `--reset-thread`), probes `agentapi get-conversation-metadata` before `send-message` append, and falls back to `agentapi new-conversation --title=<title> -- <prompt>` (with absolute `repo=<abs_path>` anchoring) at most once on missing/archived/capped threads.
- **Bounded Optional API (`official_api`):** Public `https://` API endpoints enforce `cost_cap_usd <= 2.00` per execution before every turn.
