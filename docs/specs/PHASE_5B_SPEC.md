# Better Call Bot (`BCB`) — Phase 5B Specification: GitHub Issue / PR Trigger Gate & Workflow Renderer (`v1.1.0-beta`)

- **Status:** Spec Ready — Target Release `v1.1.0-beta`
- **Depends On:** [PHASE_5A_SPEC.md](file:///home/ed/Dev/better-call-bot/docs/specs/PHASE_5A_SPEC.md) (`>= 152` cumulative tests green)
- **Source Architecture:** [BCB plan - bcb-v1-1-async-bus-fleet-ui-20261204-1646.md](file:///home/ed/Documents/Obsidian%20Vault/_Handoff/BCB%20plan%20-%20bcb-v1-1-async-bus-fleet-ui-20261204-1646.md)

---

## 1. Assumptions

- Phase 5A (`v1.1.0-alpha`, `>= 152` tests) is complete and green, providing `--task` authority-preserving dispatch (`G10`), `snapshot.md` loop breakers (`G11`), and `actions.create_draft_pr_or_fallback()`.
- Repositories may be public on GitHub where untrusted external accounts (`NONE`, `FIRST_TIME_CONTRIBUTOR`, `CONTRIBUTOR`, external `[bot]` apps, and fork pull requests) can open issues, add comments, or open PRs.
- `bcb schedule --render` remains strictly non-destructive: it prints hardened YAML to stdout for user inspection/commit and never writes `.github/workflows/` automatically.

---

## 2. Context & Scope

### Problem
1. Standard GitHub event automations that use `pull_request_target`, check out fork PR heads, or interpolate `${{ github.event.issue.body }}` / `${{ github.event.comment.body }}` inside `run:` bash blocks expose repository secrets (`GITHUB_TOKEN`, `BCB_API_KEY`) to remote code execution (RCE).
2. Relying solely on workflow YAML `if:` expressions is a single point of failure if a maintainer customizes the workflow file; untrusted Issue/PR text also poses prompt-injection risks against `.github/workflows/` and `.bcb/` state files.

### Outcome
- `better-call-bot` ships `v1.1.0-beta` with `src/better_call_bot/gates/github_trigger.py`, `scheduler.py` (`github-pr`, `github-inbox`, `antigravity-sidecar`, `windows-task`), `watcher.py` (ETag `304` polling + opt-in `agentapi` wake), `dispatcher.py` (`handler`/`runner` shared inbox contract), and `cli.py` (`bcb run --from-github-event <path>`, `bcb watch`, 8 `--render` targets), enforcing dual-layer YAML + Python authorization, zero `pull_request_target`, zero `${{ ... }}` shell interpolation, `<untrusted_github_event>` framing, `.github/`/`.bcb/` write lock, and Draft PR delivery (**G12**), verified by **`>= 26` new `pytest` tests** (**`>= 184` cumulative passing**).

### In-Scope (`v1.1.0-beta`)
- `src/better_call_bot/gates/github_trigger.py`: `GitHubTriggerEvent`, `ALLOWED_AUTHOR_ASSOCIATIONS`, `LOCKED_TRIGGER_FORBIDDEN_PATHS`, `parse_and_authorize_github_event()`, `/bcb <bot>` & `bcb:run` / `bcb:<bot>` parser, secret redaction, `<untrusted_github_event>` prompt framing, and `.github/`/`.bcb/`/`.git/`/`.env*`/`secrets/` `forbidden_paths` union.
- `src/better_call_bot/scheduler.py`: `ScheduleTarget` extended with `"github-inbox"`, `"github-pr"`, `"antigravity-sidecar"`, and `"windows-task"`.
- `src/better_call_bot/watcher.py`: `check_github_hub_etag()` (`304 Not Modified` + `private: true` fail-closed), Mode 1 quiet vs Mode 2 opt-in `agentapi new-conversation` consolidated pointer-only ASCII wake (`invoke_agentapi_wake()`, `.bcb/wake-ledger.jsonl`), and non-blocking `.watch.lock`.
- `src/better_call_bot/dispatcher.py`: Shared `inbox/` `handler` (`bcb` | `antigravity` | `manual`) skip/fail-closed guard and `runner` alias for `executor_preference`.
- `src/better_call_bot/cli.py`: `bcb schedule --render` (8 targets + `--wake`/`--hub-repo`), `bcb run --from-github-event <path>`, and `bcb watch`.

### Out-of-Scope (Deferred to Phase 5C)
- `VALID_BOT_STAGES`, Fleet UI stage animation, `+ Add Bot` / `Workspace Settings` drawers, and `1.1.0` version bump (Phase 5C).
- Direct pushes to `main` or automatic PR merging (`0` auto-merge invariant).

---

## 3. Flows

### Flow 5B-1: `github-inbox` Workflow Trigger & Anti-Loop Exclusion
1. Maintainer renders `.github/workflows/bcb-inbox.yml` via `bcb schedule --render github-inbox --bot all`.
2. Workflow triggers on `push` (`branches: [main]`, `paths: ["projects/*/inbox/*.md", ".bcb/inbox/*.md"]`, excluding `!projects/*/inbox/old/**` and `!projects/*/snapshot.md`) and `workflow_dispatch`.
3. Top-level job `if:` verifies `github.actor != 'github-actions[bot]' && !contains(github.event.head_commit.message, 'X-Bot-Execution-ID:')` before checking out and running `uv run --python 3.12 bcb run --all --from-inbox --repo .`.
   - *Branch — Commit comes from `github-actions[bot]` or carries `X-Bot-Execution-ID:` trailer:* Job is skipped at the workflow layer (`0` runner minutes, `0` LLM calls).

### Flow 5B-2: `github-pr` Dual-Layer Authorization (YAML `if:` + Python `GITHUB_EVENT_PATH`)
1. Maintainer renders `.github/workflows/bcb-pr-trigger.yml` via `bcb schedule --render github-pr --bot <bot>` (`issues: [labeled]`, `issue_comment: [created]`, `pull_request: [labeled]` — never `pull_request_target`).
2. Workflow `if:` rejects any `github.actor` ending in `[bot]`, requires `author_association` in `['OWNER', 'COLLABORATOR']`, requires `github.event.pull_request.head.repo.full_name == github.repository` (`fork == false`) on `pull_request`, and on `issue_comment` requires body starting with `/bcb ` (plus pre-checkout `gh api` same-repo PR verification when `issue.pull_request` is present, refusing fork PRs fail-closed).
3. Workflow passes `"$GITHUB_EVENT_PATH"` solely as an argv element (`shell=False`) to `uv run --python 3.12 bcb run --from-github-event "$GITHUB_EVENT_PATH" --repo .`.
4. `gates/github_trigger.py:parse_and_authorize_github_event()` independently re-verifies `actor` (not in `_BOT_AUTHORS` and not ending in `[bot]`), `author_association in ALLOWED_AUTHOR_ASSOCIATIONS` (`{"OWNER", "COLLABORATOR"}`, or `{"OWNER", "COLLABORATOR", "MEMBER"}` only when explicitly enabled in `.bcb/config.yaml`), and `pull_request.head.repo.fork is False` with `head.repo.full_name == base.repo.full_name`.
   - *Branch — `author_association` is `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, or `NONE`, or actor is `[bot]`, or PR is from a fork:* Fails closed immediately with `GitHubTriggerAuthError` (`0` worktrees, `0` LLM calls).

### Flow 5B-3: Command/Label Routing, Untrusted Framing, Path Lock & Draft PR Delivery
1. `parse_and_authorize_github_event()` extracts target bot and focus:
   - `/bcb <bot-name> [task focus]` in `issue_comment`: validates `<bot-name>` against `BOT_NAME_RE`, bounds focus to `<= 2,000 B`.
   - Label `bcb:run` (uses workflow default bot) or `bcb:<bot-name>` in `issues` / `pull_request`: extracts Issue/PR title + body truncated at line boundary to `<= 16,384 B`.
   - *Branch — Comment does not start with `/bcb `, `<bot-name>` fails `BOT_NAME_RE`, or label does not match `bcb:run` / `bcb:<bot>`:* Exits cleanly (`should_dispatch=False`) with `0` inference calls.
2. Untrusted text is passed through `linter.redact_secrets()` and wrapped inside `<untrusted_github_event kind="..." number="...">...</untrusted_github_event>` with an explicit untrusted-data boundary in the `system` prompt.
3. `ActionVerdict` is evaluated from `.bots/<target_bot>.md` + `.bcb/config.yaml` and forcibly unions `.github/`, `.bcb/`, `.git/`, and `.env*` into `forbidden_paths` (plus `G4` test-assertion immutability).
4. Passing candidates (`S_test == 1`, `Q >= 0.75`) emit strictly via `actions.create_draft_pr_or_fallback()` (`gh pr create --draft`, or `.bcb/pr-drafts/<id>.md` fallback if `gh`/`origin` is unavailable), with `0` auto-merges.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :---: | :--- | :--- |
| `FR-P5B-01` | **P0** | `[G12]` `scheduler.render_schedule()` MUST support `"github-pr"`, `"github-inbox"`, `"antigravity-sidecar"`, and `"windows-task"` targets: valid YAML (`yaml.safe_dump`) with `0` `pull_request_target` triggers, `0` `${{ ... }}` interpolation inside any `run:` shell string, explicit `if:` guards, `github-inbox` loop exclusions, valid JSON `antigravity-sidecar` (resolved `uv` binary, `agent_permissions` omitted when `wake == "none"`), and valid XML `windows-task`. | YAML/JSON/XML AST inspection tests confirm `0` `pull_request_target`, `0` `${{` in `run:`, valid `if:` guards, non-destructive stdout output, and valid sidecar/task schemas. |
| `FR-P5B-02` | **P0** | `[G12]` `gates/github_trigger.py:parse_and_authorize_github_event()` MUST parse `GITHUB_EVENT_PATH` (`<= 1,048,576 B`, symlink/traversal-safe) and fail closed on any actor in `_BOT_AUTHORS` or ending with `[bot]`, any `author_association` outside `{"OWNER", "COLLABORATOR"}` (with `"MEMBER"` opt-in only via `.bcb/config.yaml`; `"CONTRIBUTOR"`, `"FIRST_TIME_CONTRIBUTOR"`, and `"NONE"` permanently blocked in code), or any PR where `head.repo.fork is not False` or `head.repo.full_name != base.repo.full_name`. | Tests verify `NONE`, `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, `[bot]`, and fork PR payloads are rejected fail-closed with `0` LLM calls. |
| `FR-P5B-03` | **P0** | `parse_and_authorize_github_event()` MUST route `/bcb <bot-name> [focus]` (validating `BOT_NAME_RE`, `focus <= 2,000 B`) and labels `bcb:run` / `bcb:<bot-name>` (bounding Issue/PR title + body to `<= 16,384 B` on line boundary), returning non-executing no-op for unmatched comments/labels. | Tests verify `/bcb bug-hunter ...`, `bcb:run`, `bcb:security-hunter`, invalid bot-name rejection, and `16,384 B` line-boundary truncation. |
| `FR-P5B-04` | **P0** | `[G12]` Trigger execution MUST redact secrets (`linter.redact_secrets()`), frame untrusted Issue/PR text inside `<untrusted_github_event kind="..." number="...">...</untrusted_github_event>` with an explicit `system` boundary notice, execute subprocesses with `shell=False` passing `"$GITHUB_EVENT_PATH"` as an argv item, and forcibly union `.github/`, `.bcb/`, `.git/`, and `.env*` into `ActionVerdict.forbidden_paths`. | Tests verify secret redaction, `<untrusted_github_event>` wrapping, and prompt-injection attempts targeting `.github/workflows/` or test files blocked fail-closed. |
| `FR-P5B-05` | **P1** | `cli.py` MUST expose `bcb schedule --render github-pr\|github-inbox` and `bcb run --from-github-event <path> [<default_bot>]`, delivering promoted `mode: auto` bundles (`S_test == 1`, `Q >= 0.75`) exclusively via `actions.create_draft_pr_or_fallback()` (`0` direct `main` commits, `0` auto-merges). | End-to-end CLI tests verify `--from-github-event` produces a Draft PR or `.bcb/pr-drafts/<id>.md` fallback with `0` `main` mutations. |

---

## 5. Technical Contracts

### A. `GitHubTriggerEvent` & `github_trigger.py` Interface
```python
ALLOWED_AUTHOR_ASSOCIATIONS: frozenset[str] = frozenset({"OWNER", "COLLABORATOR"})
LOCKED_TRIGGER_FORBIDDEN_PATHS: tuple[str, ...] = (".github/", ".bcb/", ".git/", ".env*", "secrets/")

@dataclass(frozen=True)
class GitHubTriggerEvent:
    event_name: Literal["issues", "issue_comment", "pull_request"]
    number: int
    actor: str
    author_association: str
    target_bot: str
    task_focus: str
    framed_context: str
    signal: str
    is_pull_request: bool
    event_sha256: str

def parse_and_authorize_github_event(
    event_path: Path,
    *,
    event_name: str | None = None,
    default_bot: str | None = None,
    allow_member: bool = False,
    max_event_bytes: int = 1_048_576,
) -> GitHubTriggerEvent | None: ...
```

### B. `ScheduleTarget` Extension (`scheduler.py`) & `RepoConfig`
- `ScheduleTarget = Literal["systemd", "launchd", "agy-schedule", "github-actions", "github-inbox", "github-pr", "antigravity-sidecar", "windows-task"]`
- `antigravity-sidecar`: non-destructive JSON (`"builtin": "schedule"`, computed `interval_minutes`, resolved `uv` binary, `watch --repo <repo> --wake <wake>` with optional validated `--hub-repo`; omits `agent_permissions` when `wake == "none"`).
- `windows-task`: non-destructive Windows Task Scheduler XML (`<Task>`, `xml.sax.saxutils.escape`) invoking resolved `uv` binary for `bcb watch`.
- Optional `.bcb/config.yaml` field: `github_allow_member: bool = False` (allows adding `"MEMBER"` for private org repos; never permits `"CONTRIBUTOR"`, `"FIRST_TIME_CONTRIBUTOR"`, or `"NONE"`).
- Trigger `TriggerHash`: `SHA256(TargetBranch || CommitSHA || f"github:{event_name}:{number}:{event_sha256}" || BotManifestHash)`.

### C. `watcher.py` ETag Polling, `agentapi` Wake & Shared `inbox/` Contract
- **ETag `304` Hub Check (`check_github_hub_etag`):** Validates `HUB_REPO_RE` (`owner/repo`), enforces `private: true` via `GET /repos/{owner}/{repo}` unless `allow_public_hub=True` (fails closed with `PermissionError`), caches `etag` + `private_verified` under `.bcb/etag-cache.json` (`AtomicFileLock` + `atomic_write_json`), and checks `GET /repos/{owner}/{repo}/git/trees/main` with `If-None-Match` (`304` -> `changed=False`, `0` rate-limit cost).
- **Mode 1 vs Mode 2 `agentapi` Wake (`run_watch_tick` / `invoke_agentapi_wake`):** Serialized via non-blocking `AtomicFileLock(.bcb/.watch.lock, timeout_seconds=0.1)` (`skipped_locked` on overlap). Mode 1 (`wake="none"`) stays quiet (`0` `agentapi` calls). Mode 2 (`wake in ("review", "ide")`) builds a single-line printable ASCII pointer prompt (`<= 1024` chars, path/slug only, never untrusted bodies), deduplicates `(project_slug, content_sha256)` via `.bcb/wake-ledger.jsonl`, and invokes `[agentapi_bin, "new-conversation", "--cwd", str(repo_root), "--prompt", prompt]` with `shell=False`.
- **Shared `inbox/` `handler` & `runner` (`dispatcher.py`):** `VALID_HANDLERS = frozenset({"bcb", "antigravity", "manual"})`. `parse_addressed_task()` returns `None` untouched when `handler` is `"antigravity"` or `"manual"` (`TaskValidationError` on invalid values); `parse_inline_or_file_task()` fails closed with `TaskValidationError` if `--task @file` targets a non-BCB handler. Both accept `runner` as an alias for `executor_preference` and fail closed if both are set and disagree.

### D. State Transitions
- `webhook_event.json` -> `authorized` (`GitHubTriggerEvent`) **OR** `rejected_auth` (`0` LLM calls) **OR** `ignored_non_command` (`0` LLM calls)
- `authorized` -> `sandboxed_worker` (`.github/`, `.bcb/`, `.git/`, `.env*`, `secrets/` locked) -> `draft_pr` (`gh pr create --draft`) **OR** `pr_draft_fallback` (`.bcb/pr-drafts/<id>.md`) **OR** `quarantined` / `STUCK`.

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **Input & Context Caps** | `GITHUB_EVENT_PATH` JSON `<= 1,048,576 B` (`1 MiB`); `/bcb <bot>` focus `<= 2,000 B`; Issue/PR title + body `<= 16,384 B` (truncated on line boundary). |
| **Workflow & Shell Safety** | `0` `pull_request_target` triggers; `0` `${{ ... }}` expressions inside `run:` shell commands; `0` `shell=True` subprocess calls; `0` fork PR checkouts. |
| **Authorization & Delivery** | `ALLOWED_AUTHOR_ASSOCIATIONS` locked to `{"OWNER", "COLLABORATOR"}` (+ optional `"MEMBER"` only); `0` auto-merges; `>= 12` new tests (`>= 164` cumulative). |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Concrete Handling |
| :--- | :--- |
| **Fork PR attempts trigger via `pull_request` or `issue_comment`** | `pull_request` fails both YAML `head.repo.full_name == github.repository` and Python `fork is False`; `issue_comment` on a PR checks same-repo PR metadata via `gh api` before checkout and fails closed if forked or unreachable. |
| **User edits workflow YAML to weaken `if:` conditions** | `gates/github_trigger.py` independently re-validates `actor`, `author_association`, and `fork == False` in Python before invoking Gate 1 or the LLM bridge. |
| **Secret accidentally pasted in an Issue/PR body** | `linter.redact_secrets()` scrubs all matching secret patterns to `[REDACTED:<rule>]` before constructing `<untrusted_github_event>` or persisting bundles/drafts. |
| **Prompt injection directs worker to edit `.github/workflows/` or tests** | `ActionVerdict` locks `.github/`, `.bcb/`, `.git/`, `.env*` in `forbidden_paths`, and Gate 2A enforces `G4` test immutability, failing closed before bundle promotion. |
| **`gh` CLI missing or `GITHUB_TOKEN` lacks PR write scope** | `actions.create_draft_pr_or_fallback()` writes a lint-validated `.bcb/pr-drafts/<id>.md` artifact cleanly (`0` `main` writes, `0` crashes). |

### Abort Criteria & Rollback
- **Abort Criteria:** Halt `v1.1.0-beta` if `< 164` tests pass, if `github-pr` or `github-inbox` YAML contains `pull_request_target` or `${{` inside `run:`, if `NONE`/`CONTRIBUTOR`/`FIRST_TIME_CONTRIBUTOR`/`[bot]`/fork PR events pass authorization, or if `.github/` is writable inside a triggered worker.
- **Rollback:** Remove or disable `.github/workflows/bcb-pr-trigger.yml` and `.github/workflows/bcb-inbox.yml` in the target repo; no BCB core state migration is required.

---

## 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `FR-P5B-01` | Rendered YAML AST & shell-injection audit test | `uv run --python 3.12 pytest tests/test_github_pr_trigger.py -k yaml_template` | `0` `pull_request_target`, `0` `${{` in `run:`, valid `if:` guards and `github-inbox` loop exclusions. |
| `FR-P5B-02` | Author association, `[bot]`, & fork PR rejection test | `uv run --python 3.12 pytest tests/test_github_pr_trigger.py -k authorization` | `OWNER`/`COLLABORATOR` pass; `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, `NONE`, `[bot]`, and fork PRs fail closed. |
| `FR-P5B-03` | `/bcb <bot>` & `bcb:run` / `bcb:<bot>` parsing test | `uv run --python 3.12 pytest tests/test_github_pr_trigger.py -k routing` | Valid commands/labels dispatch; invalid bot names & non-matching comments exit cleanly with `0` LLM calls. |
| `FR-P5B-04` | Secret redaction, `<untrusted_github_event>`, & `.github/` lock test | `uv run --python 3.12 pytest tests/test_github_pr_trigger.py -k sandbox` | Embedded secrets redacted; attempts to touch `.github/` or `.bcb/` blocked by `ActionVerdict`. |
| `FR-P5B-05` | CLI `--from-github-event` & Draft PR fallback test | `uv run --python 3.12 pytest -v` | `>= 12` new tests pass in `test_github_pr_trigger.py`; `>= 164` cumulative tests pass. |

*(Verification coverage: **5 of 5 requirements** (`4` P0, `1` P1) have explicit executable proofs totaling **>= 12** new tests, **>= 164** cumulative.)*

---

## 9. Bottlenecks & Trade-offs

1. **`issue_comment` Fork PR Verification Requires Pre-Checkout API Check:** GitHub's `issue_comment` payload includes `issue.pull_request` without full `head.repo.fork` metadata, risking fork-PR exposure if checked out blindly. **Mitigation:** Query `gh api` for PR head repo parity in the workflow `if:`/pre-checkout gate and fail closed if the PR originates from a fork or the lookup fails.
2. **Dual-Layer YAML + Python Authorization vs. Single YAML Gate:** Re-parsing `GITHUB_EVENT_PATH` in Python adds ~`10 ms` startup latency, but prevents a user's accidental YAML `if:` edit from exposing `BCB_API_KEY` or repository write scopes.
3. **Draft PR Fallback vs. Failing CI on Read-Only Tokens:** Workflows scoped with `permissions: contents: read` cannot push branches directly; failing the run would discard valid verified fixes. **Mitigation:** `create_draft_pr_or_fallback()` preserves the verified fix deterministically in `.bcb/pr-drafts/<id>.md` for one-command local promotion.
