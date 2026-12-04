# Google AI Ecosystem v3 — Role-Based Bots & Native Antigravity UI Specification

- **Status:** Draft — Ready for Phase 1 Build
- **Target Baseline:** `guevae2/google-ecosystem` (`main` at `1e5c35f`, `120/120` core `pytest` passing across `ecosystem-init`, `ecosystem-hub-mcp`, and `notebook-mcp-proxy`)
- **Source Plan:** `_Handoff/GE plan - v3-ecosystem-bots-ui-20261204-0816.md` (with 4 implementation-level schema & isolation fixes applied in Sections 4, 5, and 9)

---

## 1. Assumptions

- Workstation runs Python `>=3.12,<3.14` managed by `uv`, Git `>=2.35`, and Antigravity IDE/Desktop with `SEP-1865` MCP Apps (`ui://` resources + `com.google.antigravity/ui` entrypoints) enabled.
- Existing v1/v2 packages (`ecosystem-init`, `ecosystem-hub-mcp`, `notebook-mcp-proxy`) are already installed locally and remain untouched at their shipped contracts (`120/120` passing tests, `ecosystem-hub-mcp` strictly frozen at 9 tools, `notebook-mcp-proxy` strictly isolated to `google.auth.default()`).
- End users install v3 opt-in via `python3 scripts/install.py --with-bots` with **zero Node.js / npm runtime requirement**: a pre-built single-file HTML UI (`static/dashboard.html`) is committed alongside `ui/src/` and verified in CI by SHA-256 hash. Node.js `>=20` is required only for contributors rebuilding `ui/src/`.
- Baseline operation costs **`$0/month`**, requires **zero resident background daemon**, and requires **zero GCP services** (`ecosystem-bots-mcp` declares no `google-cloud-*` or `google-auth` dependencies and opens zero listening TCP ports).
- Cross-tool shared state lives in the user's private `1A-github` / `1A-hf` hub (`projects/INDEX.md`, `projects/<slug>/`), local `~/.config/google-ecosystem/projects.json`, and plain Markdown / Obsidian `_Handoff/` folders.
- Optional notebook source staging in Phase 3 (`Researcher`) operates only when the user has already configured `notebook_id` and completed one-time Google ADC login for `notebook-mcp-proxy`.

---

## 2. Context & Scope

### Problem
1. v2 still requires manual `handoff-sync pull`, `ecosystem-check`, and ad-hoc chat inspection across multiple projects (`GE`, `IE`, `FT`, `AN`), with no live status view inside Antigravity.
2. Users who want automated maintenance, triage, or research helpers lack a bounded, `$0` role-based bot framework that prevents silent quota burn, recursive loops, and unapproved repo writes.

### Outcome
- Users open **Ecosystem Monitor** (Side Pane) or **Ecosystem Command Center** (Left Sidebar) natively inside Antigravity in `<= 250 ms` with `0` extra daemons, `0` Node runtime dependencies, and `0` GCP dependencies.
- Across 3 phases, users gain confirmed 2-step **Courier** + **Janitor** actions (Phase 1), custom `.ecosystem/bots/<name>.md` automation with `$0` OS/CI timers and deterministic SHA short-circuits (`< 100 ms`, `0` LLM calls when unchanged) (Phase 2), and quota-capped **Researcher** + **Gatekeeper** draft generators behind explicit UI approval (Phase 3).

### Tech Stack, Cost, Daemon & GCP Matrix

| Dimension | Choice in v3 | Details |
| :--- | :--- | :--- |
| **Backend & CLI Stack** | Python `>=3.12,<3.14` (`uv`), `fastmcp>=2.12.0`, `pyyaml>=6.0` | Optional 4th workspace `ecosystem-bots-mcp/`; delegates to sibling `handoff-sync`, `ecosystem-check`, `ecosystem-hygiene`, and `notebook-mcp-proxy` via shell-free `subprocess.run`. |
| **UI Stack** | TypeScript + `@modelcontextprotocol/ext-apps`, bundled via `esbuild` -> single-file `static/dashboard.html` | Zero runtime Node.js needed (pre-built HTML committed in repo); zero external CDN calls (`CSP: default-src 'none'`). |
| **Plugin Packaging** | Native Antigravity plugin (`plugin/google-ecosystem-bots/`) | `plugin.json` + `mcp_config.json` + launcher script installed via `scripts/install.py --with-bots`. |
| **Daemon?** | **None (0 resident daemons, 0 open TCP ports)** | UI spawns `ecosystem-bots-mcp` on demand over `stdio`; scheduled runs use OS user timers (`systemd --user` / `launchd`), `/schedule`, or GitHub Actions that exit immediately. |
| **GCP Involved?** | **No (`0` GCP dependencies)** | Works 100% with local repos + private GitHub (`1A-github`) / HF (`1A-hf`) / Drive (`1B`). Existing `notebook-mcp-proxy` subprocess is optional in Phase 3 only. |
| **Runtime Cost** | **`$0/month` baseline** | Free `stdio` UI, free OS timers, free GitHub Actions public/free tier, `ide` (`target: "new"`) IDE delegation or local loopback OpenAI-compatible HTTP endpoint (`local_http`). |

