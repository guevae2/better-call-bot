"""Phase 1 tests (16/16) for Gate 1 (`TriggerHash`), Gate 2 (`S_test`, G4, `Q`), and Gate 3 (`Sig_failure`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

from better_call_bot.gates import dispatch, judge, oracle, stop_policy
from better_call_bot.spec import BotSpec, GateThresholds, ResourceLimits, TriggerConfig


def _make_spec(*, enabled: bool = True, cooldown: int = 300) -> BotSpec:
    return BotSpec(
        name="bug-hunter-core",
        role="bug_hunter",
        mode="auto",
        enabled=enabled,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend="local_http",
        llm_endpoint="http://127.0.0.1:8080/v1/chat/completions",
        goal="Fix reproducible bugs.",
        trigger=TriggerConfig(type="schedule", watch_globs=("src/*.py",), cooldown_seconds=cooldown),
        allowed_tools=("read_file", "write_worktree_file", "run_oracle_suite"),
        forbidden_paths=(".env*",),
        gate_thresholds=GateThresholds(min_oracle_score=0.75, max_blast_radius=0.20, delivery="local_bundle"),
        resource_limits=ResourceLimits(
            max_retries=2,
            max_turns=5,
            max_runs_per_day=3,
            max_tokens_per_execution=2000,
            hourly_token_cap=4000,
            max_daily_proposals=2,
            cost_cap_usd=1.00,
            watchdog_timeout_seconds=600,
        ),
        instructions="Fix bugs minimally.",
        manifest_sha256="m" * 64,
        source_path=Path(".bots/bug-hunter-core.md"),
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
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True)
    return head.stdout.strip()


# --- Gate 1 (4 tests) ---


def test_gate1_trigger_hash_skip_under_100ms() -> None:
    th1 = dispatch.compute_trigger_hash("main", "abc123", "failing_test:test_mul", "manifest_hash_1")
    th2 = dispatch.compute_trigger_hash("main", "abc124", "failing_test:test_mul", "manifest_hash_1")
    assert th1 != th2

    ledger = {"version": 1, "bots": {"repo::bug": {"last_trigger_hash": th1}}}
    skipped = dispatch.evaluate_gate1(
        bot_key="repo::bug",
        role="bug_hunter",
        ledger=ledger,
        trigger_hash=th1,
        signal_type="failing_test",
    )
    assert skipped.should_wake is False
    assert skipped.reason == "unchanged_trigger_hash"
    assert skipped.elapsed_ms < 100.0

    woke = dispatch.evaluate_gate1(
        bot_key="repo::bug",
        role="bug_hunter",
        ledger=ledger,
        trigger_hash=th2,
        signal_type="failing_test",
    )
    assert woke.should_wake is True
    assert woke.classification == "WORKER_DISPATCH"


def test_gate1_drops_x_bot_execution_id_and_unreviewed_hash() -> None:
    d_loop = dispatch.evaluate_gate1(
        bot_key="r::b",
        role="bug_hunter",
        ledger={"bots": {}},
        trigger_hash="th1",
        signal_type="security_advisory",
        event_headers={"X-Bot-Execution-ID": "exec-99"},
    )
    assert d_loop.should_wake is False
    assert d_loop.reason == "dropped_x_bot_execution_id"

    d_unreviewed = dispatch.evaluate_gate1(
        bot_key="r::b",
        role="bug_hunter",
        ledger={"bots": {}},
        trigger_hash="th_pending",
        signal_type="failing_test",
        unreviewed_trigger_hashes=["th_pending"],
    )
    assert d_unreviewed.should_wake is False
    assert d_unreviewed.reason == "unreviewed_proposal_covers_state"


def test_gate1_classifier_ignore_deterministic_and_dispatch() -> None:
    assert dispatch.classify_signal("idle") == "IGNORE"
    assert dispatch.classify_signal("staged_diff", labels=["cosmetic"]) == "IGNORE"
    assert dispatch.classify_signal("staged_diff", author="dependabot[bot]") == "IGNORE"
    assert dispatch.classify_signal("formatter_fix") == "DETERMINISTIC_FIX"
    assert (
        dispatch.classify_signal("lockfile_update", changed_files=["uv.lock"]) == "DETERMINISTIC_FIX"
    )
    assert (
        dispatch.classify_signal("failing_test", changed_files=["src/app.py"]) == "WORKER_DISPATCH"
    )


def test_gate1_tier_routing_three_tiers() -> None:
    assert (
        dispatch.select_model_tier(
            role="recursive_improver", signal_type="low_risk_fix", files_count=1
        )
        == "tier_1_local"
    )
    assert (
        dispatch.select_model_tier(role="bug_hunter", signal_type="failing_test", files_count=3)
        == "tier_2_balanced"
    )
    assert (
        dispatch.select_model_tier(
            role="bug_hunter",
            signal_type="failing_test",
            files_count=1,
            touches_security_path=True,
        )
        == "tier_3_deep"
    )
    assert dispatch.select_model_tier(role="security_hunter", signal_type="staged_diff") == "tier_3_deep"


# --- Gate 2A Oracle & G4 Test Immutability (5 tests) ---


def test_gate2_oracle_pass_fail_and_red_to_green(tmp_path: Path) -> None:
    base_repo = tmp_path / "base"
    base_sha = _init_git_repo(
        base_repo,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )

    fail_res = oracle.run_oracle(base_repo, [sys.executable, "-m", "pytest", "-q"], base_sha=base_sha)
    assert fail_res.s_test == 0
    assert fail_res.passed is False
    assert fail_res.failed_count == 1
    assert fail_res.primary_test_id is not None and "test_mul" in fail_res.primary_test_id
    assert fail_res.error_class == "AssertionError"

    patched_repo = tmp_path / "patched"
    _init_git_repo(
        patched_repo,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    pass_res = oracle.run_oracle(
        patched_repo,
        [sys.executable, "-m", "pytest", "-q"],
        patch_text="--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-    return a + b\n+    return a * b\n",
        summary_text="# Fix\nFixed multiplication operator.",
        base_worktree_for_r2g=base_repo,
        regression_tests=["test_calc.py"],
    )
    assert pass_res.s_test == 1
    assert pass_res.passed is True
    assert pass_res.red_to_green_verified is True


def test_gate2_oracle_blocks_tracked_deletion_and_secret_patch(tmp_path: Path) -> None:
    repo = tmp_path / "del_repo"
    base_sha = _init_git_repo(
        repo,
        {"keep.py": "X = 1\n", "test_ok.py": "def test_ok():\n    assert True\n"},
    )
    (repo / "keep.py").unlink()
    fake_tok = "ghp_" + "Z" * 24

    res = oracle.run_oracle(
        repo,
        [sys.executable, "-m", "pytest", "-q"],
        patch_text=f"+TOKEN = '{fake_tok}'\n",
        base_sha=base_sha,
    )
    assert res.s_test == 0
    assert res.deleted_files_count == 1
    assert res.secret_scan_clean is False


def test_gate2_oracle_g4_blocks_preexisting_test_assertion_edit(tmp_path: Path) -> None:
    base = tmp_path / "base_g4"
    _init_git_repo(
        base,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    cheated = tmp_path / "cheated_g4"
    _init_git_repo(
        cheated,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            # Worker edited existing assertion to fake a green pass
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 7\n",
        },
    )

    res = oracle.run_oracle(
        cheated,
        [sys.executable, "-m", "pytest", "-q"],
        base_root_for_immutability=base,
        allow_test_edit=False,
    )
    assert res.s_test == 0
    assert res.tests_immutable is False
    assert any("modified_test_fn:test_calc.py::test_mul" in m for m in res.mutated_tests)


def test_gate2_oracle_g4_allows_additive_regression_test_and_override(tmp_path: Path) -> None:
    base = tmp_path / "base_add"
    _init_git_repo(
        base,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    additive = tmp_path / "additive"
    _init_git_repo(
        additive,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": (
                "from calc import mul\n\n"
                "def test_mul():\n    assert mul(3, 4) == 12\n\n"
                "def test_mul_zero():\n    assert mul(0, 5) == 0\n"
            ),
        },
    )
    res_add = oracle.run_oracle(
        additive,
        [sys.executable, "-m", "pytest", "-q"],
        base_root_for_immutability=base,
    )
    assert res_add.s_test == 1
    assert res_add.tests_immutable is True

    # Explicit --allow-test-edit permits editing existing test
    edited = tmp_path / "edited"
    _init_git_repo(
        edited,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 5) == 15\n",
        },
    )
    res_override = oracle.run_oracle(
        edited,
        [sys.executable, "-m", "pytest", "-q"],
        base_root_for_immutability=base,
        allow_test_edit=True,
    )
    assert res_override.s_test == 1
    assert res_override.tests_immutable is True


def test_gate2_oracle_lint_command_failure_forces_s_test_zero(tmp_path: Path) -> None:
    repo = tmp_path / "lint_repo"
    _init_git_repo(repo, {"test_ok.py": "def test_ok():\n    assert True\n"})
    res = oracle.run_oracle(
        repo,
        [sys.executable, "-m", "pytest", "-q"],
        lint_command=[sys.executable, "-c", "import sys; sys.exit(3)"],
    )
    assert res.s_test == 0
    assert res.lint_clean is False
    assert res.failed_step == "lint_command"


# --- Gate 2B Judge (4 tests) ---


def test_gate2_judge_q_formula_and_under_50ms() -> None:
    # S_test=1, S_strength=1.0, S_blast=0.0, S_sev=0.85, S_diff=1.0
    # Q = 0.40*1.0 + 0.20*1.0 + 0.25*0.85 + 0.15*1.0 = 0.9625
    import time

    t0 = time.perf_counter()
    res = judge.score_proposal(
        proposal_id="prop-bug",
        role="bug_hunter",
        s_test=1,
        patch_text="--- a/calc.py\n+++ b/calc.py\n-    return a + b\n+    return a * b\n",
        blast_radius_loc=2,
        files_touched=["calc.py"],
        severity_kind="failing_test",
        red_to_green_verified=True,
        full_suite_passed=True,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0
    assert res.q_score == 0.9625
    assert res.promoted is True


def test_gate2_judge_s_test_zero_and_cosmetic_diff_force_q_zero() -> None:
    failed_oracle = judge.score_proposal(
        proposal_id="prop-fail",
        role="bug_hunter",
        s_test=0,
        patch_text="+return a * b\n",
        files_touched=["calc.py"],
        red_to_green_verified=True,
    )
    assert failed_oracle.q_score == 0.0
    assert failed_oracle.promoted is False
    assert failed_oracle.quarantined is True

    cosmetic = judge.score_proposal(
        proposal_id="prop-cosmetic",
        role="recursive_improver",
        s_test=1,
        patch_text="--- a/app.py\n+++ b/app.py\n+# comment\n-  \n+\n",
        files_touched=["app.py"],
    )
    assert cosmetic.dropped_cosmetic is True
    assert cosmetic.q_score == 0.0
    assert cosmetic.promoted is False


def test_gate2_judge_borderline_critique_bounded_and_opt_in() -> None:
    # Base Q = 0.40*0.70 + 0.20*(1-0.25) + 0.25*0.65 + 0.15*1.0 = 0.28 + 0.15 + 0.1625 + 0.15 = 0.7425
    base_res = judge.score_proposal(
        proposal_id="prop-border",
        role="bug_hunter",
        s_test=1,
        patch_text="+guard()\n",
        outside_module_ast_ratio=0.25,
        severity_kind="edge_case_or_leak",
        has_new_assertions=True,
        borderline_critique_enabled=False,
        borderline_critique_fn=lambda _q: 0.50,
    )
    assert base_res.q_score == 0.7425
    assert base_res.critique_delta == 0.0
    assert base_res.promoted is False

    # Opt-in critique clamps +0.50 -> +0.08 -> Q = 0.8225 >= 0.75
    opted = judge.score_proposal(
        proposal_id="prop-border",
        role="bug_hunter",
        s_test=1,
        patch_text="+guard()\n",
        outside_module_ast_ratio=0.25,
        severity_kind="edge_case_or_leak",
        has_new_assertions=True,
        borderline_critique_enabled=True,
        borderline_critique_fn=lambda _q: 0.50,
    )
    assert opted.critique_delta == 0.08
    assert opted.q_score == 0.8225
    assert opted.promoted is True


def test_gate2_judge_quarantine_below_075_and_tie_breaker_ranker() -> None:
    low_q = judge.score_proposal(
        proposal_id="prop-low",
        role="recursive_improver",
        s_test=1,
        patch_text="+x = 1\n",
        files_touched=["auth/login.py", "a.py", "b.py", "c.py", "d.py"],
        outside_module_ast_ratio=0.5,
        recent_blame_deleted=True,
        severity_kind="refactor_or_digest",
        full_suite_passed=True,
    )
    assert low_q.q_score < 0.75
    assert low_q.promoted is False
    assert low_q.quarantined is True

    bug_tie = judge.score_proposal(
        proposal_id="prop-bug",
        role="bug_hunter",
        s_test=1,
        patch_text="+fix()\n",
        s_sev=1.0,
        red_to_green_verified=True,
        upstream_dep_order=1,
    )
    sec_tie = judge.score_proposal(
        proposal_id="prop-sec",
        role="security_hunter",
        s_test=1,
        patch_text="+fix()\n",
        s_sev=1.0,
        red_to_green_verified=True,
        upstream_dep_order=2,
    )
    ranked = judge.rank_proposals([low_q, bug_tie, sec_tie])
    assert [r.proposal_id for r in ranked] == ["prop-sec", "prop-bug"]


# --- Gate 3 Stop Policy (3 tests) ---


def test_gate3_pre_run_guards_cooldown_daily_proposals_and_hourly_caps() -> None:
    spec_obj = _make_spec(enabled=True, cooldown=300)
    now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)

    assert stop_policy.check_pre_run_guards("r::b", _make_spec(enabled=False), {"bots": {}}, now=now).allowed is False

    ledger_cd = {
        "bots": {
            "r::b": {
                "last_run_at": (now - timedelta(seconds=100)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "runs_today": 1,
                "proposals_today": 0,
                "runs_date": "2026-12-04",
                "tokens_window": [],
            }
        }
    }
    assert "cooldown_active" in stop_policy.check_pre_run_guards("r::b", spec_obj, ledger_cd, now=now).reason

    ledger_prop = {
        "bots": {
            "r::b": {
                "last_run_at": (now - timedelta(seconds=600)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "runs_today": 1,
                "proposals_today": 2,  # reaches max_daily_proposals=2
                "runs_date": "2026-12-04",
                "tokens_window": [],
            }
        }
    }
    assert "max_daily_proposals_reached" in stop_policy.check_pre_run_guards("r::b", spec_obj, ledger_prop, now=now).reason

    ledger_tok = {
        "bots": {
            "r::b": {
                "last_run_at": (now - timedelta(seconds=600)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "runs_today": 1,
                "proposals_today": 0,
                "runs_date": "2026-12-04",
                "tokens_window": [
                    {"ts": (now - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"), "tokens": 4000},
                ],
            }
        }
    }
    assert "hourly_token_cap_reached" in stop_policy.check_pre_run_guards("r::b", spec_obj, ledger_tok, now=now).reason


def test_gate3_in_run_caps_retries_turns_cost_and_watchdog() -> None:
    limits = _make_spec().resource_limits
    assert stop_policy.check_in_run_guards(retry_count=3, turn_count=1, tokens_used=100, cost_usd=0.1, elapsed_seconds=5.0, limits=limits).allowed is False
    assert stop_policy.check_in_run_guards(retry_count=0, turn_count=6, tokens_used=100, cost_usd=0.1, elapsed_seconds=5.0, limits=limits).allowed is False
    assert stop_policy.check_in_run_guards(retry_count=0, turn_count=1, tokens_used=2001, cost_usd=0.1, elapsed_seconds=5.0, limits=limits).allowed is False
    assert stop_policy.check_in_run_guards(retry_count=0, turn_count=1, tokens_used=100, cost_usd=1.01, elapsed_seconds=5.0, limits=limits).allowed is False
    assert stop_policy.check_in_run_guards(retry_count=0, turn_count=1, tokens_used=100, cost_usd=0.1, elapsed_seconds=601.0, limits=limits).allowed is False


def test_gate3_normalized_two_strike_sig_failure_locks_stuck_in_ledger(tmp_path: Path) -> None:
    tb1 = "Traceback:\n  File '/repo/.bcb/worktrees/run-1/app.py', line 9 (<0x7f1234>)\nAssertionError in 0.12s"
    tb2 = "Traceback:\n  File '/repo/.bcb/worktrees/run-2/app.py', line 9 (<0x7f99aa>)\nAssertionError in 0.45s"

    tracker = stop_policy.FailureTracker()
    strike1 = tracker.record_failure(tb1)
    assert strike1.allowed is True
    strike2 = tracker.record_failure(tb2)
    assert strike2.allowed is False
    assert strike2.status == "STUCK"
    assert strike1.failure_sig == strike2.failure_sig

    ledger_path = tmp_path / "bot-ledger.json"
    state = stop_policy.record_ledger_run(
        ledger_path,
        "r::b",
        trigger_hash="th_99",
        tokens_used=500,
        status="STUCK",
        failure_sig=strike2.failure_sig,
    )
    assert state["bots"]["r::b"]["status"] == "STUCK"
    assert state["bots"]["r::b"]["last_trigger_hash"] == "th_99"
    assert state["bots"]["r::b"]["last_failure_sig"] == strike2.failure_sig


def test_verify_red_to_green_blocks_tautology_missing_tests_and_allows_real_net_new_test(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base_r2g"
    _init_git_repo(
        base,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )

    # 1. Tautological net-new regression test file must FAIL verify_red_to_green
    tautology = tmp_path / "tautology_r2g"
    _init_git_repo(
        tautology,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
            "test_fake_reg.py": "def test_tautology():\n    assert True\n",
        },
    )
    cmd = [sys.executable, "-m", "pytest", "-q"]
    assert oracle.verify_red_to_green(base, tautology, cmd, ["test_fake_reg.py"]) is False
    # Missing nodeid / CLI flag injection also fail closed
    assert oracle.verify_red_to_green(base, tautology, cmd, ["test_calc.py::test_nonexistent"]) is False
    assert oracle.verify_red_to_green(base, tautology, cmd, ["-k", "test_mul"]) is False

    # 2. Genuine net-new regression test failing on base and passing on patched MUST pass
    real_net_new = tmp_path / "real_r2g"
    _init_git_repo(
        real_net_new,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
            "test_reg_real.py": "from calc import mul\n\ndef test_mul_neg():\n    assert mul(-2, 5) == -10\n",
        },
    )
    assert oracle.verify_red_to_green(base, real_net_new, cmd, ["test_reg_real.py"]) is True


def test_run_oracle_handles_empty_test_command_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "empty_cmd_repo"
    _init_git_repo(repo, {"test_ok.py": "def test_ok():\n    assert True\n"})
    res = oracle.run_oracle(repo, ())
    assert res.s_test == 0
    assert res.passed is False
    assert res.error_class == "EmptyTestCommand"
    assert "empty_test_command" in res.failure_reasons


def test_verify_red_to_green_never_mutates_base_via_symlink_dir_or_broken_symlink(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base_sym_r2g"
    _init_git_repo(
        base,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "real_tests/test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    # Absolute root-contained symlink directory + broken symlink file in base
    (base / "tests").symlink_to((base / "real_tests").resolve())
    outside_target = tmp_path / "outside_never_created.py"
    (base / "test_broken.py").symlink_to(outside_target)

    patched = tmp_path / "patched_sym_r2g"
    _init_git_repo(
        patched,
        {
            "calc.py": "def mul(a, b):\n    return a * b\n",
            "real_tests/test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
            "tests/test_new_reg.py": "from calc import mul\n\ndef test_new():\n    assert mul(2, 5) == 10\n",
            "test_broken.py": "from calc import mul\n\ndef test_broken_new():\n    assert mul(2, 5) == 10\n",
        },
    )
    cmd = [sys.executable, "-m", "pytest", "-q"]
    assert oracle.verify_red_to_green(base, patched, cmd, ["tests/test_new_reg.py"]) is False
    assert not (base / "real_tests" / "test_new_reg.py").exists()

    assert oracle.verify_red_to_green(base, patched, cmd, ["test_broken.py"]) is False
    assert not outside_target.exists()
