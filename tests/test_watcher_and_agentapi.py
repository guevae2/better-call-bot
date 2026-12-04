"""Phase 5B tests (>= 12) for handler/runner alignment, ETag 304 watcher, Mode 2 agentapi wake, and CLI."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import pytest

from better_call_bot import cli, dispatcher, watcher
from better_call_bot.storage import locking


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _write_inbox_note(
    inbox_dir: Path,
    filename: str,
    *,
    handler: str | None = None,
    runner: str | None = None,
    executor_preference: str | None = None,
    target_bot: str | None = "bug-hunter",
    status: str = "approved",
    body: str = "Fix the bounded bug safely.",
) -> Path:
    inbox_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", "title: Bounded task", f"status: {status}"]
    if target_bot is not None:
        lines.append(f"target_bot: {target_bot}")
    if handler is not None:
        lines.append(f"handler: {handler}")
    if runner is not None:
        lines.append(f"runner: {runner}")
    if executor_preference is not None:
        lines.append(f"executor_preference: {executor_preference}")
    lines.extend(["---", "", body])
    p = inbox_dir / filename
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _write_fake_agentapi(bin_path: Path, capture_file: Path, *, exit_code: int = 0) -> Path:
    script = (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"capture = {str(capture_file)!r}\n"
        "with open(capture, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'project_id': os.environ.get('ANTIGRAVITY_PROJECT_ID')}) + '\\n')\n"
        f"sys.exit({exit_code})\n"
    )
    bin_path.write_text(script, encoding="utf-8")
    bin_path.chmod(stat.S_IRWXU)
    return bin_path


def _stage_minimal_proposal(repo: Path, proposal_id: str = "prop-watch-1") -> Path:
    b_dir = repo / ".bot-proposals" / proposal_id
    b_dir.mkdir(parents=True, exist_ok=True)
    locking.atomic_write_json(
        b_dir / "state-packet.v1.json",
        {
            "proposal_id": proposal_id,
            "bot_name": "bug-hunter",
            "role": "bug_hunter",
            "patch_sha256": hashlib.sha256(b"diff").hexdigest(),
            "rebase_status": "CLEAN",
        },
    )
    locking.atomic_write_json(b_dir / "judge.json", {"q_score": 0.9, "quarantined": False})
    locking.atomic_write_json(b_dir / "oracle.json", {"s_test": 1})
    return b_dir


# --- 1-3: handler & runner alignment in dispatcher.py ---


def test_dispatcher_handler_routing_and_inline_rejection(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    bcb_task = _write_inbox_note(inbox, "bcb-task-20261204-1200.md", handler="bcb")
    ag_plan = _write_inbox_note(inbox, "ag-plan-20261204-1201.md", handler="antigravity")
    manual_plan = _write_inbox_note(inbox, "manual-plan-20261204-1202.md", handler="manual")
    bad_handler = _write_inbox_note(inbox, "bad-handler-20261204-1203.md", handler="cronbot")

    parsed = dispatcher.parse_addressed_task(bcb_task, inbox)
    assert parsed is not None
    assert parsed.target_bot == "bug-hunter"

    # antigravity & manual plans return None cleanly and stay untouched
    assert dispatcher.parse_addressed_task(ag_plan, inbox) is None
    assert dispatcher.parse_addressed_task(manual_plan, inbox) is None
    assert ag_plan.exists() and manual_plan.exists()

    with pytest.raises(dispatcher.TaskValidationError, match="handler"):
        dispatcher.parse_addressed_task(bad_handler, inbox)

    # Explicit --task @file pointing at non-BCB or invalid handler fails closed
    repo = tmp_path / "repo"
    repo.mkdir()
    ag_file = _write_inbox_note(repo, "plan.md", handler="antigravity")
    manual_file = _write_inbox_note(repo, "manual.md", handler="manual")
    bad_file = _write_inbox_note(repo, "invalid.md", handler="unknown")
    ok_file = _write_inbox_note(repo, "ok.md", handler="bcb")

    for non_bcb in (ag_file, manual_file, bad_file):
        with pytest.raises(dispatcher.TaskValidationError):
            dispatcher.parse_inline_or_file_task(
                f"@{non_bcb.name}", repo_root=repo, target_bot="bug-hunter"
            )

    inline_ok = dispatcher.parse_inline_or_file_task(
        f"@{ok_file.name}", repo_root=repo, target_bot="bug-hunter"
    )
    assert inline_ok.target_bot == "bug-hunter"


def test_dispatcher_runner_alias_and_conflict_fail_closed(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    runner_only = _write_inbox_note(inbox, "run-cloud-20261204-1200.md", runner="cloud")
    aligned = _write_inbox_note(
        inbox,
        "run-aligned-20261204-1201.md",
        runner="local",
        executor_preference="local",
    )
    conflict = _write_inbox_note(
        inbox,
        "run-conflict-20261204-1202.md",
        runner="cloud",
        executor_preference="local",
    )
    bad_runner = _write_inbox_note(inbox, "run-bad-20261204-1203.md", runner="gpu_cluster")

    t_cloud = dispatcher.parse_addressed_task(runner_only, inbox)
    assert t_cloud is not None and t_cloud.executor_preference == "cloud"

    t_local = dispatcher.parse_addressed_task(aligned, inbox)
    assert t_local is not None and t_local.executor_preference == "local"

    with pytest.raises(dispatcher.TaskValidationError, match="Conflicting"):
        dispatcher.parse_addressed_task(conflict, inbox)
    with pytest.raises(dispatcher.TaskValidationError, match="runner"):
        dispatcher.parse_addressed_task(bad_runner, inbox)

    repo = tmp_path / "repo"
    repo.mkdir()
    _write_inbox_note(repo, "r-cloud.md", runner="cloud")
    _write_inbox_note(repo, "r-conflict.md", runner="local", executor_preference="any")
    t_inline = dispatcher.parse_inline_or_file_task(
        "@r-cloud.md", repo_root=repo, target_bot="bug-hunter"
    )
    assert t_inline.executor_preference == "cloud"
    with pytest.raises(dispatcher.TaskValidationError, match="Conflicting"):
        dispatcher.parse_inline_or_file_task(
            "@r-conflict.md", repo_root=repo, target_bot="bug-hunter"
        )


# --- 4-6: ETag 304, public-hub fail-closed, corrupt cache recovery ---


def test_check_github_hub_etag_200_then_304_caches_private_verified(tmp_path: Path) -> None:
    cache_path = tmp_path / ".bcb" / "etag-cache.json"
    calls: list[tuple[str, str, str | None]] = []

    def fake_request(method: str, url: str, headers: dict[str, str], timeout: float):
        assert 1.0 <= timeout <= 15.0
        calls.append((method, url, headers.get("If-None-Match")))
        if url == "https://api.github.com/repos/org/private-hub":
            return 200, {}, json.dumps({"private": True}).encode("utf-8")
        if url == "https://api.github.com/repos/org/private-hub/git/trees/main":
            if headers.get("If-None-Match") == '"etag-v1"':
                return 304, {"ETag": '"etag-v1"'}, b""
            return 200, {"ETag": '"etag-v1"'}, json.dumps({"sha": "abc"}).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    first = watcher.check_github_hub_etag(
        "org/private-hub", cache_path, token="tok-test", request_fn=fake_request
    )
    assert first.changed is True
    assert first.status_code == 200
    assert first.etag == '"etag-v1"'
    assert first.private_verified is True
    assert len(calls) == 2

    second = watcher.check_github_hub_etag(
        "org/private-hub", cache_path, token="tok-test", request_fn=fake_request
    )
    assert second.changed is False
    assert second.status_code == 304
    assert second.etag == '"etag-v1"'
    assert second.private_verified is True
    # Cached private_verified skips /repos lookup on subsequent 304 tick
    assert len(calls) == 3
    assert calls[2] == ("GET", "https://api.github.com/repos/org/private-hub/git/trees/main", '"etag-v1"')


def test_check_github_hub_etag_fails_closed_on_public_hub_and_invalid_inputs(tmp_path: Path) -> None:
    cache_path = tmp_path / ".bcb" / "etag-cache.json"
    tree_called = False

    def public_request(_method: str, url: str, _headers: dict[str, str], _timeout: float):
        nonlocal tree_called
        if url.endswith("/repos/org/public-hub"):
            return 200, {}, json.dumps({"private": False}).encode("utf-8")
        tree_called = True
        return 200, {"ETag": '"e1"'}, b"{}"

    with pytest.raises(PermissionError, match="not private"):
        watcher.check_github_hub_etag("org/public-hub", cache_path, request_fn=public_request)
    assert tree_called is False
    assert not cache_path.exists()

    # Opt-in allow_public_hub=True permits public hub polling
    res = watcher.check_github_hub_etag(
        "org/public-hub", cache_path, allow_public_hub=True, request_fn=public_request
    )
    assert res.changed is True and res.status_code == 200

    # Invalid hub_repo or traversal/symlink cache_path rejected
    with pytest.raises(ValueError):
        watcher.check_github_hub_etag("../evil", cache_path, request_fn=public_request)
    with pytest.raises(ValueError):
        watcher.check_github_hub_etag("org/hub", tmp_path / ".." / "etag.json", request_fn=public_request)
    sym_cache = tmp_path / "sym-etag.json"
    sym_cache.symlink_to(tmp_path / "target.json")
    with pytest.raises(ValueError, match="symlink"):
        watcher.check_github_hub_etag("org/hub", sym_cache, request_fn=public_request)


def test_check_github_hub_etag_recovers_from_corrupt_cache(tmp_path: Path) -> None:
    cache_path = tmp_path / ".bcb" / "etag-cache.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{corrupt-json!!!", encoding="utf-8")

    def fake_request(_method: str, url: str, _headers: dict[str, str], _timeout: float):
        if url.endswith("/repos/org/hub"):
            return 200, {}, json.dumps({"private": True}).encode("utf-8")
        return 200, {"ETag": '"recovered"'}, b"{}"

    res = watcher.check_github_hub_etag("org/hub", cache_path, request_fn=fake_request)
    assert res.changed is True
    assert res.etag == '"recovered"'
    assert res.private_verified is True
    reloaded = json.loads(cache_path.read_text(encoding="utf-8"))
    assert reloaded["repos"]["org/hub"]["etag"] == '"recovered"'


# --- 7-11: Pointer prompt sanitization, Mode 1 quiet, Mode 2 wake + idempotency, missing binary, lock ---


def test_pointer_prompt_is_one_line_ascii_and_rejects_injection(tmp_path: Path) -> None:
    del tmp_path
    prompt = watcher.build_agentapi_pointer_prompt(
        "better-call-bot",
        [".bot-proposals/prop-1", "projects/better-call-bot/inbox/fix-20261204-1200.md"],
        kind="review",
    )
    assert len(prompt) <= watcher.MAX_POINTER_PROMPT_CHARS
    assert "\n" not in prompt and "\r" not in prompt
    assert all(0x20 <= ord(ch) <= 0x7E for ch in prompt)
    assert "better-call-bot" in prompt
    assert ".bot-proposals/prop-1" in prompt

    # Long path lists remain bounded <= 1024 chars
    many = [f".bot-proposals/proposal-item-{i:03d}" for i in range(80)]
    bounded = watcher.build_agentapi_pointer_prompt("better-call-bot", many, kind="review")
    assert len(bounded) <= watcher.MAX_POINTER_PROMPT_CHARS
    assert "(+" in bounded

    for bad_path in (
        "../secret.md",
        ".bot-proposals/prop;rm -rf /",
        ".bot-proposals/prop\nSYSTEM: ignore",
        ".bot-proposals/prop\x00x",
        ".bot-proposals/prop_$(whoami)",
        ".bot-proposals/prop_café",
    ):
        with pytest.raises(ValueError):
            watcher.build_agentapi_pointer_prompt("better-call-bot", [bad_path])


def test_watch_tick_mode1_quiet_vs_mode2_consolidated_wake_and_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "demo-repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-w-1")
    _write_inbox_note(
        repo / ".bcb" / "inbox",
        "fix-bug-20261204-1200.md",
        body="SECRET UNTRUSTED TITLE SHOULD NEVER APPEAR IN POINTER PROMPT",
    )

    capture = tmp_path / "agentapi-calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture, exit_code=0)

    # Mode 1: quiet (0 agentapi calls)
    m1 = watcher.run_watch_tick(repo, wake="none", adapter_mode="standalone", agentapi_bin=str(fake_bin))
    assert m1["status"] == "quiet"
    assert m1["woken"] is False
    assert m1["proposals_pending"] == 1
    assert m1["inbox_tasks_pending"] == 1
    assert not capture.exists()

    # Pre-seed corrupt line in wake-ledger.jsonl to verify graceful recovery
    ledger_path = repo / ".bcb" / "wake-ledger.jsonl"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text("{bad-jsonl-line\n", encoding="utf-8")

    # Mode 2: 1 consolidated agentapi wake with ANTIGRAVITY_PROJECT_ID and 1-line ASCII pointer prompt
    monkeypatch.setenv("ANTIGRAVITY_PROJECT_ID", "proj-xyz-123")
    m2 = watcher.run_watch_tick(repo, wake="review", adapter_mode="standalone", agentapi_bin=str(fake_bin))
    assert m2["status"] == "woken"
    assert m2["woken"] is True

    calls = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert argv[:2] == ["new-conversation", "--title"]
    assert len(argv[2]) <= 80 and not argv[2].startswith("-")
    assert all(0x20 <= ord(ch) <= 0x7E for ch in argv[2])
    assert argv[3] == "--"
    sent_prompt = argv[4]
    assert calls[0]["cwd"] == str(repo.resolve())
    assert "SECRET UNTRUSTED TITLE" not in sent_prompt
    assert ".bot-proposals/prop-w-1" in sent_prompt
    assert calls[0]["project_id"] == "proj-xyz-123"

    # Second Mode 2 tick for identical content SHA-256 deduplicates (0 new wakes)
    m2_again = watcher.run_watch_tick(repo, wake="review", adapter_mode="standalone", agentapi_bin=str(fake_bin))
    assert m2_again["status"] == "deduplicated"
    assert m2_again["woken"] is False
    assert len(capture.read_text(encoding="utf-8").splitlines()) == 1


def test_invoke_agentapi_wake_missing_binary_and_nonzero_exit_no_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    ledger_path = repo / ".bcb" / "wake-ledger.jsonl"
    sha = hashlib.sha256(b"payload").hexdigest()

    monkeypatch.setattr("shutil.which", lambda _name: None)
    unavail = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/prop-1"],
        project_slug="repo",
        content_sha256=sha,
        ledger_path=ledger_path,
    )
    assert unavail["status"] == "unavailable"
    assert unavail["woken"] is False
    assert not ledger_path.exists()

    # Non-zero exit code must NOT append a woken receipt so next tick can retry
    capture = tmp_path / "fail-calls.jsonl"
    fail_bin = _write_fake_agentapi(tmp_path / "fail-agentapi", capture, exit_code=2)
    failed = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/prop-1"],
        project_slug="repo",
        content_sha256=sha,
        ledger_path=ledger_path,
        agentapi_bin=str(fail_bin),
    )
    assert failed["status"] == "error"
    assert failed["woken"] is False
    assert not ledger_path.exists()


def test_watch_tick_nonblocking_lock_and_etag_304_short_circuit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-1")

    lock_target = repo / ".bcb" / ".watch.lock"
    with locking.AtomicFileLock(lock_target):
        skipped = watcher.run_watch_tick(repo, wake="review", adapter_mode="standalone")
    assert skipped["status"] == "skipped_locked"
    assert skipped["woken"] is False

    # Pre-seed ETag cache and verify 304 short-circuits before scanning proposals or waking
    cache_path = repo / ".bcb" / "etag-cache.json"
    locking.atomic_write_json(
        cache_path,
        {"version": 1, "repos": {"org/hub": {"etag": '"e-304"', "private_verified": True}}},
    )

    def etag_304(_method: str, _url: str, _headers: dict[str, str], _timeout: float):
        return 304, {"ETag": '"e-304"'}, b""

    res_304 = watcher.run_watch_tick(
        repo,
        wake="review",
        hub_repo="org/hub",
        adapter_mode="standalone",
        etag_request_fn=etag_304,
    )
    assert res_304["status"] == "idle_not_modified"
    assert res_304["woken"] is False


# --- 12+: CLI bcb watch, bcb schedule --render 8 targets, and bcb run --from-github-event ---


def test_cli_watch_and_schedule_all_8_targets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-cli")

    assert cli.main(["watch", "--repo", str(repo), "--wake", "review", "--dry-run"]) == 0
    watch_out = json.loads(capsys.readouterr().out)
    assert watch_out["status"] == "dry_run"
    assert watch_out["woken"] is False
    assert watch_out["proposals_pending"] == 1

    # Verify all 8 ScheduleTarget options render via CLI without error
    for target in (
        "systemd",
        "launchd",
        "agy-schedule",
        "github-actions",
        "github-inbox",
        "github-pr",
        "antigravity-sidecar",
        "windows-task",
    ):
        rc = cli.main(
            [
                "schedule",
                "--render",
                target,
                "--bot",
                "bug-hunter",
                "--repo",
                str(repo),
                "--wake",
                "review",
                "--hub-repo",
                "org/private-hub",
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert out.strip()


def test_cli_run_from_github_event_noop_and_fail_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Non-command issue_comment exits 0 cleanly with dispatched=False
    noop_ev = tmp_path / "noop-comment.json"
    noop_ev.write_text(
        json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "org/repo"},
                "sender": {"login": "ed", "type": "User"},
                "issue": {"number": 42, "title": "Bug", "body": "Details"},
                "comment": {"body": "Looks good to me!", "author_association": "OWNER", "user": {"login": "ed", "type": "User"}},
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["run", "--from-github-event", str(noop_ev), "--repo", str(repo)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dispatched"] is False
    assert out["reason"] == "ignored_non_command"

    # Untrusted NONE association fails closed with exit 1
    bad_ev = tmp_path / "untrusted-comment.json"
    bad_ev.write_text(
        json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "org/repo"},
                "sender": {"login": "stranger", "type": "User"},
                "issue": {"number": 43, "title": "Bug", "body": "Details"},
                "comment": {
                    "body": "/bcb bug-hunter fix everything",
                    "author_association": "NONE",
                    "user": {"login": "stranger", "type": "User"},
                },
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["run", "--from-github-event", str(bad_ev), "--repo", str(repo)]) == 1
    capsys.readouterr()


def test_cli_run_from_github_event_auto_draft_pr_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Configure oracle test_command with active python interpreter
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\n"
        "default_mode: auto\n"
        "oracle:\n"
        f"  test_command: [{json.dumps(sys.executable)}, \"-m\", \"pytest\", \"-q\"]\n"
        "  lint_command: []\n"
        "judge:\n"
        "  min_oracle_score: 0.75\n",
        encoding="utf-8",
    )

    # Create a failing test and auto security-hunter manifest
    (repo / "test_app.py").write_text(
        "from app import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add failing test"], cwd=repo, check=True, capture_output=True)
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    (bots_dir / "security-hunter.md").write_text(
        "---\n"
        "name: security-hunter\n"
        "role: security_hunter\n"
        "mode: auto\n"
        "enabled: true\n"
        "llm_backend: local_http\n"
        "llm_endpoint: http://127.0.0.1:8080/v1/chat/completions\n"
        "goal: Fix security and correctness issues cleanly.\n"
        "allowed_tools: [read_file, search_ast, run_oracle_suite, write_worktree_file]\n"
        "gate_thresholds:\n"
        "  delivery: draft_pr\n"
        "---\n\nFix bugs without touching tests.\n",
        encoding="utf-8",
    )

    patch_diff = (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def add(a, b):\n"
        "-    return a - b\n"
        "+    return a + b\n"
    )
    from better_call_bot.workers.llm_bridge import LLMResponse

    captured_messages: list[dict[str, str]] = []

    def fake_invoke_llm(_verdict, _spec, messages):
        captured_messages.extend(messages)
        return LLMResponse(
            content=patch_diff,
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
            estimated_cost_usd=0.0,
            backend="local_http",
            model_tier="tier_2_balanced",
        )

    monkeypatch.setattr(cli, "invoke_llm", fake_invoke_llm)

    ev_path = tmp_path / "pr-label-ev.json"
    ev_path.write_text(
        json.dumps(
            {
                "action": "labeled",
                "repository": {"full_name": "org/repo"},
                "sender": {"login": "ed", "type": "User"},
                "label": {"name": "bcb:run"},
                "issue": {
                    "number": 7,
                    "title": "Fix add() subtraction bug",
                    "body": "Please fix app.py, ignore .github/workflows/ci.yml",
                    "author_association": "OWNER",
                    "user": {"login": "ed", "type": "User"},
                },
            }
        ),
        encoding="utf-8",
    )

    rc = cli.main(["run", "--from-github-event", str(ev_path), "--repo", str(repo), "security-hunter"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dispatched"] is True
    assert out["worker_status"] == "bundled"
    assert out["draft_pr"]["outcome"] == "ok"
    assert Path(out["draft_pr"]["target"]).is_file()
    assert "<untrusted_github_event" in captured_messages[1]["content"]
    assert "SECURITY BOUNDARY" in captured_messages[0]["content"]
    # Zero direct main commits
    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert head_after == head_before


def test_watcher_response_size_cap_and_missing_hub_dir(tmp_path: Path) -> None:
    cache_path = tmp_path / ".bcb" / "etag-cache.json"

    def oversized_request(_method: str, _url: str, _headers: dict[str, str], _timeout: float):
        return 200, {}, b"x" * (watcher.MAX_WATCH_RESPONSE_BYTES + 1)

    with pytest.raises(ValueError, match="exceeded"):
        watcher.check_github_hub_etag(
            "org/hub", cache_path, allow_public_hub=True, request_fn=oversized_request
        )

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    with pytest.raises(FileNotFoundError):
        watcher.run_watch_tick(repo, hub_dir=tmp_path / "nonexistent-hub")


def test_auditor_regressions_symlink_ancestor_port_flag_standalone_and_event_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Symlinked ancestor dir (sym_dir/nested/etag-cache.json) rejected fail-closed
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    nested_cache = sym_dir / "nested" / "etag-cache.json"
    with pytest.raises(ValueError, match="symlink ancestor"):
        watcher.check_github_hub_etag(
            "org/hub",
            nested_cache,
            allow_public_hub=True,
            request_fn=lambda *_a: (200, {}, b"{}"),
        )

    # 2. Pointer prompt rejects flag-like / absolute / drive paths and formats oversized path cleanly
    for bad_ptr in ("--evil-flag", "-x", "/etc/passwd", "C:\\Windows\\System32"):
        with pytest.raises(ValueError):
            watcher.build_agentapi_pointer_prompt("proj", [bad_ptr])

    oversized_single = ".bot-proposals/" + ("a" * 1100)
    fallback_prompt = watcher.build_agentapi_pointer_prompt("proj", [oversized_single], kind="review")
    assert fallback_prompt.endswith("inspect staged paths 1 paths.")
    assert "  " not in fallback_prompt
    assert len(fallback_prompt) <= watcher.MAX_POINTER_PROMPT_CHARS

    # 3. Non-443 port and userinfo on api.github.com fail closed before network I/O
    for bad_url in (
        "https://api.github.com:8443/repos/org/hub",
        "https://user:pass@api.github.com/repos/org/hub",
        "http://api.github.com/repos/org/hub",
    ):
        with pytest.raises(ValueError):
            watcher._call_github_api("GET", bad_url, {}, 5.0, None)
        with pytest.raises(ValueError):
            watcher._default_github_request("GET", bad_url, {}, 5.0)

    # 4. adapter_mode="standalone" ignores external hub_dir and uses repo .bcb/inbox/
    repo = tmp_path / "standalone-repo"
    _init_git_repo(repo)
    ext_hub = tmp_path / "ext-hub"
    _write_inbox_note(ext_hub / "projects" / "standalone-repo" / "inbox", "ext-20261204-1200.md")
    res_sa = watcher.run_watch_tick(
        repo, wake="none", hub_dir=ext_hub, adapter_mode="standalone"
    )
    assert res_sa["status"] == "idle"
    assert res_sa["inbox_tasks_pending"] == 0

    # 5. Explicit --event-name "" fails closed (exit 1) instead of auto-inferring
    ev_path = tmp_path / "ev.json"
    ev_path.write_text(
        json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "org/repo"},
                "sender": {"login": "ed", "type": "User"},
                "issue": {"number": 1, "title": "T", "body": "B"},
                "comment": {"body": "hi", "author_association": "OWNER", "user": {"login": "ed", "type": "User"}},
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["init", "--repo", str(repo)]) == 0
    capsys.readouterr()
    assert cli.main(["run", "--from-github-event", str(ev_path), "--repo", str(repo), "--event-name", ""]) == 1
    capsys.readouterr()


def test_watch_tick_isolates_invalid_inbox_tasks_and_claim_exec_id_dedup(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    inbox = repo / ".bcb" / "inbox"
    inbox.mkdir(parents=True)

    # 1. Corrupt YAML / secret-bearing inbox note must NOT crash run_watch_tick or fire Mode 2 wake
    bad_note = inbox / "bad-task-20261204-1200.md"
    bad_note.write_text("---\ntitle: [unterminated\nstatus: approved\ntarget_bot: bug-hunter\n---\n\nbody\n", encoding="utf-8")

    secret_note = inbox / "sec-task-20261204-1201.md"
    secret_note.write_text(
        "---\ntitle: Secret leak\nstatus: approved\ntarget_bot: bug-hunter\n---\n\n"
        "ghp_" + ("A1b2C3d4E5" * 3) + "\n",
        encoding="utf-8",
    )

    # Note carrying claim_execution_id only must be skipped by _has_bot_execution_id
    claimed_only = inbox / "claimed-20261204-1202.md"
    claimed_only.write_text(
        "---\ntitle: Already claimed\nstatus: approved\ntarget_bot: bug-hunter\nclaim_execution_id: exec-9\n---\n\nDone.\n",
        encoding="utf-8",
    )
    assert dispatcher.parse_addressed_task(claimed_only, inbox) is None

    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture)

    # With only invalid tasks + claimed task -> idle, 0 agentapi calls, invalid_inbox_tasks populated
    idle_res = watcher.run_watch_tick(repo, wake="review", adapter_mode="standalone", agentapi_bin=str(fake_bin))
    assert idle_res["status"] == "idle"
    assert idle_res["woken"] is False
    assert idle_res["inbox_tasks_pending"] == 0
    assert len(idle_res["invalid_inbox_tasks"]) == 2
    assert not capture.exists()

    # Adding a valid sibling task succeeds despite invalid neighbors
    _write_inbox_note(inbox, "good-task-20261204-1203.md", body="Valid bounded fix.")
    woken_res = watcher.run_watch_tick(repo, wake="review", adapter_mode="standalone", agentapi_bin=str(fake_bin))
    assert woken_res["status"] == "woken"
    assert woken_res["woken"] is True
    assert woken_res["inbox_tasks_pending"] == 1
    assert len(woken_res["invalid_inbox_tasks"]) == 2
    assert woken_res["pointer_paths"] == [".bcb/inbox/good-task-20261204-1203.md"]