### In-Scope (By Phase)
- **Phase 1 (`v3.0-alpha` — Native MCP App UI + Confirmed Courier/Janitor):**
  - `ecosystem-bots-mcp` standalone Python 3.12 `uv` workspace + `static/dashboard.html` + `plugin/google-ecosystem-bots/` + `scripts/install.py --with-bots`.
  - Dual-entrypoint UI (`aux_pane`: *Ecosystem Monitor*; `global`: *Ecosystem Command Center*), `APP_ONLY` handlers, eager `${PLUGIN_DATA}/live-state.json` persistence, and 2-step dry-run -> single-use `approval_id` confirmation for **Courier**, **Janitor**, and `draft -> approved` plan promotion.
- **Phase 2 (`v3.0-beta` — Custom Declarative Bots + Anti-Loop Runner + `$0` Schedulers):**
  - `.ecosystem/bots/<name>.md` YAML+Markdown parser & strict allowlist validator (`spec.py`).
  - `ecosystem-bot-run` deterministic runner (`runner.py`) with SHA fingerprinting, `fcntl.flock`-locked ledger, `cooldown_seconds >= 60`, `X-Bot-Execution-ID` loop guard, and daily/hourly caps.
  - `ecosystem-bot-schedule` template generator (`systemd --user`, Antigravity `/schedule`, GitHub Actions `permissions: contents: read`) + **Bots** and **Audit Log** UI tabs.
- **Phase 3 (`v3.0` — Bounded LLM Workers: Researcher & Gatekeeper):**
  - Token-capped context bundler (`llm_bridge.py`) supporting `ide` (`target: "new"`) and loopback-only `local_http` (`/v1/chat/completions`).
  - Read-only, SSRF-safe **Researcher** (writes `status: draft` briefs + opt-in `notebook-mcp-proxy` source staging) and shell-free **Gatekeeper** (audits staged/PR diffs -> `pending-reviews.json` + `status: draft` triage plans) gated behind the UI **Approval Queue**.

### Out-of-Scope
- Modifying `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` (`create_server()` stays strictly at 9 tools).
- Importing `google-cloud-storage` or `google-auth` inside `ecosystem-bots-mcp` or reading Antigravity session DBs.
- Shipping a resident background daemon, background HTTP server, or Cloud Run deployment for `ecosystem-bots-mcp`.
- Requiring Node.js / `npm` on end-user machines when installing `--with-bots`.
- Autonomous `git commit`, `git push`, branch mutation, external PR comment posting, or file deletion outside `old/` archiving.

---

## 3. Flows

### Flow A (Phase 1): Native Antigravity UI & 2-Step Courier / Janitor Confirmation
1. User opens **Ecosystem Monitor** (`aux_pane` `+` menu) or **Ecosystem Command Center** (`global` sidebar); Antigravity spawns `ecosystem-bots-mcp` over `stdio` and invokes `open_ecosystem_dashboard({})`.
2. Server returns a `<= 512 B` summary + `ui://ecosystem-bots/dashboard.html`; client registers `ontoolinput`, `ontoolresult`, and `onhostcontextchanged` before `await app.connect()`, syncs host theme variables, and calls `APP_ONLY` `app_get_dashboard_state`.
   - *Branch — Surface is `global` full-page view:* `app.getHostCapabilities()` omits `message` and `updateModelContext`; UI hides **Send to Chat** and **+ Context** buttons and hides `toggle-aux-pane` Workspace Open File actions.
   - *Branch — Webview reloads or closes unexpectedly (no `ui/resource-teardown`):* Prior UI filter/tab state already saved eagerly via `app_save_ui_state` to `${PLUGIN_DATA}/live-state.json` restores automatically on next open.
3. User clicks **Preview Courier Sync** or **Preview Janitor Hygiene** -> client calls `app_preview_courier` or `app_preview_janitor` -> server runs dry-run diff/checks (`ecosystem-check`, `handoff-sync pull --dry-run`), returns preview items, and mints a single-use `approval_id` (TTL `300 s`).
4. User clicks **Confirm & Run** -> client calls `app_run_courier(approval_id=...)` or `app_run_janitor(approval_id=...)` -> server verifies valid non-expired `approval_id`, executes subprocess safely, appends structured entry to `${PLUGIN_DATA}/audit.jsonl`, and refreshes dashboard state.
   - *Branch — Missing, replayed, or expired `approval_id`:* Server rejects mutation with `{"error": "invalid_or_expired_approval_id"}` (`0` disk/hub writes).
   - *Branch — Subprocess exits non-zero or `ecosystem-check` fails:* Server logs failure details to `audit.jsonl` and displays exact line errors in the UI without marking items done.

### Flow B (Phase 2): Declarative Custom Bot Run (`ecosystem-bot-run`)
1. OS timer (`systemd --user`), `/schedule`, GitHub Action, or UI invokes `ecosystem-bot-run <name> [--project <slug>] [--dry-run] [--trigger-source manual|timer|ci]`.
2. `spec.py` loads `<repo>/.ecosystem/bots/<name>.md` via `realpath` containment check, normalizes `\r\n` / `\u2028` / `\u2029`, validates YAML schema, `allowed_tools`, `cooldown_seconds >= 60`, and resource caps.
   - *Branch — Path escapes `.ecosystem/bots/`, uses unknown/delete/shell tools, sets `cooldown_seconds < 60`, or contains secrets/banned prose:* Parser fails closed with exact line number + non-zero exit code (`0` tool executions).
