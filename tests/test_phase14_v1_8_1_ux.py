"""Phase 14 (v1.8.1) verification suite: 1-command team fanout & UI-safe Workspace Settings intelligence toggles."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import tomllib

from fastmcp import Client
import pytest

from better_call_bot import __version__, actions, cli, mcp_server, spec, sprint
from better_call_bot.linter import MAX_NOTE_BYTES, validate_markdown_note

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "ui"
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_p14_single_team_fanout_department_auto_select_and_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`bcb sprint fanout --department audit` selects enabled audit bots cleanly and still fails closed on empty/CONCURRENT BUILD."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    capsys.readouterr()

    for name, dept, goal, disabled in (
        ("project-manager", "command", "Coordinate sprint", False),
        ("logic-auditor", "audit", "Audit logic boundaries", False),
        ("security-auditor", "audit", "Audit input security", False),
        ("paused-auditor", "audit", "Disabled auditor", True),
        ("ui-builder", "build", "Build UI", False),
        ("sim-builder", "build", "Build sim", False),
    ):
        args = ["bot", "create", name, "--repo", str(repo), "--department", dept, "--goal", goal, "--json"]
        if disabled:
            args.append("--disabled")
        assert cli.main(args) == 0
        capsys.readouterr()

    assert cli.main([
        "sprint", "init", "sp-team-01", "--repo", str(repo),
        "--goal", "Audit workspace cleanly", "--owner", "project-manager", "--auto-stage", "--json",
    ]) == 0
    capsys.readouterr()

    # Unknown sprint ID must return sprint_not_active before empty_department_squad
    rc_missing = cli.main([
        "sprint", "fanout", "sp-missing-99", "--repo", str(repo),
        "--department", "research", "--json",
    ])
    assert rc_missing != 0
    assert json.loads(capsys.readouterr().err)["error"] == "sprint_not_active"

    # Pause one audit bot via .bcb/bot-ledger.json and verify --department audit skips it
    cli.main(["stage", "security-auditor", "idle", "--repo", str(repo)])
    capsys.readouterr()
    from better_call_bot.gates import stop_policy as sp_mod
    from better_call_bot.storage import locking as lk_mod

    ledger_p = repo / ".bcb" / "bot-ledger.json"
    lk_mod.update_json_locked(
        ledger_p,
        lambda st: {
            **st,
            "bots": {
                **st.get("bots", {}),
                f"{repo.name}::security-auditor": {
                    **st.get("bots", {}).get(f"{repo.name}::security-auditor", {}),
                    "enabled": False,
                    "status": "idle",
                },
            },
        },
        default_factory=lambda: {"version": 1, "bots": {}},
    )

    # 1-command audit team fanout (case-insensitive --department AUDIT, respects ledger disabled/STUCK)
    assert cli.main([
        "sprint", "fanout", "sp-team-01", "--repo", str(repo),
        "--department", "AUDIT", "--auto-stage", "--json",
    ]) == 0
    fan_out = json.loads(capsys.readouterr().out)
    assert fan_out["ok"] is True
    assert fan_out["sprint_state"]["phase"] == "AUDIT"
    assert fan_out["sprint_state"]["active_department"] == "audit"
    assert fan_out["fanned_out"] == ["logic-auditor"]

    # Concurrent BUILD without --bot-owns must still fail closed even via --department
    assert cli.main([
        "sprint", "fanout", "sp-team-01", "--repo", str(repo),
        "--department", "build", "--auto-stage", "--json",
    ]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "ownership_conflict"

    # Research team with zero enabled bots fails closed with exit code 2 + empty_department_squad
    assert cli.main([
        "sprint", "fanout", "sp-team-01", "--repo", str(repo),
        "--department", "research", "--json",
    ]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "empty_department_squad"


def test_p14_intelligence_ui_toggles_env_detection_and_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Workspace Settings UI toggles update `.bcb/config.yaml` cleanly, expose safe key booleans, and preserve exact 5-key `repo_config`."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    # Default state: disabled & key not detected
    monkeypatch.delenv("BCB_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    state_off = mcp_server.app_get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert set(state_off["repo_config"].keys()) == {
        "default_mode",
        "default_model",
        "default_thinking_effort",
        "min_oracle_score",
        "test_command",
        "lint_command",
        "model_tier_map",
        "handoff_mode",
        "max_diff_loc_per_submit",
        "max_changed_files_per_submit",
    }
    assert state_off["intelligence_config"]["decision_enabled"] is False
    assert state_off["intelligence_config"]["visual_qa_enabled"] is False
    assert state_off["intelligence_config"]["memory_enabled"] is False
    assert state_off["intelligence_config"]["decision_api_key_env"] == "BCB_GEMINI_API_KEY"
    assert state_off["intelligence_config"]["decision_api_key_detected"] is False
    assert state_off["intelligence_config"]["memory_api_key_detected"] is False

    # Export dummy test token in env (must never leak value into telemetry or YAML)
    fake_secret = "AIzaSy" + "DummyUnitTestToken1234567890"
    monkeypatch.setenv("BCB_GEMINI_API_KEY", fake_secret)

    # Hostile intelligence payloads must fail closed
    for bad in (
        {"intelligence": "yes"},
        {"intelligence": {"api_key": fake_secret}},
        {"intelligence": {"decision_enabled": "true"}},
        {"intelligence": {"memory_enabled": 1}},
    ):
        err = actions.preview_action("", "update_repo_config", repo_path=repo, payload=bad)
        assert "error" in err

    prev = mcp_server.app_preview_action(
        "",
        "update_repo_config",
        repo_path=str(repo),
        payload={
            "default_mode": "semi",
            "min_oracle_score": 0.75,
            "test_command": ["pytest", "-q"],
            "lint_command": [],
            "model_tier_map": {},
            "intelligence": {
                "decision_enabled": True,
                "visual_qa_enabled": True,
                "memory_enabled": True,
            },
        },
    )
    assert "approval_id" in prev
    conf = mcp_server.app_confirm_action(prev["approval_id"], repo_path=str(repo))
    assert conf["outcome"] == "ok"

    cfg_text = (repo / ".bcb" / "config.yaml").read_text(encoding="utf-8")
    assert fake_secret not in cfg_text

    loaded = spec.load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)
    assert loaded.intelligence.decision.enabled is True
    assert loaded.intelligence.decision.visual_qa_enabled is True
    assert loaded.intelligence.memory.enabled is True
    # Must NOT hijack shared cross-project index_path when omitted
    assert loaded.intelligence.memory.index_path is None

    state_on = mcp_server.app_get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert state_on["intelligence_config"]["decision_enabled"] is True
    assert state_on["intelligence_config"]["visual_qa_enabled"] is True
    assert state_on["intelligence_config"]["memory_enabled"] is True
    assert state_on["intelligence_config"]["decision_api_key_detected"] is True
    assert state_on["intelligence_config"]["memory_api_key_detected"] is True
    assert fake_secret not in json.dumps(state_on)


def test_p14_version_1_8_1_parity_bundle_mcp_lock_and_skills(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exact 1.9.0 parity, <= 480 KiB UI bundle, 7 MCP tools, 5 ui_state keys, and clean SKILL.md prose."""
    assert __version__ == "1.12.0"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.12.0"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.12.0"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.12.0"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.12.0"

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.12.0"

    assert STATIC_DASHBOARD.is_file()
    assert len(STATIC_DASHBOARD.read_bytes()) <= 491_520

    ui_state = actions.load_ui_state(ui_state_path=tmp_path / "ui_state.json")
    assert set(ui_state.keys()) == {
        "selected_repo",
        "active_tab",
        "expanded_id",
        "filter_role",
        "workshop_theme",
    }

    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert len(tools) == 7
    assert [t.name for t in tools if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]] == [
        "open_bcb_dashboard"
    ]

    for skill_path in (
        REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md",
        REPO_ROOT / "skills" / "bcb" / "SKILL.md",
    ):
        txt = skill_path.read_text(encoding="utf-8")
        assert ".gemini" not in txt
        assert len(txt.encode("utf-8")) <= MAX_NOTE_BYTES
        validate_markdown_note(txt, field_name=skill_path.name, check_banned_prose=True)
