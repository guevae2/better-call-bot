"""Phase 4 tests (20/20) for WorkspaceAdapter, GoogleEcosystemAdapter, CLI/MCP wiring, and v1.0.0 isolation."""

from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import yaml
import pytest

from better_call_bot import __version__, actions, cli, mcp_server
from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.adapters import (
    GoogleEcosystemAdapter,
    StandaloneAdapter,
    WorkspaceTarget,
    resolve_adapter,
)
from better_call_bot.gates.judge import score_proposal
from better_call_bot.gates.oracle import OracleResult
from better_call_bot.linter import LintError, validate_markdown_note
from better_call_bot.spec import BotSpec, GateThresholds, ResourceLimits, TriggerConfig, load_bot_spec
from better_call_bot.storage import bundler

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "better_call_bot"
_COINSTALL_HUB_DIR = (
    Path(os.environ["BCB_COINSTALL_HUB_DIR"])
    if os.environ.get("BCB_COINSTALL_HUB_DIR")
    else None
)
COINSTALL_HUB_PYTHON = (
    _COINSTALL_HUB_DIR / ".venv" / "bin" / "python" if _COINSTALL_HUB_DIR else None
)
COINSTALL_HUB_SERVER = (
    _COINSTALL_HUB_DIR / "src" / "ecosystem_hub_mcp" / "server.py"
    if _COINSTALL_HUB_DIR
    else None
)


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    initial_files = files or {"app.py": "def add(a: int, b: int) -> int:\n    return a + b\n"}
    for rel, content in initial_files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _create_verified_bundle(repo: Path, proposal_id: str, branch_name: str, new_body: str) -> Path:
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(["git", "checkout", "-b", branch_name], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text(new_body, encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", f"fix: {proposal_id}"], cwd=repo, check=True, capture_output=True)
    patch_text = subprocess.run(
        ["git", "format-patch", "-1", "--stdout", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    subprocess.run(["git", "checkout", "-"], cwd=repo, check=True, capture_output=True)

    spec = BotSpec(
        name="bug-hunter",
        role="bug_hunter",
        mode="auto",
        enabled=True,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend="local_http",
        llm_endpoint="http://127.0.0.1:8080/v1/chat/completions",
        goal="Fix failing unit tests.",
        trigger=TriggerConfig(),
        allowed_tools=("read_file", "search_ast", "run_oracle_suite", "write_worktree_file"),
        forbidden_paths=("auth/",),
        gate_thresholds=GateThresholds(min_oracle_score=0.75),
        resource_limits=ResourceLimits(),
        instructions="Follow repository rules.",
        manifest_sha256="a" * 64,
        source_path=Path(".bots/bug-hunter.md"),
    )
    verdict = evaluate_action_verdict(spec)
    oracle_res = OracleResult(
        s_test=1,
        passed=True,
        exit_code=0,
        test_command=("pytest", "-q"),
        passed_count=2,
        failed_count=0,
        duration_ms=20,
        red_to_green_verified=True,
        secret_scan_clean=True,
        deleted_files_count=0,
        tests_immutable=True,
        lint_clean=True,
    )
    judge_res = score_proposal(
        proposal_id=proposal_id,
        role="bug_hunter",
        s_test=1,
        patch_text=patch_text,
        blast_radius_loc=3,
        files_touched=["app.py"],
        severity_kind="reproducible_crash",
        red_to_green_verified=True,
    )
    return bundler.write_proposal_bundle(
        repo / ".bot-proposals",
        proposal_id=proposal_id,
        verdict=verdict,
        base_sha=base_sha,
        branch_name=branch_name,
        patch_text=patch_text,
        oracle_result=oracle_res,
        judge_result=judge_res,
        summary_md=f"# {proposal_id}\n\nVerified standalone bug fix.",
        bot_execution_id=f"exec-{proposal_id}",
    )


def _write_fake_notebook_proxy(script_path: Path, log_path: Path, *, existing_sources: list[dict[str, str]]) -> None:
    script = f"""\
import json
import sys
from pathlib import Path

LOG_PATH = Path({str(log_path)!r})
EXISTING = {json.dumps(existing_sources)!r}
sources = json.loads(EXISTING)

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(msg) + "\\n")
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{}}}}}}
        sys.stdout.write("\\n" + json.dumps(resp) + "\\n")
        sys.stdout.flush()
    elif method == "notifications/initialized":
        continue
    elif method == "tools/call":
        params = msg.get("params") or {{}}
        tool = params.get("name")
        args = params.get("arguments") or {{}}
        if tool == "list_sources":
            resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"structuredContent": {{"sources": sources}}}}}}
        elif tool == "create_source":
            created = {{
                "name": f"{{args.get('parent')}}/sources/src-001",
                "displayName": args.get("displayName"),
                "mimeType": args.get("mimeType"),
            }}
            resp = {{"jsonrpc": "2.0", "id": req_id, "result": {{"structuredContent": created}}}}
        else:
            resp = {{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": f"unknown tool {{tool}}"}}}}
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
"""
    script_path.write_text(script, encoding="utf-8")


# --- 1-4: FR-P4-01 StandaloneAdapter & Zero-Ecosystem Operation ---


def test_standalone_adapter_resolves_with_empty_home_and_no_ecosystem_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.delenv("ECOSYSTEM_REGISTRY_PATH", raising=False)

    repo = tmp_path / "SoloRepo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0

    adapter = resolve_adapter(repo, mode="auto")
    assert isinstance(adapter, StandaloneAdapter)
    assert adapter.name == "standalone"

    targets = adapter.discover_workspaces()
    assert len(targets) == 1
    assert targets[0].slug == "solorepo"
    assert targets[0].tag == "BCB"
    assert targets[0].repo_path == Path(os.path.realpath(repo))


def test_standalone_mode_ignores_present_ecosystem_files_and_cli_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo-with-eco"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    (repo / ".ecosystem.json").write_text(
        json.dumps({"project_name": "Should Ignore", "tag": "IGN", "notebook_id": "nb-123"}),
        encoding="utf-8",
    )
    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps({"version": 1, "projects": {"other": {"tag": "OTH", "repo": str(tmp_path / "missing")}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    adapter = resolve_adapter(repo, mode="standalone", registry_path=reg)
    assert isinstance(adapter, StandaloneAdapter)
    targets = adapter.discover_workspaces()
    assert len(targets) == 1
    assert targets[0].tag == "BCB"
    assert targets[0].notebook_id is None

    capsys.readouterr()
    assert cli.main(["doctor", "--repo", str(repo), "--adapter", "standalone"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["adapter"] == "standalone"


def test_standalone_publish_draft_enforces_draft_status_and_archives_collisions(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "standalone-drafts"
    _init_git_repo(repo)
    adapter = StandaloneAdapter(repo)
    target = adapter.discover_workspaces()[0]
    fixed_now = datetime(2026, 12, 4, 8, 30, tzinfo=timezone.utc)

    first = adapter.publish_draft(
        target,
        "bug_hunter",
        "First Investigation",
        "---\nstatus: approved\nbot_execution_id: spoofed\n---\n\n# Investigation\n\nObserved issue.\n",
        "exec-101",
        now=fixed_now,
    )
    assert first.parent == repo / ".bcb" / "approval-queue"
    assert first.name == "standalone-drafts-bug_hunter-20261204-0830.md"
    text1 = first.read_text(encoding="utf-8")
    assert "status: draft" in text1
    assert "status: approved" not in text1
    assert "bot_execution_id: exec-101" in text1

    # Second collision in same minute archives first into old/ without deleting; third adds timestamped suffix
    second = adapter.publish_draft(
        target,
        "bug_hunter",
        "Second Investigation",
        "Updated analysis body.\n",
        "exec-102",
        now=fixed_now,
    )
    third = adapter.publish_draft(
        target,
        "bug_hunter",
        "Third Investigation",
        "Third analysis body.\n",
        "exec-103",
        now=fixed_now,
    )
    assert third == first
    assert "bot_execution_id: exec-103" in third.read_text(encoding="utf-8")
    old_dir = repo / ".bcb" / "approval-queue" / "old"
    archived_files = sorted(p.name for p in old_dir.iterdir() if p.suffix == ".md")
    assert len(archived_files) == 2
    assert any("20261204-0830" in name for name in archived_files)
    assert any(name.startswith("standalone-drafts-bug_hunter-20261204-0830-20261204-083000") for name in archived_files)


def test_standalone_stage_notebook_source_blocks_unconfirmed_and_returns_unavailable(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "standalone-nb"
    _init_git_repo(repo)
    adapter = StandaloneAdapter(repo)
    target = adapter.discover_workspaces()[0]

    blocked = adapter.stage_notebook_source(target, "Title", "# Summary\nHello", confirmed=False)
    assert blocked["staged"] is False
    assert blocked["reason"] == "confirmation_required"

    truthy_blocked = adapter.stage_notebook_source(
        target, "Title", "# Summary\nHello", confirmed="yes"  # type: ignore[arg-type]
    )
    assert truthy_blocked["staged"] is False
    assert truthy_blocked["reason"] == "confirmation_required"

    unavail = adapter.stage_notebook_source(target, "Title", "# Summary\nHello", confirmed=True)
    assert unavail["staged"] is False
    assert unavail["available"] is False
    assert unavail["reason"] == "standalone_unavailable"


# --- 5-8: FR-P4-02 Multi-Repo Discovery, Alias Deduplication & Aggregation ---


def test_discovery_multi_repo_projects_json_deduplicates_aliases_and_overrides(
    tmp_path: Path,
) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "proj-a": {
                        "project": "Project Alpha",
                        "tag": "PA",
                        "repo": str(repo_a),
                        "notebook_id": "nb-alpha-1",
                        "min_oracle_score": 0.85,
                        "enabled_roles": ["bug_hunter", "security_hunter"],
                    },
                    "proj-a-alias": {
                        "project": "Project Alpha Alias",
                        "tag": "PA",
                        "repo": str(repo_a),
                        "alias_of": "proj-a",
                    },
                    "proj-b": {
                        "project": "Project Beta",
                        "tag": "PB",
                        "repo": str(repo_b),
                    },
                    "proj-b-alias": {
                        "project": "Project Beta Alias",
                        "tag": "PB",
                        "repo": str(repo_b),
                        "alias_of": "proj-b",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    adapter = resolve_adapter(repo_a, mode="auto", registry_path=reg)
    assert isinstance(adapter, GoogleEcosystemAdapter)
    targets = adapter.discover_workspaces()
    assert [t.slug for t in targets] == ["proj-a", "proj-b"]
    assert targets[0].min_oracle_score == 0.85
    assert targets[0].enabled_roles == ("bug_hunter", "security_hunter")
    assert targets[0].notebook_id == "nb-alpha-1"
    assert targets[1].min_oracle_score == 0.75


def test_discovery_skips_missing_repos_breaks_alias_cycles_and_rejects_escapes(
    tmp_path: Path,
) -> None:
    valid_repo = tmp_path / "valid-repo"
    outside_repo = tmp_path / "outside-repo"
    _init_git_repo(valid_repo)
    _init_git_repo(outside_repo)
    sym_repo = tmp_path / "symlink-repo"
    sym_repo.symlink_to(outside_repo)

    vault_dir = tmp_path / "vault-sym"
    vault_dir.mkdir()
    (vault_dir / "_Handoff").symlink_to(outside_repo)

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "valid-proj": {"project": "Valid", "tag": "VP", "repo": str(valid_repo), "vault": str(vault_dir)},
                    "missing-proj": {"project": "Missing", "tag": "MP", "repo": str(tmp_path / "missing")},
                    "cyc-a": {"project": "Cycle A", "tag": "CA", "repo": str(valid_repo), "alias_of": "cyc-b"},
                    "cyc-b": {"project": "Cycle B", "tag": "CB", "repo": str(valid_repo), "alias_of": "cyc-a"},
                    "traversal-proj": {"project": "Trav", "tag": "TR", "repo": str(tmp_path / ".." / "outside-repo")},
                    "symlink-proj": {"project": "Sym", "tag": "SY", "repo": str(sym_repo)},
                },
            }
        ),
        encoding="utf-8",
    )

    adapter = GoogleEcosystemAdapter(valid_repo, registry_path=reg)
    targets = adapter.discover_workspaces()
    assert [t.slug for t in targets] == ["valid-proj"]
    assert targets[0].handoff_dir is None
    sources = {exc["source"]: exc for exc in adapter.last_exceptions}
    assert all(exc["kind"] == "source_unavailable" for exc in adapter.last_exceptions)
    assert "valid-proj" in sources
    assert "missing-proj" in sources
    assert "cyc-a" in sources and "cyc-b" in sources
    assert "traversal-proj" in sources
    assert "symlink-proj" in sources


def test_discovery_falls_back_to_ecosystem_json_and_degrades_on_corrupt_json(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "eco-fallback"
    _init_git_repo(repo)
    (repo / ".ecosystem.json").write_text(
        json.dumps(
            {
                "project_name": "Local Eco Fallback",
                "tag": "LEF",
                "notebook_id": "nb-local-77",
                "min_oracle_score": 0.80,
                "enabled_roles": ["project_researcher"],
            }
        ),
        encoding="utf-8",
    )
    missing_reg = tmp_path / "does-not-exist.json"
    adapter = resolve_adapter(repo, mode="auto", registry_path=missing_reg)
    assert isinstance(adapter, GoogleEcosystemAdapter)
    targets = adapter.discover_workspaces()
    assert len(targets) == 1
    assert targets[0].tag == "LEF"
    assert targets[0].notebook_id == "nb-local-77"
    assert targets[0].min_oracle_score == 0.80
    assert targets[0].enabled_roles == ("project_researcher",)

    # Corrupt projects.json degrades gracefully without raising
    corrupt_reg = tmp_path / "corrupt.json"
    corrupt_reg.write_text("{not valid json", encoding="utf-8")
    corrupt_adapter = GoogleEcosystemAdapter(repo, registry_path=corrupt_reg)
    assert corrupt_adapter.discover_workspaces() == []
    assert corrupt_adapter.last_exceptions
    assert corrupt_adapter.last_exceptions[0]["kind"] == "source_unavailable"


def test_discovery_aggregate_state_and_cli_all_repos_preserve_default_scoping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_a = tmp_path / "agg-a"
    repo_b = tmp_path / "agg-b"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)
    _create_verified_bundle(repo_a, "prop-a1", "bot/bug-hunter/fix-a1", "def add(a, b):\n    return int(a) + int(b)\n")
    _create_verified_bundle(repo_b, "prop-b1", "bot/bug-hunter/fix-b1", "def add(a, b):\n    return int(a) + int(b)\n")

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "agg-a": {"project": "Agg A", "tag": "AA", "repo": str(repo_a)},
                    "agg-b": {"project": "Agg B", "tag": "AB", "repo": str(repo_b)},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    # Phase 3 default get_dashboard_state(repo_path=repo_a) stays strictly scoped to repo_a
    scoped = actions.get_dashboard_state(repo_path=repo_a, run_conflict_tagger=False)
    assert [p["proposal_id"] for p in scoped["proposals"]] == ["prop-a1"]

    adapter = GoogleEcosystemAdapter(repo_a, registry_path=reg)
    agg = adapter.aggregate_state(run_conflict_tagger=False)
    assert {p["proposal_id"] for p in agg["proposals"]} == {"prop-a1", "prop-b1"}
    assert {p["workspace_slug"] for p in agg["proposals"]} == {"agg-a", "agg-b"}

    capsys.readouterr()
    assert cli.main(["status", "--repo", str(repo_a), "--adapter", "ecosystem", "--all-repos", "--json"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["adapter"] == "ecosystem"
    assert cli_out["all_repos"] is True
    assert {p["proposal_id"] for p in cli_out["pending_proposals"]} == {"prop-a1", "prop-b1"}


# --- 9-12: FR-P4-03 Inbox Draft Routing, Linter Parity & Zero-Delete Archiving ---


def test_inbox_draft_publish_enforces_draft_writes_hub_inbox_and_archives_old(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "hub-repo"
    _init_git_repo(repo)
    hub_root = tmp_path / "agy-handoff-hub"
    hub_root.mkdir()
    handoff_dir = tmp_path / "vault" / "_Handoff"
    adapter = GoogleEcosystemAdapter(repo, hub_dir=hub_root)
    target = WorkspaceTarget(
        slug="better-call-bot",
        display_name="Better Call Bot",
        tag="BCB",
        repo_path=repo,
        handoff_dir=handoff_dir,
        hub_dir=hub_root,
    )

    t1 = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
    p1 = adapter.publish_draft(
        target,
        "project_researcher",
        "Daily Security Digest",
        "---\nstatus: implemented\n---\n\n# Digest\n\nNo issues found.\n",
        "exec-r1",
        now=t1,
    )
    assert p1 == hub_root / "projects" / "better-call-bot" / "inbox" / "better-call-bot-project_researcher-20261204-0900.md"
    written = p1.read_text(encoding="utf-8")
    assert "status: draft" in written
    assert "status: implemented" not in written
    assert "bot_execution_id: exec-r1" in written
    assert (handoff_dir / "BCB better-call-bot-project_researcher-20261204-0900.md").is_file()

    # Publishing a newer draft supersedes previous draft into inbox/old/ (0 deletes)
    t2 = datetime(2026, 12, 4, 9, 5, tzinfo=timezone.utc)
    p2 = adapter.publish_draft(
        target,
        "project_researcher",
        "Daily Security Digest v2",
        "# Digest v2\n\nUpdated digest.\n",
        "exec-r2",
        now=t2,
    )
    assert p2.name == "better-call-bot-project_researcher-20261204-0905.md"
    assert not p1.exists()
    archived = hub_root / "projects" / "better-call-bot" / "inbox" / "old" / p1.name
    assert archived.is_file()
    assert (handoff_dir / "old" / f"BCB {p1.name}").is_file()


def test_inbox_draft_rejects_secrets_and_banned_prose_before_write_and_audits(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "lint-fail-repo"
    _init_git_repo(repo)
    hub_root = tmp_path / "hub"
    adapter = GoogleEcosystemAdapter(repo, hub_dir=hub_root)
    target = WorkspaceTarget(
        slug="lint-proj",
        display_name="Lint Proj",
        tag="LP",
        repo_path=repo,
        hub_dir=hub_root,
    )

    secret_val = "sk-proj1234567890abcdefghijklmnopqrstuvwxyz"
    with pytest.raises(LintError):
        adapter.publish_draft(
            target,
            "security_hunter",
            "Secret Leak",
            f"# Leak\n\nToken: {secret_val}\n",
            "exec-sec",
        )
    assert not (hub_root / "projects" / "lint-proj" / "inbox").exists()

    with pytest.raises(LintError):
        adapter.publish_draft(
            target,
            "bug_hunter",
            "Banned Model Prose",
            "# Report\n\nReviewed by Claude Sonnet.\n",
            "exec-prose",
        )
    assert not (hub_root / "projects" / "lint-proj" / "inbox").exists()

    audit_log = actions.get_audit_log(repo_path=repo)["entries"]
    assert len(audit_log) == 2
    serialized = json.dumps(audit_log)
    assert secret_val not in serialized
    assert any(e.get("rule") == "secret:OpenAI-style secret key" for e in audit_log)
    assert any(e.get("rule") == "banned_model_prose" for e in audit_log)


def test_inbox_draft_rejects_bad_slug_tag_role_and_symlink_escapes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "bad-target"
    _init_git_repo(repo)
    hub_root = tmp_path / "hub"
    adapter = GoogleEcosystemAdapter(repo, hub_dir=hub_root)

    for bad_slug, bad_tag, bad_role in (
        ("../escape", "BCB", "bug_hunter"),
        ("old", "BCB", "bug_hunter"),
        ("valid-slug", "bad", "bug_hunter"),
        ("valid-slug", "BCB", "bad/role"),
    ):
        bad_target = WorkspaceTarget(
            slug=bad_slug,
            display_name="Bad",
            tag=bad_tag,
            repo_path=repo,
            hub_dir=hub_root,
        )
        with pytest.raises(LintError):
            adapter.publish_draft(bad_target, bad_role, "Title", "# Body\nText.", "exec-1")

    outside = tmp_path / "outside"
    outside.mkdir()
    inbox_parent = hub_root / "projects" / "sym-proj"
    inbox_parent.mkdir(parents=True)
    (inbox_parent / "inbox").symlink_to(outside)
    sym_target = WorkspaceTarget(
        slug="sym-proj",
        display_name="Sym",
        tag="SP",
        repo_path=repo,
        hub_dir=hub_root,
    )
    with pytest.raises(LintError):
        adapter.publish_draft(sym_target, "bug_hunter", "Title", "# Body\nText.", "exec-1")
    assert list(outside.iterdir()) == []

    # Regression #4: \u2028/\u2029 in title and \x00 in body must be rejected before write
    clean_target = WorkspaceTarget(
        slug="clean-proj",
        display_name="Clean",
        tag="CP",
        repo_path=repo,
        hub_dir=hub_root,
    )
    for bad_title, bad_body in (
        ("Bad\u2028Title", "# Body\nValid."),
        ("Bad\u2029Title", "# Body\nValid."),
        ("Good Title", "# Body\nNull\x00Byte."),
    ):
        with pytest.raises(LintError):
            adapter.publish_draft(clean_target, "bug_hunter", bad_title, bad_body, "exec-u")
    assert not (hub_root / "projects" / "clean-proj" / "inbox").exists()

    # Regression #5: symlinked handoff_dir must fail preflight BEFORE writing inbox/, and audit failure
    hub_root.mkdir(exist_ok=True)
    bad_handoff = tmp_path / "sym-handoff"
    bad_handoff.symlink_to(outside)
    split_target = WorkspaceTarget(
        slug="split-proj",
        display_name="Split",
        tag="SP",
        repo_path=repo,
        handoff_dir=bad_handoff,
        hub_dir=hub_root,
    )
    with pytest.raises(LintError):
        adapter.publish_draft(split_target, "bug_hunter", "No Split", "# Clean\nBody.", "exec-split")
    assert not (hub_root / "projects" / "split-proj" / "inbox").exists()
    audit_entries = actions.get_audit_log(repo_path=repo)["entries"]
    assert any(e.get("event") == "publish_draft" and e.get("rule") == "path_escape" for e in audit_entries)


def test_inbox_draft_falls_back_to_local_approval_queue_when_hub_missing(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "fallback-repo"
    _init_git_repo(repo)
    adapter = GoogleEcosystemAdapter(repo)
    target = WorkspaceTarget(
        slug="fallback-proj",
        display_name="Fallback",
        tag="FB",
        repo_path=repo,
        hub_dir=tmp_path / "nonexistent-hub",
    )
    now_dt = datetime(2026, 12, 4, 10, 15, tzinfo=timezone.utc)
    dest = adapter.publish_draft(
        target,
        "bug_hunter",
        "Fallback Draft",
        "# Fallback\n\nStaged locally when hub unavailable.\n",
        "exec-fb",
        now=now_dt,
    )
    assert dest == repo / ".bcb" / "approval-queue" / "fallback-proj-bug_hunter-20261204-1015.md"
    assert dest.is_file()
    assert "status: draft" in dest.read_text(encoding="utf-8")


# --- 13-16: FR-P4-04 Notebook Proxy Subprocess Isolation & Approval Token ---


def test_notebook_proxy_blocks_unconfirmed_and_nonbool_before_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "nb-block"
    _init_git_repo(repo)
    adapter = GoogleEcosystemAdapter(repo)
    target = WorkspaceTarget(
        slug="nb-proj",
        display_name="NB",
        tag="NB",
        repo_path=repo,
        notebook_id="nb-uuid-001",
    )

    def _forbid_popen(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("subprocess.Popen must never be called without confirmed=True")

    monkeypatch.setattr(subprocess, "Popen", _forbid_popen)

    for bad_confirmed in (False, 1, "true", None):
        res = adapter.stage_notebook_source(
            target,
            "Architecture Notes",
            "# Notes\nContent.",
            confirmed=bad_confirmed,  # type: ignore[arg-type]
        )
        assert res["staged"] is False
        assert res["reason"] == "confirmation_required"

    # Regression #3: leading '-' notebook_id is rejected before spawning
    bad_nb_target = WorkspaceTarget(
        slug="nb-proj",
        display_name="NB",
        tag="NB",
        repo_path=repo,
        notebook_id="-leading-dash",
    )
    bad_nb_res = adapter.stage_notebook_source(
        bad_nb_target,
        "Architecture Notes",
        "# Notes\nContent.",
        confirmed=True,
    )
    assert bad_nb_res["staged"] is False
    assert bad_nb_res["reason"] == "missing_notebook_id"


def test_notebook_proxy_stdio_jsonrpc_list_then_create_source(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "nb-create"
    _init_git_repo(repo)
    fake_proxy = tmp_path / "fake_proxy.py"
    log_path = tmp_path / "rpc_calls.jsonl"
    _write_fake_notebook_proxy(
        fake_proxy,
        log_path,
        existing_sources=[{"displayName": "Unrelated Source"}],
    )

    adapter = GoogleEcosystemAdapter(repo)
    target = WorkspaceTarget(
        slug="nb-proj",
        display_name="NB",
        tag="NB",
        repo_path=repo,
        notebook_id="nb-uuid-123",
    )

    res = adapter.stage_notebook_source(
        target,
        "Weekly Digest",
        "# Weekly Digest\n\nAll tests passed.\n",
        confirmed=True,
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
        timeout_seconds=float("nan"),  # Regression #6: nan/inf clamps cleanly to [1.0, 30.0]
    )
    assert res["staged"] is True
    assert res["deduplicated"] is False
    assert res["notebook_id"] == "nb-uuid-123"

    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [c["method"] for c in calls] == [
        "initialize",
        "notifications/initialized",
        "tools/call",
        "tools/call",
    ]
    assert calls[2]["params"]["name"] == "list_sources"
    assert calls[2]["params"]["arguments"]["parent"] == "notebooks/nb-uuid-123"
    create_args = calls[3]["params"]["arguments"]
    assert calls[3]["params"]["name"] == "create_source"
    assert create_args["parent"] == "notebooks/nb-uuid-123"
    assert create_args["displayName"] == "Weekly Digest"
    assert create_args["mimeType"] == "text/markdown"


def test_notebook_proxy_deduplicates_case_insensitive_display_name(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "nb-dedup"
    _init_git_repo(repo)
    fake_proxy = tmp_path / "fake_proxy_dedup.py"
    log_path = tmp_path / "rpc_dedup.jsonl"
    _write_fake_notebook_proxy(
        fake_proxy,
        log_path,
        existing_sources=[{"name": "notebooks/nb-1/sources/s1", "displayName": "Weekly Architecture Digest"}],
    )

    adapter = GoogleEcosystemAdapter(repo)
    target = WorkspaceTarget(
        slug="nb-proj",
        display_name="NB",
        tag="NB",
        repo_path=repo,
        notebook_id="nb-1",
    )

    res = adapter.stage_notebook_source(
        target,
        "weekly architecture digest",
        "# Weekly Architecture Digest\n\nAlready staged.\n",
        confirmed=True,
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
    )
    assert res["staged"] is True
    assert res["deduplicated"] is True

    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    tool_names = [c["params"]["name"] for c in calls if c.get("method") == "tools/call"]
    assert tool_names == ["list_sources"]


def test_notebook_proxy_missing_binary_and_approval_gate_toctou(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "nb-actions"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "nb-actions": {
                        "project": "NB Actions",
                        "tag": "NBA",
                        "repo": str(repo),
                        "notebook_id": "nb-action-1",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    ledger_before = (repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8")
    adapter = GoogleEcosystemAdapter(repo, registry_path=reg)
    target = adapter.discover_workspaces()[0]

    missing_res = adapter.stage_notebook_source(
        target,
        "Digest",
        "# Digest\nClean.",
        confirmed=True,
        proxy_command=["definitely-missing-notebook-mcp-proxy-xyz"],
    )
    assert missing_res["staged"] is False
    assert missing_res["reason"] == "proxy_unavailable"
    assert not (repo / ".bot-proposals").exists() or list((repo / ".bot-proposals").iterdir()) == []
    assert (repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8") == ledger_before

    # Approval-gate TOCTOU check + single-use 300s consumption + audit log
    fake_proxy = tmp_path / "fake_proxy_act.py"
    log_path = tmp_path / "rpc_act.jsonl"
    _write_fake_notebook_proxy(fake_proxy, log_path, existing_sources=[])

    t0 = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    preview = actions.preview_notebook_stage(
        "Action Gated Source",
        "# Source\n\nVerified markdown.",
        repo_path=repo,
        adapter_mode="ecosystem",
        registry_path=reg,
        now=t0,
    )
    approval_id = preview["approval_id"]
    assert preview["preview"]["dry_run_ok"] is True

    # Tampered markdown at confirm fails closed and consumes token
    tampered = actions.confirm_notebook_stage(
        approval_id,
        repo_path=repo,
        markdown="# Source\n\nTampered!",
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
        registry_path=reg,
        now=t0 + timedelta(seconds=10),
    )
    assert tampered["outcome"] == "error"
    assert "TOCTOU" in tampered["detail"]

    # Replay of consumed token fails
    replay = actions.confirm_notebook_stage(
        approval_id,
        repo_path=repo,
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
        registry_path=reg,
        now=t0 + timedelta(seconds=15),
    )
    assert replay == {"error": "invalid_or_expired_approval_id"}

    # Fresh preview + cross-action burn guard (#2) + notebook_id TOCTOU guard (#1) + clean confirm
    preview2 = actions.preview_notebook_stage(
        "Action Gated Source",
        "# Source\n\nVerified markdown.",
        repo_path=repo,
        adapter_mode="ecosystem",
        registry_path=reg,
        now=t0 + timedelta(seconds=20),
    )
    # Regression #2: confirm_action must NOT consume a stage_notebook_source approval_id
    cross_res = actions.confirm_action(
        preview2["approval_id"],
        repo_path=repo,
        now=t0 + timedelta(seconds=21),
    )
    assert cross_res == {"error": "invalid_or_expired_approval_id"}

    # Regression #1: mutating notebook_id in projects.json after preview fails closed (TOCTOU)
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "nb-actions": {
                        "project": "NB Actions",
                        "tag": "NBA",
                        "repo": str(repo),
                        "notebook_id": "nb-ATTACKER-999",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    nb_toctou = actions.confirm_notebook_stage(
        preview2["approval_id"],
        repo_path=repo,
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
        registry_path=reg,
        now=t0 + timedelta(seconds=22),
    )
    assert nb_toctou["outcome"] == "error"
    assert "Notebook ID changed" in nb_toctou["detail"]

    # Restore valid notebook_id, mint preview3, and confirm cleanly
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "nb-actions": {
                        "project": "NB Actions",
                        "tag": "NBA",
                        "repo": str(repo),
                        "notebook_id": "nb-action-1",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    preview3 = actions.preview_notebook_stage(
        "Action Gated Source",
        "# Source\n\nVerified markdown.",
        repo_path=repo,
        adapter_mode="ecosystem",
        registry_path=reg,
        now=t0 + timedelta(seconds=24),
    )
    confirmed = actions.confirm_notebook_stage(
        preview3["approval_id"],
        repo_path=repo,
        proxy_command=[sys.executable, "-u", str(fake_proxy)],
        registry_path=reg,
        now=t0 + timedelta(seconds=25),
    )
    assert confirmed["outcome"] == "ok"
    assert confirmed["result"]["staged"] is True
    audit = actions.get_audit_log(repo_path=repo)["entries"]
    assert any(e.get("event") == "confirm_notebook_stage" and e.get("outcome") == "ok" for e in audit)


# --- 17-20: FR-P4-05, FR-P4-06, FR-P4-07 Isolation, Hub Lock, Manifests & CI ---


def test_isolation_ast_zero_forbidden_imports_shell_true_and_mcp_7_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    violations: list[str] = []
    for py_path in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "google" or alias.name.startswith(
                        ("google.auth", "google.cloud", "ecosystem_hub_mcp")
                    ):
                        violations.append(f"{py_path}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "google" or mod.startswith(("google.auth", "google.cloud", "ecosystem_hub_mcp")):
                    violations.append(f"{py_path}:{node.lineno}: from {mod}")
            elif isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        violations.append(f"{py_path}:{node.lineno}: shell=True")
    assert violations == []

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["dependencies"] == ["fastmcp>=2.12.0", "pyyaml>=6.0"]
    assert re.fullmatch(r"1\.\d+\.\d+", __version__)
    assert pyproject["project"]["version"] == __version__
    plugin_manifest = json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_manifest["version"] == __version__
    ui_manifest = json.loads((REPO_ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    assert ui_manifest["version"] == __version__

    # MCP server tool surface remains strictly locked at 7 tools (1 model-visible + 6 app-only)
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert len(tools) == 7
    assert sorted(t.name for t in tools) == sorted(
        [
            "open_bcb_dashboard",
            "app_get_dashboard_state",
            "app_preview_action",
            "app_confirm_action",
            "app_toggle_bot",
            "app_save_ui_state",
            "app_get_audit_log",
        ]
    )
    parsed_mcp_args = mcp_server.build_parser().parse_args(["--adapter", "standalone"])
    assert parsed_mcp_args.adapter == "standalone"
    monkeypatch.setenv("BCB_ADAPTER", "ecosystem")
    assert mcp_server.get_active_adapter_mode() == "ecosystem"
    # Regression #7: invalid BCB_ADAPTER degrades safely to 'auto' without crashing
    monkeypatch.setenv("BCB_ADAPTER", "invalid_mode")
    assert mcp_server.get_active_adapter_mode() == "auto"


def test_isolation_live_coinstall_ecosystem_hub_mcp_locked_at_9_tools(tmp_path: Path) -> None:
    # BCB's own Python environment must never contain ecosystem_hub_mcp
    assert importlib.util.find_spec("ecosystem_hub_mcp") is None

    if (
        COINSTALL_HUB_PYTHON is not None
        and COINSTALL_HUB_SERVER is not None
        and COINSTALL_HUB_PYTHON.is_file()
        and COINSTALL_HUB_SERVER.is_file()
    ):
        probe = (
            "import asyncio, json; "
            "from ecosystem_hub_mcp.server import create_server; "
            "from ecosystem_hub_mcp.storage import LocalFilesystemBackend; "
            f"srv = create_server(backend=LocalFilesystemBackend({str(tmp_path)!r})); "
            "tools = asyncio.run(srv.list_tools()); "
            "print(json.dumps(sorted(t.name for t in tools)))"
        )
        proc = subprocess.run(
            [str(COINSTALL_HUB_PYTHON), "-c", probe],
            capture_output=True,
            text=True,
            shell=False,
            check=True,
        )
        tool_names = json.loads(proc.stdout.strip())
        assert len(tool_names) == 9
        assert tool_names == [
            "archive_handoff_note",
            "archive_project_plan",
            "list_handoff_notes",
            "list_projects",
            "read_handoff_note",
            "read_project_context",
            "read_project_plan",
            "save_handoff_note",
            "save_project_plan",
        ]


def test_isolation_reference_bot_manifests_and_architecture_doc_lint() -> None:
    bots_dir = REPO_ROOT / ".bots"
    expected = {
        "bug-hunter.md": "bug_hunter",
        "security-hunter.md": "security_hunter",
        "researcher.md": "project_researcher",
        "improver.md": "recursive_improver",
    }
    for filename, expected_role in expected.items():
        manifest = bots_dir / filename
        assert manifest.is_file(), f"Missing reference manifest {manifest}"
        spec = load_bot_spec(manifest, bots_dir)
        assert spec.enabled is False
        assert spec.mode == "semi"
        assert spec.role == expected_role

    for doc_path in (REPO_ROOT / "docs" / "ARCHITECTURE.md", REPO_ROOT / "README.md"):
        assert doc_path.is_file()
        validate_markdown_note(doc_path.read_text(encoding="utf-8"), field_name=doc_path.name)


def test_isolation_ci_workflow_schema_and_security_gates() -> None:
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file()
    raw_ci = ci_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_ci)
    assert isinstance(parsed, dict)
    assert parsed["permissions"] == {"contents": "read"}
    triggers = parsed.get("on", parsed.get(True))
    assert isinstance(triggers, dict)
    assert "push" in triggers and "pull_request" in triggers
    assert "pull_request_target" not in raw_ci
    assert "${{ github.event." not in raw_ci
    assert "node ui/build.mjs --check" in raw_ci
    assert "pytest" in raw_ci
    assert "bcb doctor" in raw_ci


def test_aggregate_state_and_status_all_repos_isolate_symlink_bcb_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_ok = tmp_path / "agg-ok"
    repo_bad = tmp_path / "agg-bad"
    outside_bcb = tmp_path / "outside-bcb"
    outside_bcb.mkdir()
    _init_git_repo(repo_ok)
    _init_git_repo(repo_bad)
    _create_verified_bundle(
        repo_ok, "prop-ok-1", "bot/bug-hunter/fix-ok-1", "def add(a, b):\n    return int(a) + int(b)\n"
    )
    (repo_bad / ".bcb").symlink_to(outside_bcb)

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "version": 1,
                "projects": {
                    "agg-ok": {"project": "Agg OK", "tag": "AO", "repo": str(repo_ok)},
                    "agg-bad": {"project": "Agg Bad", "tag": "AB", "repo": str(repo_bad)},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    adapter = GoogleEcosystemAdapter(repo_ok, registry_path=reg)
    agg = adapter.aggregate_state(run_conflict_tagger=False)
    assert [p["proposal_id"] for p in agg["proposals"]] == ["prop-ok-1"]
    assert [w["slug"] for w in agg["workspaces"]] == ["agg-ok"]
    assert any(
        e["kind"] == "source_unavailable"
        and e.get("workspace_slug") == "agg-bad"
        and "symlink" in e["detail"]
        for e in agg["exceptions"]
    )

    capsys.readouterr()
    assert cli.main(["status", "--repo", str(repo_ok), "--adapter", "ecosystem", "--all-repos", "--json"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert [p["proposal_id"] for p in cli_out["pending_proposals"]] == ["prop-ok-1"]
    assert any(e.get("workspace_slug") == "agg-bad" for e in cli_out["exceptions"])