3. `runner.py` acquires non-blocking/bounded `fcntl.flock` on `${PLUGIN_DATA}/bot-ledger.json` and checks: `enabled == true`, absence of `X-Bot-Execution-ID` matching active loop markers, `elapsed >= cooldown_seconds`, `runs_today < max_runs_per_day`, and `tokens_last_hour < hourly_token_cap`.
   - *Branch — `X-Bot-Execution-ID` detected or cap/cooldown violated:* Logs `skipped_guard` with reason code to `audit.jsonl` and exits cleanly (`0`) without invoking any worker.
4. `runner.py` computes deterministic SHA-256 input fingerprint (repo HEAD SHA + `INDEX.md` SHA + `runs/*.json` listing + staged diff hash).
   - *Branch — Fingerprint identical to last successful run:* Short-circuits in `< 100 ms` with `0` LLM calls and exits `0`.
   - *Branch — `--dry-run` flag set:* Outputs exact planned action & token budget and exits `0` with zero disk/ledger/hub mutations.

### Flow C (Phase 3): Bounded LLM Worker (`Researcher` / `Gatekeeper`) -> Human Approval
1. Triggered run (fingerprint changed) assembles context bundle `<= max_tokens_per_execution` under `${PLUGIN_DATA}/bundles/<run-id>.md`.
2. Worker executes via configured `llm_backend`:
   - `ide`: Dispatches formatted bundle via `aux_pane` `sendMessage(..., _meta={"com.google.antigravity/message": {"target": "new"}})` or prompts user to review.
   - `local_http`: Sends `POST` strictly to loopback URL (`http://127.0.0.1:<port>/v1/chat/completions` or `http://[::1]:<port>/...`, timeout `<= 60 s`, response cap `<= 512 KiB`).
   - *Branch — Non-loopback `local_http` host or unreachable loopback server:* Fails closed (`error: non_loopback_blocked` or `backend_unreachable`), logs to `audit.jsonl`, leaves working tree and inbox untouched.
   - *Branch — `Researcher` fetches web URL targeting loopback/RFC1918/link-local/cross-scheme redirect:* SSRF guard aborts fetch before socket connect (`0` bytes read).
3. **Researcher** captures pre-run `git status --porcelain`; synthesizes brief; validates output via `ecosystem_hub_mcp.linter.validate_content()` + `append_datetime_suffix()`; asserts post-run `git status --porcelain` unchanged; writes `status: draft` to `projects/<slug>/inbox/<slug>-research-YYYYMMDD-HHMM.md` (with optional user-confirmed `notebook-mcp-proxy` `create_source` call if `notebook_id` exists).
4. **Gatekeeper** inspects staged diff or PR patch against `AGENTS.md`, `ecosystem-check`, and `pytest` exit codes; writes structured line annotations to `${PLUGIN_DATA}/pending-reviews.json` + `status: draft` brief to `projects/<slug>/inbox/<slug>-triage-YYYYMMDD-HHMM.md`.
   - *Branch — Draft fails `linter.py` (secret key, banned AI model prose, `> 204,800 B`):* Write aborted; rejection logged to `audit.jsonl` with offending rule (`0` files written).
   - *Branch — Researcher mutates any tracked/untracked repo file:* Post-run `git status` assertion fails loudly and blocks inbox write.
5. User opens UI **Approval Queue** -> previews diff/annotations -> clicks **Approve** (`app_set_plan_status` promotes `draft -> approved` with SHA-256 audit log entry) or **Archive** (moves to `inbox/old/`).

---

## 4. Functional Requirements

