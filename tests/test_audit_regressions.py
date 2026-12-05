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


def test_cycle1_linter_redos_linear_time() -> None:
    import time

    start = time.monotonic()
    linter.check_no_banned_prose("See [link](https://" + "a" * 45 + " ")
    elapsed = time.monotonic() - start
    assert elapsed < 0.1


def test_cycle1_oracle_g4_bypasses_and_clean_addition(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    (base / "tests").mkdir()
    (base / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    # 1. Added class TestBypass with unsafe class body
    wt1 = tmp_path / "wt1"
    (wt1 / "tests").mkdir(parents=True)
    (wt1 / "tests" / "test_existing.py").write_text(
        "def test_ok():\n    assert True\n\nclass TestBypass:\n    x = __import__('os')\n    def test_pwn(self):\n        assert True\n",
        encoding="utf-8",
    )
    ok1, reasons1 = oracle.verify_test_immutability(base, wt1)
    assert not ok1 and any(r.startswith("unsafe_added_test_class:") for r in reasons1)

    # 2. Decorated def test_dec with non-pytest/unittest call
    wt2 = tmp_path / "wt2"
    (wt2 / "tests").mkdir(parents=True)
    (wt2 / "tests" / "test_existing.py").write_text(
        "def test_ok():\n    assert True\n\n"
        "@evil_decorator()\ndef test_dec():\n    assert True\n",
        encoding="utf-8",
    )
    ok2, reasons2 = oracle.verify_test_immutability(base, wt2)
    assert not ok2 and any(r.startswith("unsafe_added_test_fn:") for r in reasons2)

    # 3. Unsafe new test file (pytest_configure / sys.modules mutation)
    wt3 = tmp_path / "wt3"
    (wt3 / "tests").mkdir(parents=True)
    (wt3 / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (wt3 / "tests" / "test_00_hijack.py").write_text(
        "import sys\nsys.modules['x'] = object()\n\ndef pytest_configure(config):\n    pass\n",
        encoding="utf-8",
    )
    ok3, reasons3 = oracle.verify_test_immutability(base, wt3)
    assert not ok3 and any(r.startswith("unsafe_added_test_file:") for r in reasons3)

    # 4. Added pytest.toml config
    wt4 = tmp_path / "wt4"
    (wt4 / "tests").mkdir(parents=True)
    (wt4 / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (wt4 / "pytest.toml").write_text("[pytest]\naddopts = '-k nope'\n", encoding="utf-8")
    ok4, reasons4 = oracle.verify_test_immutability(base, wt4)
    assert not ok4 and "added_test_config:pytest.toml" in reasons4

    # 5. Non-_TEST_DIRS symlink in worktree
    wt5 = tmp_path / "wt5"
    (wt5 / "tests").mkdir(parents=True)
    (wt5 / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (wt5 / "helper_dir").symlink_to(tmp_path)
    ok5, reasons5 = oracle.verify_test_immutability(base, wt5)
    assert not ok5 and "symlink_in_test_tree:helper_dir" in reasons5

    # 6. Clean pure additive test file passes
    wt6 = tmp_path / "wt6"
    (wt6 / "tests").mkdir(parents=True)
    (wt6 / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (wt6 / "tests" / "test_clean_add.py").write_text(
        "def test_addition():\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    ok6, reasons6 = oracle.verify_test_immutability(base, wt6)
    assert ok6 and reasons6 == ()


def test_cycle1_action_gate_symlink_abspath_null_and_dot_pattern(tmp_path: Path) -> None:
    import dataclasses

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    syml = tmp_path / "allowed.py"
    syml.symlink_to(tmp_path / ".env")

    sp = dataclasses.replace(
        _spec(),
        allowed_tools=("read_file", "write_worktree_file"),
        forbidden_paths=(".git/", ".env"),
    )
    verdict = action_gate.evaluate_action_verdict(sp)

    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(verdict, target_paths=["allowed.py"], repo_root=tmp_path)
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(
            verdict, target_paths=[str(tmp_path / ".git" / "config")], repo_root=tmp_path
        )
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(verdict, target_paths=["foo\x00.py"], repo_root=tmp_path)
    assert action_gate._matches_forbidden_path("src/app.py", ["."]) is None


def test_cycle1_worktree_hooks_bypass_and_deleted_bundle_not_resurrected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"app.py": "x = 1\n"})
    hooks_dir = repo / ".git" / "hooks"
    for hook_name in ("pre-commit", "commit-msg"):
        hp = hooks_dir / hook_name
        hp.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hp.chmod(0o755)

    p_dir = repo / ".bot-proposals"
    bundle_dir = p_dir / "prop-1"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "state-packet.v1.json").write_text(
        json.dumps({"proposal_id": "prop-1", "role": "bug_hunter"}),
        encoding="utf-8",
    )
    (bundle_dir / "patch.diff").write_text(
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-x = 1\n"
        "+x = 2\n",
        encoding="utf-8",
    )
    results = worktree.tag_proposal_conflicts(repo, p_dir)
    assert results == {"prop-1": "CLEAN"}

    missing_bundle = p_dir / "deleted-prop"
    assert worktree._write_rebase_status_locked(p_dir, missing_bundle, "needs_rebase") is False
    assert not missing_bundle.exists()


def test_cycle1_bundler_and_actions_corrupt_json_bytes_bool_nan(tmp_path: Path) -> None:
    from better_call_bot import actions

    repo = tmp_path / "repo"
    _init_git_repo(repo, {"app.py": "x = 1\n"})
    bdir = repo / ".bot-proposals" / "corrupt-1"
    bdir.mkdir(parents=True)
    (bdir / "proposal.json").write_text("[]", encoding="utf-8")
    (bdir / "score.json").write_text("[]", encoding="utf-8")
    (bdir / "patch.diff").write_bytes(b"\xff\xfe\x00bad")

    state = actions.get_dashboard_state(
        repo_path=str(repo),
        ui_state_path=tmp_path / "ui.json",
        run_conflict_tagger=False,
    )
    assert isinstance(state["proposals"], list)

    b_bool = repo / ".bot-proposals" / "bool-score"
    b_bool.mkdir(parents=True)
    (b_bool / "proposal.json").write_text(
        json.dumps({"id": "bool-score", "bot": "bug-hunter", "role": "bug_hunter"}),
        encoding="utf-8",
    )
    (b_bool / "score.json").write_text(
        json.dumps({"s_test": True, "s_diff": 0.9, "s_scope": 0.9, "oracle": 0.9}),
        encoding="utf-8",
    )
    (b_bool / "patch.diff").write_text("", encoding="utf-8")
    with pytest.raises(bundler.BundleIntegrityError):
        bundler.verify_bundle_integrity(b_bool)

    with pytest.raises(ValueError):
        actions._safe_float(float("nan"), field_name="s_test")
    with pytest.raises(ValueError):
        actions._safe_float(float("inf"), field_name="s_test")


def test_cycle1_dispatcher_ignores_publish_lock(tmp_path: Path) -> None:
    from better_call_bot import dispatcher

    hub = tmp_path / "hub"
    _init_git_repo(hub, {"README.md": "ok\n"})
    (hub / ".publish.lock").write_text('{"pid": 1}\n', encoding="utf-8")
    assert dispatcher._is_dirty_ignoring_claim_locks(hub) is False


def test_cycle1_security_hunter_dep_widening_and_bare_stripping(tmp_path: Path) -> None:
    base = tmp_path / "base"
    wt = tmp_path / "wt"
    base.mkdir()
    wt.mkdir()
    (base / "requirements.txt").write_text("urllib3<2\nrequests>=2,<3\n", encoding="utf-8")
    (wt / "requirements.txt").write_text("urllib3<3.0\nrequests\n", encoding="utf-8")
    patch_text = (
        "diff --git a/requirements.txt b/requirements.txt\n"
        "--- a/requirements.txt\n"
        "+++ b/requirements.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "-urllib3<2\n"
        "-requests>=2,<3\n"
        "+urllib3<3.0\n"
        "+requests\n"
    )
    violations = security_hunter.validate_worktree_dependency_bumps(base, wt, patch_text)
    assert len(violations) == 2


def test_cycle1_github_trigger_pr_metadata_and_labeled_sender(tmp_path: Path) -> None:
    from better_call_bot.gates import github_trigger

    ev1 = tmp_path / "issue_comment_pr_no_meta.json"
    ev1.write_text(
        json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "alice", "type": "User"},
                "issue": {"number": 7, "pull_request": {"url": "https://api.github.com/repos/owner/repo/pulls/7"}},
                "comment": {"body": "/bcb review", "author_association": "OWNER"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(github_trigger.GitHubTriggerAuthError):
        github_trigger.parse_and_authorize_github_event(ev1, event_name="issue_comment")

    ev2 = tmp_path / "pr_labeled_other_sender.json"
    ev2.write_text(
        json.dumps(
            {
                "action": "labeled",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "outsider", "type": "User"},
                "label": {"name": "bcb:review"},
                "pull_request": {
                    "number": 9,
                    "user": {"login": "author", "type": "User"},
                    "author_association": "OWNER",
                    "head": {"repo": {"full_name": "owner/repo"}},
                    "base": {"repo": {"full_name": "owner/repo"}},
                    "labels": [{"name": "bcb:review"}],
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(github_trigger.GitHubTriggerAuthError):
        github_trigger.parse_and_authorize_github_event(ev2, event_name="pull_request")


def test_cycle1_watcher_reset_thread_not_resurrected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from better_call_bot import watcher

    repo = tmp_path / "repo"
    repo.mkdir()
    fake_bin = tmp_path / "agentapi"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    ledger_p = tmp_path / "wake-ledger.jsonl"
    thread_p = tmp_path / "wake-thread.json"
    history_p = tmp_path / "wake-history.jsonl"
    now_iso = datetime.now(timezone.utc).isoformat()
    thread_p.write_text(
        json.dumps(
            {
                "version": 1,
                "project_slug": "bcb",
                "repo_path": str(repo.resolve()),
                "conversation_id": "conv-existing-1",
                "created_at": now_iso,
                "last_woken_at": now_iso,
                "turn_count": 1,
            }
        ),
        encoding="utf-8",
    )

    def _fake_subprocess_run(cmd, **_kwargs):
        if any("send" in str(arg) for arg in cmd):
            thread_p.unlink(missing_ok=True)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"conversationId":"conv-existing-1"}', stderr="")

    monkeypatch.setattr(watcher.subprocess, "run", _fake_subprocess_run)
    res = watcher.invoke_agentapi_wake(
        repo,
        ["notes/daily.md"],
        project_slug="bcb",
        content_sha256="a" * 64,
        ledger_path=ledger_p,
        agentapi_bin=str(fake_bin),
        thread_mode="rolling",
        thread_path=thread_p,
        history_path=history_p,
    )
    assert res["status"] == "woken"
    assert not thread_p.exists()


def test_cycle2_oracle_g4_annotations_decorators_hooks_symlinks_and_binary(tmp_path: Path) -> None:
    base = tmp_path / "base"
    (base / "tests").mkdir(parents=True)
    (base / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (base / "tests" / "fixture.bin").write_bytes(b"\x80\xfe")
    (base / "docs" / "v2").mkdir(parents=True)
    (base / "docs" / "v2" / "note.md").write_text("v2\n", encoding="utf-8")
    (base / "docs" / "latest").symlink_to(base / "docs" / "v2")

    def _mk_wt(name: str, extra_test_code: str = "") -> Path:
        wt = tmp_path / name
        (wt / "tests").mkdir(parents=True)
        (wt / "tests" / "test_existing.py").write_text(
            "import pytest\n\ndef test_ok():\n    assert True\n\n" + extra_test_code,
            encoding="utf-8",
        )
        (wt / "tests" / "fixture.bin").write_bytes(b"\x80\xfe")
        (wt / "docs" / "v2").mkdir(parents=True)
        (wt / "docs" / "v2" / "note.md").write_text("v2\n", encoding="utf-8")
        (wt / "docs" / "latest").symlink_to(wt / "docs" / "v2")
        return wt

    # 1. Return & parameter annotation bypasses + dangerous pytest decorators
    for idx, snippet in enumerate(
        [
            'def test_ret() -> exec("x=1"):\n    pass\n',
            'def test_param(a: exec("x=1")):\n    pass\n',
            '@pytest.skip("bye", allow_module_level=True)\ndef test_skipmod():\n    assert True\n',
            '@pytest.exit("ok", returncode=0)\ndef test_exitmod():\n    assert True\n',
            '@pytest.fixture(autouse=True)\ndef test_fixt():\n    pass\n',
        ]
    ):
        wt = _mk_wt(f"wt_bad_{idx}", snippet)
        ok, reasons = oracle.verify_test_immutability(base, wt)
        assert not ok, f"Expected snippet {idx} to be rejected"

    # 2. Collection hook function in newly added test file
    wt_hook = _mk_wt("wt_hook")
    (wt_hook / "tests" / "test_00_gen.py").write_text(
        "def pytest_generate_tests(metafunc):\n    pass\n",
        encoding="utf-8",
    )
    ok_hook, reasons_hook = oracle.verify_test_immutability(base, wt_hook)
    assert not ok_hook and any(r.startswith("unsafe_added_test_file:") for r in reasons_hook)

    # 3. Pre-existing unchanged non-test dir symlink (docs/latest -> v2) is tolerated
    wt_clean = tmp_path / "wt_clean"
    (wt_clean / "tests").mkdir(parents=True)
    (wt_clean / "tests" / "test_existing.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (wt_clean / "tests" / "fixture.bin").write_bytes(b"\x80\xfe")
    (wt_clean / "docs" / "v2").mkdir(parents=True)
    (wt_clean / "docs" / "v2" / "note.md").write_text("v2\n", encoding="utf-8")
    (wt_clean / "docs" / "latest").symlink_to(wt_clean / "docs" / "v2")
    ok_clean, reasons_clean = oracle.verify_test_immutability(base, wt_clean)
    assert ok_clean and reasons_clean == ()

    # 4. New dir symlink in worktree still blocked; binary fixture mutation caught
    (wt_clean / "extra_link").symlink_to(wt_clean / "docs" / "v2")
    (wt_clean / "tests" / "fixture.bin").write_bytes(b"\xff\xfd")
    ok_mut, reasons_mut = oracle.verify_test_immutability(base, wt_clean)
    assert not ok_mut
    assert "symlink_in_test_tree:extra_link" in reasons_mut
    assert "modified_test_infra_file:tests/fixture.bin" in reasons_mut


def test_cycle2_github_trigger_and_action_gate_whitespace_symlink(tmp_path: Path) -> None:
    from better_call_bot.gates import github_trigger

    ev_empty = tmp_path / "pr_empty_assoc.json"
    ev_empty.write_text(
        json.dumps(
            {
                "action": "labeled",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "alice", "type": "User"},
                "sender_author_association": "",
                "label": {"name": "bcb:run"},
                "pull_request": {
                    "number": 5,
                    "user": {"login": "alice", "type": "User"},
                    "author_association": "OWNER",
                    "head": {"repo": {"full_name": "owner/repo"}},
                    "base": {"repo": {"full_name": "owner/repo"}},
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(github_trigger.GitHubTriggerAuthError):
        github_trigger.parse_and_authorize_github_event(ev_empty, event_name="pull_request")

    ev_no_user = tmp_path / "issue_missing_user.json"
    ev_no_user.write_text(
        json.dumps(
            {
                "action": "labeled",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "outsider", "type": "User"},
                "label": {"name": "bcb:run"},
                "issue": {"number": 8, "author_association": "OWNER"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(github_trigger.GitHubTriggerAuthError):
        github_trigger.parse_and_authorize_github_event(ev_no_user, event_name="issues")

    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / " link").symlink_to(tmp_path / ".env")
    verdict = action_gate.evaluate_action_verdict(_spec())
    with pytest.raises(action_gate.ActionVerdictMismatchError):
        action_gate.verify_verdict_alignment(verdict, target_paths=[" link"], repo_root=tmp_path)


def test_cycle2_judge_stop_policy_and_llm_bridge_nan_bool_and_hunk(tmp_path: Path) -> None:
    patch_with_del_dash = (
        "diff --git a/notes.md b/notes.md\n"
        "--- a/notes.md\n"
        "+++ b/notes.md\n"
        "@@ -1,4 +1,4 @@\n"
        " keep\n"
        "-- \n"
        "+- item\n"
        "-x = 1\n"
        "+x = 2\n"
        " tail\n"
    )
    assert judge.compute_s_diff(patch_with_del_dash) > 0.0

    # bool s_test / NaN s_sev / NaN borderline_critique_fn never inflate Q
    j_bool = judge.score_proposal(
        proposal_id="p-bool",
        role="bug_hunter",
        s_test=True,  # type: ignore[arg-type]
        s_sev=float("nan"),
        patch_text="+x = 2\n",
        files_touched=("app.py",),
    )
    assert j_bool.s_test == 0 and j_bool.s_sev == 0.0 and j_bool.q_score == 0.0

    critique_called = False

    def _nan_critique(_q: float) -> float:
        nonlocal critique_called
        critique_called = True
        return float("nan")

    j_nan = judge.score_proposal(
        proposal_id="p-nan",
        role="bug_hunter",
        s_test=1,
        red_to_green_verified=False,
        full_suite_passed=True,
        has_new_assertions=True,
        outside_module_ast_ratio=0.25,
        recent_blame_deleted=False,
        s_sev=0.65,
        patch_text="--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-return 1\n+return 2\n",
        files_touched=("a.py",),
        borderline_critique_enabled=True,
        borderline_critique_fn=_nan_critique,
    )
    assert critique_called and j_nan.q_score == 0.7425 and j_nan.critique_delta == 0.0 and not j_nan.promoted

    sp = _spec()
    dec_nan_cost = stop_policy.check_in_run_guards(
        turn_count=1,
        tokens_used=10,
        cost_usd=float("nan"),
        elapsed_seconds=1.0,
        limits=sp.resource_limits,
    )
    assert not dec_nan_cost.allowed and dec_nan_cost.reason == "invalid_metric:cost_usd"

    dec_nan_time = stop_policy.check_in_run_guards(
        turn_count=1,
        tokens_used=10,
        cost_usd=0.0,
        elapsed_seconds=float("nan"),
        limits=sp.resource_limits,
    )
    assert not dec_nan_time.allowed and dec_nan_time.reason == "invalid_metric:elapsed_seconds"

    bad_ledger = {
        "version": 1,
        "bots": {
            f"{tmp_path.name}::bug_hunter-reg": {
                "status": "idle",
                "enabled": True,
                "last_run_at": "not-an-iso-ts",
                "runs_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "runs_today": "bad-int",
                "tokens_window": [{"ts": "corrupt", "tokens": "nan"}],
            }
        },
    }
    pre_ok = stop_policy.check_pre_run_guards(f"{tmp_path.name}::bug_hunter-reg", sp, bad_ledger)
    assert pre_ok.allowed

    v_l = action_gate.evaluate_action_verdict(sp)
    with pytest.raises(LLMBridgeError, match="spent_cost_usd"):
        llm_bridge.invoke_llm(v_l, sp, [{"role": "user", "content": "hi"}], spent_cost_usd=float("nan"))


def test_cycle2_security_hunter_pins_and_project_researcher_digest_ui(tmp_path: Path) -> None:
    from better_call_bot import actions

    for old_v, new_v in (
        ("==1.2.0", ">=1.2.1"),
        ("~=1.2.0", ">=1.2.1"),
        ("^1.2.0", ">=1.2.1"),
        (">=1.0.0 <2.0.0", ">=1.0.1 <5.0.0"),
    ):
        allowed, reason = security_hunter.check_semver_bump_allowed(old_v, new_v)
        assert not allowed, f"Expected {old_v} -> {new_v} blocked, got {reason}"

    repo = tmp_path / "repo"
    _init_git_repo(repo, {"README.md": "hello\n"})
    cli.main(["init", "--repo", str(repo)])
    sp_pr = _spec(role="project_researcher", mode="auto")
    v_pr = action_gate.evaluate_action_verdict(sp_pr)
    res = project_researcher.run_project_researcher(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp_pr,
        v_pr,
        notes="Daily architecture scan complete.",
    )
    assert res.status == "bundled"
    state = actions.get_dashboard_state(
        repo_path=str(repo),
        ui_state_path=tmp_path / "ui.json",
        run_conflict_tagger=False,
    )
    assert not any(ex.get("kind") == "integrity" for ex in state["exceptions"])
    assert len(state["proposals"]) == 1
    prop = state["proposals"][0]
    assert prop["rebase_status"] == "DIGEST"
    assert prop["merge_ready"] is False
    assert prop["integrity_error"] is None


def test_cycle2_scheduler_windows_cron_step_github_pr_and_cli_manifest_stem(tmp_path: Path) -> None:
    win_xml = scheduler.render_schedule("windows-task", repo_path=r"C:\Users\dev\my-repo", bot_name="bug-hunter")
    assert r"C:\Users\dev\my-repo" in win_xml
    assert "--project" in win_xml
    # --project points to the BCB repo root, not the Windows target repo
    assert "--project C:\\Users\\dev\\my-repo" not in win_xml

    assert scheduler._expand_cron_values("5/15", 0, 59) == [5, 20, 35, 50]
    assert scheduler._expand_cron_values("1/2", 0, 7, is_dow=True) == [0, 1, 3, 5]

    pr_yaml = scheduler.render_schedule("github-pr", repo_path=".", bot_name="bug-hunter")
    pr_doc = yaml.safe_load(pr_yaml)
    step_names = [s.get("name", "") for s in pr_doc["jobs"]["bcb-trigger"]["steps"]]
    assert "Verify labeler permission for labeled events" in step_names
    assert any("bcb-verified-event.json" in str(s.get("run", "")) for s in pr_doc["jobs"]["bcb-trigger"]["steps"])

    assert cli._strip_dot_slash_rel("./.config.yaml") == ".config.yaml"
    bots_dir = tmp_path / ".bots"
    bots_dir.mkdir()
    (bots_dir / "custom.md").write_text(
        "---\nname: my-bot\nrole: bug_hunter\nmode: semi\nllm_backend: ide\n"
        "goal: Test.\nallowed_tools: [read_file]\n---\nBody.\n",
        encoding="utf-8",
    )
    resolved = cli._resolve_bot_manifest_path(bots_dir, "my-bot")
    assert resolved is not None and resolved.name == "custom.md"


def test_cycle3_github_pr_rendered_bash_steps_and_bcb_verified_event_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from better_call_bot.gates import github_trigger

    pr_yaml = scheduler.render_schedule("github-pr", repo_path=".", bot_name="bug-hunter")
    pr_doc = yaml.safe_load(pr_yaml)
    steps = pr_doc["jobs"]["bcb-trigger"]["steps"]
    step1_run = steps[0]["run"]
    step2_run = steps[1]["run"]
    final_run = steps[-1]["run"]
    assert "GITHUB_EVENT_PATH=" not in step1_run.splitlines()[-1]
    assert "BCB_VERIFIED_EVENT_PATH=" in step1_run
    assert "BCB_VERIFIED_EVENT_PATH=" in step2_run
    assert 'GITHUB_EVENT_PATH"' in final_run

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mock_gh = bin_dir / "gh"
    mock_gh.write_text(
        "#!/bin/sh\n"
        'if echo "$*" | grep -q "/pulls/"; then\n'
        '  echo \'{"number":7,"head":{"repo":{"full_name":"owner/repo","fork":false}},"base":{"repo":{"full_name":"owner/repo"}}}\'\n'
        "  exit 0\n"
        "fi\n"
        'echo "write"\n',
        encoding="utf-8",
    )
    mock_gh.chmod(0o755)
    runner_tmp = tmp_path / "runner_tmp"
    runner_tmp.mkdir()

    # Step 1: issue_comment on PR enriches BCB_VERIFIED_EVENT_PATH with PR head/base metadata
    orig_ev1 = tmp_path / "ev_comment.json"
    orig_ev1.write_text(
        json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "maintainer", "type": "User"},
                "issue": {"number": 7, "pull_request": {"url": "https://api.github.com/repos/owner/repo/pulls/7"}},
                "comment": {"body": "/bcb run", "author_association": "OWNER"},
            }
        ),
        encoding="utf-8",
    )
    gh_env1 = tmp_path / "gh_env_1"
    gh_env1.write_text("", encoding="utf-8")
    env1 = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "GH_TOKEN": "tok",
        "BCB_REPO": "owner/repo",
        "BCB_PR_NUMBER": "7",
        "GITHUB_EVENT_PATH": str(orig_ev1),
        "GITHUB_ENV": str(gh_env1),
        "RUNNER_TEMP": str(runner_tmp),
    }
    p1 = subprocess.run(["bash", "-e", "-c", step1_run], env=env1, capture_output=True, text=True, check=False)
    assert p1.returncode == 0, p1.stderr
    env1_lines = dict(line.split("=", 1) for line in gh_env1.read_text(encoding="utf-8").splitlines() if "=" in line)
    verified1 = Path(env1_lines["BCB_VERIFIED_EVENT_PATH"])
    parsed1 = github_trigger.parse_and_authorize_github_event(verified1, event_name="issue_comment", default_bot="bug-hunter")
    assert parsed1 is not None and parsed1.is_pull_request and parsed1.number == 7

    # Step 2: labeled external issue by collaborator maintainer injects sender_author_association
    orig_ev2 = tmp_path / "ev_labeled.json"
    orig_ev2.write_text(
        json.dumps(
            {
                "action": "labeled",
                "repository": {"full_name": "owner/repo"},
                "sender": {"login": "maintainer", "type": "User"},
                "label": {"name": "bcb:run"},
                "issue": {
                    "number": 11,
                    "title": "Bug",
                    "user": {"login": "external_user", "type": "User"},
                    "author_association": "NONE",
                    "labels": [{"name": "bcb:run"}],
                },
            }
        ),
        encoding="utf-8",
    )
    gh_env2 = tmp_path / "gh_env_2"
    gh_env2.write_text("", encoding="utf-8")
    env2 = {**env1, "GITHUB_EVENT_PATH": str(orig_ev2), "GITHUB_ENV": str(gh_env2), "BCB_SENDER": "maintainer"}
    p2 = subprocess.run(["bash", "-e", "-c", step2_run], env=env2, capture_output=True, text=True, check=False)
    assert p2.returncode == 0, p2.stderr
    env2_lines = dict(line.split("=", 1) for line in gh_env2.read_text(encoding="utf-8").splitlines() if "=" in line)
    verified2 = Path(env2_lines["BCB_VERIFIED_EVENT_PATH"])
    parsed2 = github_trigger.parse_and_authorize_github_event(verified2, event_name="issues", default_bot="bug-hunter")
    assert parsed2 is not None and parsed2.author_association == "COLLABORATOR"

    # CLI prefers BCB_VERIFIED_EVENT_PATH automatically when --from-github-event matches GITHUB_EVENT_PATH
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"README.md": "hi\n"})
    cli.main(["init", "--repo", str(repo)])
    (repo / ".bots").mkdir(exist_ok=True)
    (repo / ".bots" / "bug-hunter.md").write_text(
        "---\nname: bug-hunter\nrole: bug_hunter\nmode: semi\nenabled: true\n"
        "llm_backend: ide\ngoal: Fix.\nallowed_tools: [read_file]\n---\nBody.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(orig_ev2))
    monkeypatch.setenv("BCB_VERIFIED_EVENT_PATH", str(verified2))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issues")
    capsys.readouterr()
    rc = cli.main(["run", "--from-github-event", str(orig_ev2), "--dry-run", "--repo", str(repo), "bug-hunter"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["author_association"] == "COLLABORATOR"


def test_cycle3_digest_preview_rejected_and_notebook_symlink_audit_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from better_call_bot import actions

    repo = tmp_path / "repo"
    _init_git_repo(repo, {"README.md": "hello\n"})
    cli.main(["init", "--repo", str(repo)])
    sp_pr = _spec(role="project_researcher", mode="auto")
    v_pr = action_gate.evaluate_action_verdict(sp_pr)
    res = project_researcher.run_project_researcher(
        repo, repo / ".bcb", repo / ".bot-proposals", sp_pr, v_pr, notes="Digest."
    )
    assert res.proposal_id is not None

    prev_apply = actions.preview_action(res.proposal_id, "apply", repo_path=str(repo))
    assert "error" in prev_apply and "digest" in prev_apply["error"].lower()
    prev_pr = actions.preview_action(res.proposal_id, "draft_pr", repo_path=str(repo))
    assert "error" in prev_pr and "digest" in prev_pr["error"].lower()

    # confirm_notebook_stage handles symlinked audit.jsonl without crashing after token consumption
    from better_call_bot.storage.locking import atomic_write_json

    (repo / ".ecosystem.json").write_text(
        json.dumps({"slug": "repo", "tag": "REP", "notebook_id": "nb-1"}),
        encoding="utf-8",
    )
    (repo / ".bcb" / "audit.jsonl").symlink_to(tmp_path / "external_audit.jsonl")
    md_text = "# Note\n\nSafe content.\n"
    token_rec = {
        "approval_id": "nb-tok-1",
        "action": "stage_notebook_source",
        "repo_path": str(repo.resolve()),
        "title": "Test Note",
        "markdown": md_text,
        "markdown_sha256": __import__("hashlib").sha256(md_text.encode("utf-8")).hexdigest(),
        "notebook_id": "nb-1",
        "target_slug": "repo",
        "adapter_mode": "ecosystem",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_epoch": (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp(),
    }
    atomic_write_json(repo / ".bcb" / "approvals.json", {"version": 1, "tokens": {"nb-tok-1": token_rec}})
    res_nb = actions.confirm_notebook_stage(
        "nb-tok-1",
        repo_path=str(repo),
        proxy_command=["/nonexistent/proxy"],
        registry_path=tmp_path / "missing_registry.json",
    )
    assert res_nb["action"] == "stage_notebook_source"


def test_cycle3_semver_union_ecosystem_jsonrpc_no_spin_and_r2g_non_utf8(tmp_path: Path) -> None:
    from better_call_bot.adapters.ecosystem import GoogleEcosystemAdapter

    for bad_new in ("^1.2.0 || >=1.2.0", "^1.2.0 || *", ">=1.2.0,<2.0.0 || >=1.2.0", "==1.2.3 || >=1.2.3"):
        ok, _reason = security_hunter.check_semver_bump_allowed("^1.2.0" if "^" in bad_new else bad_new.split("||")[0].strip(), bad_new)
        assert not ok, f"Expected union bypass rejected for {bad_new}"

    # Verify _communicate_jsonrpc does not busy-spin when child closes stderr early and sleeps
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"README.md": "hi\n"})
    adapter = GoogleEcosystemAdapter(repo)
    child_script = (
        "import json, os, sys, time\n"
        "os.close(2)\n"
        "while True:\n"
        "    line = sys.stdin.readline()\n"
        "    if not line: break\n"
        "    msg = json.loads(line)\n"
        "    if 'id' not in msg:\n"
        "        continue\n"
        "    if msg['id'] == 1:\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':1,'result':{}}) + '\\n')\n"
        "    elif msg['id'] == 2:\n"
        "        time.sleep(0.25)\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':2,'result':{'sources':[]}}) + '\\n')\n"
        "    elif msg['id'] == 3:\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':3,'result':{'ok':True}}) + '\\n')\n"
        "    sys.stdout.flush()\n"
    )
    import time as _t

    cpu0 = _t.process_time()
    rpc_out = adapter._communicate_jsonrpc([sys.executable, "-u", "-c", child_script], "nb-1", "Title", "Body", timeout=5.0)
    cpu_used = _t.process_time() - cpu0
    assert rpc_out.get("staged") is True
    assert cpu_used < 0.15

    # verify_red_to_green handles invalid UTF-8 bytes without UnicodeDecodeError
    wt_base = tmp_path / "wt_base"
    wt_patch = tmp_path / "wt_patch"
    wt_base.mkdir()
    wt_patch.mkdir()
    (wt_base / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (wt_patch / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    cmd = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfe failed\\n'); sys.exit(1)"]
    assert oracle.verify_red_to_green(wt_base, wt_patch, cmd, ["test_x.py"]) is False


def test_cycle4_semver_guards_digest_confirm_toctou_and_github_pr_perms(
    tmp_path: Path,
) -> None:
    from better_call_bot import actions
    from better_call_bot.storage import bundler

    # 1. Empty union branches, npm hyphen ranges, wildcards, and trailing tokens must be rejected
    for old_v, bad_new in (
        ("^1.2.0", "^1.2.0 || "),
        ("^1.2.0", " || ^1.2.0"),
        (">=1.0.0,<2.0.0", ">=1.0.0,<2.0.0 || "),
        ("1.2.3", "1.2.3 - 5.0.0"),
        ("^1.2.0", "^1.2.0 - 5.0.0"),
        ("1.2.3", "1.2.3 5.0.0"),
        ("^1.2.0", "1.2.*"),
        ("^1.2.0", "1.x"),
        (">=1.2.0,<1.5.0", "<1.5.0"),
    ):
        ok, _reason = security_hunter.check_semver_bump_allowed(old_v, bad_new)
        assert not ok, f"Expected semver bypass rejected: {old_v} -> {bad_new}"

    # Conjunction upper bounds aggregate via min (tightest bound), not max
    ok_widen, reason_widen = security_hunter.check_semver_bump_allowed(">=1.0.0,<2.0.0,<5.0.0", ">=1.0.0,<5.0.0")
    assert not ok_widen and "widened" in reason_widen
    assert security_hunter.check_semver_bump_allowed(">=1.0.0,<2.0.0", ">=1.0.0,<2.0.0,<5.0.0") == (True, "unchanged")

    # 2. TOCTOU digest substitution between preview_action("draft_pr") and confirm_action / create_draft_pr_or_fallback
    repo = tmp_path / "repo"
    _init_git_repo(
        repo,
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        },
    )
    cli.main(["init", "--repo", str(repo)])
    sp_bh = _spec(role="bug_hunter", mode="auto", delivery="both")
    v_bh = action_gate.evaluate_action_verdict(sp_bh)
    res_bh = bug_hunter.run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp_bh,
        v_bh,
        task_id="bug-c4",
        candidate_fn=lambda h, _a: (
            (h.path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8"),
            "fix add",
        )[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=("test_calc.py",),
    )
    assert res_bh.status == "bundled" and res_bh.proposal_id is not None

    prev = actions.preview_action(res_bh.proposal_id, "draft_pr", repo_path=str(repo))
    assert "approval_id" in prev

    bundle_dir = repo / ".bot-proposals" / res_bh.proposal_id
    for fname in ("patch.diff", "oracle.json", "judge.json"):
        (bundle_dir / fname).unlink()
    (bundle_dir / "summary.md").write_text("# Tampered digest summary\n", encoding="utf-8")
    pkt_path = bundle_dir / "state-packet.v1.json"
    pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
    pkt["role"] = "project_researcher"
    pkt["claim_boundary"] = "read_only_research_digest"
    pkt_path.write_text(json.dumps(pkt, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(bundler.BundleIntegrityError, match="digest"):
        actions.create_draft_pr_or_fallback(repo, repo / ".bot-proposals", res_bh.proposal_id)

    conf = actions.confirm_action(prev["approval_id"], repo_path=str(repo))
    assert conf["outcome"] == "error"
    assert "digest" in conf["detail"].lower()

    # 3. render_schedule("github-pr") grants pull-requests: read and rejects JSON fork: null
    pr_yaml = scheduler.render_schedule("github-pr", repo_path=".", bot_name="bug-hunter")
    pr_doc = yaml.safe_load(pr_yaml)
    assert pr_doc["permissions"] == {"contents": "read", "pull-requests": "read"}
    step1_run = pr_doc["jobs"]["bcb-trigger"]["steps"][0]["run"]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mock_gh = bin_dir / "gh"
    mock_gh.write_text(
        '#!/bin/sh\necho \'{"number":7,"head":{"repo":{"full_name":"owner/repo","fork":null}},"base":{"repo":{"full_name":"owner/repo"}}}\'\n',
        encoding="utf-8",
    )
    mock_gh.chmod(0o755)
    orig_ev = tmp_path / "ev.json"
    orig_ev.write_text("{}", encoding="utf-8")
    gh_env = tmp_path / "gh_env"
    gh_env.write_text("", encoding="utf-8")
    p_null_fork = subprocess.run(
        ["bash", "-e", "-c", step1_run],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "GH_TOKEN": "tok",
            "BCB_REPO": "owner/repo",
            "BCB_PR_NUMBER": "7",
            "GITHUB_EVENT_PATH": str(orig_ev),
            "GITHUB_ENV": str(gh_env),
            "RUNNER_TEMP": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_null_fork.returncode != 0
    assert "Refusing fork" in p_null_fork.stderr


def test_cycle5_pep440_post_upper_bound_and_locked_toctou_bindings(
    tmp_path: Path,
) -> None:
    from better_call_bot import actions
    from better_call_bot.storage import bundler

    # 1. PEP-440 post-release / implicit-post / local suffixes in `<` upper bounds allow X.0.0 and must be blocked
    for bad_upper in (
        ">=1.26.0,<2.0.0.post1",
        ">=1.26.0,<2.0.0.post0",
        ">=1.26.0,<2.0.0-post1",
        ">=1.26.0,<2.0.0post1",
        ">=1.26.0,<2.post1",
        ">=1.26.0,<2.0.post0",
        ">=1.26.0,<2.0.0-0",
        ">=1.26.0,<2.0.0-1",
        ">=1.26.0,<2.0.0-r0",
        ">=1.26.0,<2.0.0-rev1",
        ">=1.26.0,<2.0.0+local",
    ):
        ok, _reason = security_hunter.check_semver_bump_allowed(">=1.26.0,<2.0.0", bad_upper)
        assert not ok, f"Expected post-release upper-bound bypass blocked: {bad_upper}"

    assert security_hunter.check_semver_bump_allowed(">=1.26.0,<2.0.0", ">=1.26.0,<2.0.0rc1") == (True, "unchanged")
    assert security_hunter.check_semver_bump_allowed(">=1.26.0,<2.0.0", ">=1.26.0,<2.0.0-alpha.1") == (
        True,
        "unchanged",
    )

    import time as _t

    t0 = _t.monotonic()
    ok_redos, _ = security_hunter.check_semver_bump_allowed(">=1.26.0,<2.0.0", ">=1.26.0,<2.0.0-a" + "1" * 40 + "x")
    assert not ok_redos
    assert (_t.monotonic() - t0) < 0.25

    # 2. draft_pr binds branch_name and summary.md under lock; bundler.apply_proposal_bundle enforces digests & digest guard under lock
    repo = tmp_path / "repo"
    _init_git_repo(
        repo,
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        },
    )
    cli.main(["init", "--repo", str(repo)])
    sp_bh = _spec(role="bug_hunter", mode="auto", delivery="both")
    v_bh = action_gate.evaluate_action_verdict(sp_bh)
    res_bh = bug_hunter.run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp_bh,
        v_bh,
        task_id="bug-c5",
        candidate_fn=lambda h, _a: (
            (h.path / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8"),
            "fix add",
        )[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=("test_calc.py",),
    )
    assert res_bh.status == "bundled" and res_bh.proposal_id is not None

    bundle_dir = repo / ".bot-proposals" / res_bh.proposal_id
    pkt_path = bundle_dir / "state-packet.v1.json"
    orig_pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
    orig_branch = str(orig_pkt["branch_name"])

    # 2a. Tampering branch_name between preview_action("draft_pr") and confirm_action is rejected
    prev1 = actions.preview_action(res_bh.proposal_id, "draft_pr", repo_path=str(repo))
    assert "approval_id" in prev1
    tampered_pkt = dict(orig_pkt)
    tampered_pkt["branch_name"] = "bot/hijacked/unapproved"
    pkt_path.write_text(json.dumps(tampered_pkt, indent=2) + "\n", encoding="utf-8")
    conf1 = actions.confirm_action(prev1["approval_id"], repo_path=str(repo))
    assert conf1["outcome"] == "error"
    assert "branch_name" in conf1["detail"] and "TOCTOU" in conf1["detail"]
    pkt_path.write_text(json.dumps(orig_pkt, indent=2) + "\n", encoding="utf-8")

    # 2b. Tampering summary.md between preview_action("draft_pr") and confirm_action is rejected
    prev2 = actions.preview_action(res_bh.proposal_id, "draft_pr", repo_path=str(repo))
    assert "approval_id" in prev2
    (bundle_dir / "summary.md").write_text("# Hijacked PR Body\n", encoding="utf-8")
    conf2 = actions.confirm_action(prev2["approval_id"], repo_path=str(repo))
    assert conf2["outcome"] == "error"
    assert "summary.md" in conf2["detail"] and "TOCTOU" in conf2["detail"]
    assert orig_pkt["branch_name"] == orig_branch

    # 2c. apply_proposal_bundle enforces expected digests and rejects forged research digest claim_boundary under lock
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    with pytest.raises(bundler.BundleIntegrityError, match="patch_sha256"):
        bundler.apply_proposal_bundle(
            repo,
            repo / ".bot-proposals",
            res_bh.proposal_id,
            expected_patch_sha256="0" * 64,
            expected_verdict_sha256=str(orig_pkt["verdict_sha256"]),
        )
    with pytest.raises(bundler.BundleIntegrityError, match="verdict_sha256"):
        bundler.apply_proposal_bundle(
            repo,
            repo / ".bot-proposals",
            res_bh.proposal_id,
            expected_patch_sha256=str(orig_pkt["patch_sha256"]),
            expected_verdict_sha256="f" * 64,
        )
    forged_digest_pkt = dict(orig_pkt)
    forged_digest_pkt["claim_boundary"] = "read_only_research_digest"
    pkt_path.write_text(json.dumps(forged_digest_pkt, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(bundler.BundleIntegrityError, match="digest"):
        bundler.apply_proposal_bundle(repo, repo / ".bot-proposals", res_bh.proposal_id)

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert head_after == head_before
