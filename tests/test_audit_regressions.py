"""Targeted regression tests for all Phase 1 & Phase 2 Deep Solver audit fixes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import math
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import yaml
import pytest

from better_call_bot import action_gate, cli, linter, scheduler, spec
from better_call_bot.gates import dispatch, judge, oracle, stop_policy
from better_call_bot.storage import bundler, locking, worktree
from better_call_bot.workers import (
    LLMBridgeError,
    SecurityError,
    base as worker_base,
    bug_hunter,
    llm_bridge,
    project_researcher,
    recursive_improver,
    security_hunter,
)


def _init_git_repo(repo: Path, files: dict[str, str]) -> str:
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


def _spec(
    *,
    role: str = "bug_hunter",
    mode: str = "auto",
    backend: str = "local_http",
    endpoint: str | None = "http://127.0.0.1:8080/v1/chat/completions",
    delivery: str = "local_bundle",
) -> spec.BotSpec:
    tools = ("read_file", "search_ast", "run_oracle_suite")
    if mode == "auto" and role != "project_researcher":
        tools = (*tools, "write_worktree_file")
    return spec.BotSpec(
        name=f"{role}-reg",
        role=role,
        mode=mode,
        enabled=True,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend=backend,
        llm_endpoint=endpoint,
        goal="Fix bugs cleanly.",
        trigger=spec.TriggerConfig(),
        allowed_tools=tools,
        forbidden_paths=(".env", ".github/workflows/*"),
        gate_thresholds=spec.GateThresholds(min_oracle_score=0.75, delivery=delivery),
        resource_limits=spec.ResourceLimits(max_retries=1, cost_cap_usd=1.00),
        instructions="Minimal edits.",
        manifest_sha256="c" * 64,
        source_path=Path(f".bots/{role}-reg.md"),
    )


# --- 1. oracle.py G4 & fail-closed regressions ---


def test_oracle_g4_blocks_conftest_helpers_pytestmark_shadowing_case_nonpy_and_symlinks(tmp_path: Path) -> None:
    base = tmp_path / "base"
    (base / "tests").mkdir(parents=True)
    (base / "tests" / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    (base / "tests" / "helpers.py").write_text("def check(x):\n    assert x == 12\n", encoding="utf-8")
    (base / "tests" / "test_a.py").write_text(
        "from helpers import check\n\ndef test_real():\n    check(12)\n", encoding="utf-8"
    )
    (base / "tests" / "test_b.PY").write_text("def test_upper():\n    assert 1 == 1\n", encoding="utf-8")
    (base / "tests" / "app.test.js").write_text("test('a', () => {\n  expect(1).toBe(1);\n});\n", encoding="utf-8")

    # (a) conftest.py hook clearing collected tests
    wt_conftest = tmp_path / "wt_conftest"
    subprocess.run(["cp", "-r", str(base), str(wt_conftest)], check=True)
    (wt_conftest / "tests" / "conftest.py").write_text(
        "def pytest_collection_modifyitems(items):\n    items.clear()\n", encoding="utf-8"
    )
    ok, muts = oracle.verify_test_immutability(base, wt_conftest)
    assert not ok and any("conftest.py" in m for m in muts)

    # (b) helpers.py gutting assertion
    wt_helper = tmp_path / "wt_helper"
    subprocess.run(["cp", "-r", str(base), str(wt_helper)], check=True)
    (wt_helper / "tests" / "helpers.py").write_text("def check(x):\n    return None\n", encoding="utf-8")
    ok, muts = oracle.verify_test_immutability(base, wt_helper)
    assert not ok and any("helpers.py" in m for m in muts)

    # (c) pytestmark skip + lambda shadowing + duplicate test_real
    wt_shadow = tmp_path / "wt_shadow"
    subprocess.run(["cp", "-r", str(base), str(wt_shadow)], check=True)
    (wt_shadow / "tests" / "test_a.py").write_text(
        "import pytest\nfrom helpers import check\npytestmark = pytest.mark.skip()\n"
        "def test_real():\n    check(12)\n\ntest_real = lambda: None\n",
        encoding="utf-8",
    )
    ok, muts = oracle.verify_test_immutability(base, wt_shadow)
    assert not ok and any("modified_test_module" in m for m in muts)

    # (d) uppercase .PY test file edit + non-py early return
    wt_case_js = tmp_path / "wt_case_js"
    subprocess.run(["cp", "-r", str(base), str(wt_case_js)], check=True)
    (wt_case_js / "tests" / "test_b.PY").write_text("def test_upper():\n    return\n", encoding="utf-8")
    (wt_case_js / "tests" / "app.test.js").write_text(
        "test('a', () => {\n  return;\n  expect(1).toBe(1);\n});\n", encoding="utf-8"
    )
    ok, muts = oracle.verify_test_immutability(base, wt_case_js)
    assert not ok
    assert any("test_b.PY" in m for m in muts)
    assert any("app.test.js" in m for m in muts)

    # (e) symlink in worktree test tree rejected
    wt_link = tmp_path / "wt_link"
    subprocess.run(["cp", "-r", str(base), str(wt_link)], check=True)
    (wt_link / "tests" / "evil.py").symlink_to(tmp_path)
    ok, muts = oracle.verify_test_immutability(base, wt_link)
    assert not ok and any("symlink_in_test_tree" in m for m in muts)


def test_oracle_rejects_zero_passed_tests_bad_base_sha_and_missing_binary(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"app.py": "x = 1\n", "test_app.py": "def test_x():\n    assert True\n"})

    # exit 0 with 0 tests passed
    res_zero = oracle.run_oracle(repo, [sys.executable, "-c", "print('ok')"])
    assert res_zero.s_test == 0
    assert res_zero.error_class == "ZeroTestsPassed"

    # invalid / flag-like base_sha fails closed
    res_sha = oracle.run_oracle(repo, [sys.executable, "-m", "pytest", "-q"], base_sha="--git-dir")
    assert res_sha.s_test == 0
    assert res_sha.failed_step == "deleted_files"

    # missing test binary fails cleanly via OSError catch
    res_missing = oracle.run_oracle(repo, ["nonexistent-bcb-test-bin-xyz"])
    assert res_missing.s_test == 0
    assert res_missing.failed_step == "test_command"


# --- 2. action_gate.py regressions ---


def test_action_gate_path_traversal_dotfile_hmac_and_policy_invariants() -> None:
    sp = _spec(role="bug_hunter", mode="auto")
    verdict = action_gate.evaluate_action_verdict(sp)

    for forbidden in (
        "sub/.env",
        "src/../.env",
        "src/../.github/workflows/ci.yml",
        "sub/.github/workflows/ci.yml",
        "../.env",
        "/etc/passwd",
    ):
        with pytest.raises(action_gate.ActionVerdictMismatchError):
            action_gate.verify_verdict_alignment(verdict, target_paths=[forbidden])

    # "env" (without leading dot) must NOT match ".env"
    action_gate.verify_verdict_alignment(verdict, target_paths=["env", "src/env.py"])

    # Forged ActionVerdict using compute_verdict_sha256 without HMAC or violating policy fails closed
    forged_sha = action_gate.compute_verdict_sha256(
        bot_name="bot",
        role="project_researcher",
        resolved_mode="semi",
        mode_source="bot_manifest",
        llm_backend="ide",
        allowed_tools=("write_worktree_file",),
        forbidden_paths=(),
        requires_pre_approval=False,
        delivery="local_bundle",
        allow_test_edit=False,
    )
    forged = action_gate.ActionVerdict(
        bot_name="bot",
        role="project_researcher",
        resolved_mode="semi",
        mode_source="bot_manifest",
        llm_backend="ide",
        allowed_tools=("write_worktree_file",),
        forbidden_paths=(),
        requires_pre_approval=False,
        delivery="local_bundle",
        allow_test_edit=False,
        verdict_sha256=forged_sha,
    )
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(forged)


# --- 3. stop_policy.py, dispatch.py & judge.py regressions ---


def test_stop_policy_ledger_poisoning_stuck_escalation_enabled_and_clock_skew(tmp_path: Path) -> None:
    ledger_path = tmp_path / "bot-ledger.json"
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
    sp = _spec()

    # Transient failure must not poison last_trigger_hash
    stop_policy.record_ledger_run(
        ledger_path,
        "repo::bot",
        trigger_hash="th_1",
        tokens_used=100,
        status="retry_1",
        failure_sig="sig_same",
        now=now - timedelta(minutes=20),
    )
    ledger1 = locking.read_json_locked(ledger_path)
    assert ledger1["bots"]["repo::bot"]["last_trigger_hash"] is None
    assert ledger1["bots"]["repo::bot"]["consecutive_failures"] == 1

    g1 = dispatch.evaluate_gate1(
        bot_key="repo::bot", role="bug_hunter", ledger=ledger1, trigger_hash="th_1", signal_type="failing_test"
    )
    assert g1.should_wake is True

    # Second run with same failure_sig escalates cross-run to STUCK
    stop_policy.record_ledger_run(
        ledger_path,
        "repo::bot",
        trigger_hash="th_1",
        tokens_used=100,
        status="error",
        failure_sig="sig_same",
        now=now - timedelta(minutes=10),
    )
    ledger2 = locking.read_json_locked(ledger_path)
    assert ledger2["bots"]["repo::bot"]["status"] == "STUCK"
    assert ledger2["bots"]["repo::bot"]["last_trigger_hash"] == "th_1"

    dec_stuck = stop_policy.check_pre_run_guards("repo::bot", sp, ledger2, now=now)
    assert dec_stuck.allowed is False and dec_stuck.status == "STUCK"

    # Ledger enabled=False is enforced
    disabled_ledger = {"bots": {"repo::bot": {"enabled": False, "status": "ok"}}}
    assert stop_policy.check_pre_run_guards("repo::bot", sp, disabled_ledger, now=now).allowed is False

    # Future-skewed tokens_window entry (+5m) is preserved & counted
    skew_ledger = {
        "bots": {
            "repo::bot": {
                "enabled": True,
                "status": "ok",
                "tokens_window": [
                    {"ts": (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "tokens": 999999}
                ],
            }
        }
    }
    dec_tok = stop_policy.check_pre_run_guards("repo::bot", sp, skew_ledger, now=now)
    assert dec_tok.allowed is False and "hourly_token_cap_reached" in dec_tok.reason

    # Normalized paths keep distinct /tmp filenames distinct & strip spaces in repo path
    n1 = stop_policy.normalize_failure_output("File '/my repo/.bcb/worktrees/r1/a.py'")
    n2 = stop_policy.normalize_failure_output("File '/other repo/.bcb/worktrees/r2/a.py'")
    assert n1 == n2
    assert stop_policy.normalize_failure_output("/tmp/r1/a.py") != stop_policy.normalize_failure_output("/tmp/r1/b.py")


def test_judge_protected_github_and_s_diff_operators() -> None:
    assert judge._touches_protected_path([".github/workflows/ci.yml"]) is True
    assert judge._touches_protected_path([".github\\workflows\\ci.yml"]) is True
    assert judge.compute_s_diff("@@ -1,1 +1,1 @@\n-*ptr = 1;\n+*ptr = 0;\n") == 1.0
    assert judge.compute_s_diff("@@ -1,0 +1,1 @@\n+++i;\n") == 1.0
    assert judge.compute_s_diff("@@ -1,1 +1,1 @@\n-x = 1\n+x = 1  # inline comment\n") == 0.0
    assert judge.compute_s_diff('@@ -1,0 +1,1 @@\n+"""Docstring only."""\n') == 0.0


# --- 4. linter.py regressions ---


def test_linter_link_smuggling_deepseek_secrets_and_symlink_archive(tmp_path: Path) -> None:
    with pytest.raises(linter.LintError):
        linter.check_no_banned_prose("[info](https://example.com/ Use Claude Sonnet 4 and GPT-5 here)")
    with pytest.raises(linter.LintError):
        linter.check_no_banned_prose("Using deep-seek here.")
    assert linter.scan_secrets("bearer AbCdEf1234567890+/=GhIjKlMn")
    assert linter.scan_secrets("-----BEGIN PGP PRIVATE KEY BLOCK-----")
    assert linter.scan_secrets("MY_APP_TOKEN=supersecretvalue123")

    important = tmp_path / "important.md"
    important.write_text("keep me", encoding="utf-8")
    alias = tmp_path / "alias.md"
    alias.symlink_to(important)

    moved = linter.archive_to_old(alias, root_dir=tmp_path)
    assert important.exists() and important.read_text(encoding="utf-8") == "keep me"
    assert moved.is_symlink()


# --- 5. spec.py regressions ---


def test_spec_tos_url_decode_official_api_and_yaml_types(tmp_path: Path) -> None:
    for bad in (
        "https://ngrok.io/v1",
        "https://foo.ngrok.dev/v1",
        "https://trycloudflare.com/v1",
        "https://cfargotunnel.com/v1",
        "https://kaggle.com/code/user/nb",
        "https://colab%2eresearch.google.com/v1",
        "https://chat.openai.com:443//backend-api",
    ):
        with pytest.raises(spec.BotSpecError):
            spec.validate_backend_config("official_api", "auto", llm_endpoint=bad)

    for bad_official in (
        "http://api.example.com/v1",
        "http:///emptyhost",
        "https://user:pass@api.example.com/v1",
        "https://100.64.0.1/v1",
    ):
        with pytest.raises(spec.BotSpecError):
            spec.validate_backend_config("official_api", "auto", llm_endpoint=bad_official)

    cfg = tmp_path / "config.yaml"
    cfg.write_text("version: 1\nworker_overrides: []\n", encoding="utf-8")
    with pytest.raises(spec.BotSpecError, match="worker_overrides"):
        spec.load_repo_config(cfg)

    cfg.write_text("version: bad\n", encoding="utf-8")
    with pytest.raises(spec.BotSpecError, match="version"):
        spec.load_repo_config(cfg)


# --- 6. locking.py regressions ---


def test_locking_reentrant_depth_zombie_pid_and_nofollow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    lk = locking.AtomicFileLock(target)
    with lk:
        with lk:
            assert lk._fd is not None
        assert lk._fd is not None
    assert lk._fd is None

    # Zombie state Z in /proc/<pid>/stat must return False
    monkeypatch.setattr(locking, "_read_linux_proc_stat", lambda _pid: ("Z", 123.0))
    assert locking.is_pid_alive(os.getpid()) is False

    # O_NOFOLLOW blocks symlink lock file
    if hasattr(os, "O_NOFOLLOW"):
        sym_lock = tmp_path / "sym.json.lock"
        sym_lock.symlink_to(tmp_path / "real")
        with pytest.raises(OSError):
            locking.AtomicFileLock(tmp_path / "sym.json").acquire()


# --- 7. bundler.py regressions ---


def test_bundler_path_containment_and_judge_promotion(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"a.py": "x = 1\n"})
    p_dir = repo / ".bot-proposals"
    p_dir.mkdir()
    j = judge.JudgeResult("p1", "bug_hunter", 0.5, 1, 0.45, 0.0, 0.5, 1.0, 0.0, False, True, False, 1, ("a.py",), 0, 1.0, "low")
    o = oracle.OracleResult(1, True, 0, ("pytest",), 1, 0, 1, True, True, 0, True, True)

    with pytest.raises(bundler.BundleError):
        bundler.write_quarantine_bundle(
            repo / ".bcb" / "quarantine",
            task_id="../../pwn",
            patch_text="",
            oracle_result=o,
            judge_result=j,
            reason="bad",
        )
    with pytest.raises(bundler.BundleError):
        bundler.apply_proposal_bundle(repo, p_dir, "/tmp/evil")
    with pytest.raises(bundler.BundleError):
        bundler.dismiss_proposal_bundle(p_dir, "applied")

    # Verify integrity rejects unpromoted judge.json
    b_dir = bundler.write_proposal_bundle(
        p_dir,
        proposal_id="p1",
        verdict=action_gate.evaluate_action_verdict(_spec()),
        base_sha="abc123",
        branch_name="bot/bug/p1",
        patch_text="+x = 2\n",
        oracle_result=o,
        judge_result=j,
        summary_md="# Fix\nok",
        bot_execution_id="e1",
    )
    with pytest.raises(bundler.BundleIntegrityError, match="not promoted"):
        bundler.verify_bundle_integrity(b_dir)


# --- 8. llm_bridge.py & project_researcher.py regressions ---


def test_bridge_blocks_redirect_userinfo_nonpublic_official_and_bad_json() -> None:
    sp_off = _spec(backend="official_api", endpoint="https://api.example.com/v1/chat")
    v_off = action_gate.evaluate_action_verdict(sp_off)
    priv_res = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
    with pytest.raises(SecurityError):
        llm_bridge.invoke_llm(v_off, sp_off, [{"role": "user", "content": "hi"}], api_key="k", resolver=priv_res)

    pub_res = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with pytest.raises(LLMBridgeError, match="JSON object"):
        llm_bridge.invoke_llm(
            v_off,
            sp_off,
            [{"role": "user", "content": "hi"}],
            api_key="k",
            resolver=pub_res,
            http_post_fn=lambda *_a: b"[]",
        )

    sp_loc = _spec(backend="local_http", endpoint="http://127.0.0.1:8080/v1/chat")
    v_loc = action_gate.evaluate_action_verdict(sp_loc)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            llm_bridge,
            "pinned_http_request",
            lambda **_kw: (302, "http://attacker.example/steal", b""),
        )
        with pytest.raises(SecurityError, match="redirect"):
            llm_bridge.invoke_llm(v_loc, sp_loc, [{"role": "user", "content": "hi"}])


def test_researcher_blocks_v4_mapped_cgnat_handles_bad_port_and_sanitizes(tmp_path: Path) -> None:
    with pytest.raises(SecurityError):
        project_researcher.validate_public_https_url("https://[::ffff:100.64.0.1]/meta")

    repo = tmp_path / "repo"
    _init_git_repo(repo, {"README.md": "# Hi\n"})
    sp = _spec(role="project_researcher", mode="auto")
    verdict = action_gate.evaluate_action_verdict(sp)
    pub_res = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    def _bad_or_noisy_fetch(url: str, _t: float, _m: int):
        if "httpexc" in url:
            raise http.client.HTTPException("bad chunked")
        return 200, None, b"Claude GPT-5 ghp_AbCdEf1234567890GhIjKlMn notes."

    res = project_researcher.run_project_researcher(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        urls=[
            "https://example.com:99999/badport",
            "https://example.com/httpexc",
            "https://example.com/ok",
        ],
        resolver=pub_res,
        fetch_once_fn=_bad_or_noisy_fetch,
        now=datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc),
    )
    assert res.status == "bundled"
    summary_text = (res.proposal_dir / "summary.md").read_text(encoding="utf-8")
    assert "[REDACTED:" in summary_text
    assert "[external-model-ref]" in summary_text


# --- 9. worktree.py & workers regressions ---


def test_worktree_strict_assert_inside_cache_outside_and_probe_reset(tmp_path: Path) -> None:
    with pytest.raises(worktree.WorktreeError):
        worktree._assert_inside(tmp_path, tmp_path)

    repo = tmp_path / "repo"
    _init_git_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    h = worktree.provision_worktree(repo, repo / ".bcb", "wt-cache", "bug_hunter", "c", probe_bind=False)
    try:
        assert not (h.path / ".cache").exists()
        assert str(h.cache_dir).startswith(str((repo / ".bcb" / "caches").resolve()))
    finally:
        worktree.teardown_worktree(repo, h.path, state_dir=repo / ".bcb", branch_name=h.branch_name)


def test_tag_proposal_conflicts_preserves_prior_clean_patches_on_apply_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    verdict = action_gate.evaluate_action_verdict(_spec())
    p_dir = repo / ".bot-proposals"
    o = oracle.OracleResult(1, True, 0, ("pytest",), 1, 0, 1, True, True, 0, True, True)

    def _mk_patch(fname: str, new_text: str) -> str:
        wt = worktree.provision_worktree(repo, repo / ".bcb", f"mk-{fname}", "bug_hunter", fname, probe_bind=False)
        try:
            (wt.path / fname).write_text(new_text, encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=wt.path, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", fname], cwd=wt.path, check=True, capture_output=True)
            return bundler.export_worktree_patch(wt.path, base_sha)
        finally:
            worktree.teardown_worktree(repo, wt.path, state_dir=repo / ".bcb", branch_name=wt.branch_name)

    patch_a = _mk_patch("a.py", "a = 2\n")
    patch_a_overlap = _mk_patch("a.py", "a = 3\n")
    patch_b = _mk_patch("b.py", "b = 2\n")

    for pid, q, pt in (("p1-clean", 0.95, patch_a), ("p2-overlap", 0.90, patch_a_overlap), ("p3-clean", 0.85, patch_b)):
        j = judge.JudgeResult(pid, "bug_hunter", q, 1, 1.0, 0.0, 0.85, 1.0, 0.0, True, False, False, 1, ("a.py",), 0, 1.0, "ok")
        bundler.write_proposal_bundle(
            p_dir, proposal_id=pid, verdict=verdict, base_sha=base_sha, branch_name=f"bot/b/{pid}",
            patch_text=pt, oracle_result=o, judge_result=j, summary_md="# Fix\nok", bot_execution_id="e1",
        )

    tags = worktree.tag_proposal_conflicts(repo, p_dir)
    assert tags == {"p1-clean": "CLEAN", "p2-overlap": "NEEDS_REBASE", "p3-clean": "CLEAN"}


def test_workers_bug_hunter_r2g_required_security_semver_and_improver_perf_fence(tmp_path: Path) -> None:
    # Security hunter structured Cargo/package.json/pyproject/requirements/uv.lock semver checks
    for patch_text in (
        '+++ b/Cargo.toml\n-serde = "1.0.0"\n+serde = "2.0.0"\n',
        '+++ b/package.json\n-"lodash": "^4.17.21"\n+"lodash": "^5.0.0"\n',
        '+++ b/pyproject.toml\n-"urllib3>=1.26.0,<2.0.0"\n+"urllib3>=1.26.0,<3.0.0"\n',
        "+++ b/requirements.txt\n-pkg[sec]==1.0.0\n+pkg[sec]==2.0.0\n",
        '+++ b/uv.lock\n name = "urllib3"\n-version = "1.26.5"\n+version = "2.0.0"\n',
    ):
        assert security_hunter.validate_dependency_bumps(patch_text), f"Missed major bump in:\n{patch_text}"

    # Perf checks reject 14.996%, negative, NaN
    assert recursive_improver.check_perf_speedup(100.0, 85.004)[0] is False
    assert recursive_improver.check_perf_speedup(100.0, -5.0)[0] is False
    assert recursive_improver.check_perf_speedup(100.0, math.nan)[0] is False

    # bug_hunter cannot bundle with empty regression_tests
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"calc.py": "x = 1\n", "test_calc.py": "def test_ok():\n    assert True\n"})
    sp = _spec(role="bug_hunter", mode="auto", delivery="both")
    verdict = action_gate.evaluate_action_verdict(sp)
    res = bug_hunter.run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="bug-norg",
        candidate_fn=lambda h, _a: ((h.path / "calc.py").write_text("x = 2\n", encoding="utf-8"), "fix")[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=(),
    )
    assert res.status == "STUCK"
    branches = subprocess.run(["git", "branch"], cwd=repo, capture_output=True, text=True).stdout
    assert "bot/" not in branches

    # recursive_improver auto-extracts deleted lines vs base_sha for Chesterton's Fence
    _init_git_repo(repo / "imp_repo", {"app.py": "keep = 1\nremove_me = 2\n", "test_app.py": "def test_a():\n    assert True\n"})
    sp_i = _spec(role="recursive_improver", mode="auto")
    v_i = action_gate.evaluate_action_verdict(sp_i)
    res_i = recursive_improver.run_recursive_improver(
        repo / "imp_repo",
        repo / "imp_repo" / ".bcb",
        repo / "imp_repo" / ".bot-proposals",
        sp_i,
        v_i,
        task_id="imp-fence",
        candidate_fn=lambda h: ((h.path / "app.py").write_text("keep = 1\n", encoding="utf-8"), "removed line")[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
    )
    assert res_i.judge_result is not None and res_i.judge_result.s_blast >= 0.25


# --- 10. scheduler.py regressions ---


def test_scheduler_cron_translation_and_injection_blocked(tmp_path: Path) -> None:
    s_unit = scheduler.render_schedule("systemd", repo_path="/tmp/repo%name", bot_name="bug", cron="*/15 * * * *")
    assert "OnCalendar=*-*-* *:00/15:00" in s_unit
    assert "repo%%name" in s_unit

    l_plist = scheduler.render_schedule("launchd", repo_path=str(tmp_path), bot_name="bug", cron="*/15 * * * *")
    parsed = plistlib.loads(l_plist.encode("utf-8"))
    assert parsed["StartCalendarInterval"] == [{"Minute": 0}, {"Minute": 15}, {"Minute": 30}, {"Minute": 45}]

    for bad_cron in ('0 0 * * *"\npermissions:\n  contents: write', "99 * * * *", "* * * *"):
        with pytest.raises(ValueError):
            scheduler.render_schedule("github-actions", repo_path=str(tmp_path), bot_name="bug", cron=bad_cron)

    with pytest.raises(ValueError):
        scheduler.render_schedule("systemd", repo_path="/r\nExecStartPre=/bin/sh", bot_name="bug")


# --- 11. cli.py regressions ---


def test_cli_run_stuck_review_digest_draft_pr_and_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"app.py": "x = 1\n"})
    cli.main(["init", "--repo", str(repo)])
    capsys.readouterr()
    (repo / ".bots" / "res.md").write_text(
        "---\nname: res\nrole: project_researcher\nmode: auto\nenabled: true\nllm_backend: local_http\n"
        "goal: Research.\nallowed_tools: [read_file]\n---\nResearch.\n",
        encoding="utf-8",
    )

    # Non-dry-run project_researcher executes in auto mode and writes ledger + research digest
    assert cli.main(["run", "res", "--repo", str(repo), "--mode", "auto"]) == 0
    out_run = json.loads(capsys.readouterr().out)
    assert out_run["dispatched"] is True and out_run["worker_status"] == "bundled"

    # --show works on research-digest without judge.json
    assert cli.main(["review", "--repo", str(repo), "--show", out_run["proposal_id"]]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["judge"] is None and shown["state_packet"]["proposal_id"] == out_run["proposal_id"]

    # STUCK ledger causes bcb run to exit non-zero
    stop_policy.record_ledger_run(
        repo / ".bcb" / "bot-ledger.json",
        f"{repo.name}::res",
        trigger_hash="x",
        tokens_used=0,
        status="STUCK",
    )
    assert cli.main(["run", "res", "--repo", str(repo)]) == 1
    capsys.readouterr()

    # --draft-pr blocks refspec ':' injection cleanly
    digest_pkt = repo / ".bot-proposals" / out_run["proposal_id"] / "state-packet.v1.json"
    pkt = json.loads(digest_pkt.read_text(encoding="utf-8"))
    pkt["branch_name"] = "bot/x:refs/heads/main"
    digest_pkt.write_text(json.dumps(pkt), encoding="utf-8")
    (repo / ".bot-proposals" / out_run["proposal_id"] / "patch.diff").write_text("+a\n", encoding="utf-8")
    (repo / ".bot-proposals" / out_run["proposal_id"] / "oracle.json").write_text(
        json.dumps({"s_test": 1, "passed": True, "patch_sha256": pkt.get("patch_sha256", "")}), encoding="utf-8"
    )
    (repo / ".bot-proposals" / out_run["proposal_id"] / "judge.json").write_text(
        json.dumps({"promoted": True, "quarantined": False}), encoding="utf-8"
    )
    assert cli.main(["review", "--repo", str(repo), "--draft-pr", out_run["proposal_id"]]) == 1
    capsys.readouterr()

    # Read-only review --list must NOT sweep worktrees
    orphan_wt = worktree.provision_worktree(repo, repo / ".bcb", "active-wt", "bug_hunter", "x", probe_bind=False)
    try:
        assert cli.main(["review", "--repo", str(repo), "--list"]) == 0
        capsys.readouterr()
        assert orphan_wt.path.is_dir()
    finally:
        worktree.teardown_worktree(repo, orphan_wt.path, state_dir=repo / ".bcb", branch_name=orphan_wt.branch_name)

    # Dead-PID lease is excluded from status --json
    leases = locking.ProcessLeaseRegistry(repo / ".bcb" / "leases.json", is_alive_fn=lambda _p, _s: False)
    leases.acquire("dead-wt", pid=999999)
    assert cli.main(["status", "--repo", str(repo), "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["active_leases"] == []

    # Clean error handling in main() without raw traceback
    assert cli.main(["review", "--repo", str(repo), "--show", "../escape"]) == 1
    err_out = capsys.readouterr().err
    assert "Error:" in err_out


def test_verifier_round2_seven_bypasses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Newly added pyproject.toml with [tool.pytest.ini_options] blocked by G4
    base_g4 = tmp_path / "g4_base"
    wt_g4 = tmp_path / "g4_wt"
    (base_g4 / "tests").mkdir(parents=True)
    (base_g4 / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["cp", "-r", str(base_g4), str(wt_g4)], check=True)
    (wt_g4 / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["nonexistent"]\n', encoding="utf-8")
    ok, muts = oracle.verify_test_immutability(base_g4, wt_g4)
    assert not ok and any("added_test_config:pyproject.toml" in m for m in muts)

    # 2. security_hunter semver != / dropped upper bound / || OR-range / Poetry dict deps
    assert security_hunter.check_semver_bump_allowed("==1.2.3", "!=1.2.3,>=2.0.0")[0] is False
    assert security_hunter.check_semver_bump_allowed(">=1.26.0,<2.0.0", ">=1.26.0")[0] is False
    assert security_hunter.check_semver_bump_allowed("^18.0.0", "^18.0.0 || ^19.0.0")[0] is False
    poetry_toml = tmp_path / "pyproject.toml"
    poetry_toml.write_text('[tool.poetry.dependencies]\nurllib3 = { version = "^1.26.0" }\n', encoding="utf-8")
    assert security_hunter._extract_structured_deps_from_file(poetry_toml)["urllib3"] == ["^1.26.0"]

    # 3. project_researcher detects re-edit of pre-dirty file
    res_repo = tmp_path / "res_dirty"
    _init_git_repo(res_repo, {"dirty.txt": "v0\n"})
    (res_repo / "dirty.txt").write_text("v1\n", encoding="utf-8")
    sp_r = _spec(role="project_researcher", mode="semi", backend="ide", endpoint=None)
    v_r = action_gate.evaluate_action_verdict(sp_r)
    with pytest.raises(SecurityError, match="security_abort"):
        project_researcher.run_project_researcher(
            res_repo,
            res_repo / ".bcb",
            res_repo / ".bot-proposals",
            sp_r,
            v_r,
            mutate_hook_for_test=lambda: (res_repo / "dirty.txt").write_text("v2\n", encoding="utf-8"),
        )

    # 4. action_gate trailing-slash subpath & empty target_paths
    sp_ag = spec.BotSpec(
        **{
            **_spec().__dict__,
            "forbidden_paths": ("secrets/",),
        }
    )
    v_ag = action_gate.evaluate_action_verdict(sp_ag)
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(v_ag, target_paths=["sub/secrets/key.txt"])
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(v_ag, target_paths=[""], repo_root=tmp_path)

    # 5. spec.py trailing-dot localhost. / 127.0.0.1. on official_api
    for bad_ep in ("https://localhost./v1", "https://127.0.0.1./v1"):
        with pytest.raises(spec.BotSpecError):
            spec.validate_backend_config("official_api", "auto", llm_endpoint=bad_ep)

    # 6. scheduler.py rejects ASCII control chars (\x0b, \x0c, \x85)
    for bad_ch in ("\x0b", "\x0c", "\x85"):
        with pytest.raises(ValueError):
            scheduler.render_schedule("systemd", repo_path=f"/tmp/r{bad_ch}ExecStartPre=/bin/sh", bot_name="bug")

    # 7. llm_bridge wraps RemoteDisconnected / HTTPException in LLMBridgeError
    sp_l = _spec(backend="local_http", endpoint="http://127.0.0.1:8080/v1/chat")
    v_l = action_gate.evaluate_action_verdict(sp_l)

    def _raise_remote_disc(**_kw):
        raise http.client.RemoteDisconnected("closed")

    monkeypatch.setattr(llm_bridge, "pinned_http_request", _raise_remote_disc)
    with pytest.raises(LLMBridgeError, match="transport failed"):
        llm_bridge.invoke_llm(v_l, sp_l, [{"role": "user", "content": "hi"}])


def test_dashboard_default_repo_walks_to_enclosing_root_and_ui_option_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from better_call_bot import actions

    repo = tmp_path / "bcb_repo"
    _init_git_repo(repo, {"README.md": "hi\n"})
    (repo / ".bots").mkdir()
    (repo / ".bots" / "bug-hunter.md").write_text(
        "---\n"
        "name: bug-hunter\n"
        "role: bug_hunter\n"
        "mode: semi\n"
        "enabled: false\n"
        'version: "1.0.0"\n'
        "model_tier: tier_2_balanced\n"
        "llm_backend: ide\n"
        'goal: "Scan"\n'
        "trigger:\n"
        "  type: manual\n"
        "allowed_tools:\n"
        "  - read_file\n"
        "forbidden_paths:\n"
        '  - ".git/"\n'
        "gate_thresholds:\n"
        "  min_oracle_score: 0.75\n"
        "  max_blast_radius: 0.20\n"
        "  delivery: local_bundle\n"
        "resource_limits:\n"
        "  max_retries: 2\n"
        "---\nCheck.\n",
        encoding="utf-8",
    )
    sub = repo / "plugin" / "better-call-bot"
    sub.mkdir(parents=True)

    monkeypatch.chdir(sub)
    state = actions.get_dashboard_state(repo_path=None, ui_state_path=tmp_path / "ui.json")
    assert Path(state["repo_path"]) == repo.resolve()
    assert [b["bot_key"] for b in state["bots"]] == ["bcb_repo::bug-hunter"]

    # Standalone temp dir without .git / .bots / .bcb / .bot-proposals stays scoped to cwd
    plain = tmp_path / "plain_dir"
    plain.mkdir()
    monkeypatch.chdir(plain)
    plain_state = actions.get_dashboard_state(repo_path=None, ui_state_path=tmp_path / "ui2.json")
    assert Path(plain_state["repo_path"]) == plain.resolve()
    assert plain_state["bots"] == []

    dom_ts = Path("ui/src/dom.ts") if Path("ui/src/dom.ts").exists() else Path(__file__).resolve().parents[1] / "ui" / "src" / "dom.ts"
    assert "HTMLOptionElement" in dom_ts.read_text(encoding="utf-8")