| ID | Phase | Priority | Requirement (RFC 2119) | Acceptance Criteria |
| :--- | :---: | :---: | :--- | :--- |
| `FR-V3-01` | 1 | **P0** | `ecosystem-bots-mcp` MUST reside in its own Python `3.12` `uv` workspace (`ecosystem-bots-mcp/`) declaring ONLY `fastmcp>=2.12.0` and `pyyaml>=6.0` runtime dependencies, zero `google-cloud-*` / `google-auth` dependencies, and MUST NOT alter `ecosystem-hub-mcp.server.create_server()`'s exact 9-tool surface or import Antigravity session databases. | AST/import & `pyproject.toml` scan finds `0` GCP SDK or `antigravity`/`oauth_creds` references; live assertion confirms `ecosystem_hub_mcp.server.create_server()` still registers exact 9 tool names. |
| `FR-V3-02` | 1 | **P0** | `plugin/google-ecosystem-bots/plugin.json` MUST use ONLY documented Antigravity top-level schema keys (`name`, `displayName`, `version`, `description`, `author`, `homepage`, `repository`, `logo`, `suggestedPrompts`) — omitting unrecognized fields (`is_interactive_ui`, `prevent_synthetic_project_creation`) — and `scripts/install.py --with-bots` MUST install a launcher script resolving `ecosystem-bots-mcp` cleanly under both symlink and `--copy` modes. | JSON schema validation passes against `plugin/SKILL.md` allowed key set; `install.py --with-bots --copy --dry-run` renders an executable server command containing no broken relative `../../` assumptions. |
| `FR-V3-03` | 1 | **P0** | `server.py` MUST expose `open_ecosystem_dashboard(project_slug: str \| None = None, tab: str = "pulse")` with all optional parameters, `_meta.ui.resourceUri = "ui://ecosystem-bots/dashboard.html"`, dual `com.google.antigravity/ui` entrypoints (`aux_pane`: `"Ecosystem Monitor"`, `global`: `"Ecosystem Command Center"`), `text/html;profile=mcp-app` resource MIME type, and `CallToolResult.content` text `<= 512` bytes. | Calling `open_ecosystem_dashboard({})` succeeds with `<= 512 B` text summary, exact dual entrypoint metadata, and valid `ui://` resource HTML payload. |
| `FR-V3-04` | 1 | **P0** | All UI data/mutation endpoints (`app_get_dashboard_state`, `app_preview_courier`, `app_run_courier`, `app_preview_janitor`, `app_run_janitor`, `app_set_plan_status`, `app_save_ui_state`, `app_toggle_bot`, `app_get_audit_log`) MUST set `_meta = {"ui": {"visibility": ["app"]}}`, keeping them hidden from model tool discovery. | Registered tool list inspection confirms all `app_*` handlers carry `visibility: ["app"]` and `1` model-visible tool (`open_ecosystem_dashboard`) is exposed. |
| `FR-V3-05` | 1 | **P0** | `static/dashboard.html` MUST be pre-built and committed inside `ecosystem-bots-mcp/src/ecosystem_bots_mcp/static/` alongside `ui/src/` (`< 250 KiB`), omit relaxed `_meta.ui.csp` origins (preserving strict `default-src 'none'` inline sandbox), contain zero external URLs or `innerHTML` calls, gate `sendMessage`/`updateModelContext`/`toggle-aux-pane` on `app.getHostCapabilities()`, and persist filter/tab state eagerly via `app_save_ui_state`. | CI verifies `ui/build.mjs --check` SHA-256 parity with `static/dashboard.html`; static assertions verify `< 250 KiB`, `0` `innerHTML`, `0` external `<script>`/`<link>` tags, `0` CSP origin grants, and presence of capability checks before `connect()`. |
| `FR-V3-06` | 1 | **P0** | `app_run_courier`, `app_run_janitor`, and `app_set_plan_status` MUST require a server-minted, single-use `approval_id` (TTL `300 s`) produced by the matching `app_preview_*` or queue selection step, execute subprocesses (`handoff-sync`, `ecosystem-check`, `ecosystem-hygiene`) shell-free (`shell=False`), archive superseded drafts to `inbox/old/` (never unlink user notes), and append atomic JSON lines to `${PLUGIN_DATA}/audit.jsonl`. | Missing, replayed, or expired `approval_id` calls fail closed with zero disk/hub changes; valid confirmation syncs/archives cleanly and writes matching `audit.jsonl` record. |
| `FR-V3-07` | 2 | **P0** | `spec.py` MUST parse `.ecosystem/bots/<name>.md` manifests using `os.path.realpath` containment checks inside `<repo>/.ecosystem/bots/`, normalize `\r\n`, `\u2028`, and `\u2029` breaks, reject banned prose words or secrets, require `cooldown_seconds >= 60`, and hard-reject any `allowed_tools` item outside the explicit read/draft allowlist (zero shell or delete tools). | Unit tests confirm valid specs parse to immutable `BotSpec`, while symlink escapes, `< 60 s` cooldowns, shell/delete tools, and banned prose raise `BotSpecError` with line numbers. |
| `FR-V3-08` | 2 | **P0** | `runner.py` (`ecosystem-bot-run`) MUST acquire a POSIX `fcntl.flock` lock on `${PLUGIN_DATA}/bot-ledger.json` + atomic `os.replace`, enforce `enabled`, `cooldown_seconds`, `max_runs_per_day`, and `hourly_token_cap`, drop events carrying a matching `X-Bot-Execution-ID` self-trigger header/frontmatter tag, and exit `0` in `< 100 ms` with `0` worker calls when the deterministic SHA-256 fingerprint is unchanged or `--dry-run` is set. | Concurrent lock test completes without ledger corruption; unchanged fingerprint executes `0` worker callbacks; recursive `X-Bot-Execution-ID` and exceeded caps abort cleanly before inference. |
| `FR-V3-09` | 2 | **P1** | `scheduler.py` (`ecosystem-bot-schedule --render systemd\|agy-schedule\|github-actions`) MUST render non-destructive, opt-in schedule templates (user `systemd` unit/timer, Antigravity `/schedule` prompt, and GitHub Actions YAML restricted to `permissions: contents: read`) with `0` background daemons created or enabled without explicit user install flags. | Rendered templates pass `systemd`-unit format assertions / YAML schema validation (`contents: read`) and produce zero live service changes unless user explicitly runs enable steps. |
| `FR-V3-10` | 2 | **P1** | `static/dashboard.html` Phase 2 extension MUST render **Bots** (per-bot cooldown countdown, runs today vs cap, Pause/Resume via `app_toggle_bot`) and **Audit Log** (reverse-chronological filterable `audit.jsonl` entries via `app_get_audit_log`) while staying `< 250 KiB`. | UI contract test verifies toggle updates `bot-ledger.json` (`enabled` flag) via `approval_id`-free safe UI state toggle or confirmation and renders filtered `audit.jsonl` events via DOM `textContent`. |
| `FR-V3-11` | 3 | **P0** | `workers/llm_bridge.py` MUST enforce context bundling `<= max_tokens_per_execution` under `${PLUGIN_DATA}/bundles/<run-id>.md` and restrict `llm_backend` strictly to `ide` (via Antigravity `target: "new"` delegation) or `local_http` pointing ONLY to `127.0.0.1` / `::1` (`http://localhost` resolved IP verified loopback) with `<= 60 s` timeout and `<= 512 KiB` response cap. | Attempting `local_http` against a non-loopback IP or remote domain raises `SecurityError` with zero network I/O; oversized context truncates deterministically within budget. |
| `FR-V3-12` | 3 | **P0** | `workers/researcher.py` MUST enforce SSRF protections (blocking loopback, RFC1918, carrier-grade NAT, link-local metadata `169.254.0.0/16`, and cross-scheme redirects) on optional HTTPS fetches, assert pre/post `git status --porcelain` is bit-identical, lint output via `ecosystem_hub_mcp.linter` rules (invoked cleanly without importing GCP SDKs), and write ONLY `status: draft` plans named `<slug>-research-YYYYMMDD-HHMM.md` into `projects/<slug>/inbox/`. | SSRF tests block `127.0.0.1`, `10.0.0.1`, `169.254.169.254`, and redirects; simulated repo modification fails assertion; output with secret/banned prose is rejected with zero inbox writes. |
| `FR-V3-13` | 3 | **P0** | `workers/gatekeeper.py` MUST inspect staged/PR diffs shell-free (`subprocess.run(..., shell=False)` with `--` pathspec separator) against `AGENTS.md`, `ecosystem-check`, and `pytest`, emit structured annotations (`path`, `start_line`, `end_line`, `severity`, `remediation`) to `${PLUGIN_DATA}/pending-reviews.json`, write `status: draft` triage plans named `<slug>-triage-YYYYMMDD-HHMM.md`, and hard-block `git commit`, `git push`, or unapproved PR comments. | Diff fixture produces exact line-annotated JSON + linted `status: draft` file; unit tests verify zero git write or remote PR comment code paths exist without explicit human action outside Gatekeeper. |
| `FR-V3-14` | 3 | **P1** | `workers/researcher.py` SHOULD stage approved research notes into a project's registered `notebook_id` ONLY upon explicit UI confirmation by spawning the sibling `notebook-mcp-proxy` JSON-RPC `stdio` server (`create_source` with `text/markdown`), never importing `google.auth` into `ecosystem-bots-mcp`. | Mocked `notebook-mcp-proxy` subprocess test verifies `create_source` payload & confirmation guard while `ecosystem-bots-mcp` imports `0` Google Auth packages. |
| `FR-V3-15` | 1 | **P1** | `.github/workflows/ci.yml` MUST run `ecosystem-bots-mcp` `pytest` tests (`--frozen --python 3.12`), verify `ui/build.mjs --check` bundle reproducibility, and run the 9-tool lock check on `ecosystem-hub-mcp` alongside existing core checks. | Local simulation of CI commands exits `0` across all 4 workspaces + bundle check + 9-tool invariant check. |
| `FR-V3-16` | 1–3 | **P2** | `ecosystem-bots-mcp` MAY include a `skills/ecosystem-bots/SKILL.md` guide linked by `scripts/install.py --with-bots` documenting `.ecosystem/bots/*.md` authoring and Ecosystem Monitor usage. | `install.py --with-bots --dry-run` includes `ecosystem-bots` skill alongside the 4 existing skills. |

