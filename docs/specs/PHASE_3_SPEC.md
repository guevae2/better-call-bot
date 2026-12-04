# Better Call Bot (`BCB`) — Phase 3 Specification: Native Antigravity MCP App UI, Plugin Bundle & Skill (`v0.3.0`)

- **Status:** Spec Ready — Target Release `v0.3.0`
- **Depends On:** [PHASE_2_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_2_SPEC.md) (`68/68` cumulative tests green)
- **Source Architecture:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)

---

## 1. Assumptions

- Phases 1–2 (`v0.1.0` and `v0.2.0`) are complete with `ActionVerdict`, `.bot-proposals/<id>/`, `worktree.py`, `bundler.py`, and `bcb` CLI parity green (`68/68` tests).
- Antigravity IDE/Desktop supports `SEP-1865` MCP Apps (`ui://` resources with `text/html;profile=mcp-app`, `com.google.antigravity/ui` dual entrypoints, and `visibility: ["app"]` `APP_ONLY` tools).
- End users install the plugin with **zero Node.js / npm runtime requirement** via pre-built `src/better_call_bot/static/dashboard.html` (`< 250 KiB`). Node.js `>=20` + `esbuild` is required only for contributors rebuilding `ui/src/`.
- The server communicates exclusively over `stdio` JSON-RPC (`0` open TCP ports, `0` resident background processes after panel close).

---

## 2. Context & Scope

### Problem
1. Without a native Antigravity Morning Review UI, developers must manually inspect `.bot-proposals/*/patch.diff` and JSON metadata across terminal windows, slowing down 2-minute desk triage.
2. Exposing mutation tools directly to model discovery or relaxing sandbox CSP (`_meta.ui.csp`) / using `innerHTML` on untrusted repository diffs introduces unapproved branch writes and XSS risks.

### Outcome
- Developers open **BCB Morning Review** (`aux_pane`) or **BCB Command Center** (`global`) in Antigravity with zero Node.js runtime, preview ranked `Q >= 0.75` bundles (`MERGE_READY` only when `oracle.json` matches `patch_sha256`), and execute 2-step `approval_id`-gated Apply, Draft PR, Revise, or Dismiss actions (`+28` new tests, `96/96` cumulative).

### In-Scope (`v0.3.0`)
- `mcp_server.py` & `actions.py`: `ui://bcb/dashboard.html` resource, `open_bcb_dashboard(repo_path: str | None = None, tab: str = "morning_review")`, `APP_ONLY` data/state/preview/confirm tools (`300 s` single-use `approval_id`), and eager `${PLUGIN_DATA}/live-state.json` persistence.
- `ui/src/{app.ts,styles.css}` & `ui/build.mjs` -> committed `src/better_call_bot/static/dashboard.html`: pure `createElement`/`textContent` DOM rendering, skeleton cards, host theme tokens, and `app.getHostCapabilities()` gating.
- `plugin/better-call-bot/{plugin.json,mcp_config.json,bin/bcb-mcp}`: strict 10-key `plugin.json` and portable `${PLUGIN_ROOT}` / `${PLUGIN_DATA}` launcher.
- `skills/better-call-bot/SKILL.md`: Antigravity skill documenting `.bots/*.md` authoring and Morning Review workflows.

### Out-of-Scope (Deferred to Phase 4)
- `GoogleEcosystemAdapter`, `projects.json` multi-repo discovery, `agy-handoff-hub` `inbox/` draft routing, and `notebook-mcp-proxy` subprocess staging (Phase 4).

---

## 3. Flows

### Flow 3A: MCP App Handshake, Theme Sync & Capability Gating
1. User clicks **BCB Morning Review** (`aux_pane`) or **BCB Command Center** (`global`); Antigravity spawns `${PLUGIN_ROOT}/bin/bcb-mcp --data-dir ${PLUGIN_DATA}` over `stdio` and calls `open_bcb_dashboard({})`.
2. `mcp_server.py` returns `<= 512 B` text fallback + `ui://bcb/dashboard.html` (`text/html;profile=mcp-app`) with dual `com.google.antigravity/ui` entrypoints and zero `_meta.ui.csp` overrides.
3. UI registers `ontoolinput`, `ontoolresult`, and `onhostcontextchanged` before `await app.connect()`, renders layout-matched skeleton cards, applies host CSS tokens (`--color-background-*`, `--color-text-*`, `safeAreaInsets`), and inspects `app.getHostCapabilities()`.
   - *Branch — Surface is `global` full-page view (`sendMessage` / `updateModelContext` absent):* UI hides **Evaluate with Antigravity** and `toggle-aux-pane` controls while rendering full-page split-diff triage.
   - *Branch — Panel reloads or closes without teardown event:* Prior active tab, filter, and expanded diff IDs restore immediately from `${PLUGIN_DATA}/live-state.json` via `app_get_dashboard_state`.
