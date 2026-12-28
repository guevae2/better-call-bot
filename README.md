# better-call-bot (`BCB`)

Standalone, `$0.00/mo`-capable repository worker engine with 3-gate governance, a 2-layer Watchdog with bounded 1-shot Auto-Rescue, proactive concurrent squads (`bcb orchestrate`), locked `git worktree` sandboxes, a native Antigravity Sample C Guided Command Rail MCP App UI (`ui://bcb/dashboard.html`), and an optional `google-ecosystem` adapter.

> **Platform & Mode Status (`v1.12.1`):** Production-verified on **Linux & macOS** for **`mode: semi` + IDE squads** (`Review First` workflow). Unattended **`mode: auto`** (`local_http` / `official_api`) is currently **Beta**. Native Windows plugin launching is planned for a future release.

## Highlights

- **Standalone by default:** Runs on any Git repository using `.bots/<name>.md` manifests and atomic `.bcb/` JSON state — zero Node.js runtime, zero resident daemons, zero open TCP ports, and zero cloud/auth SDKs required.
- **Two execution modes (`semi` | `auto`):**
  - **`mode: semi` (default, production-verified):** Strictly read-only co-pilot staging into `.bcb/approval-queue/` (or `inbox/`), with concurrent IDE squads verified inside locked worktrees before appearing in **For Review**.
  - **`mode: auto` (Beta):** Isolated, locked `.bcb/worktrees/<task-id>` sandboxes verified by Gate 2A (`S_test`, G4 test-immutability lock) and Gate 2B (`Q >= 0.75`, fair compiled-bundle `S_blast`, audited `--allow-test-edit`) before writing `.bot-proposals/<id>/` bundles.
- **3-Gate Decision Model:** `< 100 ms` Gate 1 `TriggerHash` skip and tier routing, `< 50 ms` deterministic Gate 2 `Q` scoring, and Gate 3 `Sig_failure` 2-strike `STUCK` lock.
- **Proactive Concurrent Squads, `full_file` Handoffs & Delta-Aware Wave 2 Audits:** Run `bcb orchestrate` to organize departments (`command`, `research`, `build`, `audit`) into parallel squads (`bcb sprint fanout|checkin`) with G4-safe disjoint `--bot-owns` partitioning and Wave 0.5 Interface Contract Freeze. Default `full_file` handoff mode writes uncut secret-redacted `0o600` (`dir_fd` + `O_NOFOLLOW`) artifacts (`<= 512 KiB`) under `.bcb/runs/<sprint_id>/`, persists `audit_round_N_findings.json` strictly before `MAX_AUDIT_LOOPS` abort, drives Wave 2 delta re-audits from fail-closed git-verified `checked_files`, and deduplicates cross-auditor findings with spoof-resistant ingest key whitelisting.
- **2-Layer Watchdog, Auto `.html` Visual Check & 1-Shot Auto-Rescue:** Deterministic `$0` scope, read-only, and diff-churn checks (`bcb watchdog check|sweep`) pair with an opt-in `0`-output-token alignment gate (`bcb decide --kind align`) and bounded 1-shot Auto-Rescue (`owner_bot` preserved). Wave 2 automatically runs `bcb watchdog visual-check` when `.html`/`.htm` files change — failing open when no optional browser runtime exists, isolating probes with process-group timeouts, blocking `file://` under `--url`, and scanning non-worktree system Chromium safely without `shutil.which()`.
- **Sample C Guided Command Rail & `8×8` Open-Plan Workshop:** Opens on **Workshop** (`4` Dark/Light HiDPI themes, `3` Team Desk Pods, Auto-Squad + `STUCK` override, `Squad/All Bots`, `Spotlight`, realistic 5-second staggered `Simulate`, non-overlapping slide-over inspector + static dock), paired with a sticky left command rail, sprint stepper, orphan sandbox `Clean Now` 2-step banner, **For Review** inbox/detail split (`j`/`k` navigation), **Bots-Profile** pod accordions with 6-level thinking effort clamping (`off..max`), global `? User Guide` & `⚙ Settings`, and exact `7` MCP tools / `5` `ui_state` keys (`0` UI secrets).
- **Async Inbox, GitHub Triggers, Rolling Repo Wake & Progressive Skills:** Claim `status: approved` tasks via `bcb run --from-inbox`, authorize `OWNER`/`COLLABORATOR` issue/PR commands via `--from-github-event`, run event-matched workflows via `--on-event`, and run `bcb watch --all-repos` (decoupled `ETag 304`, zero-write `--dry-run`, rolling `<repo>/.bcb/wake-thread.json`, and `8` non-destructive schedulers per **G14**). Discover installed skills progressively (`bcb skills list|show`) and retire ephemeral sprint specialists cleanly to `.bots/retired/`. Opt-in decision routing and SQLite vector memory ship disabled by default (`enabled: false`).
- **Optional `google-ecosystem` Adapter:** Auto-detected when `.ecosystem.json` or `projects.json` is present (`--adapter standalone` forces local-only mode).