---

## 5. Technical Contracts

### A. Plugin Manifest (`plugin/google-ecosystem-bots/plugin.json` & `mcp_config.json`)
Strictly conforms to Antigravity `plugin/SKILL.md` top-level field allowlist:
```json
{
  "name": "google-ecosystem-bots",
  "displayName": "Google Ecosystem Bots",
  "version": "3.0.0",
  "description": "Role-based project bots and native UI monitor for projects.json, agy-handoff-hub, inbox approvals, and hygiene checks.",
  "author": { "name": "Ed" },
  "homepage": "https://guevae2.github.io/google-ecosystem/",
  "repository": { "type": "git", "url": "https://github.com/guevae2/google-ecosystem" },
  "suggestedPrompts": [
    "Open the Ecosystem Monitor side pane",
    "Preview pending inbox handoffs and vault health across all projects",
    "Draft a new custom .ecosystem/bots manifest for Gatekeeper PR triage"
  ]
}
```
And `mcp_config.json` (rewritten cleanly by `scripts/install.py --with-bots` with resolved absolute `repo_root`, or `${PLUGIN_ROOT}/bin/ecosystem-bots-server` shim):
```json
{
  "mcpServers": {
    "ecosystem-bots": {
      "command": "bash",
      "args": ["${PLUGIN_ROOT}/bin/ecosystem-bots-server", "--data-dir", "${PLUGIN_DATA}"]
    }
  }
}
```
*(Namespaced inside Antigravity as `google-ecosystem-bots_ecosystem-bots`.)*

### B. MCP Tools & UI Entrypoint (`ecosystem-bots-mcp/src/ecosystem_bots_mcp/server.py`)

