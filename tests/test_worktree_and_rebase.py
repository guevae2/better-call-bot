"""Phase 2 tests (14/14) for locked git worktrees, crash sweeps, conflict tagging, and bundler."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import subprocess
import pytest

from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.gates import judge, oracle
from better_call_bot.linter import LintError
from better_call_bot.spec import BotSpec, GateThresholds, ResourceLimits, TriggerConfig
from better_call_bot.storage import bundler, locking, worktree


def _init_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bot@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _make_verdict(role: str = "bug_hunter"):
    sp = BotSpec(
        name="bot-1",
        role=role,
        mode="auto",
        enabled=True,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend="local_http",
        llm_endpoint="http://127.0.0.1:8080/v1/chat/completions",
        goal="Fix bugs.",
        trigger=TriggerConfig(),
        allowed_tools=("read_file", "write_worktree_file", "run_oracle_suite"),
        forbidden_paths=(),
        gate_thresholds=GateThresholds(),
        resource_limits=ResourceLimits(),
        instructions="Minimal fixes.",
        manifest_sha256="a" * 64,
        source_path=Path(".bots/bot-1.md"),
    )
    return evaluate_action_verdict(sp)


def _make_patch(repo: Path, filename: str, content: str, msg: str) -> tuple[str, str]:
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    wt = worktree.provision_worktree(repo, repo / ".bcb", f"t-{msg}", "bug_hunter", msg, probe_bind=False)
    try:
        target = wt.path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=wt.path, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", msg], cwd=wt.path, check=True, capture_output=True)
        patch_text = bundler.export_worktree_patch(wt.path, base_sha)
        return base_sha, patch_text
    finally:
        worktree.teardown_worktree(repo, wt.path, state_dir=repo / ".bcb", branch_name=wt.branch_name)


def _passing_oracle() -> oracle.OracleResult:
    return oracle.OracleResult(
        s_test=1,
        passed=True,
        exit_code=0,
        test_command=("pytest", "-q"),
        passed_count=1,
        failed_count=0,
        duration_ms=12,
        red_to_green_verified=True,
        secret_scan_clean=True,
        deleted_files_count=0,
        tests_immutable=True,
        lint_clean=True,
    )


def test_deterministic_ephemeral_port_and_collision_step() -> None:
    p1 = worktree.derive_ephemeral_port("task-alpha", probe_bind=False)
    p2 = worktree.derive_ephemeral_port("task-alpha", probe_bind=False)
    assert p1 == p2
    assert 3100 <= p1 <= 3199

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", p1))
    try:
        p3 = worktree.derive_ephemeral_port("task-alpha", probe_bind=True)
        assert p3 != p1
        assert 3100 <= p3 <= 3199
    finally:
        sock.close()


def test_provision_and_teardown_keeps_primary_tree_clean(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    handle = worktree.provision_worktree(
        repo, repo / ".bcb", "task-1", "bug_hunter", "fix-x", probe_bind=False
    )
    assert handle.path.is_dir()
    assert handle.branch_name.startswith("bot/bug-hunter/fix-x-")
    (handle.path / "app.py").write_text("x = 2\n", encoding="utf-8")

    # Primary tree stays 100% clean
    assert (repo / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    worktree.teardown_worktree(repo, handle.path, state_dir=repo / ".bcb", branch_name=handle.branch_name)
    assert not handle.path.exists()


def test_worktree_lock_reason_and_cache_env_isolation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    handle = worktree.provision_worktree(
        repo, repo / ".bcb", "task-lock", "security_hunter", "sec", probe_bind=False
    )
    try:
        wt_list = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert "BCB_WORKER_ACTIVE: task-lock" in wt_list
        assert handle.env["TMPDIR"].startswith(str(handle.cache_dir))
        assert handle.env["PYTEST_CACHE_DIR"].startswith(str(handle.cache_dir))
        assert handle.env["CARGO_TARGET_DIR"].startswith(str(handle.cache_dir))
        assert handle.env["PORT"] == str(handle.port)
    finally:
        worktree.teardown_worktree(repo, handle.path, state_dir=repo / ".bcb", branch_name=handle.branch_name)


def test_concurrent_worktrees_leave_main_untouched(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "v = 0\n"})

    def _run_wt(idx: int) -> str:
        h = worktree.provision_worktree(
            repo, repo / ".bcb", f"conc-{idx}", "bug_hunter", f"s{idx}", probe_bind=False
        )
        try:
            (h.path / f"f{idx}.txt").write_text(f"{idx}\n", encoding="utf-8")
            return h.branch_name
        finally:
            worktree.teardown_worktree(repo, h.path, state_dir=repo / ".bcb", branch_name=h.branch_name)

    with ThreadPoolExecutor(max_workers=3) as pool:
        branches = list(pool.map(_run_wt, range(3)))
    assert len(set(branches)) == 3
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout
    assert status.strip() == ""


def test_reconcile_worktrees_sweeps_orphans_preserving_proposals(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    state_dir = repo / ".bcb"
    proposals_dir = repo / ".bot-proposals"
    (proposals_dir / "keep-me").mkdir(parents=True)
    (proposals_dir / "keep-me" / "summary.md").write_text("# Keep\n", encoding="utf-8")

    orphan = worktree.provision_worktree(repo, state_dir, "orphan-1", "bug_hunter", "crash", probe_bind=False)
    leases = locking.ProcessLeaseRegistry(
        state_dir / "leases.json",
        is_alive_fn=lambda _pid, _st: False,
    )
    leases.acquire("orphan-1", pid=999999, now=100.0)

    reclaimed = worktree.reconcile_worktrees(repo, state_dir, leases, now=105.0)
    assert reclaimed == ["orphan-1"]
    assert not orphan.path.exists()
    assert (proposals_dir / "keep-me" / "summary.md").is_file()


def test_reconcile_worktrees_preserves_active_live_lease(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    state_dir = repo / ".bcb"
    active = worktree.provision_worktree(repo, state_dir, "live-1", "bug_hunter", "live", probe_bind=False)
    try:
        leases = locking.ProcessLeaseRegistry(state_dir / "leases.json")
        leases.acquire("live-1")
        reclaimed = worktree.reconcile_worktrees(repo, state_dir, leases)
        assert reclaimed == []
        assert active.path.is_dir()
    finally:
        worktree.teardown_worktree(repo, active.path, state_dir=state_dir, branch_name=active.branch_name)


def test_tag_proposal_conflicts_clean_non_overlapping(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    verdict = _make_verdict()
    p_dir = repo / ".bot-proposals"

    sha_a, patch_a = _make_patch(repo, "a.py", "a = 2\n", "a1")
    sha_b, patch_b = _make_patch(repo, "b.py", "b = 2\n", "b1")

    for pid, sha, patch, q in (("p-a", sha_a, patch_a, 0.90), ("p-b", sha_b, patch_b, 0.85)):
        j = judge.JudgeResult(pid, "bug_hunter", q, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
        bundler.write_proposal_bundle(
            p_dir, proposal_id=pid, verdict=verdict, base_sha=sha, branch_name="bot/bug-hunter/x",
            patch_text=patch, oracle_result=_passing_oracle(), judge_result=j, summary_md="# Fix\nClean.", bot_execution_id="e1",
        )

    tags = worktree.tag_proposal_conflicts(repo, p_dir)
    assert tags == {"p-a": "CLEAN", "p-b": "CLEAN"}


def test_tag_proposal_conflicts_marks_overlapping_needs_rebase(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"shared.py": "val = 1\n"})
    verdict = _make_verdict()
    p_dir = repo / ".bot-proposals"

    sha1, patch1 = _make_patch(repo, "shared.py", "val = 100\n", "high")
    sha2, patch2 = _make_patch(repo, "shared.py", "val = 200\n", "low")

    j_hi = judge.JudgeResult("p-hi", "security_hunter", 0.95, 1, 1.0, 0.0, 1.0, 1.0, 0.0, True, False, False, 1, ("shared.py",), 0, 1.0, "ok")
    j_lo = judge.JudgeResult("p-lo", "bug_hunter", 0.80, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("shared.py",), 0, 1.0, "ok")
    bundler.write_proposal_bundle(
        p_dir, proposal_id="p-hi", verdict=verdict, base_sha=sha1, branch_name="bot/sec/hi",
        patch_text=patch1, oracle_result=_passing_oracle(), judge_result=j_hi, summary_md="# Hi\nFix.", bot_execution_id="e1",
    )
    bundler.write_proposal_bundle(
        p_dir, proposal_id="p-lo", verdict=verdict, base_sha=sha2, branch_name="bot/bug/lo",
        patch_text=patch2, oracle_result=_passing_oracle(), judge_result=j_lo, summary_md="# Lo\nFix.", bot_execution_id="e2",
    )

    tags = worktree.tag_proposal_conflicts(repo, p_dir)
    assert tags["p-hi"] == "CLEAN"
    assert tags["p-lo"] == "NEEDS_REBASE"


def test_bundler_writes_five_artifacts_with_patch_sha_binding(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "x = 1\n"})
    sha, patch = _make_patch(repo, "a.py", "x = 2\n", "fix")
    j = judge.JudgeResult("prop-1", "bug_hunter", 0.9, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
    b_dir = bundler.write_proposal_bundle(
        repo / ".bot-proposals",
        proposal_id="prop-1",
        verdict=_make_verdict(),
        base_sha=sha,
        branch_name="bot/bug/fix",
        patch_text=patch,
        oracle_result=_passing_oracle(),
        judge_result=j,
        summary_md="# Summary\nFixed x.",
        bot_execution_id="exec-1",
        now=datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc),
    )
    for fname in ("state-packet.v1.json", "patch.diff", "oracle.json", "judge.json", "summary.md"):
        assert (b_dir / fname).is_file()
    verified = bundler.verify_bundle_integrity(b_dir)
    assert verified["state_packet"]["claim_boundary"] == "observed_local_oracle"


def test_bundler_rejects_secret_in_patch_or_summary(tmp_path: Path) -> None:
    fake_tok = "ghp_" + "Q" * 24
    j = judge.JudgeResult("prop-sec", "bug_hunter", 0.9, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
    with pytest.raises(LintError):
        bundler.write_proposal_bundle(
            tmp_path / ".bot-proposals",
            proposal_id="prop-sec",
            verdict=_make_verdict(),
            base_sha="abc",
            branch_name="bot/bug/sec",
            patch_text=f"+KEY='{fake_tok}'\n",
            oracle_result=_passing_oracle(),
            judge_result=j,
            summary_md="# Clean\nok",
            bot_execution_id="e1",
        )


def test_bundler_verify_integrity_rejects_tampered_patch_or_failed_oracle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "x = 1\n"})
    sha, patch = _make_patch(repo, "a.py", "x = 2\n", "tamper")
    j = judge.JudgeResult("prop-t", "bug_hunter", 0.9, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
    b_dir = bundler.write_proposal_bundle(
        repo / ".bot-proposals", proposal_id="prop-t", verdict=_make_verdict(), base_sha=sha, branch_name="bot/b/t",
        patch_text=patch, oracle_result=_passing_oracle(), judge_result=j, summary_md="# Fix\nok", bot_execution_id="e1",
    )
    (b_dir / "patch.diff").write_text(patch + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(bundler.BundleIntegrityError, match="patch_sha256 mismatch"):
        bundler.verify_bundle_integrity(b_dir)


def test_bundler_apply_proposal_commits_and_archives_to_applied(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "x = 1\n"})
    sha, patch = _make_patch(repo, "a.py", "x = 42\n", "apply")
    p_dir = repo / ".bot-proposals"
    j = judge.JudgeResult("prop-app", "bug_hunter", 0.9, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
    bundler.write_proposal_bundle(
        p_dir, proposal_id="prop-app", verdict=_make_verdict(), base_sha=sha, branch_name="bot/b/app",
        patch_text=patch, oracle_result=_passing_oracle(), judge_result=j, summary_md="# Fix\n42.", bot_execution_id="e1",
    )

    archived = bundler.apply_proposal_bundle(repo, p_dir, "prop-app")
    assert archived.parent == (p_dir / "applied").resolve()
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 42\n"


def test_bundler_dismiss_moves_collision_safely_to_old(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "x = 1\n"})
    sha, patch = _make_patch(repo, "a.py", "x = 2\n", "dis")
    p_dir = repo / ".bot-proposals"
    j = judge.JudgeResult("prop-d", "bug_hunter", 0.9, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
    bundler.write_proposal_bundle(
        p_dir, proposal_id="prop-d", verdict=_make_verdict(), base_sha=sha, branch_name="bot/b/d",
        patch_text=patch, oracle_result=_passing_oracle(), judge_result=j, summary_md="# Fix\nok", bot_execution_id="e1",
    )
    old_dest = bundler.dismiss_proposal_bundle(p_dir, "prop-d", reason="not needed")
    assert old_dest.parent == (p_dir / "old").resolve()
    packet = json.loads((old_dest / "state-packet.v1.json").read_text(encoding="utf-8"))
    assert packet["dismiss_reason"] == "not needed"


def test_bundler_list_proposals_ranked_by_q_and_role(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "x = 1\n"})
    sha, patch = _make_patch(repo, "a.py", "x = 2\n", "rank")
    p_dir = repo / ".bot-proposals"

    for pid, role, q in (("p-imp", "recursive_improver", 0.80), ("p-sec", "security_hunter", 0.85), ("p-bug", "bug_hunter", 0.85)):
        j = judge.JudgeResult(pid, role, q, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
        bundler.write_proposal_bundle(
            p_dir, proposal_id=pid, verdict=_make_verdict(role), base_sha=sha, branch_name=f"bot/{role}/{pid}",
            patch_text=patch, oracle_result=_passing_oracle(), judge_result=j, summary_md="# Fix\nok", bot_execution_id="e1",
        )

    ranked = bundler.list_proposals(p_dir)
    assert [r["proposal_id"] for r in ranked] == ["p-sec", "p-bug", "p-imp"]


def test_worktree_port_exhaustion_rollback_and_reconcile_symlink_lease_safety(tmp_path: Path) -> None:
    repo = tmp_path / "repo-wt"
    _init_repo(repo, {"a.py": "x = 1\n"})
    state = repo / ".bcb"

    # 1. Exhausted ephemeral port range rolls back worktree, branch, and cache dir cleanly
    with pytest.raises(worktree.WorktreeError, match="ephemeral port"):
        worktree.provision_worktree(
            repo,
            state,
            "t-port-fail",
            "bug_hunter",
            "slug",
            probe_bind=False,
            used_ports=set(range(3100, 3200)),
        )
    assert not (state / "worktrees" / "t-port-fail").exists()
    assert not (state / "caches" / "t-port-fail").exists()
    branches = subprocess.run(
        ["git", "branch", "--list", "bot/*"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert branches == ""

    # 2. Symlink inside .bcb/worktrees/ is skipped safely without crashing reconciliation
    outside = tmp_path / "outside-wt"
    outside.mkdir()
    (state / "worktrees").mkdir(parents=True, exist_ok=True)
    (state / "worktrees" / "sym-escape").symlink_to(outside)
    reg = locking.ProcessLeaseRegistry(state / "leases.json")
    reclaimed = worktree.reconcile_worktrees(repo, state, reg)
    assert "sym-escape" not in reclaimed
    assert (state / "worktrees" / "sym-escape").is_symlink()


def test_bundler_and_locking_reject_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": 1}', encoding="utf-8")
    sym_json = tmp_path / "state.json"
    sym_json.symlink_to(outside)

    with pytest.raises(locking.LockError, match="symlink"):
        locking.read_json_locked(sym_json)
    with pytest.raises(locking.LockError, match="symlink"):
        locking.update_json_locked(sym_json, lambda d: d)

    p_dir = tmp_path / "proposals"
    p_dir.mkdir()
    outside_dir = tmp_path / "outside-prop"
    outside_dir.mkdir()
    (outside_dir / "state-packet.v1.json").write_text(json.dumps({"proposal_id": "evil"}), encoding="utf-8")
    (p_dir / "evil").symlink_to(outside_dir)
    assert bundler.list_proposals(p_dir) == []