## Install & Setup (Linux / macOS)

Requirements: **Python `>=3.12,<3.14`**, **`uv`**, and **Git `>=2.35`** (end users do **not** need Node.js).

### 1. Install `bcb` and `bcb-mcp` globally

```bash
# Install directly from GitHub (or from a local clone via `uv tool install .`)
uv tool install git+https://github.com/guevae2/better-call-bot.git

# Verify installation
bcb --version
```

### 2. Install the Antigravity Plugin (Self-Contained Bundle)

`plugin/better-call-bot/` bundles both the `bcb-mcp` launcher and the `better-call-bot` + `/bcb` skills (zero manual symlinks required):

```bash
# Clone the repo once and copy the self-contained plugin into your Antigravity plugins directory
git clone https://github.com/guevae2/better-call-bot.git
cp -r better-call-bot/plugin/better-call-bot "<config_dir>/plugins/better-call-bot"
```

*(For local plugin development, symlink `better-call-bot/plugin/better-call-bot` into `<config_dir>/plugins/better-call-bot` instead of copying, then toggle **Better Call Bot** On in your Plugins manager.)*

### 3. Optional: Install Skills in Other `agentskills.io`-Compatible CLIs / IDEs

Both [`skills/better-call-bot/SKILL.md`](skills/better-call-bot/SKILL.md) and [`skills/bcb/SKILL.md`](skills/bcb/SKILL.md) follow the open `agentskills.io` `SKILL.md` format:

```bash
# Example (Hermes Agent / skills CLI):
hermes skills install guevae2/better-call-bot/skills/better-call-bot
# or:
npx skills add guevae2/better-call-bot
```

### 4. Initialize Your Repository & Run Your First Sprint

```bash
cd /path/to/your-repo
bcb init --repo .
bcb doctor --repo .
```

All **7** shipped worker manifests in this repo under [`.bots/`](.bots/) — `4` starter manifests (`bug-hunter.md`, `security-hunter.md`, `researcher.md`, `improver.md`) and `3` read-only audit specialists (`logic-auditor.md`, `security-auditor.md`, `ux-qa-auditor.md`) — ship with **`enabled: false`** and **`mode: semi`** by default so cloning or enabling BCB never starts unprompted background runs. Enable at least 1 bot in **Bots-Profile** (or set `enabled: true` in its `.bots/<name>.md`), then run `/bcb <your task>` in chat or inspect via CLI:

```bash
bcb status --repo .
bcb review --repo . --list
bcb orchestrate "<goal>" --repo . --json
bcb watchdog check --repo . --json
bcb watch --all-repos --wake review --dry-run
```

### 5. Optional Extras (`$0.00/mo` Default Without Them)

- **Auto `.html` Visual Check:** Install `playwright` (and either Playwright Chromium or a system Chromium/Chrome binary). Without it, `bcb watchdog visual-check` fails open (`skipped: true`, exit `0`).
- **Opt-In Smart Features (Routing, Alignment Gate, Vector Memory):** Disabled by default (`enabled: false`). When enabled in **⚙ Settings**, export `BCB_GEMINI_API_KEY` (or `GEMINI_API_KEY`) in your shell environment; credentials are never written into `.bots/*.md` or `.bcb/config.yaml`.
- **Manual `stdio` MCP Server Launch:**

```bash
bcb-mcp --data-dir ~/.local/share/better-call-bot
```

## Documentation & Project Policies

- Architecture & security model (`G1`–`G18`): [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Master & phase specifications: [`SPEC.md`](SPEC.md) and [`docs/specs/README.md`](docs/specs/README.md)
- Companion skills: [`skills/better-call-bot/SKILL.md`](skills/better-call-bot/SKILL.md) and [`skills/bcb/SKILL.md`](skills/bcb/SKILL.md)
- Agent & contributor guides: [`AGENTS.md`](AGENTS.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md), [`CHANGELOG.md`](CHANGELOG.md), and [`LICENSE`](LICENSE) (Apache-2.0)