| Tool / Resource | Visibility | Inputs | Outputs | Side Effects |
| :--- | :---: | :--- | :--- | :--- |
| `ui://ecosystem-bots/dashboard.html` | Resource (`text/html;profile=mcp-app`) | — | Pre-built single-file HTML (`< 250 KiB`) | None |
| `open_ecosystem_dashboard` | Model + App (`aux_pane` + `global`) | `project_slug: str \| None = None`, `tab: str = "pulse"` | `<= 512 B` text + `structuredContent` summary | Saves initial filter/tab if provided |
| `app_get_dashboard_state` | `["app"]` | `{project_slug?: str}` | `{projects, inbox_items, recent_runs, bots, ui_state}` | Read-only |
| `app_preview_courier` | `["app"]` | `{project_slug?: str}` | `{approval_id, expires_at, items_to_pull, warnings}` | Writes single-use pending token in memory/`${PLUGIN_DATA}` |
| `app_run_courier` | `["app"]` | `{approval_id: str}` | `{pulled, archived, doc_check}` | Runs `handoff-sync pull`; appends `audit.jsonl` |
| `app_preview_janitor` | `["app"]` | `{project_slug?: str}` | `{approval_id, expires_at, doc_check_results, archive_candidates}` | Runs `ecosystem-check` + `ecosystem-hygiene --dry-run` |
| `app_run_janitor` | `["app"]` | `{approval_id: str}` | `{archived_files, doc_check_ok}` | Runs `ecosystem-hygiene`; appends `audit.jsonl` |
| `app_set_plan_status` | `["app"]` | `{approval_id: str, project_slug: str, filename: str, action: "approve" \| "archive"}` | `{status, path}` | Lints & updates `draft -> approved` OR moves to `inbox/old/` |
| `app_save_ui_state` | `["app"]` | `{selected_project?: str, active_tab: str, filters?: dict}` | `{saved: true}` | Atomic `os.replace` to `live-state.json` |
| `app_toggle_bot` | `["app"]` | `{bot_name: str, project_slug: str, enabled: bool}` | `{bot_name, enabled}` | Flips `enabled` in `bot-ledger.json` + logs to `audit.jsonl` |
| `app_get_audit_log` | `["app"]` | `{project_slug?: str, limit?: int}` | `{entries: list[AuditEntry]}` | Read-only slice (`limit <= 200`) |

### C. Persistent Data Schemas (`${PLUGIN_DATA}/` & `.ecosystem/bots/<name>.md`)
- **`live-state.json`:** `{"version": 1, "selected_project": str | null, "active_tab": "pulse"|"queue"|"bots"|"audit", "updated_at": ISO8601}`
- **`bot-ledger.json` (`fcntl.flock` protected):**
  ```json
  {
    "version": 1,
    "bots": {
      "<project_slug>::<bot_name>": {
        "enabled": true,
        "last_run_at": "2026-12-04T00:00:00Z",
        "last_fingerprint": "<sha256>",
        "runs_today": 2,
        "runs_date": "2026-12-04",
        "tokens_window": [{"ts": "2026-12-04T00:00:00Z", "tokens": 1400}]
      }
    }
  }
  ```
- **`audit.jsonl`:** `{"ts": ISO8601, "execution_id": uuid4, "actor": "ui"|"timer"|"ci", "role": str, "project_slug": str, "action": str, "outcome": "ok"|"skipped"|"rejected"|"error", "sha256": str|null, "detail": str}`
- **Allowed Tools Enum in `.ecosystem/bots/<name>.md`:** Strictly `{"read_workspace_file", "git_diff_readonly", "run_ecosystem_check", "list_hub_index", "read_project_snapshot", "read_recent_runs", "fetch_https_doc_safe", "stage_notebook_source", "draft_inbox_plan"}`. Any other tool name MUST fail validation.

### D. State Transitions
- **Approval Token Lifecycle:** `minted (valid for 300s)` -> `consumed` (on matching `app_run_*` / `app_set_plan_status`, immediately invalidated) **OR** `expired` (`now > expires_at`, rejected).
- **Plan Handoff Lifecycle:** `status: draft` (bot/web-created) -> `status: approved` (human UI confirmation) -> `pulled` (Courier lands `<TAG> plan - <slug>.md` in `_Handoff/` and moves remote copy to `inbox/old/`) -> `old/` (Janitor archives `status: implemented` after 14 days). Superseded drafts skip directly to `inbox/old/` (zero deletes).

---

## 6. Non-Functional Requirements

