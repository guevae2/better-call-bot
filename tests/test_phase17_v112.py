"""Phase 17 (`v1.12.0`) end-to-end backend tests (`FR-P17-07`..`FR-P17-18`)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

import pytest

from better_call_bot import actions, cli, orchestrator, spec, sprint
from better_call_bot.gates import watchdog
from better_call_bot.storage import locking, worktree


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "BCB Test"], check=True, capture_output=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "index.html").write_text("<!doctype html><html><body><h1>Hi</h1></body></html>\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)


def _write_bot(repo: Path, name: str, *, dept: str = "build", role: str = "bug_hunter") -> None:
    bots = repo / ".bots"
    bots.mkdir(parents=True, exist_ok=True)
    (bots / f"{name}.md").write_text(
        f"---\nname: {name}\nrole: {role}\ndepartment: {dept}\nmode: semi\nenabled: true\n"
        f'version: "1.0.0"\nmodel_tier: tier_2_balanced\nllm_backend: ide\n'
        f'goal: "Do {name} work cleanly."\ntrigger:\n  type: manual\n  cooldown_seconds: 300\n'
        f"allowed_tools:\n  - read_file\n  - run_oracle_suite\n"
        f"forbidden_paths:\n  - .git/\n  - .bcb/\n---\nWork in isolated worktree.\n",
        encoding="utf-8",
    )


def test_orphan_summary_zero_write_and_degraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot(repo, "builder")
    bcb = repo / ".bcb"
    (bcb / "leases.json").write_text(json.dumps({"version": 1, "leases": {}}), encoding="utf-8")
    orphan_run = bcb / "runs" / "sp-old-run"
    orphan_run.mkdir(parents=True)
    (orphan_run / "goal.md").write_text("old", encoding="utf-8")
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    before_locks = set(bcb.glob("*.lock"))

    state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    os_sum = state["orphan_summary"]
    assert os_sum["degraded"] is False
    assert os_sum["run_dir_count"] == 1
    assert os_sum["run_dirs"] == ["sp-old-run"]
    assert set(bcb.glob("*.lock")) == before_locks
    assert not (bcb / "leases.json.lock").exists()

    # Corrupt sprint.json marks orphan_summary degraded without crashing dashboard state.
    (bcb / "sprint.json").write_text("{bad json", encoding="utf-8")
    degraded = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)["orphan_summary"]
    assert degraded["degraded"] is True
    assert degraded["worktree_count"] == 0 and degraded["run_dir_count"] == 0
    assert degraded["error_code"] == "sprint_state_corrupt"


def test_clean_orphans_preview_confirm_audit_warning_and_symlink_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot(repo, "builder")
    bcb = repo / ".bcb"
    orphan_run = bcb / "runs" / "sp-orphan-1"
    orphan_run.mkdir(parents=True)
    (orphan_run / "goal.md").write_text("old", encoding="utf-8")
    active_run = bcb / "runs" / "sp-active-1"
    active_run.mkdir(parents=True)
    (active_run / "goal.md").write_text("keep", encoding="utf-8")
    sprint.init_sprint(repo, "sp-active-1", goal="Active sprint", owner="project-manager")

    prev = actions.preview_action(proposal_id="", action="clean_orphans", repo_path=str(repo), payload={})
    assert "approval_id" in prev
    assert prev["preview"]["run_dir_count"] == 1

    # Simulate audit append failure to verify audit_warning does not mask cleanup success.
    audit_calls = 0

    def _boom(*_a: object, **_k: object) -> None:
        nonlocal audit_calls
        audit_calls += 1
        raise OSError("disk full")

    monkeypatch.setattr(actions, "_append_audit_event", _boom)
    conf = actions.confirm_action(prev["approval_id"], repo_path=str(repo))
    assert audit_calls == 2
    assert conf["outcome"] == "ok"
    assert conf["removed_run_dirs"] == ["sp-orphan-1"]
    assert "disk full" in conf["audit_warning"]
    assert not orphan_run.exists()
    assert active_run.exists()

    # Symlink race between preview and confirm must return outcome="error" (never unhandled exception).
    orphan_run2 = bcb / "runs" / "sp-orphan-2"
    orphan_run2.mkdir(parents=True)
    prev2 = actions.preview_action(proposal_id="", action="clean_orphans", repo_path=str(repo), payload={})
    assert "approval_id" in prev2
    runs_dir = bcb / "runs"
    backup = bcb / "runs_bak"
    runs_dir.rename(backup)
    runs_dir.symlink_to(tmp_path)
    conf2 = actions.confirm_action(prev2["approval_id"], repo_path=str(repo))
    assert conf2["outcome"] == "error"
    assert "symlink" in conf2["detail"].lower()


def test_handoff_config_presets_and_settings_watchdog_validation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    cfg_path = repo / ".bcb" / "config.yaml"

    default_cfg = spec.load_repo_config(cfg_path, repo_root=repo)
    assert default_cfg.handoff.mode == "full_file"
    assert spec.resolve_handoff_limits(spec.HandoffConfig(mode="compact"))["goal_max_chars"] == 1000
    assert spec.resolve_handoff_limits(spec.HandoffConfig(mode="balanced"))["goal_max_chars"] == 4000
    assert spec.resolve_handoff_limits(spec.HandoffConfig(mode="full_file"))["write_files"] is True

    # Reject invalid handoff mode
    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("version: 1\nhandoff:\n  mode: ultra_mega\n", encoding="utf-8")
    with pytest.raises(spec.BotSpecError):
        spec.load_repo_config(bad_cfg, repo_root=repo)

    # Save valid handoff + watchdog via preview/confirm
    prev = actions.preview_action(
        proposal_id="",
        action="update_repo_config",
        repo_path=str(repo),
        payload={
            "handoff": {"mode": "balanced"},
            "watchdog": {"max_diff_loc_per_submit": 4500, "max_changed_files_per_submit": 80},
        },
    )
    assert "approval_id" in prev
    conf = actions.confirm_action(prev["approval_id"], repo_path=str(repo))
    assert conf["outcome"] == "ok"
    reloaded = spec.load_repo_config(cfg_path, repo_root=repo)
    assert reloaded.handoff.mode == "balanced"
    assert reloaded.watchdog.max_diff_loc_per_submit == 4500
    assert reloaded.watchdog.max_changed_files_per_submit == 80

    # Reject out-of-range (below canonical min=50) and bool values
    bad_loc = actions.preview_action(
        proposal_id="",
        action="update_repo_config",
        repo_path=str(repo),
        payload={"watchdog": {"max_diff_loc_per_submit": 10}},
    )
    assert "error" in bad_loc
    bad_bool = actions.preview_action(
        proposal_id="",
        action="update_repo_config",
        repo_path=str(repo),
        payload={"watchdog": {"max_changed_files_per_submit": True}},
    )
    assert "error" in bad_bool
    # Negative handoff limit rejected
    with pytest.raises(spec.BotSpecError):
        spec.resolve_handoff_limits(spec.HandoffConfig(goal_max_chars=-5))


def test_full_file_handoff_uncut_goal_findings_symlink_and_truncation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot(repo, "builder")

    secret = "AIzaSyFullFileSecret1234567890abcdefghijk"
    goal_6000 = ("Build feature cleanly. " * 260) + f"END_MARKER_6K token={secret}"
    assert len(goal_6000) > 6000

    res = orchestrator.activate_orchestration(
        repo,
        goal_6000,
        sprint_id="sp-ff-6k",
        explicit_bot_owns={"builder": ["src/**"]},
        auto_stage=True,
    )
    assert len(res["goal"]) <= 4000
    goal_path = Path(res["handoff_artifacts"]["goal"]["path"])
    assert goal_path.is_file()
    assert stat.S_IMODE(goal_path.stat().st_mode) == 0o600
    disk_goal = goal_path.read_text(encoding="utf-8")
    assert "END_MARKER_6K" in disk_goal
    assert secret not in disk_goal
    assert "[REDACTED" in disk_goal
    assert str(goal_path) in res["waves"][0]["workers"][0]["worker_prompt"]
    assert str(goal_path) in res["parallel_subagent_calls"][0]["Prompt"]

    # Trailing newline filename must be rejected (\A...\Z anchor)
    with pytest.raises(orchestrator.OrchestratorError):
        orchestrator.write_handoff_artifact(repo, "sp-ff-6k", "contract.json\n", "{}")

    # Oversized JSON truncation remains valid JSON, <= cap bytes, and never splits [REDACTED tags.
    big_json = json.dumps({"findings": [{"id": i, "detail": f"x={secret} " * 40} for i in range(40)]})
    j_art = orchestrator.write_handoff_artifact(repo, "sp-ff-6k", "audit_round_1_findings.json", big_json, max_bytes=2048)
    assert j_art["truncated_at_bytes"] is True
    assert j_art["bytes"] <= 2048
    parsed = json.loads(Path(j_art["path"]).read_text(encoding="utf-8"))
    assert parsed["truncated_at_bytes"] is True
    assert not re.search(r"\[R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\]]*)?)?)?)?)?)?)?)?$", parsed["preview"])

    # Oversized MD truncation with secret ACTUALLY straddling body_budget (1448 B) stays <= 1500 B with no split tag.
    prefix_md = "line " * 288  # 1440 bytes; secret tag starts at byte 1440 and straddles 1448-byte body budget
    straddle_md = prefix_md + secret + (" trailing" * 40)
    m_art = orchestrator.write_handoff_artifact(repo, "sp-ff-6k", "rescue_builder.md", straddle_md, max_bytes=1500)
    assert m_art["truncated_at_bytes"] is True
    assert m_art["bytes"] <= 1500
    md_text = Path(m_art["path"]).read_text(encoding="utf-8")
    assert "truncated_at_bytes: true" in md_text
    assert secret not in md_text
    assert not re.search(r"\[(?:R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\]]*)?)?)?)?)?)?)?)?)?$", md_text)

    # Symlinked .bcb/runs fails closed with symlink_rejected.
    sym_repo = tmp_path / "sym_repo"
    _init_git_repo(sym_repo)
    (sym_repo / ".bcb").mkdir()
    (sym_repo / ".bcb" / "runs").symlink_to(tmp_path)
    with pytest.raises(orchestrator.OrchestratorError) as exc_info:
        orchestrator.write_handoff_artifact(sym_repo, "sp-sym", "goal.md", "hello")
    assert exc_info.value.code == "symlink_rejected"


def test_clean_runs_dry_run_parity_and_symlink_skip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    bcb = repo / ".bcb"
    runs = bcb / "runs"
    (runs / "sp-active").mkdir(parents=True)
    (runs / "sp-orphan").mkdir(parents=True)
    external = tmp_path / "outside"
    external.mkdir()
    (runs / "sp-sym").symlink_to(external)
    sprint.init_sprint(repo, "sp-active", goal="Active", owner="project-manager")

    capsys.readouterr()
    assert cli.main(["sprint", "clean", "--repo", str(repo), "--dry-run", "--json"]) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["removed_run_dirs"] == ["sp-orphan"]
    assert (runs / "sp-orphan").exists()

    assert cli.main(["sprint", "clean", "--repo", str(repo), "--json"]) == 0
    real_out = json.loads(capsys.readouterr().out)
    assert real_out["removed_run_dirs"] == ["sp-orphan"]
    assert not (runs / "sp-orphan").exists()
    assert (runs / "sp-active").exists()
    assert external.exists()

    # Active sprint.json with empty sprint_id must fail closed with sprint_state_corrupt
    (bcb / "sprint.json").write_text(json.dumps({"version": 1, "status": "active", "sprint_id": ""}), encoding="utf-8")
    with pytest.raises(worktree.WorktreeError) as sp_exc:
        worktree.clean_sprint_artifacts(repo, bcb, locking.ProcessLeaseRegistry(bcb / "leases.json"))
    assert sp_exc.value.code == "sprint_state_corrupt"


def test_doctor_strict_zero_write_and_broken_symlink(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    bcb = repo / ".bcb"
    (bcb / "leases.json").write_text(json.dumps({"version": 1, "leases": {}}), encoding="utf-8")
    (bcb / "sprint.json").symlink_to(tmp_path / "does-not-exist.json")
    before_locks = set(bcb.glob("*.lock"))

    capsys.readouterr()
    rc = cli.main(["doctor", "--repo", str(repo), "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert any("sprint.json error:" in item for item in out["issues"])
    assert set(bcb.glob("*.lock")) == before_locks
    assert not (bcb / "leases.json.lock").exists()


def test_report_sanitization_and_ephemeral_clip() -> None:
    secret = "AIzaSyEphemeralClipSecret1234567890abcdef"
    long_goal = ("Improve UI layout " * 6) + secret + " tail"
    recs = orchestrator._recommend_ephemeral_bots(
        goal=long_goal,
        sprint_id="sp-ephem",
        primary_dept="build",
        build_bots=[],
        all_bot_names=set(),
        decision={},
        skill_gap=True,
        repo_files=[],
    )
    for rec in recs:
        assert secret not in rec["goal"]
        assert not re.search(r"\[R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\]]*)?)?)?)?)?)?)?)?$", rec["goal"])

    plan = {
        "sprint_id": "sp-rep",
        "repo_path": "/tmp/rep",
        "goal": "Report redaction",
        "primary_department": "build",
        "max_audit_loops": 2,
        "test_command": ["pytest", "-q"],
        "bcb_cli_argv": ["bcb"],
        "worktree_path": "/tmp/rep-wt",
        "branch_name": "bcb/sp-rep",
        "task_id": "task-rep",
        "waves": [{"wave": 1, "phase": "BUILD", "workers": []}],
    }
    script = orchestrator.render_antigravity_workflow_script(plan)
    assert "print(json.dumps(_redact_obj(report), indent=2))" in script
    assert "_clean_field(res.get('summary') or '', max_len=240)" in script


def test_lock_residual_pid_and_windows_io_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        locking.LeaseRecord.from_dict("bad0", {"pid": 0, "acquired_at": 1.0})
    with pytest.raises(ValueError):
        locking.LeaseRecord.from_dict("badneg", {"pid": -5, "acquired_at": 1.0})

    leases_path = tmp_path / "leases.json"
    with pytest.raises(ValueError):
        locking.ProcessLeaseRegistry(leases_path).acquire("x", pid=0)
    leases_path.write_text(
        json.dumps({"version": 1, "leases": {"l1": {"pid": 0, "acquired_at": 1.0}}}),
        encoding="utf-8",
    )
    with pytest.raises(locking.LockError) as exc_info:
        locking.ProcessLeaseRegistry(leases_path).list_active_strict(acquire_lock=False)
    assert exc_info.value.code == "lease_state_corrupt"

    import errno

    class _FakeMsvcrt:
        LK_NBLCK = 1
        LK_LOCK = 2
        LK_UNLCK = 0

        @staticmethod
        def locking(*_a: object) -> None:
            raise OSError(errno.EIO, "I/O error")

    lock_path = tmp_path / "win.lock"
    with open(lock_path, "a+b") as fh:
        monkeypatch.setitem(sys.modules, "msvcrt", _FakeMsvcrt)
        lock = locking.AtomicFileLock(lock_path, timeout_seconds=0.2, blocking_windows=True)
        with pytest.raises(locking.LockError) as w_exc:
            lock._acquire_windows(fh.fileno())
        assert w_exc.value.code == "lock_io_error"


def test_visual_check_containment_fail_open_and_wave2_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot(repo, "builder")

    # Containment rejections exit 2
    for bad_args in (
        ["--html", "../etc/passwd"],
        ["--html", "README.md"],
        ["--html", "bad\tdir/index.html"],
        ["--url", "https://example.com/"],
        ["--url", "http://user:pass@127.0.0.1:8000/"],
        ["--url", "http://127.0.0.1:8000/\tfoo"],
        ["--url", "http://127.0.0.1:8000/\n"],
        ["--url", "http://[::1"],
        ["--html", "index.html", "--timeout", "0"],
    ):
        capsys.readouterr()
        assert cli.main(["watchdog", "visual-check", "--repo", str(repo), *bad_args, "--json"]) == 2
        err_out = json.loads(capsys.readouterr().err)
        assert err_out["error"] in ("containment_rejected", "invalid_timeout")

    # Symlinked .html rejected
    (repo / "sym.html").symlink_to(repo / "index.html")
    assert cli.main(["watchdog", "visual-check", "--repo", str(repo), "--html", "sym.html", "--json"]) == 2
    capsys.readouterr()

    # Missing Playwright fails open (skipped: true, exit 0)
    monkeypatch.setattr(watchdog, "_has_playwright", lambda: False)
    assert cli.main(["watchdog", "visual-check", "--repo", str(repo), "--html", "index.html", "--json"]) == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["ok"] is True and ok_out["skipped"] is True
    assert ok_out["reason"] == "headless_browser_unavailable"

    # Mock probe preserves real Playwright issue kinds and strips arbitrary top-level fields
    probe_out = watchdog.run_visual_overlap_check(
        repo,
        html_rel_path="index.html",
        _browser_probe=lambda url, t: {
            "ok": True,
            "passed": False,
            "skipped": False,
            "reason": None,
            "extra_secret_key": "should-be-dropped",
            "viewports_checked": ["1280x800", "390x844"],
            "issues": [
                {"severity": "high", "viewport": "390x844", "kind": "horizontal_overflow", "detail": "Overflow"},
                {"severity": "medium", "viewport": "390x844", "kind": "clipped_text", "detail": "Clipped"},
                {"severity": "high", "viewport": "1280x800", "kind": "page_error", "detail": "Boom"},
            ],
        },
    )
    assert probe_out["passed"] is False
    assert "extra_secret_key" not in probe_out
    assert [i["kind"] for i in probe_out["issues"]] == ["horizontal_overflow", "clipped_text", "page_error"]

    # Wave 2 rendered script AST check + behavioral execution of Decision 2A visual-check hook
    plan = orchestrator.plan_orchestration(repo, "Polish landing page", explicit_bot_owns={"builder": ["index.html"]})
    script = orchestrator.render_antigravity_workflow_script(plan)
    assert '"watchdog", "visual-check"' in script
    assert "VISUAL_QA_ENABLED" in script
    assert '_we.get("wave") == "fix"' in script
    ast.parse(script)
    assert importlib.util.find_spec("better_call_bot.gates.watchdog") is not None

    # Create non-root fallback HTML target (ui/index.html) and remove root index.html to test fallback path.
    (repo / "ui").mkdir()
    (repo / "ui" / "index.html").write_text("<html><body>ui</body></html>", encoding="utf-8")
    (repo / "index.html").unlink()
    tree = ast.parse(script)
    hook_block: list[ast.stmt] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "html_targets" for t in node.targets):
            parent_list = None
            for pnode in ast.walk(tree):
                for fld in ("body", "orelse", "finalbody"):
                    lst = getattr(pnode, fld, None)
                    if isinstance(lst, list) and node in lst:
                        parent_list = lst
                        break
                if parent_list:
                    break
            assert parent_list is not None
            idx = parent_list.index(node)
            end_idx = idx + 1
            while end_idx < len(parent_list):
                stmt = parent_list[end_idx]
                hook_end = isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Name) and stmt.test.id == "html_targets"
                end_idx += 1
                if hook_end:
                    break
            hook_block = parent_list[idx:end_idx]
            break
    assert len(hook_block) >= 6, f"Could not extract Wave 2 visual-check hook block (got {len(hook_block)})"
    import posixpath

    calls: list[list[str]] = []

    def _exec_hook(
        w1_runs: list[object],
        *,
        visual_qa: bool,
        rc: int,
        v_data: object,
        v_err: str = "",
        waves_executed: list[object] | None = None,
    ) -> dict[str, object]:
        calls.clear()

        def _fake_run_bcb(argv: list[str], timeout_s: int = 45) -> tuple[int, object, str]:
            calls.append(argv)
            return rc, v_data, v_err

        ns: dict[str, object] = {
            "Path": Path,
            "os": os,
            "posixpath": posixpath,
            "WORKTREE": str(repo),
            "REPO": str(repo),
            "VISUAL_QA_ENABLED": visual_qa,
            "w1_runs": w1_runs,
            "report": {"waves_executed": list(waves_executed or [])},
            "blocking": [],
            "_strip_rel": lambda p: str(p).lstrip("./"),
            "_clean_field": lambda s, max_len=240: " ".join(str(s).split())[:max_len],
            "_run_bcb": _fake_run_bcb,
        }
        mod = ast.Module(body=hook_block, type_ignores=[])
        ast.fix_missing_locations(mod)
        exec(compile(mod, "<wave2_hook>", "exec"), ns)
        return ns

    # 1. Malformed files_modified + symlink -> falls back to ui/index.html; fallback issues go to warnings (not blocking!)
    (repo / "dup.html").symlink_to(repo / "ui" / "index.html")
    ns1 = _exec_hook(
        [
            "not-a-dict",
            {"result": "not-a-dict"},
            {"result": {"files_modified": "bad"}},
            {"result": {"files_modified": [123, "bad\x00.html", "../escape.html", "dup.html"]}},
        ],
        visual_qa=True,
        rc=0,
        v_data={"ok": True, "skipped": False, "passed": False, "issues": [{"severity": "high", "viewport": "390x844", "kind": "overlap", "detail": "untouched page overlap"}]},
    )
    assert len(calls) == 1 and calls[0][calls[0].index("--html") + 1] == "ui/index.html"
    assert ns1["blocking"] == []
    assert len(ns1["report"]["visual_check_warnings"]) == 1  # type: ignore[index]

    # 2. Duplicate real HTML paths deduplicated; rc != 0 routed to visual_check_warnings (not blocking!)
    ns2 = _exec_hook(
        [{"result": {"files_modified": ["ui/index.html", "./ui/index.html", "ui/index.html"]}}],
        visual_qa=False,
        rc=2,
        v_data=None,
        v_err="probe crashed",
    )
    assert len(calls) == 1
    assert ns2["blocking"] == []
    assert len(ns2["report"]["visual_check_warnings"]) == 1  # type: ignore[index]

    # 3. reason in (timeout, runtime_error) -> visual_check_warnings; fix-wave modified HTML failing -> blocking!
    ns3 = _exec_hook(
        [],
        visual_qa=False,
        rc=0,
        v_data={"ok": True, "skipped": False, "passed": False, "reason": "timeout", "issues": [{"detail": "timed out"}]},
        waves_executed=[{"wave": "fix", "runs": [{"result": {"files_modified": ["ui/index.html"]}}]}],
    )
    assert ns3["blocking"] == [] and ns3["report"]["visual_check_warnings"][0]["reason"] == "timeout"  # type: ignore[index]

    ns4 = _exec_hook(
        [],
        visual_qa=False,
        rc=0,
        v_data={"ok": True, "skipped": False, "passed": False, "issues": [{"severity": "high", "viewport": "1280x800", "kind": "overflow", "detail": "hscroll"}]},
        waves_executed=[{"wave": "fix", "runs": [{"result": {"files_modified": ["ui/index.html"]}}]}],
    )
    assert len(ns4["blocking"]) == 1 and ns4["blocking"][0]["file"] == "ui/index.html"  # type: ignore[index]


def test_final_round_audit_findings_persisted_before_abort(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot(repo, "builder")

    plan = orchestrator.plan_orchestration(
        repo,
        "Verify final-round persistence",
        max_audit_loops=3,
        explicit_bot_owns={"builder": ["index.html"]},
    )
    script = orchestrator.render_antigravity_workflow_script(plan)
    tree = ast.parse(script)

    # Locate the Wave 2 audit loop block and verify audit_file write precedes `if round_idx >= MAX_AUDIT_LOOPS:`.
    loop_body: list[ast.stmt] | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == "round_idx":
            loop_body = node.body
            break
    assert loop_body is not None

    write_idx: int | None = None
    abort_if_idx: int | None = None
    for idx, stmt in enumerate(loop_body):
        if (
            write_idx is None
            and isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "audit_file" for t in stmt.targets)
        ):
            write_idx = idx
        if (
            abort_if_idx is None
            and isinstance(stmt, ast.If)
            and isinstance(stmt.test, ast.Compare)
            and isinstance(stmt.test.left, ast.Name)
            and stmt.test.left.id == "round_idx"
        ):
            abort_if_idx = idx
    assert write_idx is not None and abort_if_idx is not None
    assert write_idx < abort_if_idx, "audit_round_N_findings.json must be written strictly before max_audit_loops abort"

    # Extract statements from `audit_file = ...` through the `if round_idx >= MAX_AUDIT_LOOPS:` block and execute it.
    abort_block = loop_body[write_idx : abort_if_idx + 1]
    events: list[tuple[str, object]] = []
    out_dir = tmp_path / "runs"
    out_dir.mkdir()
    secret = "AIzaSyFinalRoundSecret1234567890abcdefghij"

    def _fake_write_handoff_file(filename: str, content: str) -> str:
        target = out_dir / filename
        target.write_text(content, encoding="utf-8")
        events.append(("write", filename))
        return str(target)

    def _fake_abort(reason: str) -> None:
        events.append(("abort", reason))

    def _fake_redact(obj: object) -> object:
        if isinstance(obj, str):
            return obj.replace(secret, "[REDACTED]")
        if isinstance(obj, dict):
            return {k: _fake_redact(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_fake_redact(v) for v in obj]
        return obj

    ns: dict[str, object] = {
        "json": json,
        "round_idx": 3,
        "MAX_AUDIT_LOOPS": 3,
        "blocking": [{"severity": "medium", "file": "src/scene.js", "detail": f"Leak test {secret}"}],
        "report": {"ok": True},
        "log": lambda msg: events.append(("log", msg)),
        "_redact_obj": _fake_redact,
        "_write_handoff_file": _fake_write_handoff_file,
        "_abort_sprint": _fake_abort,
    }
    # Wrap inside a single-iteration loop so the `break` statement is valid Python.
    mod = ast.Module(
        body=[ast.For(target=ast.Name(id="_once", ctx=ast.Store()), iter=ast.List(elts=[ast.Constant(1)], ctx=ast.Load()), body=abort_block, orelse=[])],
        type_ignores=[],
    )
    ast.fix_missing_locations(mod)
    exec(compile(mod, "<final_round_abort>", "exec"), ns)

    assert events[0] == ("write", "audit_round_3_findings.json")
    assert any(kind == "abort" for kind, _ in events)
    assert events.index(("write", "audit_round_3_findings.json")) < next(i for i, (k, _) in enumerate(events) if k == "abort")

    rep = ns["report"]
    assert isinstance(rep, dict)
    assert rep["ok"] is False
    assert rep["error"] == "max_audit_loops_exceeded"
    expected_path = str(out_dir / "audit_round_3_findings.json")
    assert rep["final_audit_findings_file"] == expected_path
    assert rep["audit_findings_files"] == [expected_path]
    written = (out_dir / "audit_round_3_findings.json").read_text(encoding="utf-8")
    assert secret not in written
    assert "[REDACTED]" in written
    parsed = json.loads(written)
    assert len(parsed) == 1 and parsed[0]["file"] == "src/scene.js"
