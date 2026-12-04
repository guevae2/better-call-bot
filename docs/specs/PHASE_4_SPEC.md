# Better Call Bot (`BCB`) — Phase 4 Specification: Optional `GoogleEcosystemAdapter` & `v1.0.0` Release Gate (`v1.0.0`)

- **Status:** Spec Ready — Target Release `v1.0.0`
- **Depends On:** [PHASE_3_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_3_SPEC.md) (`96/96` cumulative tests green)
- **Source Architecture:** [BCB plan - bcb-v1-architecture-20261204-1043.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-architecture-20261204-1043.md)

---

## 1. Assumptions

- Phases 1–3 (`v0.1.0`–`v0.3.0`) are complete and passing (`96/96` tests + `node ui/build.mjs --check`).
- Standalone Git repositories may have zero `google-ecosystem` files (`.ecosystem.json`, `~/.config/google-ecosystem/projects.json`, Obsidian Vault, `ecosystem-hub-mcp`, or `notebook-mcp-proxy`) and MUST continue to operate with `100%` functionality via `StandaloneAdapter`.
- When `google-ecosystem` is co-installed, `ecosystem-hub-mcp` remains strictly frozen at its existing 9-tool contract and all Google ADC/OAuth credentials stay isolated inside `notebook-mcp-proxy` / `ecosystem-hub-mcp`.

---

## 2. Context & Scope

### Problem
1. Coupling `better-call-bot` directly to `projects.json`, `google-auth`, or `ecosystem-hub-mcp` would break standalone open-source adoption on standard Git repos and pull cloud SDK dependencies into BCB.
2. Conversely, ecosystem users with multiple registered repos (`GE`, `IE`, `FT`, `AN`, `BCB`) need unified multi-repo Morning Review aggregation, `inbox/` draft routing, and opt-in notebook source staging without manual copy-paste.

### Outcome
- `better-call-bot` ships `v1.0.0` with a clean `WorkspaceAdapter` `Protocol` (`StandaloneAdapter` default + auto-detected `GoogleEcosystemAdapter`), default reference `.bots/*.md` manifests (`enabled: false`), `docs/ARCHITECTURE.md`, and `.github/workflows/ci.yml` passing **116/116** `pytest` tests (`+20` Phase 4 tests) with zero `google.auth` imports and an untouched 9-tool `ecosystem-hub-mcp` surface.

### In-Scope (`v1.0.0`)
- `adapters/base.py`: `WorkspaceAdapter` `Protocol` + `StandaloneAdapter` (default).
- `adapters/ecosystem.py`: `GoogleEcosystemAdapter` (auto-enabled via `.ecosystem.json`, `projects.json`, or `--adapter ecosystem`) providing multi-repo discovery from `projects.json`, linted `status: draft` writes to `projects/<slug>/inbox/<slug>-<role>-YYYYMMDD-HHMM.md` + local `_Handoff/`, and user-confirmed `notebook-mcp-proxy` `stdio` subprocess `create_source` staging.
- `.bots/{bug-hunter,security-hunter,researcher,improver}.md`: reference manifests (`enabled: false`).
- `docs/ARCHITECTURE.md` and `.github/workflows/ci.yml`.

### Out-of-Scope
- Importing `google-cloud-*`, `google-auth`, or `ecosystem-hub-mcp` as runtime Python dependencies inside `better-call-bot`.
- Modifying `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` (9 tools remain locked).
- Auto-enabling background bots in `.bots/*.md` without explicit user opt-in (`enabled: true`).

---

## 3. Flows

### Flow 4A: Adapter Auto-Detection & Multi-Repo Aggregation
1. On CLI/MCP startup, `adapters.resolve_adapter(repo_root, adapter_flag=...)` checks `--adapter` flag, `<repo>/.ecosystem.json`, and `~/.config/google-ecosystem/projects.json`.
   - *Branch — `--adapter standalone` OR neither `.ecosystem.json` nor `projects.json` exists:* Instantiates `StandaloneAdapter`, scoping discovery strictly to the active Git repository with zero external lookups.
2. When `GoogleEcosystemAdapter` activates, `discover_workspaces()` parses `projects.json` (deduplicating alias entries by canonical project key), aggregates `.bot-proposals/` and `.bcb/approval-queue/` across registered local `repo` paths, and reads per-project `min_oracle_score` / `enabled_roles` overrides if present.
   - *Branch — A registered repo path in `projects.json` is missing on disk:* Skips missing path with a structured warning in `exceptions` without failing discovery for remaining repos.

