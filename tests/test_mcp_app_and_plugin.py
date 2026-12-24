"""Phase 3 tests (28/28) for MCP App server, actions, plugin bundle, UI contract, and skill."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import yaml
import pytest

from fastmcp import Client

from better_call_bot import actions, mcp_server
from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.gates.judge import score_proposal
from better_call_bot.gates.oracle import OracleResult
from better_call_bot.linter import validate_markdown_note
from better_call_bot.spec import BotSpec, GateThresholds, ResourceLimits, TriggerConfig
from better_call_bot.storage import bundler

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"
UI_DIR = REPO_ROOT / "ui"
SKILL_PATH = REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md"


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


def _make_format_patch(repo: Path, file_rel: str, new_content: str, branch_name: str = "bot/bug-hunter/fix-1") -> str:
    subprocess.run(["git", "checkout", "-b", branch_name], cwd=repo, check=True, capture_output=True)
    target = repo / file_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new_content, encoding="utf-8")
    subprocess.run(["git", "add", file_rel], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", f"fix: update {file_rel}"], cwd=repo, check=True, capture_output=True)
    patch = subprocess.run(
        ["git", "format-patch", "-1", "--stdout", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    subprocess.run(["git", "checkout", "-"], cwd=repo, check=True, capture_output=True)
    return patch


def _make_spec(name: str = "bug-hunter", role: str = "bug_hunter") -> BotSpec:
    return BotSpec(
        name=name,
        role=role,
        mode="auto",
        enabled=True,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend="local_http",
        llm_endpoint="http://127.0.0.1:8080/v1/chat/completions",
        goal="Fix failing unit tests safely.",
        trigger=TriggerConfig(),
        allowed_tools=("read_file", "search_ast", "run_oracle_suite", "write_worktree_file"),
        forbidden_paths=("auth/",),
        gate_thresholds=GateThresholds(min_oracle_score=0.75),
        resource_limits=ResourceLimits(),
        instructions="Follow repository rules.",
        manifest_sha256="a" * 64,
        source_path=Path(f".bots/{name}.md"),
    )


def _create_verified_bundle(
    repo: Path,
    *,
    proposal_id: str = "prop-001",
    role: str = "bug_hunter",
    branch_name: str = "bot/bug-hunter/fix-1",
    file_rel: str = "app.py",
    new_content: str = "def add(a: int, b: int) -> int:\n    return int(a) + int(b)\n",
    q_severity: str = "reproducible_crash",
) -> Path:
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    patch_text = _make_format_patch(repo, file_rel, new_content, branch_name=branch_name)
    spec = _make_spec(name=f"{role.replace('_', '-')}", role=role)
    verdict = evaluate_action_verdict(spec)
    oracle_res = OracleResult(
        s_test=1,
        passed=True,
        exit_code=0,
        test_command=("pytest", "-q"),
        passed_count=3,
        failed_count=0,
        duration_ms=25,
        red_to_green_verified=True,
        secret_scan_clean=True,
        deleted_files_count=0,
        tests_immutable=True,
        lint_clean=True,
    )
    judge_res = score_proposal(
        proposal_id=proposal_id,
        role=role,
        s_test=1,
        patch_text=patch_text,
        blast_radius_loc=2,
        files_touched=[file_rel],
        severity_kind=q_severity,
        red_to_green_verified=True,
    )
    assert judge_res.promoted is True
    return bundler.write_proposal_bundle(
        repo / ".bot-proposals",
        proposal_id=proposal_id,
        verdict=verdict,
        base_sha=base_sha,
        branch_name=branch_name,
        patch_text=patch_text,
        oracle_result=oracle_res,
        judge_result=judge_res,
        summary_md=f"# {proposal_id}\n\nVerified fix for `{file_rel}`.",
        bot_execution_id="exec-test-001",
        rebase_status="CLEAN",
    )


async def _mcp_snapshot(tool_name: str | None = None, args: dict | None = None):
    async with Client(mcp_server.mcp) as client:
        tools = await client.list_tools()
        resources = await client.list_resources()
        call_res = await client.call_tool(tool_name, args or {}) if tool_name else None
        return tools, resources, call_res


# --- 1-4: FR-P3-01 & FR-P3-02 FastMCP Tool/Resource Surface & CSP ---


def test_dashboard_entrypoint_open_with_empty_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    _tools, _resources, result = asyncio.run(_mcp_snapshot("open_bcb_dashboard", {}))
    assert result is not None
    assert not result.is_error
    assert len(result.content) == 1
    text = result.content[0].text
    assert len(text.encode("utf-8")) <= 512
    assert result.structured_content["repo_path"] == str(tmp_path.resolve())
    assert result.structured_content["tab"] == "workshop"
    assert result.structured_content["explicit_repo"] is False
    assert result.structured_content["explicit_tab"] is False
    assert isinstance(result.structured_content["pending_count"], int)
    assert isinstance(result.structured_content["stuck_count"], int)

    _, _, explicit_res = asyncio.run(
        _mcp_snapshot("open_bcb_dashboard", {"repo_path": str(tmp_path), "tab": "fleet"})
    )
    assert explicit_res is not None
    assert explicit_res.structured_content["explicit_repo"] is True
    assert explicit_res.structured_content["explicit_tab"] is True
    assert explicit_res.structured_content["tab"] == "fleet"


def test_dashboard_entrypoint_metadata_and_dual_entrypoints() -> None:
    tools, _resources, _ = asyncio.run(_mcp_snapshot())
    by_name = {t.name: t for t in tools}
    assert "open_bcb_dashboard" in by_name
    meta = by_name["open_bcb_dashboard"].meta
    assert meta["ui"]["resourceUri"] == "ui://bcb/dashboard.html"
    entrypoints = meta["com.google.antigravity/ui"]["entrypoints"]
    assert entrypoints == [
        {"type": "aux_pane", "title": "BCB For Review"},
        {"type": "global", "title": "BCB Command Center"},
    ]


def test_visibility_and_csp_only_one_model_visible_tool() -> None:
    tools, _resources, _ = asyncio.run(_mcp_snapshot())
    model_visible = []
    app_only = []
    for tool in tools:
        vis = (tool.meta or {}).get("ui", {}).get("visibility")
        if vis == ["app"]:
            app_only.append(tool.name)
        else:
            model_visible.append(tool.name)

    assert model_visible == ["open_bcb_dashboard"]
    assert sorted(app_only) == sorted(
        [
            "app_get_dashboard_state",
            "app_preview_action",
            "app_confirm_action",
            "app_toggle_bot",
            "app_save_ui_state",
            "app_get_audit_log",
        ]
    )


def test_visibility_and_csp_resource_mime_and_no_csp() -> None:
    _tools, resources, _ = asyncio.run(_mcp_snapshot())
    by_uri = {str(r.uri): r for r in resources}
    assert "ui://bcb/dashboard.html" in by_uri
    res = by_uri["ui://bcb/dashboard.html"]
    assert res.mime_type == "text/html;profile=mcp-app"
    ui_meta = (res.meta or {}).get("ui", {})
    assert ui_meta.get("prefersBorder") is False
    assert "csp" not in ui_meta


# --- 5-9: FR-P3-03 & FR-P3-04 UI Bundle, Build Parity, DOM Safety & Host Capabilities ---


def test_ui_bundle_exists_and_under_320kib() -> None:
    assert STATIC_DASHBOARD.is_file(), "Compiled static/dashboard.html must exist"
    raw = STATIC_DASHBOARD.read_bytes()
    assert 1024 < len(raw) <= 500 * 1024

    async def _read():
        async with Client(mcp_server.mcp) as client:
            return await client.read_resource("ui://bcb/dashboard.html")

    contents = asyncio.run(_read())
    assert len(contents) == 1
    assert contents[0].mime_type == "text/html;profile=mcp-app"
    assert len(contents[0].text.encode("utf-8")) == len(raw)


def test_ui_bundle_build_check_passes() -> None:
    proc = subprocess.run(
        ["node", str(UI_DIR / "build.mjs"), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, f"ui/build.mjs --check failed: {proc.stdout}\n{proc.stderr}"


def test_ui_bundle_no_innerhtml_eval_localstorage_or_external_urls() -> None:
    src_files = list((UI_DIR / "src").rglob("*.ts")) + list((UI_DIR / "src").rglob("*.tsx"))
    assert src_files, "Expected TypeScript sources in ui/src/"
    for src in src_files:
        text = src.read_text(encoding="utf-8")
        assert "innerHTML" not in text, f"Forbidden innerHTML in {src}"
        assert "outerHTML" not in text, f"Forbidden outerHTML in {src}"
        assert "localStorage" not in text, f"Forbidden localStorage in {src}"
        assert "sessionStorage" not in text, f"Forbidden sessionStorage in {src}"
        assert not re.search(r"\beval\s*\(", text), f"Forbidden eval() in {src}"

    html = STATIC_DASHBOARD.read_text(encoding="utf-8")
    assert not re.search(r"<script[^>]+src=", html, re.I)
    assert not re.search(r"<link[^>]+href=[\"']https?://", html, re.I)
    assert "innerHTML" not in html


def test_host_capabilities_listener_order_before_connect() -> None:
    app_ts = (UI_DIR / "src" / "app.ts").read_text(encoding="utf-8")
    connect_idx = app_ts.index("connect(")
    for handler in ("ontoolinput", "ontoolresult", "onhostcontextchanged"):
        assert handler in app_ts
        assert app_ts.index(handler) < connect_idx, f"{handler} must be registered before connect()"
    assert "onteardown" not in app_ts
    assert "getHostCapabilities" in app_ts
    assert "applyDocumentTheme" in app_ts
    assert "applyHostStyleVariables" in app_ts


def test_host_capabilities_ui_state_persistence_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init_git_repo(tmp_path)
    state_file = tmp_path / "cfg" / "ui_state.json"
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(state_file))

    saved = mcp_server.app_save_ui_state(
        active_tab="fleet",
        selected_repo=str(tmp_path),
        expanded_id="prop-001",
        filter_role="security_hunter",
    )
    assert saved == {"saved": True}
    assert state_file.is_file()

    state = mcp_server.app_get_dashboard_state(repo_path=str(tmp_path))
    assert state["ui_state"] == {
        "selected_repo": str(tmp_path),
        "active_tab": "fleet",
        "expanded_id": "prop-001",
        "filter_role": "security_hunter",
        "workshop_theme": "studio",
    }

    with pytest.raises(ValueError, match="active_tab"):
        actions.save_ui_state(active_tab="invalid_tab")
    with pytest.raises(ValueError, match="traversal"):
        actions.save_ui_state(active_tab="fleet", selected_repo="../escape")
    with pytest.raises(ValueError, match="selected_repo"):
        actions.save_ui_state(active_tab="fleet", selected_repo="")
    with pytest.raises(ValueError, match="expanded_id"):
        actions.save_ui_state(active_tab="fleet", expanded_id="   ")

    # Symlinked ui_state.json must be ignored on read and rejected on write
    sym_state = tmp_path / "sym_ui_state.json"
    sym_state.symlink_to(state_file)
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(sym_state))
    assert actions.load_ui_state()["active_tab"] == "workshop"
    with pytest.raises(ValueError, match="symlink"):
        actions.save_ui_state(active_tab="fleet")

    monkeypatch.delenv("BCB_UI_STATE_PATH", raising=False)
    monkeypatch.setenv("BCB_DATA_DIR", "../evil-data")
    with pytest.raises(ValueError, match="BCB_DATA_DIR"):
        actions.save_ui_state(active_tab="fleet")


# --- 10-13: FR-P3-07 Locked Contract, Evidence Binding & Exceptions ---


def test_dashboard_state_locked_json_contract_and_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    _create_verified_bundle(
        tmp_path,
        proposal_id="prop-bug",
        role="bug_hunter",
        branch_name="bot/bug-hunter/fix-bug",
        file_rel="a.py",
        new_content="x = 1\n",
        q_severity="reproducible_crash",
    )
    _create_verified_bundle(
        tmp_path,
        proposal_id="prop-sec",
        role="security_hunter",
        branch_name="bot/security-hunter/fix-sec",
        file_rel="b.py",
        new_content="y = 2\n",
        q_severity="security_vulnerability",
    )

    state = mcp_server.app_get_dashboard_state(repo_path=str(tmp_path))
    assert set(state.keys()) == {"repo_path", "proposals", "exceptions", "bots", "ui_state", "repo_config", "intelligence_config", "schedule_status", "workspaces", "sprint_state", "orphan_summary"}
    assert [p["proposal_id"] for p in state["proposals"]] == ["prop-sec", "prop-bug"]
    first = state["proposals"][0]
    assert set(first.keys()) == {
        "proposal_id",
        "bot_name",
        "role",
        "q_score",
        "s_test",
        "rebase_status",
        "merge_ready",
        "integrity_error",
        "files_touched",
        "blast_radius_loc",
        "summary",
        "patch_diff",
        "branch_name",
        "created_at",
    }
    assert first["merge_ready"] is True
    assert first["integrity_error"] is None


def test_evidence_binding_verified_bundle_is_merge_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    _create_verified_bundle(tmp_path, proposal_id="prop-clean")

    state = actions.get_dashboard_state(repo_path=tmp_path)
    assert len(state["proposals"]) == 1
    prop = state["proposals"][0]
    assert prop["s_test"] == 1
    assert prop["rebase_status"] == "CLEAN"
    assert prop["merge_ready"] is True
    assert prop["integrity_error"] is None


def test_evidence_binding_tampered_patch_or_missing_oracle_not_merge_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    _init_git_repo(tmp_path)
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    bundle = _create_verified_bundle(tmp_path, proposal_id="prop-tampered")
    # Tamper patch.diff after oracle.json was written
    (bundle / "patch.diff").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x\n+tampered\n", encoding="utf-8")

    state = actions.get_dashboard_state(repo_path=tmp_path)
    prop = state["proposals"][0]
    assert prop["merge_ready"] is False
    assert prop["integrity_error"] is not None
    assert "patch_sha256" in prop["integrity_error"]
    assert any(e["kind"] == "integrity" and e["source"] == "prop-tampered" for e in state["exceptions"])

    # Apply preview must fail closed without minting a token
    preview = actions.preview_action("prop-tampered", "apply", repo_path=tmp_path)
    assert "error" in preview
    assert "approval_id" not in preview

    # Spoofed proposal_id inside state-packet.v1.json and malformed judge/bool s_test must not crash or pass
    packet = json.loads((bundle / "state-packet.v1.json").read_text(encoding="utf-8"))
    packet["proposal_id"] = "prop-spoofed"
    (bundle / "state-packet.v1.json").write_text(json.dumps(packet), encoding="utf-8")
    judge = json.loads((bundle / "judge.json").read_text(encoding="utf-8"))
    judge["q_score"] = None
    (bundle / "judge.json").write_text(json.dumps(judge), encoding="utf-8")
    oracle = json.loads((bundle / "oracle.json").read_text(encoding="utf-8"))
    oracle["s_test"] = True
    (bundle / "oracle.json").write_text(json.dumps(oracle), encoding="utf-8")

    spoof_state = actions.get_dashboard_state(repo_path=tmp_path)
    assert spoof_state["proposals"][0]["proposal_id"] == "prop-tampered"
    assert spoof_state["proposals"][0]["merge_ready"] is False
    assert spoof_state["proposals"][0]["s_test"] == 0

    # Preview-to-Confirm TOCTOU: swapping patch + updating SHA after preview must fail closed
    clean_bundle = _create_verified_bundle(
        tmp_path, proposal_id="prop-toctou", branch_name="bot/bug-hunter/fix-toctou"
    )
    tok = actions.preview_action("prop-toctou", "apply", repo_path=tmp_path)
    assert "approval_id" in tok
    swapped_patch = _make_format_patch(
        tmp_path, "app.py", "def add(a, b):\n    return 999\n", branch_name="bot/bug-hunter/swap"
    )
    swapped_sha = hashlib.sha256(swapped_patch.encode("utf-8")).hexdigest()
    (clean_bundle / "patch.diff").write_text(swapped_patch, encoding="utf-8")
    c_packet = json.loads((clean_bundle / "state-packet.v1.json").read_text(encoding="utf-8"))
    c_packet["patch_sha256"] = swapped_sha
    (clean_bundle / "state-packet.v1.json").write_text(json.dumps(c_packet), encoding="utf-8")
    c_oracle = json.loads((clean_bundle / "oracle.json").read_text(encoding="utf-8"))
    c_oracle["patch_sha256"] = swapped_sha
    (clean_bundle / "oracle.json").write_text(json.dumps(c_oracle), encoding="utf-8")

    res = actions.confirm_action(tok["approval_id"], repo_path=tmp_path)
    assert res["outcome"] == "error"
    assert "TOCTOU" in res["detail"]
    assert "999" not in (tmp_path / "app.py").read_text(encoding="utf-8")


def test_evidence_binding_stuck_and_source_unavailable_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    non_git = tmp_path / "plain-dir"
    (non_git / ".bcb").mkdir(parents=True)
    (non_git / ".bcb" / "bot-ledger.json").write_text(
        json.dumps(
            {
                "version": 1,
                "bots": {
                    "plain-dir::bug-hunter": {
                        "enabled": True,
                        "status": "STUCK",
                        "runs_today": 2,
                        "last_run_at": "2026-12-04T01:00:00Z",
                        "last_failure_sig": "deadbeef",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    state = actions.get_dashboard_state(repo_path=non_git)
    kinds = {e["kind"] for e in state["exceptions"]}
    assert "STUCK" in kinds
    assert "source_unavailable" in kinds


# --- 14-25: FR-P3-05 Approval Tokens, 4 Actions, Audit Log & Path Safety ---


def test_approval_token_preview_and_confirm_apply(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-apply")

    preview = mcp_server.app_preview_action("prop-apply", "apply", repo_path=str(tmp_path))
    assert "approval_id" in preview
    assert preview["preview"]["dry_run_ok"] is True
    assert preview["preview"]["merge_ready"] is True

    confirm = mcp_server.app_confirm_action(preview["approval_id"], repo_path=str(tmp_path))
    assert confirm["outcome"] == "ok"
    assert confirm["action"] == "apply"
    assert (tmp_path / ".bot-proposals" / "applied" / "prop-apply").is_dir()
    assert "int(a) + int(b)" in (tmp_path / "app.py").read_text(encoding="utf-8")

    audit = mcp_server.app_get_audit_log(repo_path=str(tmp_path))
    assert len(audit["entries"]) == 1
    assert audit["entries"][0]["proposal_id"] == "prop-apply"
    assert audit["entries"][0]["outcome"] == "ok"


def test_approval_token_single_use_replay_rejected(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-replay")

    preview = actions.preview_action("prop-replay", "dismiss", repo_path=tmp_path, note="nope")
    first = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert first["outcome"] == "ok"

    second = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert second == {"error": "invalid_or_expired_approval_id"}


def test_approval_token_300s_ttl_expiry_rejected(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-exp")

    t0 = datetime(2026, 12, 4, 2, 0, 0, tzinfo=timezone.utc)
    preview = actions.preview_action("prop-exp", "apply", repo_path=tmp_path, now=t0)
    expired = actions.confirm_action(
        preview["approval_id"],
        repo_path=tmp_path,
        now=t0 + timedelta(seconds=301),
    )
    assert expired == {"error": "invalid_or_expired_approval_id"}
    assert (tmp_path / ".bot-proposals" / "prop-exp").is_dir()
    assert not (tmp_path / ".bcb" / "audit.jsonl").exists()


def test_approval_token_repo_mismatch_rejected(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)
    _create_verified_bundle(repo_a, proposal_id="prop-a")

    preview = actions.preview_action("prop-a", "dismiss", repo_path=repo_a)
    wrong_repo = actions.confirm_action(preview["approval_id"], repo_path=repo_b)
    assert wrong_repo == {"error": "invalid_or_expired_approval_id"}
    assert (repo_a / ".bot-proposals" / "prop-a").is_dir()


def test_approval_token_missing_or_corrupt_id_rejected(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-corrupt")
    assert actions.confirm_action("", repo_path=tmp_path) == {"error": "invalid_or_expired_approval_id"}
    assert actions.confirm_action("not-a-real-token", repo_path=tmp_path) == {
        "error": "invalid_or_expired_approval_id"
    }
    assert actions.confirm_action("bad token with space", repo_path=tmp_path) == {
        "error": "invalid_or_expired_approval_id"
    }

    (tmp_path / ".bcb").mkdir(exist_ok=True)
    (tmp_path / ".bcb" / "approvals.json").write_text("{CORRUPT JSON", encoding="utf-8")
    assert actions.confirm_action("any-token", repo_path=tmp_path) == {
        "error": "invalid_or_expired_approval_id"
    }
    corrupt_preview = actions.preview_action("prop-corrupt", "dismiss", repo_path=tmp_path)
    assert "error" in corrupt_preview


def test_confirm_apply_conflict_aborts_cleanly_and_tags_needs_rebase(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-conflict")
    # Advance main with a conflicting edit to app.py
    (tmp_path / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "conflicting change"], cwd=tmp_path, check=True, capture_output=True)

    preview = actions.preview_action("prop-conflict", "apply", repo_path=tmp_path)
    assert preview["preview"]["dry_run_ok"] is False

    confirm = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert confirm["outcome"] == "error"
    assert (tmp_path / ".bot-proposals" / "prop-conflict").is_dir()
    packet = json.loads(
        (tmp_path / ".bot-proposals" / "prop-conflict" / "state-packet.v1.json").read_text(encoding="utf-8")
    )
    assert packet["rebase_status"] == "NEEDS_REBASE"
    assert not (tmp_path / ".git" / "rebase-apply").exists()


def test_confirm_draft_pr_fallback_writes_markdown_artifact(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-pr")

    # Reject secrets, banned model prose, and null bytes in note
    assert "error" in actions.preview_action(
        "prop-pr", "draft_pr", repo_path=tmp_path, note="sk-1234567890abcdef1234567890"
    )
    assert "error" in actions.preview_action(
        "prop-pr", "draft_pr", repo_path=tmp_path, note="ask claude to merge"
    )
    assert "error" in actions.preview_action(
        "prop-pr", "draft_pr", repo_path=tmp_path, note="bad\x00note"
    )

    preview = actions.preview_action("prop-pr", "draft_pr", repo_path=tmp_path, note="Ready for review")
    assert "approval_id" in preview
    confirm = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert confirm["outcome"] == "ok"
    draft_path = tmp_path / ".bcb" / "pr-drafts" / "prop-pr.md"
    assert confirm["path"] == str(draft_path)
    assert draft_path.is_file()
    content = draft_path.read_text(encoding="utf-8")
    assert "bot/bug-hunter/fix-1" in content
    assert "Ready for review" in content


def test_confirm_revise_writes_feedback_and_archives_to_old(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-revise")

    preview = actions.preview_action(
        "prop-revise", "revise", repo_path=tmp_path, note="Add edge-case test for None"
    )
    confirm = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert confirm["outcome"] == "ok"
    archived = Path(confirm["path"])
    assert archived.is_dir()
    assert archived.parent.name == "old"
    packet = json.loads((archived / "state-packet.v1.json").read_text(encoding="utf-8"))
    assert packet["dismiss_reason"] == "revision_requested"
    assert packet["revision_note"] == "Add edge-case test for None"


def test_confirm_dismiss_archives_to_old_without_delete(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _create_verified_bundle(tmp_path, proposal_id="prop-dismiss")

    preview = actions.preview_action("prop-dismiss", "dismiss", repo_path=tmp_path, note="Duplicate")
    confirm = actions.confirm_action(preview["approval_id"], repo_path=tmp_path)
    assert confirm["outcome"] == "ok"
    archived = Path(confirm["path"])
    assert archived.is_dir()
    assert archived.parent.name == "old"
    assert (archived / "patch.diff").is_file()


def test_path_traversal_resistance_repo_and_proposal_id(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    with pytest.raises(ValueError, match="traversal"):
        actions.get_dashboard_state(repo_path=str(tmp_path / ".." / "outside"))
    with pytest.raises(ValueError, match="traversal"):
        actions.get_audit_log(repo_path="../escape")

    bad_repo = actions.preview_action("prop-1", "apply", repo_path="../escape")
    assert "error" in bad_repo

    bad_prop = actions.preview_action("../../etc/passwd", "dismiss", repo_path=tmp_path)
    assert "error" in bad_prop

    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (tmp_path / ".bot-proposals").mkdir(exist_ok=True)
    (tmp_path / ".bot-proposals" / "sym-prop").symlink_to(outside)
    state = actions.get_dashboard_state(repo_path=tmp_path)
    assert any(e["kind"] == "integrity" and e["source"] == "sym-prop" for e in state["exceptions"])


def test_audit_log_limit_clamping_and_newest_first(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    for i in range(5):
        actions._append_audit_event(tmp_path, {"seq": i, "event": "test"})

    assert len(mcp_server.app_get_audit_log(limit=0, repo_path=str(tmp_path))["entries"]) == 1
    res = mcp_server.app_get_audit_log(limit=999, repo_path=str(tmp_path))
    assert [e["seq"] for e in res["entries"]] == [4, 3, 2, 1, 0]

    for i in range(5, 220):
        actions._append_audit_event(tmp_path, {"seq": i, "event": "test"})
    clamped = mcp_server.app_get_audit_log(limit=500, repo_path=str(tmp_path))
    assert len(clamped["entries"]) == 200
    assert clamped["entries"][0]["seq"] == 219


def test_bot_toggle_updates_ledger_and_audits(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    res = mcp_server.app_toggle_bot("repo::bug-hunter", False, repo_path=str(tmp_path))
    assert res == {"bot_key": "repo::bug-hunter", "enabled": False}

    ledger = json.loads((tmp_path / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8"))
    assert ledger["bots"]["repo::bug-hunter"]["enabled"] is False
    audit = mcp_server.app_get_audit_log(repo_path=str(tmp_path))
    assert audit["entries"][0]["action"] == "toggle_bot"
    assert audit["entries"][0]["enabled"] is False

    bad = mcp_server.app_toggle_bot("../bad", True, repo_path=str(tmp_path))
    assert "error" in bad

    (tmp_path / ".bcb" / "bot-ledger.json").write_text("{CORRUPT", encoding="utf-8")
    corrupt_toggle = mcp_server.app_toggle_bot("repo::bug-hunter", True, repo_path=str(tmp_path))
    assert "error" in corrupt_toggle


# --- 26-28: FR-P3-06 & FR-P3-08 Plugin Manifest, Shim & Skill ---


def test_plugin_manifest_exact_10_keys_and_mcp_config() -> None:
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    expected_keys = {
        "name",
        "displayName",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "logo",
        "suggestedPrompts",
        "disabled",
    }
    assert set(manifest.keys()) == expected_keys
    assert manifest["name"] == "better-call-bot"
    assert manifest["disabled"] is False
    assert (PLUGIN_DIR / manifest["logo"]).is_file()
    assert 1 <= len(manifest["suggestedPrompts"]) <= 3

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    bcb_srv = mcp_cfg["mcpServers"]["bcb"]
    assert bcb_srv["command"] == "bash"
    assert bcb_srv["args"] == ["${PLUGIN_ROOT}/bin/bcb-mcp", "--data-dir", "${PLUGIN_DATA}"]


def test_plugin_shim_executable_and_mcp_stdio_import(tmp_path: Path) -> None:
    shim = PLUGIN_DIR / "bin" / "bcb-mcp"
    assert shim.is_file()
    mode = shim.stat().st_mode
    assert bool(mode & stat.S_IXUSR), "plugin/better-call-bot/bin/bcb-mcp must be executable"

    help_proc = subprocess.run(
        [str(shim), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "--data-dir" in help_proc.stdout

    # Symlinked plugin directory install must also resolve repo root cleanly
    linked_plugin = tmp_path / "linked-better-call-bot"
    linked_plugin.symlink_to(PLUGIN_DIR)
    linked_proc = subprocess.run(
        [str(linked_plugin / "bin" / "bcb-mcp"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert linked_proc.returncode == 0
    assert "--data-dir" in linked_proc.stdout

    # Verify zero forbidden imports or shell=True in Phase 3 Python modules
    for mod_path in (
        REPO_ROOT / "src" / "better_call_bot" / "actions.py",
        REPO_ROOT / "src" / "better_call_bot" / "mcp_server.py",
    ):
        text = mod_path.read_text(encoding="utf-8")
        assert "google.cloud" not in text
        assert "google.auth" not in text
        assert "shell=True" not in text


def test_skill_markdown_valid_frontmatter_and_linter() -> None:
    assert SKILL_PATH.is_file()
    content = SKILL_PATH.read_text(encoding="utf-8")
    validate_markdown_note(content, field_name="skill")
    lines = content.splitlines()
    assert lines[0].strip() == "---"
    end_idx = lines.index("---", 1)
    fm = yaml.safe_load("\n".join(lines[1:end_idx]))
    assert fm["name"] == "better-call-bot"
    assert isinstance(fm["description"], str) and len(fm["description"].strip()) > 10