| Category | Quantified Target / Constraint |
| :--- | :--- |
| **Bundle & Payload Caps** | `static/dashboard.html` `< 250 KiB`; `open_ecosystem_dashboard` `CallToolResult.content <= 512 B`; trajectory result `< 1 MiB`; bot context bundle `<= max_tokens_per_execution` (default `8,192` tokens); `local_http` response `<= 512 KiB`; audit log query `<= 200` rows. |
| **Latency & Cost** | Unchanged-fingerprint `ecosystem-bot-run` short-circuits in `< 100 ms` with `0` LLM calls; UI `stdio` startup `<= 1,000 ms`; baseline monthly infrastructure cost **`$0.00/mo`** (`0` open TCP ports, `0` resident daemons, `0` GCP dependencies). |
| **Concurrency & Atomicity** | Max `4` concurrent `app.callServerTool()` calls in UI; `${PLUGIN_DATA}` JSON files locked via POSIX `fcntl.flock` + `tempfile` + `os.replace`; `audit.jsonl` uses single-line `os.write` under lock. |
| **Rate & Loop Limits** | `cooldown_seconds >= 60`; `approval_id` TTL `= 300 s` (single-use); `local_http` request timeout `<= 60 s`; recursive `X-Bot-Execution-ID` drop rate `100%`. |
| **Security & Hygiene** | Strict `CSP: default-src 'none'` inline sandbox; `0` `innerHTML`/`eval` calls; `realpath` containment against `.ecosystem/bots/`, repos, and vaults; shell-free `subprocess.run(..., shell=False)` with `--`; SSRF block on loopback (`127.0.0.0/8`, `::1`), RFC1918, `100.64.0.0/10`, `169.254.0.0/16`, and cross-scheme redirects; `0` secrets or banned model/vendor prose in generated files. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **`approval_id` expired, missing, or replayed** | Reject mutation immediately with structured error (`invalid_or_expired_approval_id`); require clicking Preview again. Zero side effects. |
| **`local_http` endpoint unreachable or non-loopback** | Reject non-loopback at config/call time (`SecurityError`); on loopback timeout/connection refused, record `error` in `audit.jsonl`, keep bot fingerprint unadvanced so next valid window can retry, and make `0` inbox edits. |
| **Ledger contention / crash mid-write** | `fcntl.flock` + atomic `os.replace` preserves prior valid `bot-ledger.json` and `live-state.json`; corrupt trailing JSONL line skipped cleanly with warning counter. |
| **Bot draft contains leaked secret or banned AI model prose** | Write-time linter aborts before creating `projects/<slug>/inbox/*.md`; offender string is NEVER written to `audit.jsonl` (only redacted rule name + SHA-256). |
| **Workspace dirty after Researcher run** | Post-run `git status --porcelain` diff check detects anomaly, aborts inbox draft creation, logs `security_abort` to `audit.jsonl`, and marks bot `paused` until user clears it. |
| **Third-party `gh` / `hf` / GitHub outage during Courier** | `handoff-sync pull` non-zero exit surfaces exact stderr to UI; remote inbox files remain untouched (`0` partial archives). |

### Abort Criteria (Stop Build / Feature Immediately)
- **Abort if ANY Phase change modifies `ecosystem-hub-mcp/server.py` tool count (`!= 9`)**, breaks any of the **`120` core baseline pytest tests**, adds a `google-cloud-*` / `google-auth` / `antigravity` session dependency inside `ecosystem-bots-mcp/`, or fails `ui/build.mjs --check` deterministic SHA-256 verification.
- **Rollback State:** Uninstall `--with-bots` simply removes `~/.gemini/config/plugins/google-ecosystem-bots/` symlink/dir (preserving `${PLUGIN_DATA}/audit.jsonl` or removing on explicit user choice) and `git checkout -- .` restores clean baseline `1e5c35f` (`120/120` tests passing) with zero impact on v1/v2 workflows.

---

## 8. Verification Plan

