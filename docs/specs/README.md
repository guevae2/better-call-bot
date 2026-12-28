# Better Call Bot (`BCB`) — Compiled Parent Specification Index

- **Master Spec:** [`SPEC.md`](../../SPEC.md)
- **Current Verified Release:** `guevae2/better-call-bot` on `main`, tagged **`v1.12.1`** (open-source foundation, bundled plugin skills, first-5-minutes UX/jargon polish, and automated OSS hygiene gate), **`dashboard.html`** **`441,373 B` (`431.03 KiB <= 480 KiB`)**, exact **`7` MCP tools** (`12/12` `VALID_ACTIONS` parity), exact **`5` `ui_state` keys**, all **`7` `.bots/*.md`** shipped disabled (`enabled: false`), Apache-2.0 licensed, Python `>=3.12,<3.14`, `uv`, `$0.00/mo` baseline, `0` cloud/auth SDKs, `0` resident daemons.
- **Branch Topology:** Single canonical `main` branch (`release/v1.6.0` and `feat/v1.7.0`–`feat/v1.12.0` merged and deleted).

---

## Compiled Specification Matrix (Phases 1–17)

| Phase | Release | Spec / Report File | Core Modules Delivered | Cumulative Test Gate |
| :---: | :---: | :--- | :--- | :---: |
| **Master** | `v0.1.0`–`v1.0.0` | [`SPEC.md`](../../SPEC.md) | System boundaries, locked Option-A architecture, security matrix (`G1`–`G9`) | `116 / 116` |
| **Phase 1** | `v0.1.0` | [`PHASE_1_SPEC.md`](PHASE_1_SPEC.md) | `pyproject.toml`, `storage/locking.py`, `action_gate.py`, `spec.py`, `linter.py`, `gates/{dispatch,oracle,judge,stop_policy}.py` | `34 / 34` |
| **Phase 2** | `v0.2.0` | [`PHASE_2_SPEC.md`](PHASE_2_SPEC.md) | `storage/{worktree,bundler}.py`, `workers/*`, `scheduler.py`, `cli.py` | `68 / 68` |
| **Phase 3** | `v0.3.0` | [`PHASE_3_SPEC.md`](PHASE_3_SPEC.md) | `mcp_server.py`, `actions.py`, `ui/src/*` -> `static/dashboard.html`, `plugin/better-call-bot/*`, `skills/better-call-bot/SKILL.md` | `96 / 96` |
| **Phase 4** | `v1.0.0` | [`PHASE_4_SPEC.md`](PHASE_4_SPEC.md) | `adapters/{base,ecosystem}.py`, reference `.bots/*.md` (`enabled: false`), `docs/ARCHITECTURE.md`, `.github/workflows/ci.yml` | `116 / 116` (`134/134` at `v1.0.1`) |
| **Phase 5A** | `v1.1.0-alpha` | [`PHASE_5A_SPEC.md`](PHASE_5A_SPEC.md) | `dispatcher.py`, `inbox/` CAS claim, `snapshot.md` loop-back, `G10`–`G11` | `158 / 158` |
| **Phase 5B** | `v1.1.0-beta` | [`PHASE_5B_SPEC.md`](PHASE_5B_SPEC.md) | `gates/github_trigger.py`, `watcher.py`, `scheduler.py` (`github-pr`, `github-inbox`, `antigravity-sidecar`, `windows-task`), `G12` | `198 / 198` |
| **Phase 5C** | `v1.1.0` | [`PHASE_5C_SPEC.md`](PHASE_5C_SPEC.md) | `VALID_BOT_STAGES`, `upsert_bot`/`update_repo_config`, animated Fleet UI, `G13` | `221 / 221` |
| **Phase 5D** | `v1.1.1` | [`PHASE_5D_SIDECAR_WAKE_SPEC.md`](PHASE_5D_SIDECAR_WAKE_SPEC.md) | `--all-repos`, `agent_permissions`, `--tz`, `--install`, decoupled `304`, `doctor` sidecar checks, `G14` | `250 / 250` |
| **Phase 6** | `v1.2.0` | [`PHASE_6_V1_2_ROLLING_THREAD_SPEC.md`](PHASE_6_V1_2_ROLLING_THREAD_SPEC.md) | `wake-thread.json`, `get-conversation-metadata` probe, `send-message` rolling append, `--reset-thread`, `G15` | `291 / 291` |
| **Phase 7** | `v1.3.0` | [`PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md`](PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md) | `ui/src/workshop/*` (`320×180` dimetric `<canvas>`, `5` RLE sprites, `DARK`/`LIGHT` palettes) + 4-theme 2.5D HiDPI upgrade | `310 / 310` (`311/311` + `8/8` UI) |
| **Phase 8** | `v1.4.0` | [`PHASE_8_V1_4_COMMAND_CENTER_SWARM_SPEC.md`](PHASE_8_V1_4_COMMAND_CENTER_SWARM_SPEC.md) | `model_name`/`model_tier_map`, ReDoS-free `watch_globs`, `--on-event`, `bcb schedule` cron, `queue_task`/`clear_stuck` | `338 / 338` + `10/10` UI |
| **Phase 9** | `v1.5.0` | [`PHASE_9_V1_5_IDE_SWARM_UX_SPEC.md`](PHASE_9_V1_5_IDE_SWARM_UX_SPEC.md) | Global `bin/bcb` shim, Workspace Switcher, `init_repo`, `node --test` oracle, `stage_note`, live polling | `344 / 344` + `11/11` UI |
| **Phase 10** | Field Study | [`PHASE_10_AGILE_PM_STRESS_TEST_AND_V1_6_SPEC.md`](PHASE_10_AGILE_PM_STRESS_TEST_AND_V1_6_SPEC.md) · [`V1_5_FIELD_STUDY_REPORT.md`](V1_5_FIELD_STUDY_REPORT.md) | 6-bot agile PM stress test & `7` ranked empirical `v1.5.0` weaknesses feeding `v1.6.0` | Field study complete |
| **Phase 11** | `v1.6.0` | [`PHASE_11_V1_6_WORKSHOP_STREAM_AND_SPRINT_SPEC.md`](PHASE_11_V1_6_WORKSHOP_STREAM_AND_SPRINT_SPEC.md) | `sprint.py`, `stage_log` 25-entry ring buffer, compact `<name> · <1-word>` tags, Live Stream panel, `ready -> idle` decay, `--keep-worktree-on-quarantine` | `354 / 354` + `12/12` UI |
| **Phase 12** | `v1.7.0` | [`PHASE_12_V1_7_SPRINT_ERGONOMICS_SPEC.md`](PHASE_12_V1_7_SPRINT_ERGONOMICS_SPEC.md) | `--auto-stage`, fair compiled-bundle `S_blast`, `complete --proposal-id`, `skills/bcb/SKILL.md`, audited `--allow-test-edit` | `359 / 359` + `13/13` UI |
| **Phase 13** | `v1.8.0` / `v1.8.1` | [`PHASE_13_V1_8_DEPARTMENTS_SQUADS_INTELLIGENCE_SPEC.md`](PHASE_13_V1_8_DEPARTMENTS_SQUADS_INTELLIGENCE_SPEC.md) | Departments, parallel squads (`fanout`/`checkin`), `bcb bot create`, opt-in `intelligence.py`, plain-English UX polish (`v1.8.1`) | `369 / 369` + `15/15` UI |
| **Phase 14** | `v1.9.0` | [`PHASE_14_V1_9_UX_THINKING_SKILLS_INTELLIGENCE_SPEC.md`](PHASE_14_V1_9_UX_THINKING_SKILLS_INTELLIGENCE_SPEC.md) | Sample A UI, Office walls & Bot Desks, 6-level effort clamping, `skills.py` progressive `SKILL.md` + `--ephemeral` retirement, live intelligence test/index | `377 / 377` + `16/16` UI |
| **Phase 15** | `v1.10.0` | *(Shipped directly in `orchestrator.py` + `tests/test_phase15_v1_10_orchestrator.py`)* | Proactive wave orchestrator (`bcb orchestrate`), Wave 0.5 Contract Freeze, strict `--bot-owns`, hardened `review --json` & skill cutoff | `388 / 388` + `16/16` UI |
| **Phase 16** | `v1.11.0` | [`PHASE_16_V1_11_WORKSHOP_WATCHDOG_AUTORESCUE_SPEC.md`](PHASE_16_V1_11_WORKSHOP_WATCHDOG_AUTORESCUE_SPEC.md) | Option A `8×8` Open-Plan Workshop, Team Pods, Auto-Squad + `Spotlight`, `$0` `gates/watchdog.py`, `decide --kind align`, 1-shot Auto-Rescue, `G16` | `406 / 406` + `18/18` UI |
| **Phase 17** | `v1.12.0` | [`PHASE_17_V1_12_GUIDED_RAIL_HANDOFF_CONTEXT_SPEC.md`](PHASE_17_V1_12_GUIDED_RAIL_HANDOFF_CONTEXT_SPEC.md) | Sample C Guided Command Rail, `full_file` `0o600` `dir_fd`+`O_NOFOLLOW` handoff, auto `.html` `visual-check`, two-pass ANSI/OSC redaction, AST invariant gate, pre-abort findings persistence, delta-aware Wave 2 re-audits, cross-auditor dedup, non-hijackable system-Chrome fallback, `tests/conftest.py` CI isolation, `G17`–`G18` | `452 / 452` + `19/19` UI |
| **OSS Wave 1** | **`v1.12.1`** | [`CHANGELOG.md`](../../CHANGELOG.md) | Apache-2.0 `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `AGENTS.md`, clean-machine install docs, bundled non-symlink `plugin/better-call-bot/skills/`, UI jargon & `Simulate` hint polish, personal-path scrub, automated `tests/test_oss_hygiene.py` & CI `node ui/test.mjs` gate | **`pytest` + `20/20` UI** |

---

## Per-Phase Key Notes (Phases 1–17)

- **Phases 1–4 (`v0.1.0`–`v1.0.1`):** Standalone atomic locking, 4-tier mode precedence & `ActionVerdict`, 3-gate engine (`G1`–`G9`), locked worktree sandboxes, `stdio` MCP App (`7` tools), and optional `GoogleEcosystemAdapter` (`134/134` at `v1.0.1`).
- **Phases 5A–6 (`v1.1.0`–`v1.2.0`):** Async `inbox/` CAS claim & `snapshot.md` loop-back (`G10`–`G11`), GitHub trigger authorization (`G12`), live stage telemetry & zero-secret UI config (`G13`), global `--all-repos` Antigravity sidecar (`G14`), and bounded rolling per-repo wake threads (`G15`).
- **Phases 7–9 (`v1.3.0`–`v1.5.0`):** Dimetric & 4-theme 2.5D HiDPI Workshop (`ui/src/workshop/`), `model_name`/`model_tier_map`, ReDoS-free `watch_globs`, `bcb schedule` cron, global `bin/bcb` shim, Workspace Switcher, `init_repo`, and `node --test` oracle support.
- **Phases 10–14 (`v1.6.0`–`v1.9.0`):** Empirical agile PM stress test (`V1_5_FIELD_STUDY_REPORT.md`), shared `.bcb/sprint.json` + Live Stream Panel, `--auto-stage` + fair compiled-bundle `S_blast` + audited `--allow-test-edit`, Departments + Parallel Squads (`fanout`/`checkin`), opt-in `intelligence.py` (`enabled: false` default), 6-level effort clamping (`off..max`), progressive `SKILL.md` discovery, and `.bots/retired/` archival.
- **Phases 15–17 (`v1.10.0`–`v1.12.0`):** Concurrent `bcb orchestrate` with Wave 0.5 Contract Freeze, Option A `8×8` Open-Plan Workshop & Team Pods, 2-layer Watchdog (`$0` fence + `0`-output-token alignment gate) + 1-shot Auto-Rescue (`G16`), Sample C Guided Command Rail UI (`440,438 B`), `full_file` redacted `0o600` `dir_fd`+`O_NOFOLLOW` handoffs + two-pass ANSI/OSC/DCS/ISO-2022 redaction + zero-allowlist AST invariant gate (`G17`), delta-aware Wave 2 re-audits with fail-closed git-verified `checked_files`, spoof-resistant cross-auditor dedup, pre-abort findings persistence, non-hijackable system-Chrome Playwright fallback (`G18`), and hermetic `tests/conftest.py` CI isolation.

---

## Verification Command Cheatsheet (`v1.12.1` Release Gate)

```bash
# Full CI-parity verification on main (tagged v1.12.1)
npm --prefix ui run typecheck \
  && node ui/build.mjs --check \
  && node ui/test.mjs \
  && uv lock --check \
  && uv run --python 3.12 pytest -v \
  && uv run --python 3.12 bcb doctor --repo .
```

Historical phase specs under `docs/specs/` record the branch names and test counts at the time each spec was authored; `README.md`, `docs/ARCHITECTURE.md`, and this index reflect the merged `v1.12.1` state on `main`.
