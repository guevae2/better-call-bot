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