| Requirement ID | Test / Proof Method | Command or Step | Expected Result |
| :--- | :--- | :--- | :--- |
| `FR-V3-01` | Static AST/dependency & 9-tool lock test | `uv --directory ecosystem-bots-mcp run --python 3.12 pytest tests/test_invariants_bridge.py` + `uv --directory ecosystem-hub-mcp run --python 3.12 pytest` | `0` GCP/ADC/Antigravity imports in `ecosystem-bots-mcp`; `ecosystem-hub-mcp` exposes exact 9 tools; `120/120` core tests pass. |
| `FR-V3-02` | Manifest key allowlist + `--copy` installer test | `pytest ecosystem-bots-mcp/tests/test_invariants_bridge.py` + `python3 scripts/install.py --with-bots --copy --dry-run` | `plugin.json` contains only documented Antigravity keys; installer outputs valid launcher shim path for `--copy` and symlink modes. |
| `FR-V3-03` | FastMCP empty-arg & metadata contract test | `pytest ecosystem-bots-mcp/tests/test_mcp_app_server.py -k dashboard_entrypoint` | `open_ecosystem_dashboard({})` returns `<= 512 B` text, dual `aux_pane`/`global` entrypoints, and `text/html;profile=mcp-app` resource. |
| `FR-V3-04` | `APP_ONLY` visibility unit test | `pytest ecosystem-bots-mcp/tests/test_mcp_app_server.py -k app_only_visibility` | All `app_*` tools report `_meta["ui"]["visibility"] == ["app"]`; model-visible list size is `1`. |
| `FR-V3-05` | UI bundle size, zero-CSP-leak, DOM safety & hash check | `node ecosystem-bots-mcp/ui/build.mjs --check` + `pytest ecosystem-bots-mcp/tests/test_ui_bundle_contract.py` | Bundle `< 250 KiB`, SHA-256 matches `static/dashboard.html`, `0` `innerHTML`, `0` external URLs, `getHostCapabilities()` checks present. |
| `FR-V3-06` | Approval token & subprocess confirmation integration test | `pytest ecosystem-bots-mcp/tests/test_actions_courier_janitor.py` | Invalid/replayed/expired `approval_id` fails closed; valid confirmation invokes Courier/Janitor, moves superseded drafts to `old/`, writes `audit.jsonl`. |
| `FR-V3-07` | Spec parser boundary & injection unit test | `pytest ecosystem-bots-mcp/tests/test_bot_spec_parser.py` | Valid specs pass; symlinks, Unicode line breaks + invalid schemas, `cooldown < 60`, and banned tools raise `BotSpecError` with line numbers. |
| `FR-V3-08` | Runner lock, fingerprint short-circuit & anti-loop test | `pytest ecosystem-bots-mcp/tests/test_runner_guards.py` | Unchanged fingerprint short-circuits `< 100 ms` with `0` LLM calls; `X-Bot-Execution-ID` dropped; parallel `flock` writes stay consistent. |
| `FR-V3-09` | Scheduler template validator test | `pytest ecosystem-bots-mcp/tests/test_scheduler_templates.py` | Rendered `systemd`, `/schedule`, and GitHub Actions YAML (`permissions: contents: read`) parse cleanly with `0` live timer mutations. |
| `FR-V3-10` | UI Bots toggle & audit slice contract test | `pytest ecosystem-bots-mcp/tests/test_actions_courier_janitor.py -k bots_and_audit` | `app_toggle_bot` persists `enabled` bit atomically; `app_get_audit_log` clamps `<= 200` and filters by `project_slug`. |
| `FR-V3-11` | Context budget & loopback-only `local_http` test | `pytest ecosystem-bots-mcp/tests/test_researcher_worker.py -k llm_bridge` | Bundle stays `<= max_tokens_per_execution`; remote/RFC1918 URLs raise `SecurityError`; loopback mock respects `60 s` timeout & `512 KiB` cap. |
| `FR-V3-12` | SSRF, git cleanliness & linter integration test | `pytest ecosystem-bots-mcp/tests/test_researcher_worker.py` | SSRF targets blocked; dirty working tree aborts; planted secrets/banned prose rejected before disk write; outputs land strictly as `status: draft` with `-YYYYMMDD-HHMM`. |
| `FR-V3-13` | Shell-free diff inspection & mutation hard-block test | `pytest ecosystem-bots-mcp/tests/test_gatekeeper_worker.py` | Produces valid `pending-reviews.json` line annotations + `status: draft` triage file; zero git write or remote PR actions permitted. |
| `FR-V3-14` | Opt-in mocked `notebook-mcp-proxy` subprocess test | `pytest ecosystem-bots-mcp/tests/test_researcher_worker.py -k notebook_staging` | Staged `create_source` succeeds over `stdio` JSON-RPC when `notebook_id` set + confirmed; `0` `google.auth` imports in `ecosystem-bots-mcp`. |
| `FR-V3-15` | CI matrix dry-run & repo hygiene check | Local execution of all commands in `.github/workflows/ci.yml` | All core + v3 tests (`>= 194` total), SHA-256 UI check, 9-tool lock, and secret hygiene scan exit `0`. |

*(Total Verification Coverage: **15/15 P0 & P1 requirements** have explicit executable proofs; `FR-V3-16` is optional P2 covered by `install.py --with-bots --dry-run`.)*

---

## 9. Bottlenecks & Trade-offs

1. **Pre-Built HTML Committed vs. Build-on-Install (`dashboard.html`):** Committing pre-built `static/dashboard.html` guarantees zero Node.js dependency for Python/`uv` users, at the cost of requiring contributors who edit `ui/src/` to run `ui/build.mjs` before pushing. **Mitigation:** CI enforces deterministic SHA-256 match between `ui/src/` build output and `static/dashboard.html`.
2. **OS Timers (`$0`) vs. Always-On Cloud Daemon:** Skipping a resident daemon keeps cost at `$0` and resource footprint near zero, but timed local bots sleep while the user's laptop is powered off (catching up cleanly on wake or via optional GitHub Actions PR triage). **Mitigation:** Deterministic SHA fingerprinting makes catch-up runs settle in `< 100 ms` with zero wasted LLM calls.
3. **Cross-Platform Locking Open Question (`fcntl.flock` on Windows):** POSIX `fcntl.flock` covers Linux and macOS cleanly, but native Windows Python needs a tiny `msvcrt.locking` fallback inside `state.py` if Windows Phase 2 timer concurrency is supported without WSL. *(Open decision for Phase 2 build: implement lightweight POSIX + Windows lock wrapper or scope CLI timer parallelism to POSIX/WSL first.)*

### Corrections Applied from Draft Planning Notes
- Dropped unrecognized `is_interactive_ui` / `prevent_synthetic_project_creation` fields from `plugin.json` (Antigravity silently ignores unknown top-level keys).
- Removed custom `_meta.ui.csp` string override in favor of omitting CSP overrides so Antigravity enforces strict `default-src 'none'` automatically.
- Replaced fragile `${PLUGIN_ROOT}/../../ecosystem-bots-mcp` relative `uv` path with a generated `${PLUGIN_ROOT}/bin/ecosystem-bots-server` launcher written by `install.py --with-bots` (safe under `--copy`).
- Removed `ecosystem-hub-mcp` as a runtime PyPI dependency of `ecosystem-bots-mcp` so `ecosystem-bots-mcp` pulls **zero GCP packages** (`google-cloud-storage`, `google-auth`), using shell-free subprocesses to sibling CLIs instead.
