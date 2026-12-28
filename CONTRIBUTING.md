# Contributing to Better Call Bot (`BCB`)

Contributions, bug reports, and focused pull requests are welcome.

## Development Setup (Linux / macOS)

Requirements: Python `>=3.12,<3.14` (`uv`), Git `>=2.35`, and Node.js `>=20` (only needed when editing `ui/`).

```bash
# 1. Install Python dependencies
uv sync --python 3.12

# 2. Install UI build/test dependencies (when editing ui/)
npm --prefix ui ci
```

## Verification Before Opening a Pull Request

Run the full local CI-parity suite before pushing:

```bash
npm --prefix ui run typecheck \
  && node ui/build.mjs --check \
  && node ui/test.mjs \
  && uv lock --check \
  && uv run --python 3.12 pytest -v \
  && uv run --python 3.12 bcb doctor --repo .
```

If you modify files under `ui/src/`, rebuild the single-file dashboard first with `node ui/build.mjs` and commit the updated `src/better_call_bot/static/dashboard.html` (must stay `<= 480 KiB` soft cap).

## Project Invariants & Hygiene Rules

1. **Zero cloud/auth SDKs and zero `shell=True`:** Keep runtime Python dependencies limited to `fastmcp` and `pyyaml`.
2. **Shipped `.bots/*.md` disabled by default:** Every tracked manifest under `.bots/` must ship with `enabled: false`.
3. **Locked MCP surface:** Preserve exact `7` MCP tools (`12/12` `VALID_ACTIONS` parity) and exact `5` `ui_state` keys unless a dedicated spec changes the contract.
4. **Plugin skill parity:** Whenever you edit `skills/better-call-bot/SKILL.md` or `skills/bcb/SKILL.md`, copy the updated file to `plugin/better-call-bot/skills/<name>/SKILL.md` (enforced by `tests/test_oss_hygiene.py`).
5. **Clean prose & zero personal paths:** Keep documentation vendor-neutral (zero banned model/vendor names in prose, zero personal filesystem paths, zero secrets) and never push directly to `main`.
