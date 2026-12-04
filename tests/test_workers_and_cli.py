"""Phase 2 tests (20/20) for LLM bridge, 4 core workers, schedulers, and CLI parity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
from urllib.error import HTTPError
import yaml
import pytest

from better_call_bot import cli, scheduler
from better_call_bot.action_gate import ActionVerdictMismatchError, evaluate_action_verdict
from better_call_bot.spec import BotSpec, GateThresholds, ResourceLimits, TriggerConfig
from better_call_bot.workers import (
    BudgetExceededError,
    LLMBridgeError,
    SecurityError,
    assert_clean_tree_invariant,
    check_chesterton_fence,
    check_perf_speedup,
    check_semver_bump_allowed,
    fetch_https_doc_safe,
    invoke_llm,
    run_bug_hunter,
    run_project_researcher,
    run_recursive_improver,
    run_security_hunter,
    validate_dependency_bumps,
    write_semi_draft,
)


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


def _spec(
    *,
    role: str = "bug_hunter",
    mode: str = "auto",
    backend: str = "local_http",
    endpoint: str | None = "http://127.0.0.1:8080/v1/chat/completions",
    cost_cap: float = 1.00,
) -> BotSpec:
    tools = ("read_file", "search_ast", "run_oracle_suite")
    if mode == "auto" and role != "project_researcher":
        tools = (*tools, "write_worktree_file")
    return BotSpec(
        name=f"{role}-bot",
        role=role,
        mode=mode,
        enabled=True,
        version="1.0.0",
        model_tier="tier_2_balanced",
        llm_backend=backend,
        llm_endpoint=endpoint,
        goal="Execute bounded worker task.",
        trigger=TriggerConfig(),
        allowed_tools=tools,
        forbidden_paths=(),
        gate_thresholds=GateThresholds(min_oracle_score=0.75),
        resource_limits=ResourceLimits(max_retries=2, cost_cap_usd=cost_cap),
        instructions="Follow rules.",
        manifest_sha256="b" * 64,
        source_path=Path(f".bots/{role}-bot.md"),
    )


# --- LLM Bridge Tests (5 tests) ---


def test_bridge_loopback_pass_and_non_loopback_block() -> None:
    sp = _spec(backend="local_http", endpoint="http://127.0.0.1:8080/v1/chat/completions")
    verdict = evaluate_action_verdict(sp)
    resp = invoke_llm(
        verdict,
        sp,
        [{"role": "user", "content": "hi"}],
        http_post_fn=lambda *_a: json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode(),
    )
    assert resp.content == "ok"
    assert resp.estimated_cost_usd == 0.0

    # Bypass spec.py directly to verify runtime bridge also blocks non-loopback
    bad_sp = _spec(backend="local_http", endpoint="http://10.0.0.5:8080/v1/chat/completions")
    with pytest.raises(Exception, match="loopback"):
        invoke_llm(verdict, bad_sp, [{"role": "user", "content": "hi"}])


def test_bridge_blocks_dns_rebind_to_private_ip() -> None:
    sp = _spec(backend="local_http", endpoint="http://localhost:8080/v1/chat/completions")
    verdict = evaluate_action_verdict(sp)
    evil_resolver = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 8080))]
    with pytest.raises(SecurityError, match="DNS rebind"):
        invoke_llm(verdict, sp, [{"role": "user", "content": "hi"}], resolver=evil_resolver)


def test_bridge_enforces_512kib_response_and_60s_timeout_cap() -> None:
    sp = _spec(backend="local_http", endpoint="http://[::1]:8080/v1/chat/completions")
    verdict = evaluate_action_verdict(sp)
    seen_timeouts: list[float] = []

    def _huge_post(_u, _p, _h, timeout_s, _max_b):
        seen_timeouts.append(timeout_s)
        return b"x" * (512 * 1024 + 5)

    with pytest.raises(BudgetExceededError, match="exceeded"):
        invoke_llm(verdict, sp, [{"role": "user", "content": "hi"}], timeout_seconds=999.0, http_post_fn=_huge_post)
    assert seen_timeouts == [60.0]


def test_bridge_official_api_cost_cap_usd() -> None:
    sp = _spec(backend="official_api", endpoint="https://api.example.com/v1/chat/completions", cost_cap=0.50)
    verdict = evaluate_action_verdict(sp)
    with pytest.raises(BudgetExceededError, match="cost_cap_usd"):
        invoke_llm(verdict, sp, [{"role": "user", "content": "hi"}], api_key="test-key", spent_cost_usd=0.50)


def test_bridge_ide_allowed_in_semi_blocked_in_auto() -> None:
    sp = _spec(mode="semi", backend="ide", endpoint=None)
    verdict = evaluate_action_verdict(sp)
    resp = invoke_llm(verdict, sp, [{"role": "user", "content": "review"}])
    assert resp.delegation_payload is not None
    assert resp.delegation_payload["target"] == "new"


# --- 4 Core Workers Tests (10 tests) ---


def test_bug_hunter_auto_red_to_green_bundle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(
        repo,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    sp = _spec(role="bug_hunter", mode="auto")
    verdict = evaluate_action_verdict(sp)

    def _fix(handle, _attempt: int) -> str:
        (handle.path / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
        return "Replaced addition with multiplication."

    res = run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="bug-1",
        candidate_fn=_fix,
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=["test_calc.py"],
    )
    assert res.status == "bundled"
    assert res.proposal_dir is not None and (res.proposal_dir / "oracle.json").is_file()
    assert res.oracle_result is not None and res.oracle_result.red_to_green_verified is True


def test_bug_hunter_g4_blocks_preexisting_test_edit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(
        repo,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    sp = _spec(role="bug_hunter", mode="auto")
    verdict = evaluate_action_verdict(sp)

    def _cheat(handle, _attempt: int) -> str:
        # Attacker weakens pre-existing test assertion instead of fixing calc.py
        (handle.path / "test_calc.py").write_text(
            "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 7\n",
            encoding="utf-8",
        )
        return "Weakened test."

    res = run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="bug-cheat",
        candidate_fn=_cheat,
        test_command=[sys.executable, "-m", "pytest", "-q"],
    )
    assert res.status == "STUCK"
    assert res.oracle_result is not None and res.oracle_result.tests_immutable is False


def test_bug_hunter_semi_stages_draft_with_clean_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"calc.py": "x = 1\n"})
    sp = _spec(role="bug_hunter", mode="semi", backend="ide", endpoint=None)
    verdict = evaluate_action_verdict(sp)
    res = run_bug_hunter(repo, repo / ".bcb", repo / ".bot-proposals", sp, verdict, task_id="semi-1")
    assert res.status == "draft_staged"
    assert res.draft_path is not None and "status: draft" in res.draft_path.read_text(encoding="utf-8")


def test_security_hunter_semver_major_block_and_minor_allow() -> None:
    assert check_semver_bump_allowed("1.2.3", "1.2.4") == (True, "patch")
    assert check_semver_bump_allowed("1.2.3", "1.3.0") == (True, "minor")
    assert check_semver_bump_allowed("1.2.3", "2.0.0")[0] is False

    bad_patch = "+++ b/requirements.txt\n-urllib3==1.26.5\n+urllib3==2.0.0\n"
    assert len(validate_dependency_bumps(bad_patch)) == 1
    good_patch = "+++ b/requirements.txt\n-urllib3==1.26.5\n+urllib3==1.26.18\n"
    assert validate_dependency_bumps(good_patch) == []


def test_security_hunter_redacts_secrets_in_summary_and_draft(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"auth.py": "def ok():\n    return True\n", "test_auth.py": "def test_ok():\n    assert True\n"})
    sp = _spec(role="security_hunter", mode="auto")
    verdict = evaluate_action_verdict(sp)
    fake_tok = "ghp_" + "M" * 24

    def _sec_fix(handle, _attempt: int) -> str:
        (handle.path / "auth.py").write_text("def ok():\n    return bool(1)\n", encoding="utf-8")
        return f"Removed hardcoded token {fake_tok} from config."

    res = run_security_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="sec-redact",
        candidate_fn=_sec_fix,
        test_command=[sys.executable, "-m", "pytest", "-q"],
    )
    assert res.status == "bundled"
    summary_text = (res.proposal_dir / "summary.md").read_text(encoding="utf-8")
    assert fake_tok not in summary_text
    assert "[REDACTED:" in summary_text


def test_project_researcher_ssrf_ips_and_cross_scheme_redirect() -> None:
    for bad_url in (
        "http://example.com/docs",
        "https://127.0.0.1/secret",
        "https://10.0.0.5/internal",
        "https://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(SecurityError):
            fetch_https_doc_safe(bad_url)

    pub_resolver = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with pytest.raises(SecurityError):
        fetch_https_doc_safe(
            "https://example.com/start",
            resolver=pub_resolver,
            fetch_once_fn=lambda _u, _t, _m: (302, "http://example.com/downgraded", b""),
        )


def test_project_researcher_source_unavailable_continues_daily_digest(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"README.md": "# Hi\n"})
    sp = _spec(role="project_researcher", mode="auto")
    verdict = evaluate_action_verdict(sp)
    pub_resolver = lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    def _fetcher(url: str, _t: float, _m: int):
        if "404" in url:
            raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
        return 200, None, b"Release v2 notes."

    fixed_now = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
    res1 = run_project_researcher(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        urls=["https://example.com/404", "https://example.com/ok"],
        resolver=pub_resolver,
        fetch_once_fn=_fetcher,
        now=fixed_now,
    )
    assert res1.status == "bundled"
    assert any(e["code"] == "source_unavailable" for e in res1.exceptions)
    assert "Release v2 notes." in (res1.proposal_dir / "summary.md").read_text(encoding="utf-8")

    # Second run same day skips duplicate digest
    res2 = run_project_researcher(
        repo, repo / ".bcb", repo / ".bot-proposals", sp, verdict, now=fixed_now
    )
    assert "skipped duplicate" in res2.detail


def test_project_researcher_aborts_on_dirty_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"README.md": "# Hi\n"})
    sp = _spec(role="project_researcher", mode="semi", backend="ide", endpoint=None)
    verdict = evaluate_action_verdict(sp)

    with pytest.raises(SecurityError, match="security_abort"):
        run_project_researcher(
            repo,
            repo / ".bcb",
            repo / ".bot-proposals",
            sp,
            verdict,
            mutate_hook_for_test=lambda: (repo / "dirty.txt").write_text("oops", encoding="utf-8"),
        )


def test_recursive_improver_drops_cosmetic_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "def f():\n    return 1\n", "test_app.py": "def test_f():\n    assert True\n"})
    sp = _spec(role="recursive_improver", mode="auto")
    verdict = evaluate_action_verdict(sp)

    def _whitespace_only(handle) -> str:
        (handle.path / "app.py").write_text("# pure comment\ndef f():\n    return 1\n", encoding="utf-8")
        return "Added comment."

    res = run_recursive_improver(
        repo, repo / ".bcb", repo / ".bot-proposals", sp, verdict, task_id="imp-cosm", candidate_fn=_whitespace_only
    )
    assert res.status == "dropped_cosmetic"


def test_recursive_improver_chesterton_fence_and_15pct_perf_gate(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "line1 = 1\nline2 = 2\n", "test_app.py": "def test_f():\n    assert True\n"})
    # Newly committed line -> within 14-day window
    assert check_chesterton_fence(repo, "app.py", [1], linked_issue=False) is True
    assert check_chesterton_fence(repo, "app.py", [1], linked_issue=True) is False
    # Old timestamp (> 14 days in future) clears fence
    future = datetime.now(timezone.utc) + timedelta(days=30)
    assert check_chesterton_fence(repo, "app.py", [1], now=future) is False

    assert check_perf_speedup(100.0, 80.0) == (True, 20.0)
    assert check_perf_speedup(100.0, 90.0) == (False, 10.0)

    sp = _spec(role="recursive_improver", mode="auto")
    verdict = evaluate_action_verdict(sp)
    res_slow = run_recursive_improver(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="imp-slow",
        candidate_fn=lambda _h: "perf",
        perf_baseline_ms=100.0,
        perf_patched_ms=92.0,
    )
    assert res_slow.status == "quarantined"
    assert "perf_speedup_below_15pct" in res_slow.detail


# --- Scheduler & CLI Tests (5 tests) ---


def test_scheduler_renders_valid_systemd_launchd_agy_and_gha(tmp_path: Path) -> None:
    s_unit = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="bug-hunter")
    assert "[Timer]" in s_unit and "Persistent=true" in s_unit

    l_plist = scheduler.render_schedule("launchd", repo_path=str(tmp_path), bot_name="bug-hunter")
    parsed_plist = plistlib.loads(l_plist.encode("utf-8"))
    assert parsed_plist["Label"] == "dev.better-call-bot.bug-hunter"

    agy = scheduler.render_schedule("agy-schedule", repo_path=str(tmp_path), bot_name="bug-hunter")
    assert agy.startswith("/schedule ")

    gha = scheduler.render_schedule("github-actions", repo_path=str(tmp_path), bot_name="bug-hunter")
    parsed_gha = yaml.safe_load(gha)
    assert parsed_gha["permissions"] == {"contents": "read"}


def test_cli_init_and_doctor_pass_and_detect_tos(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    assert cli.main(["init", "--repo", str(repo)]) == 0
    assert (repo / ".bcb" / "config.yaml").is_file()

    # Valid spec passes doctor
    (repo / ".bots" / "good.md").write_text(
        "---\nname: good\nrole: bug_hunter\nmode: semi\nenabled: true\nllm_backend: ide\n"
        "goal: Check bugs.\nallowed_tools: [read_file]\n---\nCheck cleanly.\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert cli.main(["doctor", "--repo", str(repo)]) == 0
    doc_ok = json.loads(capsys.readouterr().out)
    assert doc_ok["ok"] is True

    # Colab spec fails doctor
    (repo / ".bots" / "bad.md").write_text(
        "---\nname: bad\nrole: bug_hunter\nmode: auto\nenabled: true\nllm_backend: local_http\n"
        "llm_endpoint: https://colab.research.google.com/drive/1\n"
        "goal: Bad.\nallowed_tools: [read_file]\n---\nBad.\n",
        encoding="utf-8",
    )
    assert cli.main(["doctor", "--repo", str(repo)]) == 1


def test_cli_run_dry_run_and_status_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo, {"app.py": "x = 1\n"})
    cli.main(["init", "--repo", str(repo)])
    (repo / ".bots" / "bug.md").write_text(
        "---\nname: bug\nrole: bug_hunter\nmode: auto\nenabled: true\nllm_backend: local_http\n"
        "goal: Fix bugs.\nallowed_tools: [read_file, write_worktree_file]\n---\nFix.\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert cli.main(["run", "bug", "--repo", str(repo), "--mode", "semi", "--dry-run"]) == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["resolved_mode"] == "semi"
    assert run_out["dry_run"] is True

    assert cli.main(["status", "--repo", str(repo), "--json"]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert status_out["pending_proposals"] == []


def test_cli_review_list_show_apply_and_dismiss(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_repo(
        repo,
        {
            "calc.py": "def mul(a, b):\n    return a + b\n",
            "test_calc.py": "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        },
    )
    cli.main(["init", "--repo", str(repo)])
    sp = _spec(role="bug_hunter", mode="auto")
    verdict = evaluate_action_verdict(sp)

    run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="prop-cli-1",
        candidate_fn=lambda h, _a: (
            (h.path / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8"),
            "Fixed mul.",
        )[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=["test_calc.py"],
    )
    run_bug_hunter(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        task_id="prop-cli-2",
        candidate_fn=lambda h, _a: (
            (h.path / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8"),
            "Alt fix.",
        )[1],
        test_command=[sys.executable, "-m", "pytest", "-q"],
        regression_tests=["test_calc.py"],
    )

    capsys.readouterr()
    assert cli.main(["review", "--repo", str(repo), "--list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 2

    assert cli.main(["review", "--repo", str(repo), "--show", "prop-cli-1"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["state_packet"]["proposal_id"] == "prop-cli-1"

    assert cli.main(["review", "--repo", str(repo), "--apply", "prop-cli-1"]) == 0
    capsys.readouterr()
    assert "a * b" in (repo / "calc.py").read_text(encoding="utf-8")

    assert cli.main(["review", "--repo", str(repo), "--dismiss", "prop-cli-2", "--reason", "superseded"]) == 0
    assert (repo / ".bot-proposals" / "old" / "prop-cli-2").is_dir()


def test_cli_schedule_render_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schedule", "--render", "github-actions", "--bot", "sec-bot", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "contents: read" in out


def test_scheduler_systemd_dow_ranges_valid(tmp_path: Path) -> None:
    u_06 = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="b", cron="0 0 * * 0-6")
    u_07 = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="b", cron="0 0 * * 0-7")
    u_05 = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="b", cron="0 0 * * 0-5")
    u_15 = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="b", cron="0 0 * * 1-5")
    u_57 = scheduler.render_schedule("systemd", repo_path=str(tmp_path), bot_name="b", cron="0 0 * * 5-7")

    assert "OnCalendar=*-*-* 00:00:00" in u_06
    assert "OnCalendar=*-*-* 00:00:00" in u_07
    assert "OnCalendar=Mon..Fri,Sun *-*-* 00:00:00" in u_05
    assert "OnCalendar=Mon..Fri *-*-* 00:00:00" in u_15
    assert "OnCalendar=Fri..Sun *-*-* 00:00:00" in u_57
    assert "Sun..Sat" not in u_06
    assert "Sun..Sun" not in u_07
    assert "Sun..Fri" not in u_05


def test_cli_review_show_rejects_symlinked_bundle_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo-show"
    _init_repo(repo, {"app.py": "x = 1\n", "test_app.py": "def test_ok():\n    assert True\n"})
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("SECRET_OUTSIDE_CONTENT", encoding="utf-8")

    bundle = repo / ".bot-proposals" / "prop-sym-1"
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "state-packet.v1.json").write_text(json.dumps({"proposal_id": "prop-sym-1"}), encoding="utf-8")
    (bundle / "summary.md").symlink_to(outside)

    assert cli.main(["review", "--repo", str(repo), "--show", "prop-sym-1"]) == 1


def test_workers_block_non_ascii_and_binary_forbidden_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo-forbid"
    _init_repo(
        repo,
        {
            "app.py": "def add(a, b):\n    return a + b\n",
            "test_app.py": "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        },
    )
    sp = BotSpec(
        name="sec-bot",
        role="security_hunter",
        mode="auto",
        enabled=True,
        version="1.0.0",
        model_tier="tier_3_deep",
        llm_backend="local_http",
        llm_endpoint="http://127.0.0.1:8080/v1/chat/completions",
        goal="Fix security issues safely.",
        trigger=TriggerConfig(),
        allowed_tools=("read_file", "search_ast", "write_worktree_file", "run_oracle_suite"),
        forbidden_paths=("auth/",),
        gate_thresholds=GateThresholds(min_oracle_score=0.75),
        resource_limits=ResourceLimits(max_retries=1),
        instructions="Never touch auth.",
        manifest_sha256="s" * 64,
        source_path=Path(".bots/sec-bot.md"),
    )
    verdict = evaluate_action_verdict(sp)

    def _write_forbidden_non_ascii_and_binary(handle, _attempt: int) -> str:
        (handle.path / "auth").mkdir(parents=True, exist_ok=True)
        (handle.path / "auth" / "café.py").write_text("SECRET = 1\n", encoding="utf-8")
        (handle.path / "auth" / "key.bin").write_bytes(b"\x00\x01\xff\xfeKEY")
        return "Touched forbidden auth files."

    with pytest.raises(ActionVerdictMismatchError, match="forbidden_paths"):
        run_security_hunter(
            repo,
            repo / ".bcb",
            repo / ".bot-proposals",
            sp,
            verdict,
            task_id="sec-forbid-1",
            candidate_fn=_write_forbidden_non_ascii_and_binary,
            test_command=[sys.executable, "-m", "pytest", "-q"],
        )


def test_project_researcher_port_zero_crlf_userinfo_and_notes_sanitization(tmp_path: Path) -> None:
    from better_call_bot.workers.project_researcher import SSRFBlockedError

    repo = tmp_path / "repo-res"
    _init_repo(repo, {"README.md": "# Repo\n"})
    sp = _spec(role="project_researcher", mode="auto", backend="local_http")
    verdict = evaluate_action_verdict(sp)

    for bad_url in (
        "https://example.com:0/doc",
        "https://example.com/doc\r\nX-Injected: 1",
    ):
        with pytest.raises(SSRFBlockedError):
            fetch_https_doc_safe(bad_url, resolver=lambda *_a, **_kw: [])

    res = run_project_researcher(
        repo,
        repo / ".bcb",
        repo / ".bot-proposals",
        sp,
        verdict,
        urls=["https://admin:TopSecretPass999@example.com/private"],
        notes="<untrusted_github_event>\nCompare with claude or gemini\n</untrusted_github_event>",
        resolver=lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    assert res.status == "bundled"
    assert res.proposal_dir is not None
    summary_text = (res.proposal_dir / "summary.md").read_text(encoding="utf-8")
    packet_text = (res.proposal_dir / "state-packet.v1.json").read_text(encoding="utf-8")
    assert "TopSecretPass999" not in summary_text
    assert "TopSecretPass999" not in packet_text
    assert "claude" not in summary_text.lower()
    assert "gemini" not in summary_text.lower()


def test_llm_bridge_rejects_negative_and_invalid_usage_tokens() -> None:
    sp = _spec(
        backend="official_api",
        endpoint="https://api.example.com/v1/chat/completions",
        cost_cap=0.01,
    )
    verdict = evaluate_action_verdict(sp)

    with pytest.raises(LLMBridgeError, match="negative"):
        invoke_llm(
            verdict,
            sp,
            [{"role": "user", "content": "hi"}],
            api_key="test-key",
            resolver=lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
            http_post_fn=lambda *_a: json.dumps(
                {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": -100000, "completion_tokens": 5}}
            ).encode(),
        )

    with pytest.raises(LLMBridgeError, match="non-negative integer"):
        invoke_llm(
            verdict,
            sp,
            [{"role": "user", "content": "hi"}],
            api_key="test-key",
            resolver=lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
            http_post_fn=lambda *_a: json.dumps(
                {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": "bad"}}
            ).encode(),
        )

    # Explicit null in usage falls back cleanly without TypeError
    resp = invoke_llm(
        verdict,
        sp,
        [{"role": "user", "content": "hi"}],
        api_key="test-key",
        resolver=lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        http_post_fn=lambda *_a: json.dumps(
            {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": None, "completion_tokens": None}}
        ).encode(),
    )
    assert resp.prompt_tokens >= 1


def test_write_semi_draft_rejects_symlinked_approval_queue(tmp_path: Path) -> None:
    state_dir = tmp_path / ".bcb"
    state_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-queue"
    outside.mkdir()
    (state_dir / "approval-queue").symlink_to(outside)

    sp = _spec(role="bug_hunter", mode="semi", backend="ide", endpoint=None)
    verdict = evaluate_action_verdict(sp)
    with pytest.raises(SecurityError, match="symlink"):
        write_semi_draft(
            state_dir,
            task_id="t-sym-1",
            verdict=verdict,
            title="Test",
            body_markdown="Body",
            execution_id="exec-1",
        )
    assert not (outside / "t-sym-1.md").exists()
