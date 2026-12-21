"""Phase 13 (v1.8.0) verification suite: Departments, Parallel Squads, Model Delegation, Bot Factory & Opt-In Intelligence."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import tomllib
from typing import Any

import pytest

from better_call_bot import __version__, actions, cli, intelligence, mcp_server, spec, sprint
from better_call_bot.gates import stop_policy
from better_call_bot.linter import validate_markdown_note

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
UI_DIR = REPO_ROOT / "ui"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# Demo Repo\nPure 2D Canvas diorama arena.\n", encoding="utf-8")
    (repo / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)


def test_p13_complete_settles_readonly_and_terminal_complete_phase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P13-01 & FR-P13-02: sprint complete settles non-proposal bots to idle immediately and logs COMPLETE phase."""
    repo = tmp_path / "p13-settle"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    (repo / ".bots" / "project-manager.md").write_text(
        "---\nname: project-manager\nrole: custom\ndepartment: command\nmode: semi\nenabled: true\nversion: '1.1.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Coordinate sprint.\nallowed_tools: [read_file]\n---\nCoordinate sprint.\n",
        encoding="utf-8",
    )
    capsys.readouterr()

    # Run a multi-bot sprint: project-manager -> researcher -> planner -> builder -> auditor -> tester -> builder
    assert cli.main(["sprint", "init", "sp-18", "--repo", str(repo), "--goal", "Test v1.8 settlement", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "RESEARCH", "--to", "researcher", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "PLAN", "--to", "planner", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "TEST", "--to", "tester", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "handoff", "sp-18", "--repo", str(repo), "--phase", "SUBMIT", "--to", "builder", "--auto-stage", "--json"]) == 0
    capsys.readouterr()

    # Mark a separate bot STUCK and verify complete never clobbers STUCK
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    stuck_key = f"{repo.name}::security-hunter"
    stop_policy.record_ledger_run(
        ledger_path, stuck_key, trigger_hash="h1", tokens_used=5, status="STUCK", now=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    )
    stop_policy.record_bot_stage(ledger_path, stuck_key, stage="stuck", stage_note="Gate stuck")

    # Stage a verified pending proposal owned by builder
    pid = "builder-abc12345"
    p_bundle = repo / ".bot-proposals" / pid
    p_bundle.mkdir(parents=True, exist_ok=True)
    (p_bundle / "state-packet.v1.json").write_text(json.dumps({"bot_name": "builder"}), encoding="utf-8")

    assert cli.main(["sprint", "complete", "sp-18", "--repo", str(repo), "--proposal-id", pid, "--auto-stage", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    st = out["sprint_state"]
    assert st["status"] == "completed"
    assert st["proposal_id"] == pid
    assert st["active_bots"] == []
    assert st["history"][-1]["phase"] == "COMPLETE"
    assert st["history"][-2]["phase"] == "SUBMIT"

    led = json.loads(ledger_path.read_text(encoding="utf-8"))["bots"]
    for ro_bot in ("project-manager", "researcher", "planner", "auditor", "tester"):
        assert led[f"{repo.name}::{ro_bot}"]["stage"] == "idle", f"{ro_bot} must settle to idle immediately"
    assert led[f"{repo.name}::builder"]["stage"] == "ready", "builder owns pending proposal and stays on Ready Shelf"
    assert led[stuck_key]["stage"] == "stuck"
    assert led[stuck_key]["status"] == "STUCK"


def test_p13_department_validation_inference_and_readonly_guard(tmp_path: Path) -> None:
    """FR-P13-04: department auto-inference on legacy manifests and read-only guard on explicit research/audit."""
    assert spec.infer_department("project-manager", "custom") == "command"
    assert spec.infer_department("planner", "custom") == "command"
    assert spec.infer_department("memory-scout", "custom") == "research"
    assert spec.infer_department("researcher", "project_researcher") == "research"
    assert spec.infer_department("logic-auditor", "custom") == "audit"
    assert spec.infer_department("code-reviewer", "custom") == "audit"
    assert spec.infer_department("game-tester", "custom") == "audit"
    assert spec.infer_department("ui-designer", "custom") == "build"
    assert spec.infer_department("test-builder", "custom") == "build"

    bots_dir = tmp_path / ".bots"
    bots_dir.mkdir(parents=True)

    # Legacy manifest without department field auto-infers cleanly
    legacy = bots_dir / "logic-auditor.md"
    legacy.write_text(
        "---\nname: logic-auditor\nrole: custom\nmode: semi\nenabled: true\nversion: '1.0.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Audit invariants.\n"
        "allowed_tools: [read_file]\nforbidden_paths: [.git/]\n---\nAudit code.\n",
        encoding="utf-8",
    )
    loaded = spec.load_bot_spec(legacy, bots_dir)
    assert loaded.department == "audit"

    # Explicit audit department with write_worktree_file MUST fail closed
    bad_audit = bots_dir / "bad-auditor.md"
    bad_audit.write_text(
        "---\nname: bad-auditor\nrole: custom\ndepartment: audit\nmode: auto\nenabled: true\nversion: '1.0.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: local_http\nllm_endpoint: http://127.0.0.1:11434/v1/chat/completions\n"
        "goal: Should fail.\nallowed_tools: [read_file, write_worktree_file]\nforbidden_paths: [.git/]\n---\nNope.\n",
        encoding="utf-8",
    )
    with pytest.raises(spec.BotSpecError, match="read-only department"):
        spec.load_bot_spec(bad_audit, bots_dir)

    # Invalid department value MUST fail closed
    bad_dept = bots_dir / "bad-dept.md"
    bad_dept.write_text(
        "---\nname: bad-dept\nrole: custom\ndepartment: marketing\nmode: semi\nenabled: true\nversion: '1.0.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Should fail.\n"
        "allowed_tools: [read_file]\nforbidden_paths: [.git/]\n---\nNope.\n",
        encoding="utf-8",
    )
    with pytest.raises(spec.BotSpecError, match="Field 'department'"):
        spec.load_bot_spec(bad_dept, bots_dir)


def test_p13_sprint_v2_migration_fanout_and_checkin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P13-05 & FR-P13-06: v1->v2 migration, 3-way parallel fanout, ownership conflict lock, and checkin."""
    repo = tmp_path / "p13-squad"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    (repo / ".bots" / "project-manager.md").write_text(
        "---\nname: project-manager\nrole: custom\ndepartment: command\nmode: semi\nenabled: true\nversion: '1.1.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Coordinate sprint.\nallowed_tools: [read_file]\n---\nCoordinate sprint.\n",
        encoding="utf-8",
    )
    capsys.readouterr()

    # 1. Seed a legacy v1 sprint.json and verify load_sprint_state upgrades seamlessly to v2
    sp_path = repo / ".bcb" / "sprint.json"
    sp_path.write_text(
        json.dumps(
            {
                "version": 1,
                "sprint_id": "sp-legacy",
                "status": "completed",
                "goal": "Legacy sprint",
                "phase": "SUBMIT",
                "current_bot": "builder",
                "shared_worktree": None,
                "shared_branch": None,
                "audit_loop": 1,
                "max_audit_loops": 3,
                "started_at": "2026-12-06T09:00:00Z",
                "updated_at": "2026-12-06T09:10:00Z",
                "history": [],
            }
        ),
        encoding="utf-8",
    )
    migrated = sprint.load_sprint_state(repo)
    assert migrated is not None
    assert migrated["version"] == 2
    assert migrated["active_bots"] == []
    assert migrated["max_parallel"] == 3

    # 2. Init new sprint with max_parallel=3
    assert cli.main(["sprint", "init", "sp-par", "--repo", str(repo), "--goal", "Parallel squad test", "--max-parallel", "3", "--auto-stage", "--json"]) == 0
    capsys.readouterr()

    # 3. Exceeding max_parallel (4 bots > 3) MUST fail closed with exit 2
    rc_over = cli.main(
        ["sprint", "fanout", "sp-par", "--repo", str(repo), "--phase", "RESEARCH", "--department", "research", "--bots", "b1,b2,b3,b4", "--auto-stage", "--json"]
    )
    assert rc_over == 2
    assert json.loads(capsys.readouterr().err)["error"] == "parallel_cap_exceeded"

    # 4. Concurrent BUILD with OVERLAPPING owns[] MUST fail closed (exit 2) with 0 disk writes
    rc_conflict = cli.main(
        [
            "sprint", "fanout", "sp-par", "--repo", str(repo), "--phase", "BUILD", "--department", "build",
            "--bot-owns", "core-builder=src/**",
            "--bot-owns", "ui-builder=src/app.js",
            "--auto-stage", "--json",
        ]
    )
    assert rc_conflict == 2
    assert json.loads(capsys.readouterr().err)["error"] == "ownership_conflict"
    assert sprint.load_sprint_state(repo)["phase"] == "INIT"

    # 5. Concurrent BUILD with strictly DISJOINT owns[] succeeds and stages all 3 builders concurrently
    rc_ok = cli.main(
        [
            "sprint", "fanout", "sp-par", "--repo", str(repo), "--phase", "BUILD", "--department", "build",
            "--bot-owns", "core-builder=src/sim/**",
            "--bot-owns", "ui-builder=src/ui/**,*.html",
            "--bot-owns", "test-builder=tests/**",
            "--auto-stage", "--json",
        ]
    )
    assert rc_ok == 0
    fan_out = json.loads(capsys.readouterr().out)
    assert len(fan_out["sprint_state"]["active_bots"]) == 3
    assert fan_out["fanned_out"] == ["core-builder", "ui-builder", "test-builder"]
    assert len(fan_out["auto_staged"]["incoming_squad"]) == 3

    # Verify hostile glob bypasses are all rejected by check_ownership_disjoint
    for pat_a, pat_b in (
        ("src/a", "src/*/a"),
        ("src", "src/*.py"),
        ("src", "**/*.py"),
        ("src/a.py", "src/**/*.py"),
        ("foo", "**/foo"),
        ("src/a*/**", "src/ab"),
        ("src/App.py", "src/app.py"),
        ("src/dir/", "src/dir/*.py"),
        ("src/[ab].py", "src/[bc].py"),
        ("src/foo[12]/*.py", "src/foo[23]/*.py"),
        ("src/file_[12].ts", "src/file_[23].ts"),
    ):
        with pytest.raises(sprint.SprintError) as exc_info:
            sprint.check_ownership_disjoint({"b1": (pat_a,), "b2": (pat_b,)})
        assert exc_info.value.code == "ownership_conflict", f"Expected overlap for ({pat_a}, {pat_b})"

    for bad_pat in ("../etc/passwd", "/abs/path", "src//a.py", "src/./a.py", ".git/../x"):
        with pytest.raises(sprint.SprintError) as exc_info:
            sprint.check_ownership_disjoint({"b1": (bad_pat,), "b2": ("tests/**",)})
        assert exc_info.value.code == "invalid_ownership", f"Expected invalid_ownership for {bad_pat}"

    ledger = json.loads((repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8"))["bots"]
    for b_name in ("core-builder", "ui-builder", "test-builder"):
        assert ledger[f"{repo.name}::{b_name}"]["stage"] == "worktree"

    # 6. 3-way parallel /loop-audit squad fanout + individual checkin -> read-only auditors settle to idle
    assert cli.main(
        [
            "sprint", "fanout", "sp-par", "--repo", str(repo), "--phase", "AUDIT", "--department", "audit",
            "--bots", "logic-auditor,security-auditor,ux-qa-auditor", "--auto-stage", "--json",
        ]
    ) == 0
    capsys.readouterr()

    assert cli.main(["sprint", "checkin", "sp-par", "--repo", str(repo), "--bot", " security-auditor ", "--note", "0 security findings", "--auto-stage", "--json"]) == 0
    chk_out = json.loads(capsys.readouterr().out)
    assert chk_out["remaining_active_bots"] == ["logic-auditor", "ux-qa-auditor"]
    assert [s["bot"] for s in chk_out["sprint_state"]["active_bots"]] == ["logic-auditor", "ux-qa-auditor"]
    led2 = json.loads((repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8"))["bots"]
    assert led2[f"{repo.name}::security-auditor"]["stage"] == "idle"
    assert led2[f"{repo.name}::logic-auditor"]["stage"] == "scoring"

    # Check in remaining 2 bots; a duplicate checkin on the last bot MUST fail closed (exit 2)
    assert cli.main(["sprint", "checkin", "sp-par", "--repo", str(repo), "--bot", "logic-auditor", "--auto-stage", "--json"]) == 0
    assert cli.main(["sprint", "checkin", "sp-par", "--repo", str(repo), "--bot", "ux-qa-auditor", "--auto-stage", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "checkin", "sp-par", "--repo", str(repo), "--bot", "ux-qa-auditor", "--auto-stage", "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "bot_not_active"


def test_p13_default_model_delegation_and_bot_create(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P13-08 & FR-P13-10: Neon High for PM/Planner/Tester, Hydrogen High default for rest & Bot Factory."""
    assert spec.default_model_for_bot("project-manager") == "gemini-4-neon"
    assert spec.default_model_for_bot("planner") == "gemini-4-neon"
    assert spec.default_model_for_bot("tester") == "gemini-4-neon"
    assert spec.default_model_for_bot("game-tester") == "gemini-4-neon"
    assert spec.default_model_for_bot("builder") == "gemini-4-hydrogen"
    assert spec.default_model_for_bot("ui-designer") == "gemini-4-hydrogen"
    assert spec.default_model_for_bot("logic-auditor") == "gemini-4-hydrogen"
    assert spec.default_thinking_effort_for_bot("project-manager") == "high"
    assert spec.default_thinking_effort_for_bot("builder") == "high"

    repo = tmp_path / "p13-factory"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    (repo / ".bots" / "project-manager.md").write_text(
        "---\nname: project-manager\nrole: custom\ndepartment: command\nmode: semi\nenabled: true\nversion: '1.1.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Coordinate sprint.\nallowed_tools: [read_file]\n---\nCoordinate sprint.\n",
        encoding="utf-8",
    )
    capsys.readouterr()

    # 1. bcb bot create ui-designer defaults to gemini-4-hydrogen (thinking_effort: high) & build department
    assert cli.main(
        [
            "bot", "create", "ui-designer", "--repo", str(repo), "--department", "build",
            "--goal", "Craft clean HiDPI 2D vector interfaces.",
            "--instructions", "Keep layouts responsive with zero overlap.", "--json",
        ]
    ) == 0
    c1 = json.loads(capsys.readouterr().out)
    assert c1["model_name"] == "gemini-4-hydrogen"
    assert c1["thinking_effort"] == "high"
    assert c1["department"] == "build"
    loaded_ui = spec.load_bot_spec(repo / ".bots" / "ui-designer.md", repo / ".bots")
    assert loaded_ui.model_name == "gemini-4-hydrogen"
    assert loaded_ui.thinking_effort == "high"
    assert loaded_ui.department == "build"

    # 2. bcb bot create planner defaults to gemini-4-neon (thinking_effort: high) & command department
    assert cli.main(
        ["bot", "create", "planner", "--repo", str(repo), "--goal", "Write atomic sprint implementation plans.", "--json"]
    ) == 0
    c2 = json.loads(capsys.readouterr().out)
    assert c2["model_name"] == "gemini-4-neon"
    assert c2["thinking_effort"] == "high"
    assert c2["department"] == "command"

    # 3. Re-creating without --force fails closed; with --force archives prior to .bcb/spec-history/old/
    assert cli.main(["bot", "create", "ui-designer", "--repo", str(repo), "--goal", "Duplicate.", "--json"]) == 2
    capsys.readouterr()

    assert cli.main(["bot", "create", "ui-designer", "--repo", str(repo), "--goal", "Updated UI craft.", "--force", "--json"]) == 0
    c3 = json.loads(capsys.readouterr().out)
    assert c3["archived_path"] is not None
    assert Path(c3["archived_path"]).is_file()

    # 4. init_repo starter bots get delegated Hydrogen High + departments
    repo2 = tmp_path / "p13-init-repo"
    _init_git_repo(repo2)
    prev = mcp_server.app_preview_action(proposal_id="", action="init_repo", repo_path=str(repo2), payload={"include_starter_bots": True})
    assert "approval_id" in prev
    conf = mcp_server.app_confirm_action(prev["approval_id"], repo_path=str(repo2))
    assert conf["outcome"] == "ok"
    bug_spec = spec.load_bot_spec(repo2 / ".bots" / "bug-hunter.md", repo2 / ".bots")
    assert bug_spec.model_name == "gemini-4-hydrogen"
    assert bug_spec.thinking_effort == "high"
    assert bug_spec.department == "build"


def test_p13_decision_router_offline_mocked_and_fallback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P13-11: Opt-in gemini-decision-1 makes 0 HTTP calls when disabled, works on mocked 200, fails open on error."""
    calls: list[str] = []

    def _spy_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
        calls.append(url)
        return (
            200,
            {
                "answers": {
                    "department": {"type": "choice", "choice": "audit", "confidence": 0.96},
                    "parallel_recommended": {"type": "noul", "noul": 0.91},
                    "needs_ui_specialist": {"type": "noul", "noul": 0.1},
                },
                "usage": {"total_input_tokens": 120, "total_output_tokens": 0},
            },
        )

    # 1. Disabled by default -> 0 HTTP calls, local_fallback
    disabled_cfg = spec.DecisionIntelligenceConfig(enabled=False)
    r_off = intelligence.decide_action(kind="route", config=disabled_cfg, prompt="Audit security and XSS", http_post_fn=_spy_post)
    assert r_off["claim_boundary"] == "local_fallback"
    assert r_off["decision"]["department"] == "audit"
    assert calls == []

    # 2. Enabled -> calls official generativelanguage.googleapis.com endpoint & returns structured decision
    enabled_cfg = spec.DecisionIntelligenceConfig(enabled=True, visual_qa_enabled=True)
    r_on = intelligence.decide_action(kind="route", config=enabled_cfg, prompt="Run 3-way audit", http_post_fn=_spy_post)
    assert r_on["claim_boundary"] == "gemini_decision_1"
    assert r_on["decision"]["department"] == "audit"
    assert len(calls) == 1
    assert calls[0] == "https://generativelanguage.googleapis.com/v1beta/decisions"

    # 3. Upstream HTTP 500 -> fail open cleanly to local_fallback
    def _fail_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
        return (500, {"error": "overloaded"})

    r_err = intelligence.decide_action(
        kind="rank",
        config=enabled_cfg,
        proposals=[{"proposal_id": "p1", "q_score": 0.80}, {"proposal_id": "p2", "q_score": 0.95}],
        http_post_fn=_fail_post,
    )
    assert r_err["claim_boundary"] == "local_fallback"
    assert r_err["decision"]["ranking"][0]["proposal_id"] == "p2"

    # 4. Visual QA rejects non-image files (e.g. .env) cleanly via fallback & passes valid PNG on mocked 200
    fake_env = tmp_path / ".env"
    fake_env.write_text("SECRET=123\n", encoding="utf-8")
    r_bad_img = intelligence.decide_action(kind="visual", config=enabled_cfg, screenshot_path=fake_env, http_post_fn=_spy_post)
    assert r_bad_img["claim_boundary"] == "local_fallback"
    assert r_bad_img["fallback_reason"].startswith("invalid_screenshot")

    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

    def _visual_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
        calls.append(url)
        return (
            200,
            {
                "answers": {
                    "passed": {"type": "noul", "noul": 0.15},
                    "has_hud_overlap": {"type": "noul", "noul": 0.92},
                    "has_clipped_text": {"type": "noul", "noul": 0.1},
                    "has_blank_canvas": {"type": "noul", "noul": 0.05},
                },
                "usage": {"total_input_tokens": 400, "total_output_tokens": 0},
            },
        )

    r_vis = intelligence.decide_action(kind="visual", config=enabled_cfg, screenshot_path=png, http_post_fn=_visual_post)
    assert r_vis["claim_boundary"] == "gemini_decision_1"
    assert r_vis["decision"]["passed"] is False

    # Model path injection (`foo/bar`) MUST fail closed to local_fallback without calling HTTP
    bad_model_cfg = spec.DecisionIntelligenceConfig(enabled=True, model="foo/bar")
    calls_before = len(calls)
    r_bad_m = intelligence.decide_action(kind="route", config=bad_model_cfg, prompt="test", http_post_fn=_spy_post)
    assert r_bad_m["claim_boundary"] == "local_fallback"
    assert len(calls) == calls_before

    # 5. CLI bcb decide works out-of-the-box offline with 0 network calls
    repo = tmp_path / "p13-dec"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    (repo / ".bots" / "project-manager.md").write_text(
        "---\nname: project-manager\nrole: custom\ndepartment: command\nmode: semi\nenabled: true\nversion: '1.1.0'\n"
        "model_tier: tier_2_balanced\nllm_backend: ide\ngoal: Coordinate sprint.\nallowed_tools: [read_file]\n---\nCoordinate sprint.\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert cli.main(["decide", "--repo", str(repo), "--kind", "route", "--prompt", "Build a 2D canvas game", "--json"]) == 0
    dec_out = json.loads(capsys.readouterr().out)
    assert dec_out["ok"] is True
    assert dec_out["claim_boundary"] == "local_fallback"
    assert dec_out["decision"]["suggest_specialist"] == "ui-designer"

    # 6. Reject raw secret pasted into config.intelligence.decision.api_key_env
    cfg_path = repo / ".bcb" / "config.yaml"
    cfg_path.write_text(
        "version: 1\nintelligence:\n  decision:\n    enabled: true\n    api_key_env: AIzaSySecretKey12345\n",
        encoding="utf-8",
    )
    with pytest.raises(spec.BotSpecError, match="uppercase env-var name"):
        spec.load_repo_config(cfg_path, repo_root=repo)


def test_p13_cross_project_memory_redaction_vector_and_lexical_fallback(tmp_path: Path) -> None:
    """FR-P13-12: Opt-in gemini-embedding-2 redacts secrets, enforces 0600 perms, supports vector & offline lexical search."""
    repo_a = tmp_path / "alpha-game"
    repo_b = tmp_path / "beta-api"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)
    (repo_a / "README.md").write_text(
        "# Alpha Isometric Cutaway Game\nUses HiDPI 2D Canvas and sk-proj-SECRETTOKEN12345678901234567890.\n",
        encoding="utf-8",
    )
    (repo_b / "README.md").write_text("# Beta REST API\nFastAPI webhook authentication service.\n", encoding="utf-8")

    db_path = tmp_path / "memory-index.sqlite"

    # 1. Offline lexical indexing (enabled=False -> 0 HTTP calls)
    http_calls: list[str] = []

    def _mock_embed(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
        http_calls.append(url)
        txt = json.dumps(payload).lower()
        vec = [1.0, 0.0, 0.0, 0.0] if "isometric" in txt or "canvas" in txt else [0.0, 1.0, 0.0, 0.0]
        return (200, {"embedding": {"values": vec}})

    off_cfg = spec.MemoryIntelligenceConfig(enabled=False, index_path=str(db_path))
    idx_off = intelligence.index_workspace_memory([repo_a, repo_b], config=off_cfg, http_post_fn=_mock_embed)
    assert idx_off["mode"] == "lexical_only"
    assert idx_off["indexed_count"] == 2
    assert http_calls == []
    assert stat.S_IMODE(os.stat(db_path).st_mode) == 0o600

    # Secret MUST be redacted inside SQLite
    q_lex = intelligence.query_workspace_memory("isometric cutaway canvas", config=off_cfg, top_k=3)
    assert q_lex["mode"] == "lexical_fallback"
    assert q_lex["results"][0]["repo"] == "alpha-game"
    assert "SECRETTOKEN" not in q_lex["results"][0]["excerpt"]

    # 2. Opt-in vector indexing & cosine retrieval across both repos
    on_cfg = spec.MemoryIntelligenceConfig(enabled=True, dimensions=256, index_path=str(db_path))
    idx_on = intelligence.index_workspace_memory([repo_a, repo_b], config=on_cfg, http_post_fn=_mock_embed)
    assert idx_on["mode"] == "embedding"
    assert idx_on["embedded_count"] == 2

    q_vec = intelligence.query_workspace_memory("isometric canvas", config=on_cfg, top_k=2, http_post_fn=_mock_embed)
    assert q_vec["mode"] == "vector"
    assert q_vec["results"][0]["repo"] == "alpha-game"
    assert q_vec["results"][0]["score"] == 1.0


def test_p13_version_parity_bundle_cap_mcp_lock_and_skill_policy(tmp_path: Path) -> None:
    """FR-P13-13: 1.8.1 parity across all manifests, <= 480 KiB bundle, 7 MCP tools, 5 ui_state keys, clean SKILL.md."""
    assert __version__ == "1.10.0"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.10.0"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.10.0"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.10.0"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.10.0"

    assert STATIC_DASHBOARD.is_file()
    assert len(STATIC_DASHBOARD.read_bytes()) <= 491_520

    # 5-key ui_state lock
    ui_state = actions.load_ui_state(ui_state_path=tmp_path / "ui_state.json")
    assert set(ui_state.keys()) == {
        "selected_repo",
        "active_tab",
        "expanded_id",
        "filter_role",
        "workshop_theme",
    }

    # Exact 7-tool MCP lock (1 model-visible + 6 APP_ONLY)
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert len(tools) == 7
    model_visible = [t.name for t in tools if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]]
    assert model_visible == ["open_bcb_dashboard"]

    # Legacy auto-mode security-hunter preserves write_worktree_file on upsert_bot edits (Cycle 1 H1 regression)
    repo_sec = tmp_path / "legacy-sec"
    _init_git_repo(repo_sec)
    bots_dir = repo_sec / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    (bots_dir / "security-hunter.md").write_text(
        "---\nname: security-hunter\nrole: security_hunter\nmode: auto\nenabled: true\nversion: '1.0.0'\n"
        "model_tier: tier_3_deep\nllm_backend: local_http\nllm_endpoint: http://127.0.0.1:11434/v1/chat/completions\n"
        "goal: Fix security issues.\nallowed_tools: [read_file, write_worktree_file]\nforbidden_paths: [.git/]\n---\nFix safely.\n",
        encoding="utf-8",
    )
    prev = mcp_server.app_preview_action(
        proposal_id="", action="upsert_bot", repo_path=str(repo_sec), payload={"name": "security-hunter", "goal": "Updated goal."}
    )
    assert "approval_id" in prev
    conf = mcp_server.app_confirm_action(prev["approval_id"], repo_path=str(repo_sec))
    assert conf["outcome"] == "ok"
    reloaded_sec = spec.load_bot_spec(bots_dir / "security-hunter.md", bots_dir)
    assert "write_worktree_file" in reloaded_sec.allowed_tools

    # Repo-configured memory index_path traversal MUST fail closed (Cycle 1 C2 regression)
    cfg_bad = repo_sec / ".bcb" / "config.yaml"
    cfg_bad.parent.mkdir(parents=True, exist_ok=True)
    cfg_bad.write_text("version: 1\nintelligence:\n  memory:\n    enabled: false\n    index_path: ../../../tmp/evil.sqlite\n", encoding="utf-8")
    with pytest.raises(spec.BotSpecError, match="traversal|inside"):
        spec.load_repo_config(cfg_bad, repo_root=repo_sec)

    # Repo-local absolute index_path inside <repo>/.bcb/ MUST survive Workspace Settings preview/confirm (Cycle 2 M2 regression)
    local_idx = repo_sec / ".bcb" / "memory.sqlite"
    cfg_bad.write_text(
        f"version: 1\nintelligence:\n  memory:\n    enabled: false\n    index_path: {local_idx}\n",
        encoding="utf-8",
    )
    cfg_prev = mcp_server.app_preview_action(
        proposal_id="", action="update_repo_config", repo_path=str(repo_sec), payload={"min_oracle_score": 0.80}
    )
    assert "approval_id" in cfg_prev
    cfg_conf = mcp_server.app_confirm_action(cfg_prev["approval_id"], repo_path=str(repo_sec))
    assert cfg_conf["outcome"] == "ok"

    # SKILL.md prose hygiene (zero .gemini, zero MODEL_RE matches)
    for rel in ("skills/bcb/SKILL.md", "skills/better-call-bot/SKILL.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert ".gemini" not in text
        validate_markdown_note(text, field_name=rel)