### Flow 4B: `agy-handoff-hub` Inbox Draft Routing & Opt-In Notebook Staging
1. In `mode: semi` (or escalated `security_hunter` -> `project_researcher` handoffs), `GoogleEcosystemAdapter.publish_draft(...)` validates content via `linter.validate_markdown_note()`, stamps `status: draft` and `X-Bot-Execution-ID`, and writes `<slug>-<role>-YYYYMMDD-HHMM.md` via shell-free `handoff-sync` or hub backend into `projects/<slug>/inbox/` (and archives superseded copies to `inbox/old/`).
   - *Branch — Draft fails `linter.py` or lacks valid `projects.json` tag/slug:* Write fails closed (`0` hub or `_Handoff/` mutations) and logs error rule to `audit.jsonl`.
2. When user explicitly confirms notebook staging in Morning Review (`approval_id`-gated) and `notebook_id` is configured, `stage_notebook_source(...)` spawns `notebook-mcp-proxy` over `stdio` JSON-RPC, calls `list_sources` (case-insensitive title deduplication), and calls `create_source` (`mimeType: "text/markdown"`).
   - *Branch — `notebook_id` unset, `notebook-mcp-proxy` unavailable, or user did not confirm:* Subprocess is never spawned or returns non-destructively with error surfaced to UI.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P4-01` | **P0** | `adapters/base.py` MUST define `WorkspaceAdapter` (`Protocol`) and `StandaloneAdapter` so every Phase 1–3 workflow executes with `0` `google-ecosystem` files or configuration present. | Standalone tests in an isolated temp git repo with fake `$HOME` pass completely using `StandaloneAdapter`. |
| `FR-P4-02` | **P0** | `adapters/ecosystem.py` MUST auto-detect `.ecosystem.json` or `~/.config/google-ecosystem/projects.json` (unless `--adapter standalone`), deduplicate `alias_of` entries, and aggregate multi-repo proposals and `bot-ledger.json` status safely. | Multi-repo adapter tests verify deduplicated aggregation across >= 2 repos and graceful skip on missing paths. |
| `FR-P4-03` | **P0** | `GoogleEcosystemAdapter.publish_draft()` MUST enforce `linter.py` parity checks, write ONLY `status: draft` notes matching `<slug>-<role>-YYYYMMDD-HHMM.md` into `projects/<slug>/inbox/`, embed `bot_execution_id`, and archive superseded drafts to `inbox/old/` (`0` deletes). | Tests verify `status: draft` enforcement, secret/prose rejection before write, and `inbox/old/` collision-safe archiving. |
| `FR-P4-04` | **P0** | `GoogleEcosystemAdapter.stage_notebook_source()` MUST execute `notebook-mcp-proxy` strictly as a `stdio` JSON-RPC subprocess (`shell=False`) only after explicit user confirmation (`approval_id`) and deduplicate via `list_sources` before calling `create_source`. | Mocked `notebook-mcp-proxy` subprocess test verifies `list_sources` -> `create_source` flow and blocks unconfirmed calls. |
| `FR-P4-05` | **P0** | `better-call-bot` MUST maintain `0` `google.auth` / `google-cloud-*` / `ecosystem-hub-mcp` imports in `src/` and `pyproject.toml`, and when co-installed with `google-ecosystem`, `ecosystem-hub-mcp.server.create_server()` MUST remain locked at its exact 9 tools. | AST isolation scan finds `0` forbidden imports; live co-install assertion verifies exact 9-tool surface on `ecosystem-hub-mcp`. |
| `FR-P4-06` | **P1** | `.github/workflows/ci.yml` MUST run `uv run --python 3.12 pytest` (`116/116`), `node ui/build.mjs --check`, and AST/dependency isolation checks on every push and pull request (`permissions: contents: read`). | Local simulation of all `.github/workflows/ci.yml` steps exits `0` with `116/116` tests passing. |
| `FR-P4-07` | **P2** | The repository SHOULD ship `.bots/{bug-hunter,security-hunter,researcher,improver}.md` (`enabled: false`) and `docs/ARCHITECTURE.md` passing `spec.load_bot_spec()` and `linter.validate_markdown_note()`. | All 4 `.bots/*.md` manifests load cleanly with `enabled is False` and `docs/ARCHITECTURE.md` passes linter. |

---

## 5. Technical Contracts

### A. `WorkspaceAdapter` Protocol (`adapters/base.py`)
```python
class WorkspaceAdapter(Protocol):
    name: str
    def discover_workspaces(self) -> list[WorkspaceTarget]: ...
    def publish_draft(self, target: WorkspaceTarget, role: str, title: str, content: str, execution_id: str) -> Path: ...
    def stage_notebook_source(self, target: WorkspaceTarget, title: str, markdown: str, *, confirmed: bool) -> dict[str, Any]: ...
```
- `WorkspaceTarget(slug, display_name, tag, repo_path, handoff_dir, notebook_id, min_oracle_score, enabled_roles)`
- `resolve_adapter(repo_root: Path, *, mode: Literal["auto", "standalone", "ecosystem"] = "auto", registry_path: Path | None = None) -> WorkspaceAdapter`

### B. State Transitions
- **Adapter Selection:** `auto` -> `StandaloneAdapter` (no `.ecosystem.json` & no `projects.json`) **OR** `GoogleEcosystemAdapter` (`.ecosystem.json` or `projects.json` detected).
- **Ecosystem Plan Lifecycle:** `status: draft` (`projects/<slug>/inbox/`) -> `status: approved` -> `pulled` (`_Handoff/` + `inbox/old/`) -> `old/`.

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Isolation & Coupling** | `0` `google-cloud-*` or `google.auth` imports in `better-call-bot`; `ecosystem-hub-mcp` tool count `== 9`. |
| **Draft & Notebook Limits** | `inbox/` draft `<= 204,800 B`; `notebook-mcp-proxy` JSON-RPC subprocess timeout `<= 30 s`; `0` unconfirmed `create_source` calls. |
| **CI & Release Gate** | `116/116` cumulative `pytest` tests green; CI permissions restricted to `contents: read`; baseline cost `$0.00/mo`. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **`projects.json` malformed or missing local repo directory** | Logs structured warning in `exceptions` list and falls back to valid entries (or `StandaloneAdapter` on `--adapter standalone`). |
| **`notebook-mcp-proxy` binary missing or ADC unauthenticated** | Surfacing clear subprocess stderr in UI/CLI without touching `.bot-proposals/` or `bot-ledger.json`. |
| **`ecosystem-hub-mcp` missing during `GoogleEcosystemAdapter` run** | `publish_draft()` falls back cleanly to local `.bcb/approval-queue/` and reports hub CLI unavailable. |

### Abort Criteria & Rollback
- **Abort Criteria:** Stop `v1.0.0` release if standalone mode fails when `projects.json` is absent, if `google.auth` is imported anywhere in `src/`, if `ecosystem-hub-mcp` tool count `!= 9`, or if any of the `116` tests fail.
- **Rollback:** Set `--adapter standalone` (or remove `adapters/ecosystem.py` registration) and `git checkout -- .`.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P4-01` | Standalone zero-ecosystem-file execution test | `uv run --python 3.12 pytest tests/test_ecosystem_adapter.py -k standalone` | Full pipeline passes with empty `$HOME` and no `.ecosystem.json`. |
| `FR-P4-02` | Multi-repo `projects.json` merge & alias dedupe test | `uv run --python 3.12 pytest tests/test_ecosystem_adapter.py -k discovery` | Deduplicates `alias_of` entries and skips missing repo paths cleanly. |
| `FR-P4-03` | `inbox/` `status: draft`, linter & `old/` archive test | `uv run --python 3.12 pytest tests/test_ecosystem_adapter.py -k inbox_draft` | Only linted `status: draft` written; superseded drafts moved to `inbox/old/`. |
| `FR-P4-04` | Mocked `notebook-mcp-proxy` `stdio` staging test | `uv run --python 3.12 pytest tests/test_ecosystem_adapter.py -k notebook_proxy` | Unconfirmed staging blocked; confirmed staging deduplicates and calls `create_source`. |
| `FR-P4-05` | Isolation scan & 9-tool `ecosystem-hub-mcp` lock check | `uv run --python 3.12 pytest tests/test_ecosystem_adapter.py -k isolation` | `20/20` tests pass; `0` `google.auth` imports; `ecosystem-hub-mcp` exposes exact 9 tools. |
| `FR-P4-06` | Full CI matrix verification run | `uv run --python 3.12 pytest && node ui/build.mjs --check` | `116/116` tests pass and UI bundle hash matches (`exit 0`). |

*(Verification coverage: **6 of 6 P0/P1 requirements** have explicit executable proofs totaling **+20** new tests, **116/116** cumulative; `FR-P4-07` is P2 validated via `load_bot_spec()` and `validate_markdown_note()`.)*

---

## 9. Bottlenecks & Trade-offs

1. **Subprocess Bridge (`notebook-mcp-proxy`) vs. Direct Import:** Spawning `notebook-mcp-proxy` over `stdio` adds ~`200 ms` process startup latency per confirmed staging action, but strictly isolates Google ADC credentials and dependencies outside `better-call-bot`. **Mitigation:** Only invoke subprocesses on explicit user-confirmed staging clicks.
2. **Multi-Repo Discovery Latency in `projects.json`:** Scanning 5+ repos sequentially on every dashboard open could push refresh past `250 ms`. **Mitigation:** Bound per-repo discovery with shallow `.bot-proposals/` stat checks and `<= 4` concurrent UI server calls.
3. **Default Manifest Safety (`enabled: false`):** Shipping `.bots/*.md` disabled by default adds one onboarding toggle before autonomous runs start, preventing surprise overnight token or CPU activity immediately upon clone.
