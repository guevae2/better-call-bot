# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in **Better Call Bot (`BCB`)**, please report it responsibly instead of opening a public issue with exploit details:

1. Use GitHub's private Security Advisory flow (`Security -> Advisories -> Report a vulnerability`) on `guevae2/better-call-bot`.
2. Include reproduction steps, affected component/version, and potential impact.
3. We aim to acknowledge reports within 72 hours and ship a verified fix before public disclosure.

## Built-In Security Guarantees (`G1`–`G18`)

Better Call Bot is engineered around fail-closed local repository containment:

- **Disabled-by-Default Shipping:** All shipped `.bots/*.md` manifests default to `enabled: false` and `mode: semi` so cloning or enabling BCB never triggers unprompted background runs.
- **Primary Tree Isolation (`G1`):** `mode: semi` stays read-only on repository branches; `mode: auto` executes inside locked `.bcb/worktrees/<task-id>` sandboxes.
- **2-Step Tokenized UI Mutations (`G2`, `G13`):** Every mutating UI action requires `app_preview_action` -> single-use `300 s` `approval_id` -> `app_confirm_action` with SHA-256 TOCTOU checks. Zero credentials are accepted or stored in UI payloads or `.bots/*.md`.
- **Strict MCP App Sandbox (`G3`):** `static/dashboard.html` omits `_meta.ui.csp` (`default-src 'none'`) and enforces `0` `innerHTML`, `eval`, `localStorage`, `fetch`, or external URLs via `ui/build.mjs`.
- **Test Immutability Lock (`G4`):** `gates/oracle.py` verifies SHA-256 hashes of pre-existing test files unless an audited `--allow-test-edit` flag is explicitly passed.
- **Secret Redaction & Handoff Containment (`G7`, `G17`):** Two-pass ANSI/C1/OSC/DCS/ISO-2022 escape-stripped redaction runs before clipping; `full_file` handoff artifacts use `dir_fd` + `O_NOFOLLOW` + `0o600` permissions; zero-allowlist AST gates in `tests/test_invariants_v112.py` enforce redaction and safe JSON loading.
- **Watchdog & Isolated Visual Probe (`G16`, `G18`):** Enforces strict file-ownership scope fences, read-only audit snapshots, fail-closed git-verified delta audit lists, ingest key whitelisting, child-process `killpg` timeouts, blocked `file://` under `--url`, and non-hijackable system-browser discovery excluding the worktree and CWD.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete `G1`–`G18` security matrix.
