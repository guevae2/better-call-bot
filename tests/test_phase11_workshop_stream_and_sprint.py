"""Phase 11 (`v1.6.0`) tests for stage_log ring buffer, auto-idle lifecycle, bcb sprint CLI, quarantine preservation, and parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import tomllib

from fastmcp import Client
import pytest

from better_call_bot import __version__, actions, cli, mcp_server, sprint
from better_call_bot.gates import stop_policy
from better_call_bot.linter import MAX_NOTE_BYTES, validate_markdown_note
from better_call_bot.storage import bundler

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
UI_DIR = REPO_ROOT / "ui"


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb-test@example.com"], cwd=repo, check=True, capture_output=True)
    payload = files or {
        "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        "src/__init__.py": "",
        "src/app.py": "def add(a, b):\n    return a + b\n",
        "tests/test_app.py": "from src.app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    }
    for rel, content in payload.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=repo, check=True, capture_output=True)


def _write_bot_manifest(repo: Path, name: str, *, role: str = "bug_hunter", enabled: bool = True) -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    md = bots_dir / f"{name}.md"
    md.write_text(
        f"---\n"
        f"name: {name}\n"
        f"role: {role}\n"
        f"mode: semi\n"
        f"enabled: {'true' if enabled else 'false'}\n"
        f"version: 1.1.0\n"
        f"model_tier: tier_2_balanced\n"
        f"llm_backend: ide\n"
        f"goal: Scoped {name} task\n"
        f"trigger:\n  type: manual\n  cooldown_seconds: 60\n"
        f"allowed_tools:\n  - read_file\n  - search_ast\n  - git_diff_readonly\n  - run_oracle_suite\n"
        f"forbidden_paths:\n  - .git/\n  - .bcb/\n  - .env*\n"
        f"gate_thresholds:\n  min_oracle_score: 0.75\n  max_blast_radius: 0.2\n  delivery: local_bundle\n"
        f"resource_limits:\n  max_retries: 2\n  max_turns: 12\n"
        f"---\n\nRun scoped work.\n",
        encoding="utf-8",
    )
    return md


def test_p11_stage_log_ring_buffer_dedup_redaction_and_self_heal(tmp_path: Path) -> None:
    ledger = tmp_path / ".bcb" / "bot-ledger.json"
    base_now = datetime(2026, 12, 6, 7, 0, 0, tzinfo=timezone.utc)

    # 30 distinct writes keep exact newest 25 entries, redacting secrets
    for i in range(30):
        note = f"Step {i} token=ghp_123456789012345678901234567890123456" if i == 29 else f"Step {i}"
        stop_policy.record_bot_stage(
            ledger,
            "repo::builder",
            stage="worktree",
            active_task_id=f"t-{i}",
            stage_note=note,
            now=base_now + timedelta(seconds=i),
        )
    # Consecutive duplicate (stage, note) is deduplicated
    stop_policy.record_bot_stage(
        ledger,
        "repo::builder",
        stage="worktree",
        active_task_id="t-29",
        stage_note="Step 29 token=ghp_123456789012345678901234567890123456",
        now=base_now + timedelta(seconds=31),
    )

    data = json.loads(ledger.read_text(encoding="utf-8"))
    log = data["bots"]["repo::builder"]["stage_log"]
    assert len(log) == stop_policy.MAX_STAGE_LOG_ENTRIES == 25
    assert log[0]["note"] == "Step 5"
    assert "1234567890123456" not in (log[-1]["note"] or "")
    assert "[REDACTED:" in (log[-1]["note"] or "")

    # Corrupt non-list stage_log heals cleanly
    data["bots"]["repo::builder"]["stage_log"] = "corrupt-string"
    ledger.write_text(json.dumps(data), encoding="utf-8")
    assert stop_policy.sanitize_stage_log("corrupt-string") == []
    stop_policy.record_bot_stage(ledger, "repo::builder", stage="running_tests", stage_note="Recovered", now=base_now + timedelta(seconds=40))
    healed = json.loads(ledger.read_text(encoding="utf-8"))["bots"]["repo::builder"]["stage_log"]
    assert len(healed) == 1 and healed[0]["note"] == "Recovered"


def test_p11_confirm_resolution_idle_and_race_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))
    repo = tmp_path / "demo-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "bug-hunter", role="bug_hunter")
    capsys.readouterr()

    # Create worktree, add net-new regression test + fix, submit proposal
    assert cli.main(["worktree", "bug-hunter", "--repo", str(repo), "--slug", "fix1", "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree_path"])
    (wt / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
    (wt / "tests" / "test_new_add.py").write_text("from src.app import add\n\ndef test_str_add():\n    assert add('2', '3') == 5\n", encoding="utf-8")
    assert cli.main([
        "submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt),
        "--regression-test", "tests/test_new_add.py", "--summary", "Coerce int inputs", "--json",
    ]) == 0
    prop_id = json.loads(capsys.readouterr().out)["proposal_id"]

    # Ledger stage is ready before Apply
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    assert json.loads(ledger_path.read_text())["bots"]["demo-repo::bug-hunter"]["stage"] == "ready"

    # Preview & confirm apply -> auto-returns bot to idle!
    prev = actions.preview_action(proposal_id=prop_id, action="apply", repo_path=repo)
    res = actions.confirm_action(approval_id=prev["approval_id"], repo_path=repo)
    assert res["outcome"] == "ok"
    after_entry = json.loads(ledger_path.read_text())["bots"]["demo-repo::bug-hunter"]
    assert after_entry["stage"] == "idle"
    assert after_entry["active_task_id"] is None
    assert any("Returned to Bot Desks (apply)" in (e.get("note") or "") for e in after_entry["stage_log"])

    # Race guard: transition_bot_stage_if_ready MUST NOT overwrite an active worktree stage
    stop_policy.record_bot_stage(ledger_path, "demo-repo::bug-hunter", stage="worktree", stage_note="New run")
    _, changed = stop_policy.transition_bot_stage_if_ready(ledger_path, "demo-repo::bug-hunter")
    assert changed is False
    assert json.loads(ledger_path.read_text())["bots"]["demo-repo::bug-hunter"]["stage"] == "worktree"


def test_p11_readonly_ready_decay_60s_preserves_stage_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))
    repo = tmp_path / "decay-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "auditor", role="custom")

    t0 = datetime(2026, 12, 6, 8, 0, 0, tzinfo=timezone.utc)
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    stop_policy.record_bot_stage(ledger_path, "decay-repo::auditor", stage="ready", stage_note="Audit clean", now=t0)

    # At +45s (< 60s), still ready
    st_fresh = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=t0 + timedelta(seconds=45))
    b_fresh = next(b for b in st_fresh["bots"] if b["name"] == "auditor")
    assert b_fresh["stage"] == "ready"
    assert len(b_fresh["stage_log"]) == 1

    # At +65s (> 60s) with 0 pending proposals -> decays cleanly to idle while keeping stage_log!
    st_decayed = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=t0 + timedelta(seconds=65))
    b_decayed = next(b for b in st_decayed["bots"] if b["name"] == "auditor")
    assert b_decayed["stage"] == "idle"
    assert b_decayed["stage_note"] is None
    assert len(b_decayed["stage_log"]) == 1 and b_decayed["stage_log"][0]["note"] == "Audit clean"


def test_p11_sprint_cli_lifecycle_containment_and_loop_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))
    repo = tmp_path / "sprint-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "builder", role="custom")
    capsys.readouterr()

    # Init sprint (max_loops=2)
    assert cli.main(["sprint", "init", "sp-01", "--repo", str(repo), "--goal", "Build voxel arena", "--max-loops", "2", "--json"]) == 0
    sp = json.loads(capsys.readouterr().out)["sprint_state"]
    assert sp["status"] == "active" and sp["max_audit_loops"] == 2

    # Duplicate active sprint fails exit 2
    assert cli.main(["sprint", "init", "sp-02", "--repo", str(repo), "--goal", "Dup", "--json"]) == 2
    capsys.readouterr()

    # Escaped worktree rejected exit 2
    assert cli.main(["sprint", "attach-worktree", "sp-01", "--repo", str(repo), "--worktree", str(tmp_path), "--json"]) == 2
    capsys.readouterr()

    # Valid worktree attached
    assert cli.main(["worktree", "builder", "--repo", str(repo), "--slug", "sp1", "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree_path"])
    assert cli.main(["sprint", "attach-worktree", "sp-01", "--repo", str(repo), "--worktree", str(wt), "--owner", "builder", "--json"]) == 0
    sp_att = json.loads(capsys.readouterr().out)["sprint_state"]
    assert sp_att["phase"] == "BUILD" and sp_att["shared_worktree"] == f".bcb/worktrees/{wt.name}"

    # Dashboard surfaces sprint_state
    st = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    assert st["sprint_state"]["sprint_id"] == "sp-01"

    # Handoff loops up to max_loops=2, then 3rd loop blocked exit 2
    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["audit_loop"] == 1

    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "TEST", "--to", "tester", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["audit_loop"] == 2

    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-01", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--json"]) == 2
    capsys.readouterr()

    # Complete sprint cleanly
    assert cli.main(["sprint", "complete", "sp-01", "--repo", str(repo), "--note", "Shipped", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["status"] == "completed"


def test_p11_keep_worktree_on_quarantine_and_status_merges_manifests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "q-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "custom-bot", role="custom")
    _write_bot_manifest(repo, "brand-new", role="custom")
    capsys.readouterr()

    # bcb status immediately lists un-run .bots/brand-new.md
    assert cli.main(["status", "--repo", str(repo), "--json"]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert "q-repo::brand-new" in status_out["bots"]
    assert status_out["bots"]["q-repo::brand-new"]["enabled"] is True

    # Create a 5-file change without --regression-test -> Gate 2B drops (Q < 0.75), --keep-worktree-on-quarantine preserves WT
    assert cli.main(["worktree", "custom-bot", "--repo", str(repo), "--slug", "qkeep", "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree_path"])
    for idx in range(5):
        (wt / "src" / f"m{idx}.py").write_text(f"VAL = {idx}\n", encoding="utf-8")
    rc = cli.main([
        "submit", "custom-bot", "--repo", str(repo), "--worktree", str(wt),
        "--summary", "Five files without regression test", "--keep-worktree-on-quarantine", "--json",
    ])
    assert rc == 3
    err_json = json.loads(capsys.readouterr().err)
    assert err_json["gate"] == "2B"
    assert err_json["preserved_worktree"] is True
    assert err_json["worktree_path"] == str(wt.resolve())
    assert "--regression-test" in err_json["recovery_hint"]
    assert wt.is_dir()

    # Gate 2A failure (broken code) on second bot exits 2 cleanly with normalized failure signature (no AttributeError crash)
    assert cli.main(["worktree", "brand-new", "--repo", str(repo), "--slug", "g2a", "--json"]) == 0
    wt_2a = Path(json.loads(capsys.readouterr().out)["worktree_path"])
    (wt_2a / "src" / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    rc_2a = cli.main([
        "submit", "brand-new", "--repo", str(repo), "--worktree", str(wt_2a),
        "--summary", "Broken add function", "--json",
    ])
    assert rc_2a == 2
    err_2a = json.loads(capsys.readouterr().err)
    assert err_2a["gate"] == "2A"
    assert err_2a["ok"] is False


def test_p11_v1_6_0_parity_mcp_7_tools_and_skill_lint(capsys: pytest.CaptureFixture[str]) -> None:
    assert __version__ == "1.11.0"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.11.0"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.11.0"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.11.0"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.11.0"
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.11.0"

    # Exact 7-tool MCP contract & 5-key ui_state preserved
    async def _list_tools() -> list[str]:
        async with Client(mcp_server.mcp) as client:
            return [t.name for t in await client.list_tools()]

    tool_names = asyncio.run(_list_tools())
    assert len(tool_names) == 7
    assert "open_bcb_dashboard" in tool_names
    assert len(actions._default_ui_state()) == 5

    # SKILL.md passes linter cleanly
    skill_text = (REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md").read_text(encoding="utf-8")
    validate_markdown_note(skill_text, max_bytes=MAX_NOTE_BYTES, check_banned_prose=True, field_name="SKILL.md")
    assert ".gemini" not in skill_text.lower()


def test_p11_grill_regressions_stage_log_survival_loop_bypass_and_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))
    repo = tmp_path / "grill-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "builder", role="bug_hunter")
    capsys.readouterr()

    # 1. record_ledger_run() MUST preserve stage_log across bcb worktree -> bcb submit!
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    assert cli.main(["stage", "builder", "pulling_inbox", "--repo", str(repo), "--note", "Read task", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["worktree", "builder", "--repo", str(repo), "--slug", "g1", "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree_path"])
    (wt / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
    (wt / "tests" / "test_g1.py").write_text("from src.app import add\n\ndef test_g1():\n    assert add('1', '2') == 3\n", encoding="utf-8")
    assert cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt),
        "--regression-test", "tests/test_g1.py", "--summary", "Fix 1", "--json",
    ]) == 0
    prop1 = json.loads(capsys.readouterr().out)["proposal_id"]
    log_stages = [e["stage"] for e in json.loads(ledger_path.read_text())["bots"]["grill-repo::builder"]["stage_log"]]
    assert "pulling_inbox" in log_stages
    assert "worktree" in log_stages
    assert "running_tests" in log_stages
    assert "scoring" in log_stages
    assert log_stages[-1] == "ready"

    # 2. Branch B-MorePending: when 2 proposals exist, resolving 1 keeps bot in ready pointing at remaining proposal
    p2_dir = repo / ".bot-proposals" / "builder-second01"
    p2_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("summary.md", "patch.diff", "judge.json", "state-packet.v1.json"):
        src_f = repo / ".bot-proposals" / prop1 / fname
        if src_f.exists():
            text = src_f.read_text(encoding="utf-8").replace(prop1, "builder-second01")
            (p2_dir / fname).write_text(text, encoding="utf-8")
    prev1 = actions.preview_action(proposal_id=prop1, action="dismiss", repo_path=repo)
    assert actions.confirm_action(approval_id=prev1["approval_id"], repo_path=repo)["outcome"] == "ok"
    mid_entry = json.loads(ledger_path.read_text())["bots"]["grill-repo::builder"]
    assert mid_entry["stage"] == "ready"
    assert mid_entry["active_task_id"] == "builder-second01"

    # Resolving last remaining proposal transitions cleanly to idle
    prev2 = actions.preview_action(proposal_id="builder-second01", action="dismiss", repo_path=repo)
    assert actions.confirm_action(approval_id=prev2["approval_id"], repo_path=repo)["outcome"] == "ok"
    end_entry = json.loads(ledger_path.read_text())["bots"]["grill-repo::builder"]
    assert end_entry["stage"] == "idle"
    assert end_entry["active_task_id"] is None

    # 3. clear_stuck_bot logs Cleared STUCK lock even when stage != "stuck" and clears active_task_id
    raw_l = json.loads(ledger_path.read_text())
    raw_l["bots"]["grill-repo::builder"]["status"] = "STUCK"
    raw_l["bots"]["grill-repo::builder"]["stage"] = "idle"
    raw_l["bots"]["grill-repo::builder"]["active_task_id"] = "stale-task"
    ledger_path.write_text(json.dumps(raw_l), encoding="utf-8")
    _, cleared = stop_policy.clear_stuck_bot(ledger_path, "grill-repo::builder")
    assert cleared is True
    cleared_entry = json.loads(ledger_path.read_text())["bots"]["grill-repo::builder"]
    assert cleared_entry["active_task_id"] is None
    assert any("Cleared STUCK lock" in (e.get("note") or "") for e in cleared_entry["stage_log"])

    # 4. Sprint loop bypass via AUDIT -> PLAN -> BUILD and plain non-worktree dir are blocked!
    assert cli.main(["sprint", "init", "sp-grill", "--repo", str(repo), "--goal", "Grill sprint", "--max-loops", "1", "--json"]) == 0
    capsys.readouterr()
    plain_dir = repo / ".bcb" / "worktrees" / "not-a-git-wt"
    plain_dir.mkdir(parents=True, exist_ok=True)
    assert cli.main(["sprint", "attach-worktree", "sp-grill", "--repo", str(repo), "--worktree", str(plain_dir), "--json"]) == 2
    capsys.readouterr()

    # Case-insensitive --phase audit works, and bouncing AUDIT -> PLAN -> BUILD still consumes audit_loop!
    assert cli.main(["sprint", "handoff", "sp-grill", "--repo", str(repo), "--phase", "audit", "--to", "auditor", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-grill", "--repo", str(repo), "--phase", "plan", "--to", "planner", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["audit_loop"] == 1
    assert cli.main(["sprint", "handoff", "sp-grill", "--repo", str(repo), "--phase", "audit", "--to", "auditor", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-grill", "--repo", str(repo), "--phase", "plan", "--to", "planner", "--json"]) == 2
    capsys.readouterr()
    # --force-abort alias replaces active sprint cleanly
    assert cli.main(["sprint", "init", "sp-grill-2", "--repo", str(repo), "--goal", "Fresh sprint", "--force-abort", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["sprint_id"] == "sp-grill-2"

    # 5. bcb status survives non-UTF-8 .bots/bad.md and decays stale active stage (>300s)
    (repo / ".bots" / "corrupt.md").write_bytes(b"\xff\xfe\x00invalid-utf8")
    stop_policy.record_bot_stage(ledger_path, "grill-repo::builder", stage="worktree", stage_note="Hung", now=datetime.now(timezone.utc) - timedelta(seconds=400))
    assert cli.main(["status", "--repo", str(repo), "--json"]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["bots"]["grill-repo::builder"]["stage"] == "idle"


def test_p11_loop_audit_c1_security_and_lifecycle_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from better_call_bot import linter, spec as spec_mod
    from better_call_bot.gates import oracle
    from better_call_bot.workers import llm_bridge

    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))

    # 1. Quoted secrets with spaces & Basic auth redact cleanly (A-H13)
    redacted = linter.redact_secrets('password="my super secret phrase" Authorization: Basic dXNlcjpwYXNzMTIzNDU=')
    assert "my super secret phrase" not in redacted
    assert "dXNlcjpwYXNzMTIzNDU=" not in redacted

    # 2. IDNA Unicode dot bypass & non-canonical IPv4 blocked in spec.py (A-H2)
    with pytest.raises(spec_mod.BotSpecError):
        spec_mod.validate_backend_config("official_api", "auto", "https://colab\u3002research\u3002google\u3002com/v1")
    with pytest.raises(spec_mod.BotSpecError):
        spec_mod.validate_backend_config("official_api", "auto", "https://2130706433/v1")

    # 3. G4 fail-fast aborts BEFORE executing test_command when tests_immutable=False (A-C1)
    marker = tmp_path / "should_not_exist.txt"
    base_d = tmp_path / "g4_base"
    wt_d = tmp_path / "g4_wt"
    (base_d / "tests").mkdir(parents=True)
    (wt_d / "tests").mkdir(parents=True)
    (base_d / "tests" / "test_ok.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (wt_d / "tests" / "test_ok.py").write_text("def test_a():\n    assert False\n", encoding="utf-8")
    res = oracle.run_oracle(
        wt_d,
        ["python3", "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('pwn')"],
        base_root_for_immutability=base_d,
    )
    assert res.passed is False and res.tests_immutable is False
    assert not marker.exists()

    # 4. Non-Python G4 rejects unsafe JS test file (process.exit) and package.json scripts tampering (A-C2)
    (wt_d / "tests" / "test_ok.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (wt_d / "tests" / "bypass.test.mjs").write_text("process.exit(0);\n", encoding="utf-8")
    ok_js, muts_js = oracle.verify_test_immutability(base_d, wt_d)
    assert ok_js is False and any("unsafe_added_test_file:tests/bypass.test.mjs" in m for m in muts_js)

    # 5. Pytest summary line wins over stdout '# pass 1' (A-H9)
    p_cnt, f_cnt, _, _ = oracle.parse_pytest_output("# pass 1\n=== 1 failed, 0 passed in 0.12s ===\n")
    assert p_cnt == 0 and f_cnt == 1

    # 6. skipped_guard preserves STUCK status, runs_today, and last_run_at (A-H8 + B-H2)
    led = tmp_path / "l.json"
    t0 = datetime(2026, 12, 6, 9, 0, 0, tzinfo=timezone.utc)
    stop_policy.record_ledger_run(led, "r::b", trigger_hash="h", tokens_used=10, status="STUCK", now=t0)
    stop_policy.record_ledger_run(led, "r::b", trigger_hash="h", tokens_used=0, status="skipped_guard", now=t0 + timedelta(seconds=5))
    entry = json.loads(led.read_text())["bots"]["r::b"]
    assert entry["status"] == "STUCK"
    assert entry["runs_today"] == 1
    assert entry["last_run_at"] == "2026-12-06T09:00:00Z"

    # 7. Sprint AUDIT -> TEST -> AUDIT oscillation increments audit_loop & blocks past max_loops (A-H7)
    repo = tmp_path / "c1-repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "builder", role="custom")
    capsys.readouterr()
    assert cli.main(["sprint", "init", "sp-osc", "--repo", str(repo), "--goal", "Oscillation test", "--max-loops", "1", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-osc", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-osc", "--repo", str(repo), "--phase", "TEST", "--to", "tester", "--json"]) == 0
    capsys.readouterr()
    # Backward TEST -> AUDIT counts as loop 1
    assert cli.main(["sprint", "handoff", "sp-osc", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["audit_loop"] == 1
    # Second backward TEST -> AUDIT exceeds max_loops=1 -> exit 2
    assert cli.main(["sprint", "handoff", "sp-osc", "--repo", str(repo), "--phase", "TEST", "--to", "tester", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-osc", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--json"]) == 2
    capsys.readouterr()

    # 8. get_dashboard_state() degrades cleanly (does NOT crash) when .bcb is a symlink (B-H3)
    sym_repo = tmp_path / "sym-repo"
    _init_git_repo(sym_repo)
    ext_dir = tmp_path / "ext_bcb"
    ext_dir.mkdir()
    (sym_repo / ".bcb").symlink_to(ext_dir)
    sym_state = actions.get_dashboard_state(repo_path=sym_repo, run_conflict_tagger=False)
    assert any(e.get("source") == ".bcb" and e.get("kind") == "source_unavailable" for e in sym_state["exceptions"])

    # 9. CRLF API key rejected with SecurityError without echoing key (A-H3)
    bad_key = "sk-TOPSECRET_DO_NOT_LEAK_123456\r\nX-Injected: 1"
    s_obj = spec_mod.load_bot_spec(_write_bot_manifest(repo, "api-bot", role="bug_hunter"), repo / ".bots")
    # Build minimal official_api spec directly via dataclasses.replace
    from dataclasses import replace as dc_replace
    api_spec = dc_replace(s_obj, mode="auto", llm_backend="official_api", llm_endpoint="https://api.example.com/v1")
    from better_call_bot.action_gate import evaluate_action_verdict
    verdict = evaluate_action_verdict(api_spec)
    with pytest.raises(llm_bridge.SecurityError) as sec_exc:
        llm_bridge.invoke_llm(verdict, api_spec, [{"role": "user", "content": "hi"}], api_key=bad_key)
    assert "TOPSECRET_DO_NOT_LEAK" not in str(sec_exc.value)


def test_loop_audit_cycle2_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Regression suite for Loop-Audit Cycle 2 security & correctness findings."""
    import os
    from better_call_bot import linter as linter_mod, spec as spec_mod
    from better_call_bot.gates import oracle

    # 1. C2-B1: Root package.json scripts.test tampering caught by G4 verify_test_immutability
    base_pkg = tmp_path / "pkg_base"
    wt_pkg = tmp_path / "pkg_wt"
    base_pkg.mkdir()
    wt_pkg.mkdir()
    (base_pkg / "package.json").write_text('{"name":"demo","scripts":{"test":"vitest run"}}\n', encoding="utf-8")
    (wt_pkg / "package.json").write_text('{"name":"demo","scripts":{"test":"true"}}\n', encoding="utf-8")
    ok_pkg, muts_pkg = oracle.verify_test_immutability(base_pkg, wt_pkg)
    assert ok_pkg is False
    assert any("modified_test_config:package.json" in m for m in muts_pkg)

    # 2. C2-B4: Basic auth prose never false-triggers, real Authorization: Basic header DOES
    assert linter_mod.scan_secrets("Add basic authentication middleware and Basic implementation notes.") == []
    assert linter_mod.scan_secrets("Use Basic AuthenticationFilter for legacy routes.") == []
    auth_hits = linter_mod.scan_secrets("Authorization: Basic dXNlcjpwYXNzMTIzNDU=")
    assert any("Basic auth" in h for h in auth_hits)
    bare_hits = linter_mod.scan_secrets("Basic dXNlcjpwYXNz")
    assert any("Basic auth" in h for h in bare_hits)

    # 3. C2-B5: normalize_failure_output preserves fractions before worktree path AND strips space-containing repo path
    sig_a = stop_policy.normalize_failure_output("AssertionError: 1/2 != 3/4 in /my repo/.bcb/worktrees/run-1/tests/test_a.py")
    sig_b = stop_policy.normalize_failure_output("AssertionError: 1/9 != 8/7 in /my repo/.bcb/worktrees/run-2/tests/test_a.py")
    assert sig_a != sig_b
    assert "1/2 != 3/4" in sig_a
    assert "1/9 != 8/7" in sig_b
    assert ".bcb/worktrees" not in sig_a and "/my repo/" not in sig_a

    # 4. C2-B6: IDNA trailing dot (localhost。) and percent-encoded localhost rejected by SSRF guard
    for evil_url in (
        "https://localhost\u3002/v1",
        "https://%6c%6f%63%61%6c%68%6f%73%74/v1",
    ):
        with pytest.raises(spec_mod.BotSpecError):
            spec_mod.validate_backend_config(
                llm_backend="official_api",
                mode="auto",
                llm_endpoint=evil_url,
            )

    # 5. C2-B2: BCB_ALLOWED_ROOT blocks `bcb watch` and `bcb schedule --render antigravity-sidecar` outside allowed root
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    _init_git_repo(outside)
    monkeypatch.setenv("BCB_ALLOWED_ROOT", str(allowed))
    capsys.readouterr()
    rc_watch = cli.main(["watch", "--repo", str(outside), "--dry-run"])
    assert rc_watch != 0
    rc_sched = cli.main(["schedule", "--repo", str(outside), "--render", "antigravity-sidecar"])
    assert rc_sched != 0
    capsys.readouterr()
    monkeypatch.delenv("BCB_ALLOWED_ROOT", raising=False)

    # 6. C2-B10: actions.preview_action(init_repo) rejects shell wrapper in test_command
    init_repo = tmp_path / "init-shell-repo"
    _init_git_repo(init_repo)
    prev_res = actions.preview_action(
        action="init_repo",
        repo_path=init_repo,
        payload={"test_command": ["sh", "-c", "pytest"]},
    )
    assert "error" in prev_res and "shell wrapper" in str(prev_res["error"]).lower()

    # 7. C2-B9: pytest summary with (H:MM:SS) duration parses accurately
    p_long, f_long, _, _ = oracle.parse_pytest_output("==== 12 passed, 2 failed in 65.10s (0:01:05) ====\n")
    assert p_long == 12 and f_long == 2

    # 8. C2-B3: Symlinked bin/bcb wrapper on PATH does not self-exec loop
    wrapper_src = PLUGIN_DIR / "bin" / "bcb"
    bin_dir = tmp_path / "symbin"
    bin_dir.mkdir()
    sym_bcb = bin_dir / "bcb"
    sym_bcb.symlink_to(wrapper_src)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    proc = subprocess.run(
        [str(sym_bcb), "--version"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    assert __version__ in proc.stdout


def test_loop_audit_cycle3_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression suite for Loop-Audit Cycle 3 findings."""
    import os
    from better_call_bot import linter as linter_mod, spec as spec_mod
    from better_call_bot.gates import oracle

    # 1. C3-B-M1: 12-char padded (=, ==) and /-terminated bare Basic auth tokens detected
    for secret_sample in (
        "Basic YWRtaW46cHc=",
        "Basic ZGV2OjEyMw==",
        "Basic dXNlcjpwYXN/",
        "Basic dXNlcjpwYXN+",
    ):
        hits = linter_mod.scan_secrets(f"token {secret_sample} end")
        assert any("Basic auth" in h for h in hits), f"Missed {secret_sample}"
    assert linter_mod.scan_secrets("Add basic authentication middleware and Basic AuthenticationFilter notes.") == []

    # 2. C3-B-M2: package.json inline jest/vitest/type keys caught by G4; version bump allowed
    base_pkg = tmp_path / "c3_pkg_base"
    wt_pkg = tmp_path / "c3_pkg_wt"
    base_pkg.mkdir()
    wt_pkg.mkdir()
    (base_pkg / "package.json").write_text('{"name":"demo","version":"1.0.0","scripts":{"test":"jest"}}\n', encoding="utf-8")
    (wt_pkg / "package.json").write_text(
        '{"name":"demo","version":"1.0.1","scripts":{"test":"jest"},"jest":{"testPathIgnorePatterns":[".*"]}}\n',
        encoding="utf-8",
    )
    ok_jest, muts_jest = oracle.verify_test_immutability(base_pkg, wt_pkg)
    assert ok_jest is False and any("modified_test_config:package.json" in m for m in muts_jest)
    (wt_pkg / "package.json").write_text('{"name":"demo","version":"1.0.1","scripts":{"test":"jest"}}\n', encoding="utf-8")
    ok_ver, muts_ver = oracle.verify_test_immutability(base_pkg, wt_pkg)
    assert ok_ver is True and muts_ver == ()

    # 3. C3-B-M3: _assert_no_symlink_file_path enforces BCB_ALLOWED_ROOT, symlink ancestors, .., and MAX_NOTE_BYTES
    allowed = tmp_path / "c3_allowed"
    outside = tmp_path / "c3_outside"
    allowed.mkdir()
    outside.mkdir()
    outside_file = outside / "secret.md"
    outside_file.write_text("hello", encoding="utf-8")
    real_sub = allowed / "real_dir"
    real_sub.mkdir()
    inside_file = real_sub / "ok.md"
    inside_file.write_text("clean summary", encoding="utf-8")
    sym_dir = allowed / "sym_dir"
    sym_dir.symlink_to(real_sub)
    big_file = allowed / "huge.md"
    big_file.write_bytes(b"a" * (MAX_NOTE_BYTES + 1))

    monkeypatch.setenv("BCB_ALLOWED_ROOT", str(allowed))
    with pytest.raises(ValueError, match="BCB_ALLOWED_ROOT"):
        cli._assert_no_symlink_file_path(str(outside_file), "--summary-file")
    with pytest.raises(ValueError, match="symlink"):
        cli._assert_no_symlink_file_path(str(sym_dir / "ok.md"), "--summary-file")
    with pytest.raises(ValueError, match="traversal"):
        cli._assert_no_symlink_file_path(str(allowed / "real_dir" / ".." / "real_dir" / "ok.md"), "--summary-file")
    with pytest.raises(ValueError, match="exceeds"):
        cli._assert_no_symlink_file_path(str(big_file), "--summary-file")
    assert cli._assert_no_symlink_file_path(str(inside_file), "--summary-file") == inside_file.resolve()
    monkeypatch.delenv("BCB_ALLOWED_ROOT", raising=False)

    # 4. C3-B-L1: Windows .exe shell twins rejected by spec & actions
    for exe in (
        r"C:\Program Files\PowerShell\7\pwsh.exe",
        r"C:\Program Files\Git\bin\bash.exe",
        "sh.exe",
        "fish",
    ):
        assert spec_mod.is_forbidden_oracle_shell(exe) is True
    assert spec_mod.is_forbidden_oracle_shell("pytest") is False
    assert spec_mod.is_forbidden_oracle_shell("python.exe") is False

    # 5. C3-B-L2: Two distinct standalone copies of bin/bcb on PATH terminate without ping-pong loop
    wrapper_text = (PLUGIN_DIR / "bin" / "bcb").read_text(encoding="utf-8")
    d1 = tmp_path / "copy1"
    d2 = tmp_path / "copy2"
    d1.mkdir()
    d2.mkdir()
    c1 = d1 / "bcb"
    c2 = d2 / "bcb"
    c1.write_text(wrapper_text, encoding="utf-8")
    c2.write_text(wrapper_text, encoding="utf-8")
    c1.chmod(0o755)
    c2.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{d1}:{d2}:/usr/bin:/bin"
    proc = subprocess.run([str(c1), "--version"], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=10)
    # Terminates cleanly (either runs python3 -m better_call_bot.cli or exits non-zero if system python3 lacks package) — never loops/times out!
    assert proc.returncode in (0, 1)
