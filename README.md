# better-call-bot (`BCB`)

Standalone, `$0.00/mo`-capable repository worker engine with 3-gate governance, locked `git worktree` sandboxes, a native Antigravity Morning Review UI (`ui://bcb/dashboard.html`), and an optional `google-ecosystem` adapter.

## Highlights

- **Standalone by default:** Runs on any Git repository using `.bots/<name>.md` manifests and atomic `.bcb/` JSON state—no Obsidian, NotebookLM, Node.js runtime, or cloud SDKs required.
- **Two execution modes (`semi` | `auto`):**
  - **`mode: semi` (default):** Strictly read-only co-pilot staging into `.bcb/approval-queue/` (or `inbox/`).
  - **`mode: auto`:** Isolated, locked `.bcb/worktrees/<task-id>` sandboxes verified by Gate 2A (`S_test`, G4 test-immutability lock) and Gate 2B (`Q >= 0.75`) before writing `.bot-proposals/<id>/` bundles.
- **3-Gate Decision Model:** `< 100 ms` Gate 1 `TriggerHash` skip and tier routing, `< 50 ms` deterministic Gate 2 `Q` scoring, and Gate 3 `Sig_failure` 2-strike `STUCK` lock.
- **Async Inbox, GitHub Triggers & Rolling Repo Wake (`v1.2.0`):** Claim `status: approved` tasks via `bcb run --from-inbox`, authorize `OWNER`/`COLLABORATOR` issue/PR commands via `--from-github-event`, and run `bcb watch --all-repos` (decoupled `ETag 304`, zero-write `--dry-run`, single rolling conversation per repo via `<repo>/.bcb/wake-thread.json`, `get-conversation-metadata` liveness probe, `send-message` append with bounded auto-rotation after `20` turns / `14` days, `--thread-mode {rolling,fresh}`, and `--reset-thread`) or render 8 non-destructive schedules (`bcb schedule --render antigravity-sidecar [--tz <IANA>] [--thread-mode rolling|fresh] [--install]` — never edits `<config_dir>/config.json` per **G14**).
- **Live Fleet Telemetry, Zero-Secret UI Configuration & 2D Pixel Workshop (`v1.3.0`):** Tracks 7 bot lifecycle stages (`idle` -> `pulling_inbox` -> `worktree` -> `running_tests` -> `scoring` -> `ready`/`stuck`) with `120 s` dead-lease auto-heal, animated Fleet progress cards, a **4th `Workshop` tab** rendering a `320×180` integer-scaled dimetric `<canvas>` (`6` interactive stations + pulsing `stuck_alarm` beacon, `5` 1-byte RLE role sprites, `2,400 ms` corridor walks, `0%`/`12`/`60` fps `rAF` gating, and Dark/Light themes — zero external assets), and `APP_ONLY` 2-step `approval_id` configuration (`0` UI credential inputs).
- **Optional `google-ecosystem` Adapter:** Auto-detected when `.ecosystem.json` or `projects.json` is present (`--adapter standalone` forces local-only mode), enabling multi-repo discovery, `inbox/` `status: draft` routing, and user-confirmed `notebook-mcp-proxy` staging.

## `v1.3.0` Quickstart

```bash
# 1. Install dependencies (Python >=3.12,<3.14 via uv)
uv sync --python 3.12

# 2. Initialize .bcb/, .bots/, and .bot-proposals/ in a repository
uv run --python 3.12 bcb init --repo .

# 3. Validate Git, locks, .bots/*.md manifests, sidecars, and ToS compliance
uv run --python 3.12 bcb doctor --repo .
```

Reference worker manifests under [`.bots/`](.bots/) (`bug-hunter.md`, `security-hunter.md`, `researcher.md`, `improver.md`) ship with **`enabled: false`** and **`mode: semi`** by default so cloning or enabling BCB never starts unprompted background runs. Edit a manifest's `enabled: true` flag to opt in, then run or inspect via:

```bash
uv run --python 3.12 bcb status --repo .
uv run --python 3.12 bcb review --repo . --list
uv run --python 3.12 bcb watch --all-repos --wake review --dry-run
```

To launch the Morning Review MCP App `stdio` server (used by [`plugin/better-call-bot`](plugin/better-call-bot/)):

```bash
uv run --python 3.12 bcb-mcp --data-dir ~/.local/share/better-call-bot
```

## Documentation

- Architecture & security model (`G1`–`G9`, 3-gate pipeline, `WorkspaceAdapter`, `$0.00/mo` cost model): [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Master & phase specifications: [`SPEC.md`](SPEC.md) and [`docs/specs/README.md`](docs/specs/README.md)
- Companion skill: [`skills/better-call-bot/SKILL.md`](skills/better-call-bot/SKILL.md)
