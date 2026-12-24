# better-call-bot (`BCB`)

Standalone, `$0.00/mo`-capable repository worker engine with 3-gate governance, a 2-layer Watchdog with bounded 1-shot Auto-Rescue, proactive concurrent squads (`bcb orchestrate`), locked `git worktree` sandboxes, a native Antigravity Sample C Guided Command Rail MCP App UI (`ui://bcb/dashboard.html`), and an optional `google-ecosystem` adapter.

## Highlights

- **Standalone by default:** Runs on any Git repository using `.bots/<name>.md` manifests and atomic `.bcb/` JSON state — zero Node.js runtime, zero resident daemons, zero open TCP ports, and zero cloud/auth SDKs required.
- **Two execution modes (`semi` | `auto`):**
  - **`mode: semi` (default):** Strictly read-only co-pilot staging into `.bcb/approval-queue/` (or `inbox/`).
  - **`mode: auto`:** Isolated, locked `.bcb/worktrees/<task-id>` sandboxes verified by Gate 2A (`S_test`, G4 test-immutability lock) and Gate 2B (`Q >= 0.75`, fair compiled-bundle `S_blast`, audited `--allow-test-edit`) before writing `.bot-proposals/<id>/` bundles.
- **3-Gate Decision Model:** `< 100 ms` Gate 1 `TriggerHash` skip and tier routing, `< 50 ms` deterministic Gate 2 `Q` scoring, and Gate 3 `Sig_failure` 2-strike `STUCK` lock.
- **Proactive Concurrent Squads, `full_file` Handoffs & Delta-Aware Wave 2 Audits (`v1.10.0`–`v1.12.0`):** Run `bcb orchestrate` to organize departments (`command`, `research`, `build`, `audit`) into parallel squads (`bcb sprint fanout|checkin`) with G4-safe disjoint `--bot-owns` partitioning and Wave 0.5 Interface Contract Freeze. Default `full_file` handoff mode writes uncut secret-redacted `0o600` (`dir_fd` + `O_NOFOLLOW`) artifacts (`<= 512 KiB`) under `.bcb/runs/<sprint_id>/`, persists `audit_round_N_findings.json` strictly before `MAX_AUDIT_LOOPS` abort, drives Wave 2 delta re-audits from fail-closed git-verified `checked_files`, and deduplicates cross-auditor findings with spoof-resistant ingest key whitelisting.
- **2-Layer Watchdog, Auto `.html` Visual Check & 1-Shot Auto-Rescue (`v1.11.0`–`v1.12.0`):** Deterministic `$0` scope, read-only, and diff-churn checks (`bcb watchdog check|sweep`) pair with an opt-in `0`-output-token alignment gate (`bcb decide --kind align`) and bounded 1-shot Auto-Rescue (`owner_bot` preserved). Wave 2 automatically runs `bcb watchdog visual-check` when `.html`/`.htm` files change — failing open when no optional browser runtime exists, isolating probes with process-group timeouts, blocking `file://` under `--url`, and scanning non-worktree system Chromium safely without `shutil.which()`.
- **Sample C Guided Command Rail & `8×8` Open-Plan Workshop (`v1.9.0`–`v1.12.0`):** Opens on **Workshop** (`4` Dark/Light HiDPI themes, `3` Team Desk Pods, Auto-Squad + `STUCK` override, `Squad/All Bots`, `Spotlight`, non-overlapping slide-over inspector + static dock), paired with a sticky left command rail, sprint stepper, orphan sandbox `Clean Now` 2-step banner, **For Review** inbox/detail split (`j`/`k` navigation), **Bots-Profile** pod accordions with 6-level thinking effort clamping (`off..max`), global `? Guide` & `⚙ Settings`, and exact `7` MCP tools / `5` `ui_state` keys (`0` UI secrets).
- **Async Inbox, GitHub Triggers, Rolling Repo Wake & Progressive Skills (`v1.2.0`–`v1.9.0`):** Claim `status: approved` tasks via `bcb run --from-inbox`, authorize `OWNER`/`COLLABORATOR` issue/PR commands via `--from-github-event`, run event-matched workflows via `--on-event`, and run `bcb watch --all-repos` (decoupled `ETag 304`, zero-write `--dry-run`, rolling `<repo>/.bcb/wake-thread.json`, `get-conversation-metadata` liveness probe, `send-message` append with bounded rotation, and `8` non-destructive schedulers per **G14**). Discover installed skills progressively (`bcb skills list|show`) and retire ephemeral sprint specialists to `.bots/retired/`. Opt-in decision routing and SQLite vector memory ship disabled by default (`enabled: false`).
- **Optional `google-ecosystem` Adapter:** Auto-detected when `.ecosystem.json` or `projects.json` is present (`--adapter standalone` forces local-only mode), enabling multi-repo discovery, `inbox/` `status: draft` routing, and user-confirmed `notebook-mcp-proxy` staging.

## `v1.12.0` Quickstart

```bash
# 1. Install dependencies (Python >=3.12,<3.14 via uv)
uv sync --python 3.12

# 2. Initialize .bcb/, .bots/, and .bot-proposals/ in a repository
uv run --python 3.12 bcb init --repo .

# 3. Validate Git, locks, .bots/*.md manifests, sidecars, and ToS compliance
uv run --python 3.12 bcb doctor --repo .
```

All **7** shipped worker manifests under [`.bots/`](.bots/) — the `4` starter manifests (`bug-hunter.md`, `security-hunter.md`, `researcher.md`, `improver.md`) and `3` read-only audit specialists (`logic-auditor.md`, `security-auditor.md`, `ux-qa-auditor.md`) — ship with **`enabled: false`** and **`mode: semi`** by default so cloning or enabling BCB never starts unprompted background runs. Edit a manifest's `enabled: true` flag to opt in, then run or inspect via:

```bash
uv run --python 3.12 bcb status --repo .
uv run --python 3.12 bcb review --repo . --list
uv run --python 3.12 bcb orchestrate "<goal>" --repo . --json
uv run --python 3.12 bcb watchdog check --repo . --json
uv run --python 3.12 bcb watch --all-repos --wake review --dry-run
```

To launch the MCP App `stdio` server (used by [`plugin/better-call-bot`](plugin/better-call-bot/)):

```bash
uv run --python 3.12 bcb-mcp --data-dir ~/.local/share/better-call-bot
```

## Documentation

- Architecture & security model (`G1`–`G18`, 3-gate pipeline, concurrent orchestration, Watchdog, `WorkspaceAdapter`, `$0.00/mo` cost model): [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Master & phase specifications: [`SPEC.md`](SPEC.md) and [`docs/specs/README.md`](docs/specs/README.md)
- Companion skills: [`skills/better-call-bot/SKILL.md`](skills/better-call-bot/SKILL.md) and [`skills/bcb/SKILL.md`](skills/bcb/SKILL.md)
- Repository engineering guardrails: [workspace rules](https://github.com/guevae2/better-call-bot/blob/main/GEMINI.md)