4. UI renders ranked proposals strictly from `ActionVerdict` + observed `oracle.json` (`MERGE_READY` badge shown ONLY when `oracle.s_test == 1` and `patch_sha256` matches).
   - *Branch — Unmatched dispatch flags vs `ActionVerdict` or missing `oracle.json`:* Card displays `UNVERIFIED_OR_MISMATCHED` warning and disables **Apply** / **Promote to Draft PR**.

### Flow 3B: 2-Step Tokenized Mutation (`approval_id`, `TTL 300 s`)
1. User clicks **Apply**, **Promote to Draft PR**, **Request Revision**, or **Dismiss** -> UI calls `app_preview_action(proposal_id, action)`.
2. `actions.py` runs dry-run (`git apply --check --3way` for `apply`), verifies `ActionVerdict` + `patch_sha256`, mints a single-use `approval_id` (`TTL = 300 s`) in `${PLUGIN_DATA}/approval-tokens.json` under `AtomicFileLock`, and returns preview summary.
3. User clicks **Confirm** -> UI calls `app_confirm_action(approval_id)`.
   - *Branch — Token missing, expired (`> 300 s`), or already consumed:* Returns `{"error": "invalid_or_expired_approval_id"}` with `0` Git or disk mutations.
   - *Branch — Valid token:* Invalidates token atomically, executes `git am --3way` (`.bot-proposals/applied/`), pushes Draft PR branch, or moves bundle to `.bot-proposals/old/` (`0` deletes), appends entry to `${PLUGIN_DATA}/audit.jsonl`, and refreshes dashboard state.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P3-01` | **P0** | `mcp_server.py` MUST expose ONLY `1` model-visible tool `open_bcb_dashboard(repo_path: str \| None = None, tab: str = "morning_review")` (`{}` launch-safe, `CallToolResult.content <= 512 B`) with `_meta.ui.resourceUri = "ui://bcb/dashboard.html"`, dual `com.google.antigravity/ui` entrypoints (`aux_pane`: `"BCB Morning Review"`, `global`: `"BCB Command Center"`), and `text/html;profile=mcp-app` MIME type. | FastMCP inspection confirms `1` model-visible tool, `{}` succeeds with `<= 512 B` text, and exact dual entrypoint metadata is present. |
| `FR-P3-02` | **P0** | `mcp_server.py` MUST omit `_meta.ui.csp` origin grants (preserving Antigravity's `default-src 'none'` sandbox) and mark all UI data/state/mutation tools (`app_get_dashboard_state`, `app_preview_action`, `app_confirm_action`, `app_toggle_bot`, `app_save_ui_state`, `app_get_audit_log`) with `_meta = {"ui": {"visibility": ["app"]}}`. | Tests assert `_meta.ui.csp` is absent and every `app_*` handler carries `visibility: ["app"]`. |
| `FR-P3-03` | **P0** | `ui/build.mjs` MUST bundle `ui/src/{app.ts,styles.css}` + `@modelcontextprotocol/ext-apps` deterministically into `src/better_call_bot/static/dashboard.html` (`< 250 KiB`), with `0` `innerHTML`/`eval` calls, `0` external `<script>`/`<link>` tags, `0` Node.js runtime needs for end users, and `--check` SHA-256 verification. | `node ui/build.mjs --check` exits `0`; static scan asserts `< 250 KiB`, `0` `innerHTML`/`eval`, and `0` external URLs. |
| `FR-P3-04` | **P0** | `ui/src/app.ts` MUST register `ontoolinput`, `ontoolresult`, and `onhostcontextchanged` before `await app.connect()`, render skeleton cards while loading, apply host theme/safe-area tokens, gate `sendMessage`/`updateModelContext`/`toggle-aux-pane` on `app.getHostCapabilities()`, and persist UI state eagerly via `app_save_ui_state`. | UI contract tests verify handler registration order before `connect()`, host capability gating in `global` vs `aux_pane`, and `live-state.json` persistence. |
| `FR-P3-05` | **P0** | `actions.py` MUST enforce `approval_id` (`TTL = 300 s`, single-use, `AtomicFileLock`-backed) on `app_confirm_action`, verify `ActionVerdict` + observed `oracle.json` (`s_test == 1` & matching `patch_sha256`) before `apply`/`draft_pr`, archive dismissed/applied bundles without deleting, and append to `audit.jsonl`. | Missing/expired/replayed tokens and unverified bundles fail closed with `0` mutations; valid confirm executes and logs `audit.jsonl`. |
| `FR-P3-06` | **P0** | `plugin/better-call-bot/plugin.json` MUST declare strictly the 10 documented Antigravity top-level keys (`name`, `displayName`, `version`, `description`, `author`, `homepage`, `repository`, `logo`, `suggestedPrompts`, `disabled`), and `mcp_config.json` MUST invoke `${PLUGIN_ROOT}/bin/bcb-mcp --data-dir ${PLUGIN_DATA}`. | JSON schema test asserts exact allowed key set (`0` unknown keys) and verifies `${PLUGIN_ROOT}/bin/bcb-mcp` shim executability. |
| `FR-P3-07` | **P1** | UI cards MUST never display `MERGE_READY` unless observed `oracle.json` (`s_test == 1`) matches `state-packet.v1.json.patch_sha256` and `ActionVerdict.verdict_sha256`, and MUST surface `STUCK` and `source_unavailable` exceptions in a dedicated banner. | Contract tests verify mismatched/prepared-only packets cannot render `MERGE_READY` and `STUCK` tasks appear in exceptions banner. |
| `FR-P3-08` | **P1** | `skills/better-call-bot/SKILL.md` MUST document `.bots/*.md` authoring, `mode: semi|auto` safety rules, and Morning Review workflow cleanly under `linter.validate_markdown_note()`. | `SKILL.md` passes `validate_markdown_note()` and YAML frontmatter validation. |

---

## 5. Technical Contracts

### A. Plugin & MCP Tool Contracts
- **`plugin/better-call-bot/plugin.json` (10 allowed keys only):** `name`, `displayName`, `version`, `description`, `author`, `homepage`, `repository`, `logo`, `suggestedPrompts`, `disabled`.
- **`plugin/better-call-bot/mcp_config.json`:**
  ```json
  {
    "mcpServers": {
      "bcb": {
        "command": "bash",
        "args": ["${PLUGIN_ROOT}/bin/bcb-mcp", "--data-dir", "${PLUGIN_DATA}"]
      }
    }
  }
  ```

| Tool / Resource | Visibility | Inputs | Outputs | Side Effects |
| :--- | :---: | :--- | :--- | :--- |
| `ui://bcb/dashboard.html` | Resource (`text/html;profile=mcp-app`) | — | Single-file HTML (`< 250 KiB`) | None |
| `open_bcb_dashboard` | Model + App (`aux_pane`, `global`) | `{repo_path?: str, tab?: str}` | `<= 512 B` text + summary | Updates initial UI selection |
| `app_get_dashboard_state` | `["app"]` | `{repo_path?: str}` | `{proposals, exceptions, bots, ui_state}` | Read-only (runs non-destructive conflict tagger) |
| `app_preview_action` | `["app"]` | `{proposal_id: str, action: "apply"\|"draft_pr"\|"revise"\|"dismiss"}` | `{approval_id, expires_at, preview}` | Mints single-use token (`300 s`) |
| `app_confirm_action` | `["app"]` | `{approval_id: str}` | `{outcome, path, detail}` | `git am`, Draft PR, or `old/` archive; logs `audit.jsonl` |
| `app_toggle_bot` | `["app"]` | `{bot_key: str, enabled: bool}` | `{bot_key, enabled}` | Updates `.bcb/bot-ledger.json`; logs `audit.jsonl` |
| `app_save_ui_state` | `["app"]` | `{selected_repo?: str, active_tab: str, expanded_id?: str}` | `{saved: true}` | Atomic replace `${PLUGIN_DATA}/live-state.json` |
| `app_get_audit_log` | `["app"]` | `{limit?: int}` | `{entries}` (`limit <= 200`) | Read-only slice |

### B. State Transitions
- **Approval Token (`approval-tokens.json`):** `minted (expires_at = now + 300s)` -> `consumed` (deleted/invalidated atomically on first `app_confirm_action`) **OR** `expired` (rejected on use and swept).
- **UI State (`live-state.json`):** Updated eagerly via `app_save_ui_state` on every tab switch, repo filter change, or diff expansion.

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Bundle & Payload Caps** | `static/dashboard.html` `< 250 KiB` (`256,000 B`); `open_bcb_dashboard` text `<= 512 B`; `app_get_audit_log` `limit <= 200`. |
| **Latency & Concurrency** | `bcb-mcp` `stdio` startup `<= 1,000 ms`; max `4` concurrent `app.callServerTool()` calls in UI; `0` open TCP ports. |
| **Security & Sandbox** | `_meta.ui.csp` omitted (`default-src 'none'`); `0` `innerHTML`/`eval`; `0` external CDN/script/link tags; `approval_id` TTL `= 300 s`. |
| **Runtime Dependencies** | `0` Node.js / `npm` requirement on end-user machines (`static/dashboard.html` pre-built and SHA-256 verified). |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **`approval_id` expired (`> 300 s`), missing, or replayed** | `actions.py` returns `invalid_or_expired_approval_id` with `0` Git/disk mutations; UI prompts user to re-preview. |
| **`ui/src/` edited without rebuilding `static/dashboard.html`** | `node ui/build.mjs --check` fails CI immediately on SHA-256 mismatch. |
| **Webview closes/reloads unexpectedly** | Prior tab, filter, and expanded diff state already persisted in `${PLUGIN_DATA}/live-state.json` restores cleanly. |
| **Proposal patch fails `git am --3way` during confirm** | Runs `git am --abort` cleanly inside repo, leaves bundle in `.bot-proposals/<id>/` tagged `NEEDS_REBASE`, and surfaces stderr in UI. |

### Abort Criteria & Rollback
- **Abort Criteria:** Stop Phase 3 if `static/dashboard.html` exceeds `250 KiB`, contains `innerHTML`/external URLs, exposes `_meta.ui.csp` relaxations, exposes `app_*` tools to model discovery, or fails `node ui/build.mjs --check`.
- **Rollback:** Unlink `plugin/better-call-bot` from the user's Antigravity plugins directory and revert via `git checkout -- .`.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P3-01` | FastMCP empty-arg & metadata contract test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k dashboard_entrypoint` | `open_bcb_dashboard({})` returns `<= 512 B` text, dual entrypoints, and `text/html;profile=mcp-app`. |
| `FR-P3-02` | Omitted CSP & `APP_ONLY` visibility test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k visibility_and_csp` | `_meta.ui.csp` absent; `1` model-visible tool; all `app_*` tools `["app"]`. |
| `FR-P3-03` | Deterministic build hash, size & DOM safety check | `node ui/build.mjs --check && uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k ui_bundle` | `< 250 KiB`, exact SHA-256 parity, `0` `innerHTML`/`eval`, `0` external URLs. |
| `FR-P3-04` | Handshake ordering, capability gating & state save test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k host_capabilities` | Listeners registered before `connect()`, `global` hides chat controls, `live-state.json` updates. |
| `FR-P3-05` | Tokenized preview -> confirm & replay/expiry fail-closed test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k approval_token` | Expired/replayed `approval_id` fails closed; valid confirm applies/archives and writes `audit.jsonl`. |
| `FR-P3-06` | Strict 10-key `plugin.json` & shim test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k plugin_manifest` | Only allowed 10 keys present; `bin/bcb-mcp` shim executable with `--data-dir`. |
| `FR-P3-07` | Evidence binding & exception banner contract test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k evidence_binding` | Prepared-only/mismatched SHA cannot show `MERGE_READY`; `STUCK` surfaced in banner. |
| `FR-P3-08` | Skill markdown lint & frontmatter test | `uv run --python 3.12 pytest tests/test_mcp_app_and_plugin.py -k skill` | `28/28` tests pass (`96/96` cumulative green); `SKILL.md` passes linter. |

*(Verification coverage: **8 of 8 P0/P1 requirements** have explicit executable proofs totaling **+28** new tests, **96/96** cumulative.)*

---

## 9. Bottlenecks & Trade-offs

1. **Committed Pre-Built HTML (`static/dashboard.html`) vs. Contributor Drift:** Pre-building keeps end-user installs Node-free at the cost of stale bundles if contributors edit `ui/src/` without rebuilding. **Mitigation:** `node ui/build.mjs --check` in CI blocks mismatched commits.
2. **Eager UI State Persistence vs. Tool-Call Chatter:** Calling `app_save_ui_state` on every keystroke could saturate the 4-call UI concurrency cap. **Mitigation:** Debounce filter/expand persistence (`250 ms`) and coalesce updates in `ui/src/app.ts`.
3. **2-Step `approval_id` Friction vs. Safety:** Requiring preview -> confirm adds one click per Morning Review action but guarantees models and stale UI tabs cannot mutate branches or push Draft PRs unconfirmed.
