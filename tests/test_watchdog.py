"""Phase 16 (v1.11.0) tests: 2-Layer Watchdog, Task Alignment Gate, and 1-Shot Auto-Rescue."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from better_call_bot import actions, cli, intelligence, orchestrator, sprint
from better_call_bot.gates import stop_policy, watchdog
from better_call_bot.linter import SECRET_PATTERNS
from better_call_bot.spec import (
    BotSpecError,
    DecisionIntelligenceConfig,
    WatchdogConfig,
    load_repo_config,
)
from better_call_bot.storage import locking, worktree


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "src").mkdir()
    (repo / "ui").mkdir()
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n', encoding="utf-8")
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "ui" / "style.css").write_text("body { color: #111; }\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(
        "from src.app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    (repo / ".bcb").mkdir()
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\ntest_command:\n  - pytest\n  - -q\nmin_oracle_score: 0.70\n",
        encoding="utf-8",
    )
    (repo / ".bots").mkdir()
    for name, dept, role in [
        ("builder", "build", "custom"),
        ("ui-designer", "build", "custom"),
        ("logic-auditor", "audit", "custom"),
        ("bug-hunter", "build", "bug_hunter"),
    ]:
        (repo / ".bots" / f"{name}.md").write_text(
            f"---\nname: {name}\nrole: {role}\ndepartment: {dept}\nmode: semi\nenabled: true\n"
            f'version: "1.0.0"\nmodel_tier: tier_2_balanced\nllm_backend: ide\n'
            f'goal: "Test {name}"\ntrigger:\n  type: manual\n  cooldown_seconds: 300\n'
            f"allowed_tools:\n  - read_file\n  - run_oracle_suite\n"
            f"forbidden_paths:\n  - .git/\n  - .bcb/\n---\nInstructions for {name}.\n",
            encoding="utf-8",
        )
    return repo


# ---- FR-18: WatchdogConfig YAML Schema & Range Validation ----

def test_watchdog_config_defaults_and_range_validation(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("version: 1\nmin_oracle_score: 0.75\n", encoding="utf-8")
    cfg = load_repo_config(cfg_path, repo_root=tmp_path)
    assert isinstance(cfg.watchdog, WatchdogConfig)
    assert cfg.watchdog.stage_stall_seconds == 900
    assert cfg.watchdog.max_changed_files_per_submit == 50
    assert cfg.watchdog.max_diff_loc_per_submit == 3000
    assert cfg.watchdog.alignment_min_confidence == pytest.approx(0.70)
    assert cfg.watchdog.auto_rescue_enabled is True

    # Valid custom watchdog block
    cfg_path.write_text(
        "version: 1\nwatchdog:\n  stage_stall_seconds: 120\n  max_changed_files_per_submit: 10\n"
        "  max_diff_loc_per_submit: 500\n  alignment_min_confidence: 0.80\n  auto_rescue_enabled: false\n",
        encoding="utf-8",
    )
    cfg2 = load_repo_config(cfg_path, repo_root=tmp_path)
    assert cfg2.watchdog.stage_stall_seconds == 120
    assert cfg2.watchdog.max_changed_files_per_submit == 10
    assert cfg2.watchdog.max_diff_loc_per_submit == 500
    assert cfg2.watchdog.alignment_min_confidence == pytest.approx(0.80)
    assert cfg2.watchdog.auto_rescue_enabled is False

    # Out-of-range values fail closed
    for bad_yaml in [
        "version: 1\nwatchdog:\n  stage_stall_seconds: 10\n",
        "version: 1\nwatchdog:\n  alignment_min_confidence: 1.5\n",
        "version: 1\nwatchdog:\n  max_changed_files_per_submit: 0\n",
        "version: 1\nwatchdog:\n  max_diff_loc_per_submit: 10\n",
        "version: 1\nwatchdog:\n  auto_rescue_enabled: 'yes'\n",
    ]:
        cfg_path.write_text(bad_yaml, encoding="utf-8")
        with pytest.raises(BotSpecError):
            load_repo_config(cfg_path, repo_root=tmp_path)


# ---- FR-08: Persistent sprint_owned_globs surviving AUDIT transitions ----

def test_sprint_owned_globs_persists_across_audit_transition(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    sprint.init_sprint(repo, "sp-own-1", goal="Build + audit", now=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc))
    sprint.fanout_sprint(
        repo,
        "sp-own-1",
        phase="BUILD",
        department="build",
        bots=["builder", "ui-designer"],
        bot_owns={"builder": ["src/**"], "ui-designer": ["ui/**"]},
    )
    st1 = sprint.load_sprint_state(repo)
    assert st1 is not None
    assert st1["sprint_owned_globs"] == {"builder": ["src/**"], "ui-designer": ["ui/**"]}

    # Transition to AUDIT overwrites active_bots, MUST preserve sprint_owned_globs!
    sprint.fanout_sprint(
        repo,
        "sp-own-1",
        phase="AUDIT",
        department="audit",
        bots=["logic-auditor"],
    )
    st2 = sprint.load_sprint_state(repo)
    assert st2 is not None
    assert st2["phase"] == "AUDIT"
    assert st2["sprint_owned_globs"] == {"builder": ["src/**"], "ui-designer": ["ui/**"]}


# ---- FR-09 & FR-10: Layer 1 Scope Fence, Read-Only Guard, Diff Churn, Streaming LOC & CLI ----

def test_watchdog_scope_fence_and_readonly_unit() -> None:
    ok_res = watchdog.check_scope_fence(
        ["src/app.py", "tests/test_new_feature.py"],
        ["src/**"],
        department="build",
        allow_new_test_files=True,
        new_test_files=["tests/test_new_feature.py"],
    )
    assert ok_res["ok"] is True

    bad_res = watchdog.check_scope_fence(
        ["src/app.py", "ui/style.css"],
        ["src/**"],
        department="build",
    )
    assert bad_res["ok"] is False
    assert bad_res["error"] == "scope_fence_violation"
    assert bad_res["offending_paths"] == ["ui/style.css"]

    ro_bad = watchdog.check_scope_fence(["src/app.py"], (), department="audit")
    assert ro_bad["ok"] is False
    assert ro_bad["gate"] == "watchdog_readonly"
    assert ro_bad["error"] == "readonly_violation"

    churn_bad = watchdog.check_diff_churn([f"file_{i}.py" for i in range(51)], 100, max_files=50, max_loc=3000)
    assert churn_bad["ok"] is False
    assert churn_bad["error"] == "diff_churn_exceeded"


def test_watchdog_cli_scope_readonly_churn_and_symlink_rejection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _init_sample_repo(tmp_path)
    wt = worktree.provision_worktree(repo, repo / ".bcb", "ide-wd-1", "custom", "builder")
    sprint.init_sprint(repo, "sp-wd-1", goal="Test watchdog")
    sprint.attach_sprint_worktree(repo, "sp-wd-1", wt.path, owner="builder")
    sprint.fanout_sprint(
        repo,
        "sp-wd-1",
        phase="BUILD",
        department="build",
        bots=["builder", "ui-designer"],
        bot_owns={"builder": ["src/**"], "ui-designer": ["ui/**"]},
    )

    # Pre-audit snapshot hash
    rc_snap = cli.main(["watchdog", "check", "--repo", str(repo), "--worktree", str(wt.path), "--snapshot-only", "--json"])
    assert rc_snap == 0
    snap_hash = json.loads(capsys.readouterr().out)["snapshot_hash"]
    assert len(snap_hash) == 64

    # Clean audit snapshot check passes
    rc_ro_ok = cli.main([
        "watchdog", "check", "--repo", str(repo), "--worktree", str(wt.path),
        "--department", "audit", "--since-snapshot", snap_hash, "--json",
    ])
    assert rc_ro_ok == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # In-scope multi-builder edits pass union check
    (wt.path / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n# ok\n", encoding="utf-8")
    (wt.path / "ui" / "style.css").write_text("body { color: #222; }\n", encoding="utf-8")
    rc_ok = cli.main([
        "watchdog", "check", "--sprint", "sp-wd-1", "--repo", str(repo),
        "--worktree", str(wt.path), "--department", "build", "--json",
    ])
    assert rc_ok == 0
    ok_data = json.loads(capsys.readouterr().out)
    assert ok_data["ok"] is True

    # Audit snapshot now detects mutation -> exit 2 readonly_violation
    rc_ro_bad = cli.main([
        "watchdog", "check", "--repo", str(repo), "--worktree", str(wt.path),
        "--department", "audit", "--since-snapshot", snap_hash, "--json",
    ])
    assert rc_ro_bad == 2
    assert json.loads(capsys.readouterr().err)["error"] == "readonly_violation"

    # Out-of-scope rogue file fails both watchdog check AND bcb submit with exit 2
    (wt.path / "rogue.txt").write_text("oops\n", encoding="utf-8")
    rc_bad = cli.main([
        "watchdog", "check", "--sprint", "sp-wd-1", "--repo", str(repo),
        "--worktree", str(wt.path), "--department", "build", "--json",
    ])
    assert rc_bad == 2
    bad_data = json.loads(capsys.readouterr().err)
    assert bad_data["error"] == "scope_fence_violation"
    assert "rogue.txt" in bad_data["offending_paths"]

    rc_sub_bad = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--summary", "Rogue edit", "--json",
    ])
    assert rc_sub_bad == 2
    sub_err = json.loads(capsys.readouterr().err)
    assert sub_err["error"] == "scope_fence_violation"

    # Symlink ancestor on --worktree MUST be rejected (NFR Section 6)
    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(wt.path.parent)
    sym_wt = sym_parent / wt.path.name
    rc_sym = cli.main(["watchdog", "check", "--repo", str(repo), "--worktree", str(sym_wt), "--json"])
    assert rc_sym == 2
    assert "symlink" in capsys.readouterr().err.lower()

    # Unknown --since-sha returns structured JSON + exit 2 (not traceback)
    rc_bad_sha = cli.main([
        "watchdog", "check", "--repo", str(repo), "--worktree", str(wt.path),
        "--since-sha", "deadbeefdeadbeef", "--json",
    ])
    assert rc_bad_sha == 2
    assert json.loads(capsys.readouterr().err)["ok"] is False

    # Binary untracked file is skipped cleanly by streaming LOC counter
    (wt.path / "rogue.txt").unlink()
    (wt.path / "src" / "blob.bin").write_bytes(b"\x00\x01\x02\n" * 200)
    loc = watchdog.compute_worktree_diff_loc(wt.path, _git(repo, "rev-parse", "HEAD"))
    assert loc < 20


# ---- FR-11: Stall Detection (Read-Only Dashboard vs --auto-trip-stuck) ----

def test_watchdog_stall_sweep_and_readonly_dashboard(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    bot_key = f"{repo.name}::builder"
    old_ts = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
    now_ts = old_ts + timedelta(seconds=1200)
    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="worktree",
        active_task_id="t-1",
        stage_note="Coding...",
        now=old_ts,
    )
    mtime_before = ledger_path.stat().st_mtime_ns
    raw_before = ledger_path.read_text(encoding="utf-8")

    # get_dashboard_state surfaces stale_stage_seconds read-only (0 disk writes)
    dash = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    assert ledger_path.read_text(encoding="utf-8") == raw_before
    assert ledger_path.stat().st_mtime_ns == mtime_before
    b_entry = next(b for b in dash["bots"] if b["name"] == "builder")
    assert b_entry["stale_stage_seconds"] is not None and b_entry["stale_stage_seconds"] >= 900

    # Sweep dry-run reports stalled without tripping STUCK
    res_dry = watchdog.sweep_stalled_bots(ledger_path, stall_seconds=900, auto_trip_stuck=False, now=now_ts)
    assert len(res_dry["stalled"]) == 1
    assert res_dry["tripped_stuck"] == []

    # Sweep with --auto-trip-stuck trips STUCK atomically
    res_trip = watchdog.sweep_stalled_bots(ledger_path, stall_seconds=900, auto_trip_stuck=True, now=now_ts)
    assert res_trip["tripped_stuck"] == [bot_key]
    ledger_after = locking.read_json_locked(ledger_path, default=dict)
    assert ledger_after["bots"][bot_key]["status"] == "STUCK"
    assert ledger_after["bots"][bot_key]["stage"] == "stuck"
    assert ledger_after["bots"][bot_key]["last_failure_sig"] == "watchdog_stall_timeout"


# ---- FR-12 & FR-13: Layer 2 Task Alignment Gate + Submit Exit Code 3 Bounce ----

def test_decide_action_align_live_redaction_and_fail_open() -> None:
    # Disabled -> fail open local_fallback ON_TRACK
    res_off = intelligence.decide_action(
        kind="align",
        config=DecisionIntelligenceConfig(enabled=False),
        prompt="Add watchdog",
        summary="Added watchdog",
    )
    assert res_off["ok"] is True
    assert res_off["claim_boundary"] == "local_fallback"
    assert res_off["decision"]["verdict"] == "ON_TRACK"

    # Live mocked Decisions API -> verifies secret redaction & 0-output-token choice/noul questions
    captured: dict[str, object] = {}

    def _mock_post(url: str, headers: dict[str, str], payload: dict[str, object], timeout: float):
        captured["url"] = url
        captured["payload"] = payload
        return 200, {
            "answers": {
                "alignment": {"choice": "SCOPE_DRIFT", "confidence": 0.88},
                "matches_goal": {"noul": 0.12},
            }
        }

    secret_val = "AIzaSyA1234567890abcdefghijklmnopqrstuvwx"
    res_live = intelligence.decide_action(
        kind="align",
        config=DecisionIntelligenceConfig(enabled=True, model="gemini-decision-1"),
        prompt=f"Implement workshop pods (leak={secret_val})",
        summary="Tweaked unrelated README only",
        files_touched=["README.md"],
        diff_stat=f"README.md | 2 +-\n# token={secret_val}",
        contract="Keep edits inside ui/src/workshop/**",
        http_post_fn=_mock_post,
    )
    assert res_live["claim_boundary"] == "gemini_decision_1"
    assert res_live["decision"]["verdict"] == "SCOPE_DRIFT"
    assert res_live["decision"]["confidence"] == pytest.approx(0.88)
    assert res_live["decision"]["matches_goal_prob"] == pytest.approx(0.12)
    payload_str = json.dumps(captured["payload"])
    assert secret_val not in payload_str
    assert "alignment" in captured["payload"]["questions"]
    assert "matches_goal" in captured["payload"]["questions"]


def test_submit_alignment_bounce_and_skip_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\ntest_command:\n  - pytest\n  - -q\nmin_oracle_score: 0.70\n"
        "intelligence:\n  decision:\n    enabled: true\nwatchdog:\n  alignment_min_confidence: 0.70\n",
        encoding="utf-8",
    )
    wt = worktree.provision_worktree(repo, repo / ".bcb", "ide-align-1", "custom", "builder")
    sprint.init_sprint(repo, "sp-align-1", goal="Implement add multiplier")
    sprint.attach_sprint_worktree(repo, "sp-align-1", wt.path, owner="builder")
    sprint.fanout_sprint(
        repo,
        "sp-align-1",
        phase="BUILD",
        department="build",
        bots=["builder"],
        bot_owns={"builder": ["src/**"]},
    )
    (wt.path / "src" / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef mul(a: int, b: int) -> int:\n    return a * b\n",
        encoding="utf-8",
    )
    (wt.path / "tests" / "test_mul.py").write_text(
        "from src.app import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        encoding="utf-8",
    )

    # High-confidence SCOPE_DRIFT bounces with exit 3 and preserves worktree
    monkeypatch.setattr(
        intelligence,
        "decide_action",
        lambda **kwargs: {
            "ok": True,
            "kind": "align",
            "claim_boundary": "gemini_decision_1",
            "decision": {"verdict": "SCOPE_DRIFT", "confidence": 0.85, "matches_goal_prob": 0.15},
        },
    )
    rc_bounce = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--regression-test", "tests/test_mul.py",
        "--summary", "Changed unrelated helper", "--json",
    ])
    assert rc_bounce == 3
    bounce_err = json.loads(capsys.readouterr().err)
    assert bounce_err["error"] == "task_alignment_rejected"
    assert bounce_err["verdict"] == "SCOPE_DRIFT"
    assert wt.path.is_dir()
    assert not list((repo / ".bot-proposals").glob("builder-*"))

    # --skip-alignment bypasses bounce, publishes proposal, and records alignment_check in state-packet.v1.json
    rc_skip = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--regression-test", "tests/test_mul.py",
        "--summary", "Added mul helper", "--skip-alignment", "--json",
    ])
    assert rc_skip == 0
    sub_out = json.loads(capsys.readouterr().out)
    pkt = json.loads((Path(sub_out["bundle_path"]) / "state-packet.v1.json").read_text(encoding="utf-8"))
    assert pkt["alignment_check"]["skipped_reason"] == "skip_alignment_flag"


# ---- FR-14, FR-15, FR-16: 1-Shot Auto-Rescue Ladder, Rendered Workflow AST & Ledger ----

def test_compute_rescue_escalation_all_three_rungs() -> None:
    bots = [
        {"bot": "builder", "role": "custom", "enabled": True},
        {"bot": "bug-hunter", "role": "bug_hunter", "enabled": True},
    ]
    # Rung 1: Effort bump within model ceiling (hydrogen mid -> high)
    r1 = orchestrator.compute_rescue_escalation(
        failing_bot="builder",
        base_model="gemini-4-hydrogen",
        effective_effort="mid",
        available_bots=bots,
    )
    assert r1["strategy"] == "effort_bump"
    assert r1["base_model"] == "gemini-4-hydrogen"
    assert r1["effective_effort"] == "high"
    assert r1["rescue_bot"] == "builder"

    # Rung 2: At ceiling on hydrogen (xhigh) -> upgrade to gemini-4-neon (xhigh)
    r2 = orchestrator.compute_rescue_escalation(
        failing_bot="builder",
        base_model="gemini-4-hydrogen",
        effective_effort="xhigh",
        available_bots=bots,
    )
    assert r2["strategy"] == "model_escalation"
    assert r2["base_model"] == "gemini-4-neon"
    assert r2["effective_effort"] == "xhigh"
    assert r2["workflow_model"] == "pro"

    # Rung 3a: Already at neon xhigh -> handoff to distinct enabled bug_hunter
    r3a = orchestrator.compute_rescue_escalation(
        failing_bot="builder",
        base_model="gemini-4-neon",
        effective_effort="xhigh",
        available_bots=bots,
    )
    assert r3a["strategy"] == "bug_hunter_handoff"
    assert r3a["rescue_bot"] == "bug-hunter"

    # Rung 3b: Already at neon xhigh without another bug_hunter -> fresh diagnostic retry
    r3b = orchestrator.compute_rescue_escalation(
        failing_bot="bug-hunter",
        base_model="gemini-4-neon",
        effective_effort="xhigh",
        available_bots=bots,
    )
    assert r3b["strategy"] == "diagnostic_retry"
    assert r3b["rescue_bot"] == "bug-hunter"


def test_rendered_workflow_ast_rescue_bounds_and_secret_parity(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    plan = orchestrator.plan_orchestration(
        repo,
        "Add multiply helper and polish UI",
        explicit_bot_owns={"builder": ["src/**"], "ui-designer": ["ui/**"]},
        auto_rescue=True,
    )
    assert plan["auto_rescue_enabled"] is True
    for w in plan["waves"][0]["workers"]:
        assert "rescue_plan" in w

    script = orchestrator.render_antigravity_workflow_script(plan)
    ast.parse(script)
    assert "MAX_AUTO_RESCUES_PER_BOT = 1" in script
    assert "AUTO_RESCUE_ENABLED = bool(PLAN.get(\"auto_rescue_enabled\", True))" in script
    # Full SECRET_PATTERNS parity from linter.py (github_pat_, AKIA, PRIVATE KEY, JWT)
    assert "github_pat_" in script
    assert "PRIVATE KEY" in script
    assert len(SECRET_PATTERNS) >= 15
    # Re-activates rescue worker in sprint.json via fanout before launching & preserves owner_bot for scope checks
    assert "Auto-rescue (1/1) for" in script
    assert "--since-snapshot" in script
    assert 'rescue_run["owner_bot"] = bot_name' in script
    assert 'run.get("owner_bot") or run["bot"]' in script

    # --no-auto-rescue disables rescue cleanly in plan
    plan_no_rescue = orchestrator.plan_orchestration(
        repo,
        "Add multiply helper",
        explicit_bot_owns={"builder": ["src/**"]},
        auto_rescue=False,
    )
    assert plan_no_rescue["auto_rescue_enabled"] is False


def test_ledger_rescue_attempted_lifecycle(tmp_path: Path) -> None:
    ledger_path = tmp_path / "bot-ledger.json"
    bot_key = "repo::builder"
    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="stuck",
        stage_note="Double failure after 1-shot rescue",
        rescue_attempted=True,
        failure_sig="auto_rescue_exhausted",
    )
    data = locking.read_json_locked(ledger_path, default=dict)
    assert data["bots"][bot_key]["status"] == "STUCK"
    assert data["bots"][bot_key]["rescue_attempted"] is True

    # clear_stuck_bot resets rescue_attempted to False
    _, cleared = stop_policy.clear_stuck_bot(ledger_path, bot_key)
    assert cleared is True
    data2 = locking.read_json_locked(ledger_path, default=dict)
    assert data2["bots"][bot_key]["status"] == "idle"
    assert data2["bots"][bot_key]["rescue_attempted"] is False


# ---- Cycle 1 Audit Hardening Regressions (Security F5 + Logic C1/H4/H5/M6/M8) ----

def test_symlink_rejection_submit_decide_and_contract_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    wt = worktree.provision_worktree(repo, repo / ".bcb", "ide-sym-1", "custom", "builder")
    sym_parent = tmp_path / "sym_wt_parent"
    sym_parent.symlink_to(wt.path.parent)
    sym_wt = sym_parent / wt.path.name

    # 1. bcb submit rejects symlink worktree ancestor
    rc_sub = cli.main(["submit", "builder", "--repo", str(repo), "--worktree", str(sym_wt), "--summary", "test", "--json"])
    assert rc_sub in (1, 2)
    assert "symlink" in capsys.readouterr().err.lower()

    # 2. bcb decide align rejects symlink worktree ancestor
    rc_dec_wt = cli.main([
        "decide", "align", "--repo", str(repo), "--goal", "g", "--summary", "s",
        "--worktree", str(sym_wt), "--json",
    ])
    assert rc_dec_wt in (1, 2)
    assert "symlink" in capsys.readouterr().err.lower()

    # 3. bcb decide align AND bcb submit reject symlink --contract-file
    real_contract = tmp_path / "real_contract.md"
    real_contract.write_text("Keep edits inside src/**\n", encoding="utf-8")
    sym_contract = tmp_path / "sym_contract.md"
    sym_contract.symlink_to(real_contract)

    rc_dec_c = cli.main([
        "decide", "align", "--repo", str(repo), "--goal", "g", "--summary", "s",
        "--contract-file", str(sym_contract), "--json",
    ])
    assert rc_dec_c in (1, 2)
    assert "symlink" in capsys.readouterr().err.lower()

    (wt.path / "src" / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef dbl(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )
    rc_sub_c = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--check-alignment", "--contract-file", str(sym_contract), "--summary", "s", "--json",
    ])
    assert rc_sub_c in (1, 2)
    assert "symlink" in capsys.readouterr().err.lower()


def test_contract_file_redacts_secret_spanning_4096_boundary(tmp_path: Path) -> None:
    secret_tok = "AIzaSyBoundary1234567890abcdefghijklmnop"
    # Place secret starting right at byte 4085 (after a space for word boundary) spanning across 4096 chars
    content = ("A" * 4084) + " " + secret_tok + " trailing"
    cf = tmp_path / "contract.md"
    cf.write_text(content, encoding="utf-8")
    res = cli._read_redacted_contract_file(str(cf))
    assert len(res) <= 4096
    assert "AIzaSyBoundary" not in res
    assert secret_tok not in res
    assert "[REDACTED" in res


def test_submit_diff_churn_exceeded_and_allow_large_diff_audit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\ntest_command:\n  - pytest\n  - -q\nmin_oracle_score: 0.70\n"
        "watchdog:\n  max_changed_files_per_submit: 1\n  max_diff_loc_per_submit: 100\n",
        encoding="utf-8",
    )
    wt = worktree.provision_worktree(repo, repo / ".bcb", "ide-churn-1", "custom", "builder")
    (wt.path / "src" / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef inc(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (wt.path / "tests" / "test_inc.py").write_text(
        "from src.app import inc\n\ndef test_inc():\n    assert inc(4) == 5\n",
        encoding="utf-8",
    )

    # Exceeding max_changed_files_per_submit=1 fails with exit 2
    rc_fail = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--regression-test", "tests/test_inc.py",
        "--summary", "Two files", "--json",
    ])
    assert rc_fail == 2
    err_data = json.loads(capsys.readouterr().err)
    assert err_data["error"] == "diff_churn_exceeded"

    # --allow-large-diff bypasses churn cap and writes an audit event in .bcb/audit.jsonl
    rc_ok = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--regression-test", "tests/test_inc.py",
        "--summary", "Two files justified", "--allow-large-diff", "--json",
    ])
    assert rc_ok == 0
    capsys.readouterr()
    audit_lines = (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in audit_lines if line.strip()]
    assert any(ev.get("action") == "submit_allow_large_diff" for ev in events)


def test_watchdog_sweep_cli_and_audit_secret_redaction(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    bot_key = f"{repo.name}::builder"
    old_ts = datetime.now(timezone.utc) - timedelta(seconds=2000)
    secret_val = "AIzaSyLeakTest1234567890abcdefghijklmnop"

    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="worktree",
        active_task_id=f"t-{secret_val}",
        stage_note="Stalled",
        now=old_ts,
    )
    # Non-vacuous last_failure_sig secret redaction check on a STUCK bot (stage="stuck" persists failure_sig)
    stuck_key = f"{repo.name}::ui-designer"
    stop_policy.record_bot_stage(
        ledger_path,
        stuck_key,
        stage="stuck",
        stage_note="Blocked",
        failure_sig=f"sig:{secret_val}",
        now=old_ts,
    )
    dash = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    ui_entry = next(b for b in dash["bots"] if b["name"] == "ui-designer")
    ui_sig = ui_entry.get("last_failure_sig") or ""
    assert ui_sig != ""
    assert secret_val not in ui_sig
    assert "[REDACTED:" in ui_sig
    stuck_exc = [e for e in dash["exceptions"] if e.get("source") == stuck_key]
    assert stuck_exc and secret_val not in stuck_exc[0]["detail"] and "[REDACTED:" in stuck_exc[0]["detail"]

    # CLI bcb watchdog sweep --auto-trip-stuck --json trips STUCK on stalled builder
    rc_swp = cli.main(["watchdog", "sweep", "--repo", str(repo), "--auto-trip-stuck", "--json"])
    assert rc_swp == 0
    swp_out = json.loads(capsys.readouterr().out)
    assert bot_key in swp_out["tripped_stuck"]

    # Recursive audit redaction strips secrets from nested event payloads
    actions._append_audit_event(repo, {"event": "test_nested", "nested": {"task_id": f"id-{secret_val}"}})
    raw_audit = (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8")
    assert secret_val not in raw_audit
    assert "[REDACTED:" in raw_audit


def test_decide_align_http_retry_fail_open_verdicts_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)

    # 1. Missing API key fails open to ON_TRACK local_fallback
    monkeypatch.delenv("BCB_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    res_no_key = intelligence.decide_action(
        kind="align",
        config=DecisionIntelligenceConfig(enabled=True, model="gemini-decision-1"),
        prompt="Goal",
        summary="Summary",
    )
    assert res_no_key["ok"] is True
    assert res_no_key["claim_boundary"] == "local_fallback"
    assert res_no_key["decision"]["verdict"] == "ON_TRACK"

    # 2. HTTP 500/429 retries and fails open gracefully
    attempts = {"n": 0}

    def _mock_fail(url: str, headers: dict[str, str], payload: dict[str, object], timeout: float):
        attempts["n"] += 1
        return 500, {"error": "server error"}

    monkeypatch.setattr(intelligence.time, "sleep", lambda _: None)
    res_500 = intelligence.decide_action(
        kind="align",
        config=DecisionIntelligenceConfig(enabled=True, model="gemini-decision-1"),
        prompt="Goal",
        summary="Summary",
        http_post_fn=_mock_fail,
    )
    assert attempts["n"] >= 2
    assert res_500["claim_boundary"] == "local_fallback"
    assert res_500["decision"]["verdict"] == "ON_TRACK"

    # 3. ON_TRACK and INCOMPLETE live verdicts
    for verdict in ("ON_TRACK", "INCOMPLETE"):
        res_v = intelligence.decide_action(
            kind="align",
            config=DecisionIntelligenceConfig(enabled=True, model="gemini-decision-1"),
            prompt="Goal",
            summary="Summary",
            http_post_fn=lambda *a, v=verdict: (
                200,
                {"answers": {"alignment": {"choice": v, "confidence": 0.91}, "matches_goal": {"noul": 0.9 if v == "ON_TRACK" else 0.2}}},
            ),
        )
        assert res_v["decision"]["verdict"] == verdict

    # 4. bcb decide align CLI offline path
    rc_cli = cli.main(["decide", "align", "--repo", str(repo), "--goal", "Fix bug", "--summary", "Fixed bug", "--json"])
    assert rc_cli == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["kind"] == "align"
    assert cli_out["decision"]["verdict"] == "ON_TRACK"


def test_submit_low_confidence_advisory_and_skip_alignment_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\ntest_command:\n  - pytest\n  - -q\nmin_oracle_score: 0.70\n"
        "intelligence:\n  decision:\n    enabled: true\nwatchdog:\n  alignment_min_confidence: 0.70\n",
        encoding="utf-8",
    )
    wt = worktree.provision_worktree(repo, repo / ".bcb", "ide-lowconf-1", "custom", "builder")
    (wt.path / "src" / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef sub(a: int, b: int) -> int:\n    return a - b\n",
        encoding="utf-8",
    )
    (wt.path / "tests" / "test_sub.py").write_text(
        "from src.app import sub\n\ndef test_sub():\n    assert sub(5, 2) == 3\n",
        encoding="utf-8",
    )

    # Low-confidence (0.55 < 0.70) SCOPE_DRIFT must NOT bounce (downgraded to advisory)
    monkeypatch.setattr(
        intelligence,
        "decide_action",
        lambda **kwargs: {
            "ok": True,
            "kind": "align",
            "claim_boundary": "gemini_decision_1",
            "decision": {"verdict": "SCOPE_DRIFT", "confidence": 0.55, "matches_goal_prob": 0.45},
        },
    )
    rc_adv = cli.main([
        "submit", "builder", "--repo", str(repo), "--worktree", str(wt.path),
        "--check-alignment", "--regression-test", "tests/test_sub.py",
        "--summary", "Added sub helper", "--json",
    ])
    assert rc_adv == 0
    adv_out = json.loads(capsys.readouterr().out)
    pkt = json.loads((Path(adv_out["bundle_path"]) / "state-packet.v1.json").read_text(encoding="utf-8"))
    assert pkt["alignment_check"]["verdict"] == "ON_TRACK"
    assert pkt["alignment_check"]["advisory_verdict"] == "SCOPE_DRIFT"

    # --skip-alignment records submit_skip_alignment audit event (use ui-designer to avoid builder cooldown)
    wt2 = worktree.provision_worktree(repo, repo / ".bcb", "ide-skip-1", "custom", "ui-designer")
    (wt2.path / "src" / "app.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\ndef div_int(a: int, b: int) -> int:\n    return a // b\n",
        encoding="utf-8",
    )
    (wt2.path / "tests" / "test_div.py").write_text(
        "from src.app import div_int\n\ndef test_div():\n    assert div_int(6, 2) == 3\n",
        encoding="utf-8",
    )
    rc_skip = cli.main([
        "submit", "ui-designer", "--repo", str(repo), "--worktree", str(wt2.path),
        "--regression-test", "tests/test_div.py",
        "--summary", "Added div_int helper", "--skip-alignment", "--json",
    ])
    assert rc_skip == 0
    capsys.readouterr()
    audit_events = [json.loads(ln) for ln in (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(ev.get("action") == "submit_skip_alignment" for ev in audit_events)


def test_snapshot_hash_ignores_bcb_pycache_and_catches_binary_and_staged_edits(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / "src" / "asset.bin").write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", "src/asset.bin")
    _git(repo, "commit", "-m", "add binary asset")

    h0 = watchdog.compute_worktree_snapshot_hash(repo)
    # Writing inside .bcb/ or __pycache__/ MUST NOT change snapshot hash
    (repo / ".bcb" / "ephemeral.log").write_text("noise\n", encoding="utf-8")
    (repo / "src" / "__pycache__").mkdir(exist_ok=True)
    (repo / "src" / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\x00pyc")
    h1 = watchdog.compute_worktree_snapshot_hash(repo)
    assert h1 == h0

    # Mutating a tracked binary file MUST change snapshot hash
    (repo / "src" / "asset.bin").write_bytes(b"\x00\x01\x02\x99")
    h2 = watchdog.compute_worktree_snapshot_hash(repo)
    assert h2 != h0

    # Staging a change (even if reverted in working tree) MUST change snapshot hash
    _git(repo, "add", "src/asset.bin")
    (repo / "src" / "asset.bin").write_bytes(b"\x00\x01\x02\x03")
    h3 = watchdog.compute_worktree_snapshot_hash(repo)
    assert h3 != h0


def test_fanout_rejects_extra_bot_owns_and_conftest_not_exempt(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    sprint.init_sprint(repo, "sp-strict-1", goal="Strict ownership")
    with pytest.raises(sprint.SprintError) as exc_info:
        sprint.fanout_sprint(
            repo,
            "sp-strict-1",
            phase="BUILD",
            department="build",
            bots=["builder"],
            bot_owns={"builder": ["src/**"], "rogue-bot": ["ui/**"]},
        )
    assert exc_info.value.code == "invalid_ownership"

    # tests/conftest.py MUST NOT be exempted as a named test file by allow_new_test_files
    assert watchdog.is_named_test_file_path("tests/conftest.py") is False
    assert watchdog.is_named_test_file_path("tests/test_valid.py") is True
    res = watchdog.check_scope_fence(
        ["src/app.py", "tests/conftest.py"],
        ["src/**"],
        department="build",
        allow_new_test_files=True,
        new_test_files=["tests/conftest.py"],
    )
    assert res["ok"] is False
    assert "tests/conftest.py" in res["offending_paths"]


# ---- Live Sandbox Field-Test Bug Fixes (v1.11.0+ Hardening) ----

def test_orchestrator_preserves_long_goal_and_redacts_secrets(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    secret_tok = "AIzaSyLongGoalSecret1234567890abcdefghijk"
    long_goal = (
        "Build self-contained 3D shelter showcase with drag-to-orbit camera, pet selector, "
        + ("requirement-detail " * 60)
        + f"FINAL_MARKER_DAY_DUSK_TOGGLE token={secret_tok}"
    )
    assert len(long_goal) > 1000
    assert len(long_goal) < 4000

    res = orchestrator.activate_orchestration(
        repo,
        long_goal,
        sprint_id="sp-long-goal",
        explicit_bot_owns={"builder": ["src/**"]},
        auto_stage=True,
    )
    assert "FINAL_MARKER_DAY_DUSK_TOGGLE" in res["goal"]
    assert secret_tok not in res["goal"]
    assert "[REDACTED:" in res["goal"]
    assert "FINAL_MARKER_DAY_DUSK_TOGGLE" in res["waves"][0]["workers"][0]["worker_prompt"]

    loaded = sprint.load_sprint_state(repo)
    assert loaded is not None
    assert "FINAL_MARKER_DAY_DUSK_TOGGLE" in loaded["goal"]
    assert secret_tok not in loaded["goal"]
    assert len(loaded["history"][0]["note"]) <= 140

    # Also verify non-truncated <= 4000-char boundary & over-4000-char safe clipping
    over_goal = "G" * 4050
    plan_over = orchestrator.plan_orchestration(repo, over_goal, explicit_bot_owns={"builder": ["src/**"]})
    assert len(plan_over["goal"]) == 4000
    assert plan_over["goal"].endswith("...")

    # Control characters & newlines are converted to spaces (never glued!) so secret word boundaries stay intact
    raw_ctrl = "Line one\nLine two\t" + "x" * 300 + "\x07 END_CTRL"
    plan_ctrl = orchestrator.plan_orchestration(repo, raw_ctrl, explicit_bot_owns={"builder": ["src/**"]})
    assert "Line one Line two" in plan_ctrl["goal"]
    assert "END_CTRL" in plan_ctrl["goal"]
    assert "\n" not in plan_ctrl["goal"]
    assert "\x07" not in plan_ctrl["goal"]

    # Direct sprint._sanitize_sprint_record test: \t/\n/\r/\x00/\x0b/\x0c/\x1b[31m/\x7f become spaces so \b secret redaction catches tokens
    san = sprint._sanitize_sprint_record({
        "version": 2,
        "sprint_id": "sp-san-1",
        "status": "active",
        "goal": f"Fix\tlogin\n{secret_tok}\r\nDone\x07!",
        "phase": "INIT",
        "current_bot": "builder",
        "audit_loop": 0,
        "max_audit_loops": 2,
    })
    assert san is not None
    assert "Fix login " in san["goal"]
    assert secret_tok not in san["goal"]
    assert "[REDACTED:" in san["goal"]
    assert "\x07" not in san["goal"]

    # Token-gluing control chars and ANSI CSI escapes MUST NOT bypass \b secret redaction in any sanitizer
    for payload in (
        f"prefix\x00{secret_tok}",
        "prefix\x0bpassword=supersecret123",
        f"prefix\x0c{secret_tok}",
        f"foo\x1b[31m{secret_tok}\x0bbar",
        f"prefix\x7f{secret_tok}",
    ):
        cleaned_orch = orchestrator._sanitize_single_line(payload, max_len=400)
        assert secret_tok not in cleaned_orch and "supersecret123" not in cleaned_orch
        assert "[REDACTED" in cleaned_orch
        san_p = sprint._sanitize_sprint_record({
            "version": 2, "sprint_id": "sp-san-2", "status": "active",
            "goal": payload, "phase": "INIT", "current_bot": "builder",
            "audit_loop": 0, "max_audit_loops": 2,
        })
        assert san_p is not None and secret_tok not in san_p["goal"] and "supersecret123" not in san_p["goal"]
        assert "[REDACTED" in san_p["goal"]

    # sprint._clean_single_line clips safely without slicing [REDACTED:...] and normalizes control/ANSI chars
    cl_edge = sprint._clean_single_line("x" * 3990 + f" {secret_tok}", max_len=4000)
    assert cl_edge is not None and len(cl_edge) <= 4000 and "[REDAC" not in cl_edge and secret_tok not in cl_edge
    cl_ctrl = sprint._clean_single_line(f"abc\x07\x0b\x1b[31m{secret_tok}\tghi", max_len=4000)
    assert cl_ctrl is not None and "\x07" not in cl_ctrl and "\x1b" not in cl_ctrl and "\t" not in cl_ctrl
    assert secret_tok not in cl_ctrl and "[REDACTED" in cl_ctrl

    # bcb sprint init --auto-stage handles 1000+ char goal without failing stage_note cap and persists cleanly
    rc_init = cli.main(["sprint", "init", "sp-cli-long", "--repo", str(repo), "--goal", long_goal, "--force-abort", "--auto-stage", "--json"])
    assert rc_init == 0
    cli_loaded = sprint.load_sprint_state(repo)
    assert cli_loaded is not None and "FINAL_MARKER_DAY_DUSK_TOGGLE" in cli_loaded["goal"]
    assert secret_tok not in cli_loaded["goal"]


def test_orchestrator_propagates_thinking_effort_to_worker_and_model_mapping(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / ".bots" / "builder.md").write_text(
        "---\nname: builder\nrole: custom\ndepartment: build\nmode: semi\nenabled: true\n"
        'version: "1.0.0"\nmodel_tier: tier_2_balanced\nmodel_name: gemini-4-hydrogen\n'
        'thinking_effort: high\nllm_backend: ide\ngoal: "Build high"\n'
        "trigger:\n  type: manual\n  cooldown_seconds: 60\n"
        "allowed_tools:\n  - read_file\nforbidden_paths:\n  - .git/\n---\nHigh effort builder.\n",
        encoding="utf-8",
    )
    (repo / ".bots" / "ui-designer.md").write_text(
        "---\nname: ui-designer\nrole: custom\ndepartment: build\nmode: semi\nenabled: true\n"
        'version: "1.0.0"\nmodel_tier: tier_3_deep\nmodel_name: gemini-4-neon\n'
        'thinking_effort: xhigh\nllm_backend: ide\ngoal: "Design xhigh"\n'
        "trigger:\n  type: manual\n  cooldown_seconds: 60\n"
        "allowed_tools:\n  - read_file\nforbidden_paths:\n  - .git/\n---\nXHigh designer.\n",
        encoding="utf-8",
    )
    (repo / ".bots" / "bug-hunter.md").write_text(
        "---\nname: bug-hunter\nrole: bug_hunter\ndepartment: build\nmode: semi\nenabled: true\n"
        'version: "1.0.0"\nmodel_tier: tier_1_local\nmodel_name: gemini-4-hydrogen\n'
        'thinking_effort: low\nllm_backend: ide\ngoal: "Low hunter"\n'
        "trigger:\n  type: manual\n  cooldown_seconds: 60\n"
        "allowed_tools:\n  - read_file\nforbidden_paths:\n  - .git/\n---\nLow hunter.\n",
        encoding="utf-8",
    )
    (repo / "helpers").mkdir(exist_ok=True)
    (repo / "helpers" / "util.py").write_text("X = 1\n", encoding="utf-8")
    plan = orchestrator.plan_orchestration(
        repo,
        "Test thinking effort propagation",
        explicit_bot_owns={"builder": ["src/**"], "ui-designer": ["ui/**"], "bug-hunter": ["helpers/**"]},
    )
    by_bot = {w["bot"]: w for w in plan["waves"][0]["workers"]}
    assert by_bot["builder"]["thinking_effort"] == "high"
    assert by_bot["builder"]["effective_effort"] == "high"
    assert by_bot["builder"]["antigravity_subagent_model"] == "Gemini Hydrogen (High)"

    assert by_bot["ui-designer"]["thinking_effort"] == "xhigh"
    assert by_bot["ui-designer"]["effective_effort"] == "xhigh"
    assert by_bot["ui-designer"]["antigravity_subagent_model"] == "Gemini Neon (XHigh)"
    assert by_bot["ui-designer"]["antigravity_workflow_model"] == "pro"

    assert by_bot["bug-hunter"]["thinking_effort"] == "low"
    assert by_bot["bug-hunter"]["antigravity_subagent_model"] == "Gemini Hydrogen (Low)"

    # Clamped effort flag (argon ceiling=high with xhigh requested -> clamped=True, effective=high)
    (repo / ".bots" / "bug-hunter.md").write_text(
        "---\nname: bug-hunter\nrole: bug_hunter\ndepartment: build\nmode: semi\nenabled: true\n"
        'version: "1.0.0"\nmodel_tier: tier_2_balanced\nmodel_name: gemini-4-argon\n'
        'thinking_effort: xhigh\nllm_backend: ide\ngoal: "Clamped hunter"\n'
        "trigger:\n  type: manual\n  cooldown_seconds: 60\n"
        "allowed_tools:\n  - read_file\nforbidden_paths:\n  - .git/\n---\nClamped.\n",
        encoding="utf-8",
    )
    plan2 = orchestrator.plan_orchestration(
        repo,
        "Test clamped effort",
        explicit_bot_owns={"bug-hunter": ["helpers/**"]},
    )
    bh2 = plan2["waves"][0]["workers"][0]
    assert bh2["requested_effort"] == "xhigh"
    assert bh2["effective_effort"] == "high"
    assert bh2["clamped"] is True


def test_format_fix_findings_keeps_all_15_findings_sorted_and_redacted(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    plan = orchestrator.plan_orchestration(
        repo,
        "Format fix findings test",
        explicit_bot_owns={"builder": ["src/**"], "ui-designer": ["ui/**"]},
    )
    script = orchestrator.render_antigravity_workflow_script(plan)
    assert 'FINDINGS_MAX_CHARS = int(HANDOFF_CFG.get("findings_max_chars") or 12000)' in script
    assert 'RESCUE_FINDINGS_MAX_CHARS = int(HANDOFF_CFG.get("rescue_findings_max_chars") or 8000)' in script
    assert 'RESCUE_EXTRA_MAX_CHARS = int(HANDOFF_CFG.get("rescue_extra_max_chars") or 8500)' in script
    assert "_format_fix_findings(pair[1], max_chars=FINDINGS_MAX_CHARS)" in script
    assert "_format_fix_findings(builder_fixes[fb_name][1], max_chars=RESCUE_FINDINGS_MAX_CHARS)" in script
    assert "max_extra_chars=RESCUE_EXTRA_MAX_CHARS" in script
    assert 'report["cleanup_hint"]' in script
    assert '"--rescue-attempted"' in script
    assert "stage_target = rescue_bot" in script

    tree = ast.parse(script)
    keep = [
        node for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("_SECRET_PATTERNS", "_SEV_RANK", "_ANSI_CSI_RE") for t in node.targets))
        or (isinstance(node, ast.FunctionDef) and node.name in ("_strip_rel", "_has_traversal_segment", "_normalize_finding_path", "_dedup_file_key", "_normalize_and_dedup_findings", "_redact_text", "_redact_obj", "_clip_no_split_tag", "_clip_utf8_bytes_no_split_tag", "_clean_field", "_format_fix_findings"))
    ]
    ns: dict[str, object] = {"WORKTREE": str(repo), "REPO": str(repo)}
    mod = ast.Module(body=keep, type_ignores=[])
    ast.fix_missing_locations(mod)
    exec(compile(mod, "<rendered_fix_findings>", "exec"), ns)
    fmt = ns["_format_fix_findings"]

    secret_tok = "AIzaSyFixFindingLeak1234567890abcdefghijk"
    findings = []
    for i in range(15):
        sev = "low" if i == 0 else ("high" if i == 14 else ("critical" if i == 13 else "medium"))
        findings.append({
            "severity": sev,
            "file": f"src/mod_{i:02d}.py",
            "detail": f"FINDING_MARKER_{i:02d} " + ("detail text " * 55) + (f" key={secret_tok}" if i == 7 else ""),
            "fix_hint": f"FIX_HINT_{i:02d} tighten validation",
        })
    # Include an exact duplicate and a lower-severity duplicate of critical finding #13 (critical MUST win)
    findings.append(dict(findings[2]))
    findings.insert(0, {"severity": "low", "file": "src/mod_13.py", "detail": findings[13]["detail"], "fix_hint": "wrong low"})
    # Non-string / control char hostile finding must not crash or inject newlines
    findings.append({"severity": 999, "file": "src/bad\nfile.py\x07", "detail": {"nested": "x"}, "fix_hint": None})

    out = fmt(findings, max_chars=12000)
    assert len(out) <= 12000
    assert secret_tok not in out
    assert "[REDACTED" in out
    for i in range(15):
        assert f"src/mod_{i:02d}.py" in out, f"Missing finding {i}"
    # Critical #13 must win dedup over inserted low duplicate and sort ahead of High #14 and Low #00
    assert "[CRITICAL] src/mod_13.py" in out
    assert out.index("src/mod_13.py") < out.index("src/mod_14.py") < out.index("src/mod_00.py")
    assert "bad\nfile" not in out
    assert "bad file.py" in out
    # Verify _clip_utf8_bytes_no_split_tag keeps multi-byte UTF-8 contracts strictly <= 4096 bytes & drops partial [REDACTED
    utf8_heavy = "🚀🐾" * 1500
    clipped_utf8 = ns["_clip_utf8_bytes_no_split_tag"](utf8_heavy, 3900)
    assert len(clipped_utf8.encode("utf-8")) <= 3900
    partial_utf8 = ns["_clip_utf8_bytes_no_split_tag"]("a" * 20 + "[REDACTED:google_api_key]", 26)
    assert partial_utf8 == "a" * 20
    # Partial [REDACTED prefix is trimmed cleanly
    assert sprint._clip_safe_text("a" * 104 + "[REDACTED:google_api_key]", 110) == "a" * 104

    # Rendered _clean_field normalizes \x00 / \x0b / \x1b[31m to spaces before secret redaction
    for bad_val in (
        f"prefix\x00{secret_tok}",
        f"foo\x1b[31m{secret_tok}\x0bbar",
        "prefix\x0bpassword=supersecret123",
    ):
        cleaned_f = ns["_clean_field"](bad_val)
        assert secret_tok not in cleaned_f and "supersecret123" not in cleaned_f
        assert "[REDACTED" in cleaned_f

    # Short fix_hint (1-11 chars) MUST be preserved verbatim instead of discarded when detail fills budget
    short_out = fmt([{"severity": "high", "file": "src/a.py", "detail": "D" * 300, "fix_hint": "fix it"}], max_chars=120)
    assert len(short_out) <= 120
    assert "| Fix: fix it" in short_out

    # Hostile 100-finding stress case stays strictly <= max_chars=8000 and keeps [100/100]
    many = [{"severity": "medium", "file": f"src/f{i:03d}.py", "detail": "d" * 200, "fix_hint": "h" * 50} for i in range(100)]
    out_many = fmt(many, max_chars=8000)
    assert len(out_many) <= 8000
    assert "[100/100]" in out_many

    # Verify _attempt_auto_rescue actually forwards 8000-char findings intact (no [:1500] truncation!)
    rescue_keep = [
        node for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("MAX_AUTO_RESCUES_PER_BOT", "BUILD_RESULT_SCHEMA", "_SECRET_PATTERNS", "_SEV_RANK", "_ANSI_CSI_RE") for t in node.targets))
        or (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("_strip_rel", "_has_traversal_segment", "_normalize_finding_path", "_dedup_file_key", "_normalize_and_dedup_findings", "_redact_text", "_redact_obj", "_clip_no_split_tag", "_clip_utf8_bytes_no_split_tag", "_clean_field", "_single_line_redacted", "_format_fix_findings", "_run_worker", "_attempt_auto_rescue"))
    ]
    captured_prompts: list[str] = []
    stage_calls: list[list[str]] = []

    def _mock_bcb(args):
        stage_calls.append(list(args))
        return 0, {"ok": True}, ""

    async def _mock_agent(prompt, schema, role, type_name, workspace, model):
        captured_prompts.append(prompt)
        return {"status": "ok", "files_modified": ["src/app.py"], "summary": "ok"}

    rns: dict[str, object] = {
        "PLAN": plan,
        "REPO": str(repo),
        "WORKTREE": str(repo),
        "SPRINT_ID": "sp-rescue-full",
        "AUTO_RESCUE_ENABLED": True,
        "RESCUE_EXTRA_MAX_CHARS": 8500,
        "_write_handoff_file": lambda *_a, **_k: None,
        "contract_block": "",
        "rescue_counts": {},
        "report": {"auto_rescues": []},
        "log": lambda *a, **k: None,
        "phase": lambda *a, **k: None,
        "_run_bcb": _mock_bcb,
        "agent": _mock_agent,
    }
    rmod = ast.Module(body=rescue_keep, type_ignores=[])
    ast.fix_missing_locations(rmod)
    exec(compile(rmod, "<rendered_rescue_ctx>", "exec"), rns)
    import asyncio as _asyncio
    w0 = plan["waves"][0]["workers"][0]
    _asyncio.run(rns["_attempt_auto_rescue"](w0, "Fix failed", "diag", extra_context="AUDIT FINDINGS:\n" + fmt(findings, max_chars=8000)))
    assert len(captured_prompts) == 1
    assert "src/mod_14.py" in captured_prompts[0] and "src/mod_00.py" in captured_prompts[0]
    assert any("--rescue-attempted" in c for c in stage_calls)

    # Rendered _single_line_redacted delegates to _clean_field (redacts \x00/\x1b[31m/\x9b31m, never splits [REDACTED)
    slr = rns["_single_line_redacted"]
    for slr_in in (
        f"prefix\x00{secret_tok}",
        f"foo\x1b[31m{secret_tok}\x0bbar",
        f"foo\x9b31m{secret_tok}",
        f"foo\x1b[38:2::255:0:0m{secret_tok}",
    ):
        slr_out = slr(slr_in, 140)
        assert secret_tok not in slr_out and "[REDACTED" in slr_out
    assert slr("a" * 10 + f" {secret_tok}", 15) == "a" * 10
    # _redact_text normalizes ECMA-48 CSI + \x00 while preserving \n, and _clip_* return "" for <= 0
    rt = rns["_redact_text"]
    rt_out = rt(f"line1\nfoo\x1b[38:2::255:0:0m{secret_tok}\x00bar")
    assert "\n" in rt_out and secret_tok not in rt_out and "\x00" not in rt_out and "\x1b" not in rt_out
    assert "[REDACTED" in rt_out
    assert ns["_clip_no_split_tag"]("hello", 0) == "" and ns["_clip_no_split_tag"]("hello", -1) == ""
    assert ns["_clip_utf8_bytes_no_split_tag"]("hello", 0) == "" and ns["_clip_utf8_bytes_no_split_tag"]("hello", -1) == ""

    # sprint._sanitize_sprint_record sibling fields (history note/ts, active_bots started_at, started_at, updated_at)
    san_sib = sprint._sanitize_sprint_record({
        "version": 2,
        "sprint_id": "sp-san-sib",
        "status": "active",
        "goal": "ok",
        "phase": "INIT",
        "current_bot": "builder",
        "audit_loop": 0,
        "max_audit_loops": 2,
        "started_at": "2026-01-01\x1b[31mZ",
        "updated_at": f"2026-01-01\x00{secret_tok}",
        "active_bots": [{
            "bot": "builder",
            "department": "build",
            "phase": "BUILD",
            "stage": f"worktree\x1b[31m{secret_tok}",
            "started_at": f"x\x1b[38:2::255:0:0m{secret_tok}",
        }],
        "history": [{
            "ts": "2026-01-01\x1b[31mZ",
            "phase": "INIT",
            "bot": "builder",
            "note": f"foo\x1b[31m{secret_tok}",
        }, {
            "ts": "2026-01-01T00:00:00Z",
            "phase": "BUILD",
            "bot": "builder",
            "note": "a" * 135 + f" {secret_tok}",
        }],
    })
    assert san_sib is not None
    assert "\x1b" not in san_sib["started_at"] and "\x1b" not in san_sib["history"][0]["ts"]
    assert san_sib["updated_at"] == "2026-01-01" and "AIzaSy" not in san_sib["updated_at"]
    assert "\x1b" not in san_sib["active_bots"][0]["started_at"] and "AIzaSy" not in san_sib["active_bots"][0]["started_at"]
    assert san_sib["active_bots"][0]["stage"] == sprint.PHASE_STAGE_MAP["BUILD"]
    assert secret_tok not in san_sib["history"][0]["note"]
    assert "[REDACTED" in san_sib["history"][0]["note"]
    assert san_sib["history"][1]["note"] == "a" * 135


def test_doctor_watch_json_flag_and_stage_rescue_audit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    rc_doc = cli.main(["doctor", "--repo", str(repo), "--json"])
    assert rc_doc == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["ok"] is True

    # Failing doctor --json returns rc=1 with structured issues
    bad_repo = tmp_path / "not_a_repo"
    bad_repo.mkdir()
    rc_doc_bad = cli.main(["doctor", "--repo", str(bad_repo), "--json"])
    assert rc_doc_bad == 1
    doc_bad = json.loads(capsys.readouterr().out)
    assert doc_bad["ok"] is False and len(doc_bad["issues"]) >= 1

    # watch --dry-run --json executes cleanly (and empty --hub-dir emits JSON error)
    rc_w_err = cli.main(["watch", "--repo", str(repo), "--hub-dir", "", "--json"])
    assert rc_w_err == 1
    assert json.loads(capsys.readouterr().err)["ok"] is False

    # bcb stage --rescue-attempted persists rescue_attempted=True, redacts secrets, and logs audit event
    sec_tok = "AIzaSyStageNoteLeak1234567890abcdefghijk"
    rc_st = cli.main([
        "stage", "builder", "worktree",
        "--repo", str(repo),
        "--task-id", f"sp-{sec_tok}",
        "--rescue-attempted",
        "--note", f"Auto-rescue note {sec_tok}",
        "--json",
    ])
    assert rc_st == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["rescue_attempted"] is True
    ledger = locking.read_json_locked(repo / ".bcb" / "bot-ledger.json", default=dict)
    b_key = f"{repo.name}::builder"
    assert ledger["bots"][b_key]["rescue_attempted"] is True
    raw_audit = (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8")
    assert sec_tok not in raw_audit
    audit_events = [json.loads(ln) for ln in raw_audit.splitlines() if ln.strip()]
    assert any(ev.get("action") == "auto_rescue_attempted" and ev.get("bot_name") == "builder" for ev in audit_events)
    audit_count_before = len(audit_events)

    # STUCK-locked bot ignores non-stuck stage --rescue-attempted without emitting a false attempted audit event
    stop_policy.record_bot_stage(repo / ".bcb" / "bot-ledger.json", b_key, stage="stuck", stage_note="Locked stuck")
    rc_stuck = cli.main(["stage", "builder", "worktree", "--repo", str(repo), "--rescue-attempted", "--json"])
    assert rc_stuck == 0
    stuck_out = json.loads(capsys.readouterr().out)
    assert stuck_out["skipped_reason"] == "stuck_locked"
    assert stuck_out["stage"] == "stuck"
    audit_after = [json.loads(ln) for ln in (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(audit_after) == audit_count_before


def test_sprint_clean_preserves_active_and_prunes_aborted_worktrees_and_caches(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_sample_repo(tmp_path)
    bcb_dir = repo / ".bcb"

    # 1. Active sprint worktree MUST be protected from dry-run and real clean
    wt_active = worktree.provision_worktree(repo, bcb_dir, "ide-active-1", "custom", "builder")
    sprint.init_sprint(repo, "sp-clean-active", goal="Keep active worktree")
    sprint.attach_sprint_worktree(repo, "sp-clean-active", wt_active.path, owner="builder")
    (bcb_dir / "caches" / wt_active.path.name / "tmp").mkdir(parents=True, exist_ok=True)

    # Also add an orphan aborted worktree + orphan empty cache dir
    wt_orphan = worktree.provision_worktree(repo, bcb_dir, "ide-orphan-1", "custom", "ui-designer")
    orphan_cache = bcb_dir / "caches" / wt_orphan.path.name
    (orphan_cache / "pytest").mkdir(parents=True, exist_ok=True)
    stale_cache_only = bcb_dir / "caches" / "stale-cache-dir"
    stale_cache_only.mkdir(parents=True, exist_ok=True)

    # Dry-run lists orphans without deleting anything
    rc_dry = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["active_sprint_worktree"] == wt_active.path.name
    assert wt_orphan.path.name in dry_out["reclaimed_worktrees"]
    assert wt_active.path.name not in dry_out["reclaimed_worktrees"]
    assert "stale-cache-dir" in dry_out["removed_caches"]
    assert wt_orphan.path.is_dir() and stale_cache_only.is_dir()

    # Real clean removes orphan worktree + caches, preserves active sprint worktree + cache
    rc_clean = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_clean == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert wt_orphan.path.name in clean_out["reclaimed_worktrees"]
    assert "stale-cache-dir" in clean_out["removed_caches"]
    assert not wt_orphan.path.exists()
    assert not orphan_cache.exists()
    assert not stale_cache_only.exists()
    assert wt_active.path.is_dir()
    assert (bcb_dir / "caches" / wt_active.path.name).is_dir()

    # Audit event logged
    audit_events = [json.loads(ln) for ln in (bcb_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(ev.get("action") == "sprint_clean" for ev in audit_events)

    # Symlinked cache child is skipped safely
    (bcb_dir / "caches" / "sym-escape").symlink_to(tmp_path)
    rc_sym = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_sym == 0
    capsys.readouterr()
    assert (bcb_dir / "caches" / "sym-escape").is_symlink()

    # Live-PID lease older than TTL (3600s) MUST still be protected by BOTH --dry-run and real sprint clean
    wt_live = worktree.provision_worktree(repo, bcb_dir, "ide-live-ttl", "custom", "builder")
    (bcb_dir / "caches" / wt_live.path.name).mkdir(parents=True, exist_ok=True)
    reg = locking.ProcessLeaseRegistry(bcb_dir / "leases.json")
    old_now = 1_000.0
    reg.acquire(wt_live.path.name, pid=os.getpid(), now=old_now)
    rc_live_dry = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_live_dry == 0
    assert wt_live.path.name not in json.loads(capsys.readouterr().out)["reclaimed_worktrees"]
    rc_live_real = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_live_real == 0
    assert wt_live.path.name not in json.loads(capsys.readouterr().out)["reclaimed_worktrees"]
    assert wt_live.path.is_dir()

    # Uninitialized repo --dry-run MUST NOT create .bcb/ or leases.json.lock
    uninit = tmp_path / "uninit_repo"
    uninit.mkdir()
    rc_uninit = cli.main(["sprint", "clean", "--repo", str(uninit), "--dry-run", "--json"])
    assert rc_uninit == 0
    capsys.readouterr()
    assert not (uninit / ".bcb").exists()

    # Standalone worktree referenced ONLY in bot-ledger.json MUST be protected by BOTH --dry-run and real sprint clean!
    wt_ledger = worktree.provision_worktree(repo, bcb_dir, "ide-ledger-only", "custom", "builder")
    (bcb_dir / "caches" / wt_ledger.path.name).mkdir(parents=True, exist_ok=True)
    stop_policy.record_bot_stage(
        bcb_dir / "bot-ledger.json",
        f"{repo.name}::builder",
        stage="worktree",
        active_task_id=wt_ledger.path.name,
        stage_note="Standalone active worktree",
    )
    rc_ld_dry = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_ld_dry == 0
    assert wt_ledger.path.name not in json.loads(capsys.readouterr().out)["reclaimed_worktrees"]
    rc_ld_real = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_ld_real == 0
    assert wt_ledger.path.name not in json.loads(capsys.readouterr().out)["reclaimed_worktrees"]
    assert wt_ledger.path.is_dir()
    assert (bcb_dir / "caches" / wt_ledger.path.name).is_dir()

    # Corrupt sprint.json fails closed (never deletes worktrees)
    (bcb_dir / "sprint.json").write_text("{corrupt json", encoding="utf-8")
    rc_corrupt = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_corrupt == 1
    assert "corrupt" in capsys.readouterr().err.lower()
    assert wt_active.path.is_dir()

    # Symlinked .bcb/caches root fails closed with exit 2
    sym_repo = tmp_path / "sym_repo"
    sym_repo.mkdir()
    (sym_repo / ".bcb").mkdir()
    (sym_repo / ".bcb" / "caches").symlink_to(tmp_path)
    rc_sym_root = cli.main(["sprint", "clean", "--repo", str(sym_repo), "--json"])
    assert rc_sym_root == 2
    assert "symlink" in capsys.readouterr().err.lower()

    # Malformed bot-ledger.json ('bots' not a dict and 'bots': null) fail closed cleanly
    bad_led_repo = tmp_path / "bad_led_repo"
    bad_led_repo.mkdir()
    (bad_led_repo / ".bcb").mkdir()
    (bad_led_repo / ".bcb" / "bot-ledger.json").write_text('{"version": 1, "bots": ["bad"]}', encoding="utf-8")
    rc_bad_led = cli.main(["sprint", "clean", "--repo", str(bad_led_repo), "--dry-run", "--json"])
    assert rc_bad_led == 1
    assert "ledger" in capsys.readouterr().err.lower()

    (bad_led_repo / ".bcb" / "bot-ledger.json").write_text('{"version": 1, "bots": null}', encoding="utf-8")
    rc_null_led = cli.main(["sprint", "clean", "--repo", str(bad_led_repo), "--dry-run", "--json"])
    assert rc_null_led == 1
    assert "ledger" in capsys.readouterr().err.lower()

    # Non-directory .bcb file fails closed (exit 1)
    file_bcb_repo = tmp_path / "file_bcb_repo"
    file_bcb_repo.mkdir()
    (file_bcb_repo / ".bcb").write_text("not a dir", encoding="utf-8")
    rc_file_bcb = cli.main(["sprint", "clean", "--repo", str(file_bcb_repo), "--dry-run", "--json"])
    assert rc_file_bcb == 1
    assert json.loads(capsys.readouterr().err)["ok"] is False

    # Repo path containing "symlink" with corrupt sprint.json returns sprint_state_corrupt (exit 1), NOT symlink_rejected (exit 2)
    symname_repo = tmp_path / "repo_with_symlink_in_name"
    symname_repo.mkdir()
    (symname_repo / ".bcb").mkdir()
    (symname_repo / ".bcb" / "sprint.json").write_text("{corrupt", encoding="utf-8")
    rc_sn = cli.main(["sprint", "clean", "--repo", str(symname_repo), "--dry-run", "--json"])
    assert rc_sn == 1
    sn_err = json.loads(capsys.readouterr().err)
    assert sn_err["error"] == "sprint_state_corrupt"


def test_sprint_clean_cycle4_boundary_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_sample_repo(tmp_path)
    bcb_dir = repo / ".bcb"

    # 1. --dry-run with existing leases.json and NO .lock file MUST NOT create leases.json.lock!
    wt_lock = worktree.provision_worktree(repo, bcb_dir, "ide-lockcheck", "custom", "builder")
    (bcb_dir / "caches" / wt_lock.path.name).mkdir(parents=True, exist_ok=True)
    leases_file = bcb_dir / "leases.json"
    leases_file.write_text('{"version": 1, "leases": {}}', encoding="utf-8")
    lock_file = bcb_dir / "leases.json.lock"
    assert not lock_file.exists()
    rc_nolock = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_nolock == 0
    dry_nl = json.loads(capsys.readouterr().out)
    assert wt_lock.path.name in dry_nl["reclaimed_worktrees"]
    assert wt_lock.path.name in dry_nl["removed_caches"]
    assert not lock_file.exists()

    # 2. Fail-closed on corrupt / non-regular / malformed leases.json (never deletes live worktrees!)
    for bad_payload in ("", "[]", '{"version": 1, "leases": ["x"]}', '{"version": 1, "leases": {"a": "bad"}}'):
        leases_file.write_text(bad_payload, encoding="utf-8")
        rc_bl = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
        assert rc_bl == 1
        assert json.loads(capsys.readouterr().err)["error"] == "lease_state_corrupt"
        assert wt_lock.path.is_dir()
    leases_file.unlink()
    leases_file.mkdir()
    rc_ldir = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_ldir == 1
    assert json.loads(capsys.readouterr().err)["error"] == "lease_state_corrupt"
    leases_file.rmdir()
    leases_file.write_text('{"version": 1, "leases": {}}', encoding="utf-8")

    # 3. STUCK bot and whitespace-padded stage=" worktree " MUST be protected from dry-run and real clean
    wt_stuck = worktree.provision_worktree(repo, bcb_dir, "ide-stuck-wt", "custom", "builder")
    (bcb_dir / "caches" / wt_stuck.path.name).mkdir(parents=True, exist_ok=True)
    wt_ws = worktree.provision_worktree(repo, bcb_dir, "ide-ws-wt", "custom", "ui-designer")
    (bcb_dir / "caches" / wt_ws.path.name).mkdir(parents=True, exist_ok=True)
    (bcb_dir / "bot-ledger.json").write_text(
        json.dumps({
            "version": 1,
            "bots": {
                f"{repo.name}::builder": {"stage": "stuck", "status": "STUCK", "active_task_id": wt_stuck.path.name},
                f"{repo.name}::ui-designer": {"stage": " worktree ", "status": "running", "active_task_id": wt_ws.path.name},
            },
        }),
        encoding="utf-8",
    )

    # 4. Dry-run and real clean have exact removed_caches parity (including reclaimed orphan worktree cache)
    rc_d = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_d == 0
    d_out = json.loads(capsys.readouterr().out)
    assert wt_stuck.path.name not in d_out["reclaimed_worktrees"]
    assert wt_ws.path.name not in d_out["reclaimed_worktrees"]
    assert d_out["reclaimed_worktrees"] == [wt_lock.path.name]
    assert d_out["removed_caches"] == [wt_lock.path.name]

    # Audit-append failure MUST NOT mask clean exit or suppress JSON summary
    from better_call_bot import actions as _actions
    def _boom(*_a: object, **_k: object) -> None:
        raise _actions.ActionError("audit boom")
    monkeypatch.setattr(_actions, "_append_audit_event", _boom)
    rc_r = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_r == 0
    r_out = json.loads(capsys.readouterr().out)
    assert r_out["reclaimed_worktrees"] == d_out["reclaimed_worktrees"]
    assert r_out["removed_caches"] == d_out["removed_caches"]
    assert "audit boom" in r_out["audit_warning"]
    assert wt_stuck.path.is_dir() and wt_ws.path.is_dir()

    # 5. Failed teardown_worktree preserves BOTH worktree and its cache
    wt_fail = worktree.provision_worktree(repo, bcb_dir, "ide-fail-td", "custom", "builder")
    fail_cache = bcb_dir / "caches" / wt_fail.path.name
    fail_cache.mkdir(parents=True, exist_ok=True)
    def _fail_td(*_a: object, **_k: object) -> None:
        raise OSError("busy")
    monkeypatch.setattr(worktree, "teardown_worktree", _fail_td)
    rc_ft = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_ft == 0
    ft_out = json.loads(capsys.readouterr().out)
    assert wt_fail.path.name not in ft_out["reclaimed_worktrees"]
    assert wt_fail.path.name not in ft_out["removed_caches"]
    assert wt_fail.path.is_dir() and fail_cache.is_dir()

    # 6. _is_repo_worktree rejects symlinked candidate without calling resolve_git_common_dir
    sym_cand = bcb_dir / "worktrees" / "sym-cand"
    sym_cand.symlink_to(repo)
    called_common = False
    def _no_common(_p: Path) -> Path | None:
        nonlocal called_common
        called_common = True
        return None
    monkeypatch.setattr(worktree, "resolve_git_common_dir", _no_common)
    assert worktree._is_repo_worktree(repo, sym_cand) is False
    assert called_common is False

    # 7. reconcile_worktrees(protect_live_pids=True) does NOT run git worktree prune when failing closed
    (bcb_dir / "sprint.json").write_text("{bad", encoding="utf-8")
    git_calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(worktree, "_run_git", lambda _r, args, check=True: git_calls.append(tuple(args)))
    with pytest.raises(worktree.WorktreeError) as ei:
        worktree.reconcile_worktrees(repo, bcb_dir, locking.ProcessLeaseRegistry(leases_file), protect_live_pids=True)
    assert ei.value.code == "sprint_state_corrupt"
    assert git_calls == []


def test_cmd_worktree_holds_lease_across_provision_and_ledger(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_sample_repo(tmp_path)
    events: list[str] = []
    orig_acq = locking.ProcessLeaseRegistry.acquire
    orig_rel = locking.ProcessLeaseRegistry.release
    orig_rec = stop_policy.record_bot_stage

    def _spy_acq(self: locking.ProcessLeaseRegistry, lease_id: str, **kw: object) -> locking.LeaseRecord:
        events.append("acquire")
        return orig_acq(self, lease_id, **kw)  # type: ignore[arg-type]

    def _spy_rec(*args: object, **kw: object) -> dict[str, object]:
        events.append("record_stage")
        return orig_rec(*args, **kw)  # type: ignore[arg-type]

    def _spy_rel(self: locking.ProcessLeaseRegistry, lease_id: str, **kw: object) -> bool:
        events.append("release")
        return orig_rel(self, lease_id, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(locking.ProcessLeaseRegistry, "acquire", _spy_acq)
    monkeypatch.setattr(stop_policy, "record_bot_stage", _spy_rec)
    monkeypatch.setattr(locking.ProcessLeaseRegistry, "release", _spy_rel)
    rc = cli.main(["worktree", "builder", "--repo", str(repo), "--json"])
    assert rc == 0
    capsys.readouterr()
    assert events == ["acquire", "record_stage", "release"]

    # If record_bot_stage raises or skips (stuck_locked), worktree & branch are cleaned up and leases.json is empty
    def _boom_rec(*args: object, **kw: object) -> dict[str, object]:
        raise RuntimeError("ledger write boom")
    monkeypatch.setattr(stop_policy, "record_bot_stage", _boom_rec)
    rc_boom = cli.main(["worktree", "builder", "--repo", str(repo), "--json"])
    assert rc_boom != 0
    err_boom = json.loads(capsys.readouterr().err)
    assert err_boom["ok"] is False and "ledger write boom" in err_boom["detail"]
    leases_after = json.loads((repo / ".bcb" / "leases.json").read_text(encoding="utf-8"))
    assert leases_after["leases"] == {}
    wt_dirs = [p for p in (repo / ".bcb" / "worktrees").iterdir() if p.is_dir()]
    assert len(wt_dirs) == 1  # only the first committed worktree remains

    def _skip_rec(*args: object, **kw: object) -> dict[str, object]:
        out = kw.get("outcome_out")
        if isinstance(out, dict):
            out["applied"] = False
            out["skipped_reason"] = "stuck_locked"
        return {}
    monkeypatch.setattr(stop_policy, "record_bot_stage", _skip_rec)
    rc_skip = cli.main(["worktree", "builder", "--repo", str(repo), "--json"])
    assert rc_skip != 0
    capsys.readouterr()
    wt_dirs2 = [p for p in (repo / ".bcb" / "worktrees").iterdir() if p.is_dir()]
    assert len(wt_dirs2) == 1


def test_cycle5_lock_symlink_overflow_and_stage_audit_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_sample_repo(tmp_path)
    bcb_dir = repo / ".bcb"

    # 1. Symlinked leases.json.lock fails closed with exit 2 (symlink_rejected)
    (bcb_dir / "leases.json").write_text('{"version": 1, "leases": {}}', encoding="utf-8")
    target = tmp_path / "dummy_target"
    target.write_text("", encoding="utf-8")
    lock_sym = bcb_dir / "leases.json.lock"
    lock_sym.symlink_to(target)
    rc_ls = cli.main(["sprint", "clean", "--repo", str(repo), "--json"])
    assert rc_ls == 2
    assert json.loads(capsys.readouterr().err)["error"] == "symlink_rejected"
    lock_sym.unlink()

    # 2. OverflowError / Infinity / float-or-string pid fail closed with lease_state_corrupt (exit 1)
    bad_leases = [
        '{"version": 1, "leases": {"a": {"pid": Infinity, "acquired_at": 1.0}}}',
        '{"version": 1, "leases": {"a": {"pid": 1, "acquired_at": ' + str(10**400) + '}}}',
        '{"version": 1, "leases": {"a": {"pid": 123.7, "acquired_at": 1.0}}}',
        '{"version": 1, "leases": {"a": {"pid": "123", "acquired_at": 1.0}}}',
        '{"version": 1, "leases": {"a": {"pid": 2147483648, "acquired_at": 1.0}}}',
    ]
    for raw in bad_leases:
        (bcb_dir / "leases.json").write_text(raw, encoding="utf-8")
        rc_ov = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
        assert rc_ov == 1
        assert json.loads(capsys.readouterr().err)["error"] == "lease_state_corrupt"
    (bcb_dir / "leases.json").write_text('{"version": 1, "leases": {}}', encoding="utf-8")

    # 2b. Shared read_regular_json_strict rejects NaN/Infinity in sprint.json & bot-ledger.json too
    (bcb_dir / "sprint.json").write_text('{"status": "active", "audit_loop": NaN}', encoding="utf-8")
    rc_snan = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_snan == 1
    assert json.loads(capsys.readouterr().err)["error"] == "sprint_state_corrupt"
    (bcb_dir / "sprint.json").unlink()
    (bcb_dir / "bot-ledger.json").write_text('{"bots": {}, "x": Infinity}', encoding="utf-8")
    rc_lnan = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
    assert rc_lnan == 1
    assert json.loads(capsys.readouterr().err)["error"] == "ledger_corrupt"
    (bcb_dir / "bot-ledger.json").unlink()
    for bad_led in (
        '{"bots": {"b": {"stage": ["worktree"], "active_task_id": "t1"}}}',
        '{"bots": {"b": {"stage": "worktree", "active_task_id": 123}}}',
    ):
        (bcb_dir / "bot-ledger.json").write_text(bad_led, encoding="utf-8")
        rc_blt = cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"])
        assert rc_blt == 1
        assert json.loads(capsys.readouterr().err)["error"] == "ledger_corrupt"
    (bcb_dir / "bot-ledger.json").unlink()

    # 3. _cmd_stage --rescue-attempted returns ok=True with audit_warning if audit append fails
    from better_call_bot import actions as _actions
    def _audit_fail(*_a: object, **_k: object) -> None:
        raise _actions.ActionError("audit symlink denied")
    monkeypatch.setattr(_actions, "_append_audit_event", _audit_fail)
    rc_st = cli.main(["stage", "builder", "worktree", "--repo", str(repo), "--rescue-attempted", "--json"])
    assert rc_st == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["ok"] is True
    assert st_out["rescue_attempted"] is True
    assert "audit symlink denied" in st_out["audit_warning"]
