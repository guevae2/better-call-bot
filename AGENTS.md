# AGENTS.md — Better Call Bot (`BCB`) Repository Guide

Portable instructions for coding agents and CLI assistants working in this repository.

## Engineering Guardrails

- **Verify source semantics before diagnosing:** Always inspect the actual implementation and state/field definitions before calling behavior a bug or proposing a change (for example, `sprint.py`'s `audit_loop` tracks completed `AUDIT -> BUILD` fix cycles, not total audit passes).
- **Prefer informed, containment-preserving designs over rushed hacks:** Never graft complex new security surfaces onto a clean release when a narrow proven fallback or dedicated `/spec` is safer.
- **Never push directly to `main`:** Develop on a feature/fix branch and merge via pull request after CI passes.
- **Keep `.bots/*.md` disabled by default:** All tracked worker manifests in `.bots/` must ship with `enabled: false`.
- **Keep plugin skills in sync:** Any edit to `skills/better-call-bot/SKILL.md` or `skills/bcb/SKILL.md` must be mirrored to `plugin/better-call-bot/skills/<name>/SKILL.md`.
- **Preserve locked invariants:** Exact `7` MCP tools (`12/12` `VALID_ACTIONS` parity), exact `5` `ui_state` keys, `static/dashboard.html <= 480 KiB`, zero `shell=True`, zero cloud/auth SDK dependencies, zero personal paths, and vendor-neutral documentation prose.

## Verification Commands

```bash
npm --prefix ui run typecheck \
  && node ui/build.mjs --check \
  && node ui/test.mjs \
  && uv lock --check \
  && uv run --python 3.12 pytest -q \
  && uv run --python 3.12 bcb doctor --repo .
```

## Key Companion Skills (`agentskills.io`)

- `skills/better-call-bot/SKILL.md` — Full BCB orchestration, Watchdog, For Review, and invariants workflow.
- `skills/bcb/SKILL.md` — Short `/bcb` trigger workflow.
