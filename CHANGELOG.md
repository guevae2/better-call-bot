# Changelog

All notable changes to **Better Call Bot (`BCB`)** are documented in this file.

## [1.12.1] — 2026-12-28

### Added
- **Open-Source Foundation:** Added Apache-2.0 `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `AGENTS.md`, package metadata/URLs in `pyproject.toml`, and a clean-machine Linux/macOS install guide in `README.md`.
- **Self-Contained Plugin Skills:** Bundled tracked copies of `skills/better-call-bot/SKILL.md` and `skills/bcb/SKILL.md` inside `plugin/better-call-bot/skills/` so copied plugin installs include `/bcb` automatically with zero manual symlinks.
- **Automated Open-Source Hygiene Gate:** Added `tests/test_oss_hygiene.py` (enforcing zero personal paths, zero non-test secret prefixes, bundled skill parity, `.gitignore` rules, and lint-clean OSS docs) and added `node ui/test.mjs` to `.github/workflows/ci.yml`.
- **Realistic Workshop `Simulate` Pacing:** Slowed Workshop `Simulate` from a 1.5s all-bots tick to 5-second staggered wave gaps (`5000 ms` multi-bot / `7400 ms` single-bot = `2.4 s` walk + `5.0 s` calm work dwell) with an inline hint when `0` bots are enabled.

### Changed
- **First-5-Minutes UI Polish:** Updated the in-app `? User Guide` to match Sample C (`pod accordions`, `Sprint Stepper`, `Full File` handoffs, Watchdog, and `/bcb` sprint kickoff), replaced insider labels (`Raw Role` -> `Role`, `Failure Sig` -> `Error Fingerprint`), labeled `mode: auto` clearly as `Full Auto (Beta)`, and scrubbed hardcoded personal paths from `ui/src/app.ts`, `tests/test_ecosystem_adapter.py`, `SPEC.md`, and `docs/specs/*.md`.
- **Git Hygiene:** Added `.bots/retired/` to `.gitignore`.

## [1.12.0] — 2026-12-24

### Added
- **Sample C Guided Command Rail UI:** Sticky left command rail, sprint stepper, orphan sandbox `Clean Now` 2-step banner, For Review inbox/detail split (`j`/`k` navigation), collapsible Bots pod accordions, and non-overlapping slide-over Workshop inspector + static dock (`440,438 B`).
- **Full-File Handoff Artifacts (1B):** Default `HandoffConfig.mode = "full_file"` writing redacted `0o600` (`dir_fd` + `O_NOFOLLOW`) artifacts (`<= 512 KiB`) under `.bcb/runs/<sprint_id>/`.
- **Delta-Aware Wave 2 Re-Audits & Auditor Dedup:** Persists `audit_round_N_findings.json` strictly before `MAX_AUDIT_LOOPS` abort, scopes Wave 2 delta re-audits from fail-closed git-verified `checked_files`, whitelists ingest keys (stripping spoofed `auditors`), and deduplicates cross-auditor findings in O(N).
- **Auto `.html` Visual Check & System-Chrome Fallback (2A):** Runs isolated `bcb watchdog visual-check` when `.html`/`.htm` files change with process-group `killpg` timeout, shared allowlists, and non-hijackable system-Chrome Playwright fallback.
- **Security & CI Gates:** Two-pass ANSI/C1/OSC/DCS/ISO-2022 escape-stripped redaction, zero-allowlist AST invariant gates (`tests/test_invariants_v112.py`), `AtomicFileLock` target-path discipline, and hermetic `tests/conftest.py` CI env isolation.

## [1.11.0] — 2026-12-21
- Option A `8x8` Open-Plan Workshop (`0` interior walls, `3` Department Team Pods, Auto-Squad + `Spotlight`, clickable `Alert` + `Retry Stronger`), 2-Layer Watchdog (`$0` scope/read-only/churn fence + `0`-output-token alignment gate), and bounded 1-shot Auto-Rescue.

## [1.10.0] — 2026-12-21
- Proactive concurrent wave orchestrator (`bcb orchestrate`), Wave 0.5 Interface Contract Freeze, strict `--bot-owns` partitioning, uniform `bcb review --json`, and strict `0.75` skill-gap cutoff.

## [1.9.0] — 2026-12-12
- Office cutaway Workshop floor & Bot Desks, 6-level Thinking Effort clamping (`off..max`), 3-tier defaults hierarchy, progressive `SKILL.md` scanner (`skills.py`), `--ephemeral` retirement to `.bots/retired/`, and live `Test Connection` / `Index Memory`.

## [1.8.0] / [1.8.1] — 2026-12-06
- Departments (`command|research|build|audit`), parallel squads (`bcb sprint fanout|checkin`), `bcb bot create`, opt-in stdlib `intelligence.py` (`enabled: false` default), and plain-English UX polish (`v1.8.1`).

## [1.6.0] / [1.7.0] — 2026-12-06
- Shared `.bcb/sprint.json` pipeline (`bcb sprint`), Workshop Live Stream panel (`25`-entry redacted ring buffer), `--auto-stage`, fair compiled-bundle `S_blast`, audited `--allow-test-edit`, and `/bcb` shortcut skill.

## [1.0.0] – [1.5.0] — 2026-12-04 to 2026-12-06
- Standalone 3-gate governance engine (`G1`–`G15`), locked git worktree sandboxes, `stdio` MCP App (`7` tools), optional `GoogleEcosystemAdapter`, async `inbox/` CAS dispatcher, GitHub PR triggers, rolling per-repo wake threads, 2.5D Workshop (`4` Dark/Light themes), and global `bin/bcb` CLI shim.
