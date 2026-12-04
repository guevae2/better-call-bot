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

from better_call_bot import cli, dispatcher, mcp_server, scheduler, watcher
from better_call_bot.linter import validate_markdown_note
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
    assert argv[0] == "new-conversation"
    assert argv[1].startswith("--title=")
    title_val = argv[1].split("=", 1)[1]
    assert len(title_val) <= 80 and not title_val.startswith("-")
    assert all(0x20 <= ord(ch) <= 0x7E for ch in title_val)
    assert argv[2] == "--"
    sent_prompt = argv[3]
    assert calls[0]["cwd"] == str(repo.resolve())
    assert f"repo={repo.resolve().as_posix()}" in sent_prompt
    assert "kind=mixed" in sent_prompt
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

    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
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

    res_304_quiet = watcher.run_watch_tick(
        repo,
        wake="none",
        hub_repo="org/hub",
        adapter_mode="standalone",
        etag_request_fn=etag_304,
    )
    assert res_304_quiet["status"] == "quiet"
    assert res_304_quiet["proposals_pending"] == 1
    assert res_304_quiet["etag_check"]["changed"] is False

    # When local .bot-proposals/ is empty, 304 returns idle_not_modified
    import shutil as _shutil

    _shutil.rmtree(repo / ".bot-proposals" / "prop-1")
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


# =============================================================================
# Phase 5D Tests (>= 24): Sidecar Permissions, Decoupled 304, Zero-Write Dry-Run,
# Multi-Repo Watch, Argv/Fallback Hardening, G14 Safe Install, Doctor, & Locks
# =============================================================================


def _snapshot_tree_sha256(root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if ".git/" in rel or rel == ".git":
            continue
        if p.is_symlink():
            snap[rel] = f"SYMLINK:{os.readlink(p)}"
        elif p.is_dir():
            snap[rel] = "DIR"
        elif p.is_file():
            snap[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


# --- FR-P5D-01: TZ validation, global default, IDE labels, read-only grants ---


def test_p5d_tz_validation_accepts_iana_and_rejects_offsets_or_abbreviations() -> None:
    assert scheduler.validate_iana_timezone("UTC") == "UTC"
    assert scheduler.validate_iana_timezone("Asia/Manila") == "Asia/Manila"
    assert scheduler.validate_iana_timezone("America/Argentina/Buenos_Aires") == "America/Argentina/Buenos_Aires"

    for bad_tz in (
        "",
        " ",
        " UTC",
        "Asia/Manila ",
        "Asia/Manila\n",
        "PST",
        "EST",
        "GMT",
        "+08:00",
        "-05:00",
        "UTC+8",
        "Etc/GMT+8",
        "posix/Asia/Manila",
        "Mars/Olympus",
        "Asia/Manila;rm -rf /",
    ):
        with pytest.raises(ValueError):
            scheduler.validate_iana_timezone(bad_tz)


def test_p5d_sidecar_schema_defaults_all_repos_when_repo_omitted_and_single_repo_opt_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/uv" if name == "uv" else None)
    capsys.readouterr()

    # A1: Omitting --repo defaults to global --all-repos mode
    assert cli.main(["schedule", "--render", "antigravity-sidecar", "--adapter", "standalone"]) == 0
    global_doc = json.loads(capsys.readouterr().out)
    assert global_doc["display_name"] == "Better Call Bot Auto-Sync"
    assert "agent_permissions" not in global_doc
    assert "--all-repos" in global_doc["args"]
    assert global_doc["args"][0].startswith("CRON_TZ=UTC ")
    proj_idx = global_doc["args"].index("--project")
    assert Path(global_doc["args"][proj_idx + 1]).name == "better-call-bot"

    # Explicit --repo without --all-repos renders single-repo mode
    assert (
        cli.main(
            [
                "schedule",
                "--render",
                "antigravity-sidecar",
                "--repo",
                str(tmp_path),
                "--adapter",
                "standalone",
            ]
        )
        == 0
    )
    single_doc = json.loads(capsys.readouterr().out)
    assert "--all-repos" not in single_doc["args"]
    assert "--repo" in single_doc["args"]
    repo_idx = single_doc["args"].index("--repo")
    assert single_doc["args"][repo_idx + 1] == str(tmp_path.resolve())


def test_p5d_sidecar_schema_ide_labels_and_strict_readonly_agent_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/uv" if name == "uv" else None)
    ws = tmp_path / "repo-ide"
    ws.mkdir()

    ide_doc = json.loads(
        scheduler.render_schedule(
            "antigravity-sidecar",
            repo_path=str(ws),
            wake="ide",
            tz="America/New_York",
            cron="*/10 * * * *",
        )
    )
    assert ide_doc["display_name"] == "Better Call Bot IDE Wake"
    assert "IDE wake" in ide_doc["description"]
    assert ide_doc["args"][0] == "CRON_TZ=America/New_York */10 * * * *"
    perms = ide_doc["agent_permissions"]
    assert set(perms.keys()) == {"workspace_uris", "access_grants"}
    for legacy in ("mode", "allow_new_conversation", "pointer_prompt_only"):
        assert legacy not in perms
    assert perms["workspace_uris"] == [ws.resolve().as_uri()]
    grants = perms["access_grants"]
    assert f"read_file({(ws.resolve() / '.bot-proposals').as_posix()})" in grants
    assert f"read_file({(ws.resolve() / '.bcb' / 'inbox').as_posix()})" in grants
    assert "mcp(better-call-bot_bcb/open_bcb_dashboard)" in grants
    assert "command(bcb status)" in grants
    assert "command(bcb review --list)" in grants
    assert "command(bcb review --show)" in grants
    assert all("*" not in g and "write_file(" not in g for g in grants)


def test_p5d_sidecar_schema_rejects_wildcards_root_read_and_write_grants(tmp_path: Path) -> None:
    for bad_grant in (
        "command(*)",
        "read_file(*)",
        "read_file(/)",
        "write_file(/tmp/out)",
        "write_file(*)",
        "mcp(*)",
        "mcp(better-call-bot_bcb/*)",
        "command(bcb status; rm -rf /)",
        "command(bcb status && id)",
        "command(sh -c id)",
        "command(bcb review --apply)",
        f"read_file({tmp_path}/../etc/passwd)",
        "read_file(relative/path)",
        "unknown(foo)",
    ):
        with pytest.raises(ValueError):
            scheduler._validate_access_grants([bad_grant])

    mcp_only = json.loads(
        scheduler.render_schedule(
            "antigravity-sidecar",
            repo_path=str(tmp_path),
            wake="review",
            grant_profile="mcp_only",
        )
    )
    assert mcp_only["agent_permissions"]["access_grants"] == ["mcp(better-call-bot_bcb/open_bcb_dashboard)"]

    plus_dry = json.loads(
        scheduler.render_schedule(
            "antigravity-sidecar",
            repo_path=str(tmp_path),
            wake="review",
            grant_profile="read_plus_dry_run",
        )
    )
    assert "command(bcb watch --dry-run)" in plus_dry["agent_permissions"]["access_grants"]


def test_p5d_sidecar_schema_multi_workspace_and_custom_tz_cron_tz(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    inbox_b = tmp_path / "hub" / "projects" / "repo-b" / "inbox"
    repo_a.mkdir()
    repo_b.mkdir()
    inbox_b.mkdir(parents=True)

    doc = json.loads(
        scheduler.render_schedule(
            "antigravity-sidecar",
            repo_path=str(repo_a),
            all_repos=True,
            tz="Asia/Manila",
            cron="*/5 * * * *",
            wake="review",
            workspace_paths=[repo_a, repo_b, repo_a],
            inbox_paths=[repo_a / ".bcb" / "inbox", inbox_b],
        )
    )
    assert doc["args"][0] == "CRON_TZ=Asia/Manila */5 * * * *"
    assert "--all-repos" in doc["args"]
    uris = doc["agent_permissions"]["workspace_uris"]
    assert uris == [repo_a.resolve().as_uri(), repo_b.resolve().as_uri()]
    grants = doc["agent_permissions"]["access_grants"]
    assert f"read_file({(repo_a.resolve() / '.bot-proposals').as_posix()})" in grants
    assert f"read_file({(repo_b.resolve() / '.bot-proposals').as_posix()})" in grants
    assert f"read_file({inbox_b.resolve().as_posix()})" in grants


# --- FR-P5D-02: Decoupled ETag 304 vs local discovery ---


def test_p5d_304_still_scans_local_proposal_and_inbox(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    locking.atomic_write_json(
        repo / ".bcb" / "etag-cache.json",
        {"version": 1, "repos": {"org/hub": {"etag": '"e-304"', "private_verified": True}}},
    )

    def etag_304(_method: str, _url: str, _headers: dict[str, str], _timeout: float):
        return 304, {"ETag": '"e-304"'}, b""

    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture)

    # Empty local -> idle_not_modified
    empty_res = watcher.run_watch_tick(
        repo, wake="review", hub_repo="org/hub", adapter_mode="standalone",
        etag_request_fn=etag_304, agentapi_bin=str(fake_bin),
    )
    assert empty_res["status"] == "idle_not_modified"
    assert empty_res["woken"] is False
    assert not capture.exists()

    # Local proposal staged under 304 -> still scans local and wakes
    _stage_minimal_proposal(repo, "prop-local-304")
    prop_res = watcher.run_watch_tick(
        repo, wake="review", hub_repo="org/hub", adapter_mode="standalone",
        etag_request_fn=etag_304, agentapi_bin=str(fake_bin),
    )
    assert prop_res["status"] == "woken"
    assert prop_res["woken"] is True
    assert prop_res["proposals_pending"] == 1
    assert prop_res["etag_check"]["changed"] is False

    # Adding local inbox task under 304 triggers mixed consolidated wake
    _write_inbox_note(repo / ".bcb" / "inbox", "fix-304-20261204-1200.md")
    mixed_res = watcher.run_watch_tick(
        repo, wake="review", hub_repo="org/hub", adapter_mode="standalone",
        etag_request_fn=etag_304, agentapi_bin=str(fake_bin),
    )
    assert mixed_res["status"] == "woken"
    assert mixed_res["wake_result"]["kind"] == "mixed"


def test_p5d_304_still_scans_local_quiet_mode(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_inbox_note(repo / ".bcb" / "inbox", "task-304-20261204-1201.md")
    locking.atomic_write_json(
        repo / ".bcb" / "etag-cache.json",
        {"version": 1, "repos": {"org/hub": {"etag": '"e1"', "private_verified": True}}},
    )
    res = watcher.run_watch_tick(
        repo,
        wake="none",
        hub_repo="org/hub",
        adapter_mode="standalone",
        etag_request_fn=lambda *_a: (304, {"ETag": '"e1"'}, b""),
    )
    assert res["status"] == "quiet"
    assert res["inbox_tasks_pending"] == 1
    assert res["etag_check"]["changed"] is False


# --- FR-P5D-03: Zero-disk-mutation --dry-run ---


def test_p5d_dry_run_zero_disk_fresh_repo_and_seeded_caches(tmp_path: Path) -> None:
    # 1. Fresh repo with NO .bcb/ dir
    fresh = tmp_path / "fresh"
    _init_git_repo(fresh)
    _stage_minimal_proposal(fresh, "prop-dry-1")
    before_fresh = _snapshot_tree_sha256(fresh)

    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture)

    res_fresh = watcher.run_watch_tick(
        fresh,
        wake="review",
        hub_repo="org/hub",
        allow_public_hub=True,
        dry_run=True,
        adapter_mode="standalone",
        etag_request_fn=lambda *_a: (200, {"ETag": '"new-etag"'}, b"{}"),
        agentapi_bin=str(fake_bin),
    )
    assert res_fresh["status"] == "dry_run"
    assert res_fresh["woken"] is False
    assert not (fresh / ".bcb").exists()
    assert not capture.exists()
    assert _snapshot_tree_sha256(fresh) == before_fresh
    wr = res_fresh["wake_result"]
    assert wr["cmd"][0] == str(fake_bin)
    assert wr["cmd"][1] == "new-conversation"
    assert wr["cmd"][2].startswith("--title=")
    assert wr["cmd"][3] == "--"
    assert f"repo={fresh.resolve().as_posix()}" in wr["prompt"]
    assert wr["cwd"] == str(fresh.resolve())

    # 2. Seeded etag-cache.json & wake-ledger.jsonl remain byte-identical on HTTP 200 dry-run
    seeded = tmp_path / "seeded"
    _init_git_repo(seeded)
    _stage_minimal_proposal(seeded, "prop-dry-2")
    locking.atomic_write_json(
        seeded / ".bcb" / "etag-cache.json",
        {"version": 1, "repos": {"org/hub": {"etag": '"old-etag"', "private_verified": True}}},
    )
    (seeded / ".bcb" / "wake-ledger.jsonl").write_text("", encoding="utf-8")
    before_seeded = _snapshot_tree_sha256(seeded)

    res_seeded = watcher.run_watch_tick(
        seeded,
        wake="review",
        hub_repo="org/hub",
        dry_run=True,
        adapter_mode="standalone",
        etag_request_fn=lambda *_a: (200, {"ETag": '"newer-etag"'}, b"{}"),
        agentapi_bin=str(fake_bin),
    )
    assert res_seeded["status"] == "dry_run"
    assert _snapshot_tree_sha256(seeded) == before_seeded


def test_p5d_dry_run_zero_disk_all_repos_and_corrupt_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r1 = tmp_path / "repo1"
    r2 = tmp_path / "repo2"
    _init_git_repo(r1)
    _init_git_repo(r2)
    _stage_minimal_proposal(r1, "prop-a")
    (r1 / ".bcb").mkdir()
    (r1 / ".bcb" / "etag-cache.json").write_text("{corrupt", encoding="utf-8")
    (r1 / ".bcb" / "wake-ledger.jsonl").write_text("{bad\n", encoding="utf-8")

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "projects": {
                    "repo-one": {"tag": "RO", "repo": str(r1)},
                    "repo-two": {"tag": "RT", "repo": str(r2)},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    snap1 = _snapshot_tree_sha256(r1)
    snap2 = _snapshot_tree_sha256(r2)
    all_res = watcher.run_watch_all_repos(
        r1,
        wake="review",
        hub_repo="org/hub",
        allow_public_hub=True,
        dry_run=True,
        etag_request_fn=lambda *_a: (200, {"ETag": '"e200"'}, b"{}"),
        agentapi_bin="agentapi",
    )
    assert all_res["status"] == "ok"
    assert all_res["workspaces_scanned"] == 2
    assert all_res["woken_count"] == 0
    assert _snapshot_tree_sha256(r1) == snap1
    assert _snapshot_tree_sha256(r2) == snap2
    assert not (r2 / ".bcb").exists()


# --- FR-P5D-04: Multi-repo watch & CLI --all-repos ---


def test_p5d_watch_all_repos_shared_etag_lock_isolation_and_consolidated_wake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r_idle = tmp_path / "repo-idle"
    r_locked = tmp_path / "repo-locked"
    r_pending = tmp_path / "repo-pending"
    for r in (r_idle, r_locked, r_pending):
        _init_git_repo(r)
    _stage_minimal_proposal(r_pending, "prop-p1")
    _write_inbox_note(r_pending / ".bcb" / "inbox", "task-p1-20261204-1200.md")

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "projects": {
                    "repo-idle": {"tag": "RI", "repo": str(r_idle)},
                    "repo-locked": {"tag": "RL", "repo": str(r_locked)},
                    "repo-pending": {"tag": "RP", "repo": str(r_pending)},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    etag_calls: list[str] = []

    def fake_req(_method: str, url: str, _headers: dict[str, str], _timeout: float):
        etag_calls.append(url)
        if url.endswith("/repos/org/hub"):
            return 200, {}, json.dumps({"private": True}).encode("utf-8")
        return 200, {"ETag": '"shared-1"'}, b"{}"

    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture)

    with locking.AtomicFileLock(r_locked / ".bcb" / ".watch.lock"):
        res = watcher.run_watch_all_repos(
            r_idle,
            wake="review",
            hub_repo="org/hub",
            etag_request_fn=fake_req,
            agentapi_bin=str(fake_bin),
        )

    assert res["workspaces_scanned"] == 3
    assert res["woken_count"] == 1
    assert res["status"] == "ok"
    # Shared single hub check (1 /repos lookup + 1 /git/trees lookup = 1 tree fetch total)
    assert len([u for u in etag_calls if "/git/trees/" in u]) == 1
    statuses = {Path(item["repo_path"]).name: item["status"] for item in res["results"]}
    assert statuses == {
        "repo-idle": "idle",
        "repo-locked": "skipped_locked",
        "repo-pending": "woken",
    }
    sent = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
    assert len(sent) == 1
    assert f"repo={r_pending.resolve().as_posix()}" in sent[0]["argv"][3]


def test_p5d_watch_all_repos_error_isolation_and_cli_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    r_ok = tmp_path / "repo-ok"
    r_bad = tmp_path / "repo-bad"
    _init_git_repo(r_ok)
    _init_git_repo(r_bad)
    _stage_minimal_proposal(r_ok, "prop-ok")

    # Corrupt .bcb symlink in r_bad triggers per-repo error while r_ok still succeeds
    outside = tmp_path / "outside"
    outside.mkdir()
    (r_bad / ".bcb").symlink_to(outside)

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "projects": {
                    "repo-ok": {"tag": "OK", "repo": str(r_ok)},
                    "repo-bad": {"tag": "BD", "repo": str(r_bad)},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    capsys.readouterr()
    rc = cli.main(["watch", "--repo", str(r_ok), "--all-repos", "--wake", "none"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "partial_error"
    assert out["workspaces_scanned"] == 2
    by_name = {Path(item["repo_path"]).name: item["status"] for item in out["results"]}
    assert by_name["repo-ok"] == "quiet"
    assert by_name["repo-bad"] == "error"


def test_p5d_watch_all_repos_public_hub_fails_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-1")

    res = watcher.run_watch_all_repos(
        repo,
        wake="review",
        hub_repo="org/public-hub",
        adapter_mode="standalone",
        etag_request_fn=lambda *_a: (200, {}, json.dumps({"private": False}).encode("utf-8")),
    )
    assert res["status"] == "error"
    assert res["woken_count"] == 0
    assert res["results"] == []


# --- FR-P5D-05: Argv --title=, repo= anchor, mixed kind, fallback bin ---


def test_p5d_agentapi_argv_and_fallback_mixed_kind_and_repo_anchor(tmp_path: Path) -> None:
    repo = tmp_path / "my-proj"
    _init_git_repo(repo)
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "fake-agentapi", capture)

    sha = hashlib.sha256(b"mixed-1").hexdigest()
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1", ".bcb/inbox/t1-20261204-1200.md"],
        project_slug="my-proj",
        content_sha256=sha,
        ledger_path=ledger,
        kind="mixed",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["kind"] == "mixed"
    calls = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
    argv = calls[0]["argv"]
    assert argv[0] == "new-conversation"
    assert argv[1] == "--title=BCB Morning Review & Inbox: my-proj"
    assert argv[2] == "--"
    prompt = argv[3]
    assert len(prompt) <= 1000
    assert f"repo={repo.resolve().as_posix()}" in prompt
    assert "slug=my-proj" in prompt
    assert "kind=mixed" in prompt
    assert "read-only first" in prompt


def test_p5d_agentapi_argv_and_fallback_resolves_antigravity_bin_when_not_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    fb_dir = tmp_path / ".gemini" / "antigravity" / "bin"
    fb_dir.mkdir(parents=True)
    capture = tmp_path / "calls.jsonl"
    fb_bin = _write_fake_agentapi(fb_dir / "agentapi", capture)

    assert watcher._resolve_agentapi_bin(None, fallback_dirs=[fb_dir]) == str(fb_bin)

    # Also resolves via Path.home() fallback when HOME points to tmp_path
    monkeypatch.setenv("HOME", str(tmp_path))
    assert watcher._resolve_agentapi_bin(None) == str(fb_bin)

    # Symlinked binary in fallback dir is rejected fail-closed
    sym_dir = tmp_path / "sym-bin"
    sym_dir.mkdir()
    (sym_dir / "agentapi").symlink_to(fb_bin)
    assert watcher._resolve_agentapi_bin(None, fallback_dirs=[sym_dir]) is None


def test_p5d_agentapi_argv_and_fallback_prompt_rejects_bad_repo_or_oversized(tmp_path: Path) -> None:
    for bad_repo in ("", "/tmp/bad;rm", "/tmp/bad\nline", "/tmp/café"):
        with pytest.raises(ValueError):
            watcher.build_agentapi_pointer_prompt("proj", [".bot-proposals/p1"], repo_path=bad_repo)

    many = [f".bot-proposals/proposal-{i:03d}" for i in range(100)]
    prompt = watcher.build_agentapi_pointer_prompt("proj", many, kind="mixed", repo_path=tmp_path)
    assert len(prompt) <= 1000
    assert f"repo={tmp_path.resolve().as_posix()}" in prompt
    assert "(+" in prompt


def test_p5d_agentapi_argv_and_fallback_timeout_clamped_and_no_ledger_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    fake_bin = _write_fake_agentapi(tmp_path / "agentapi", tmp_path / "c.jsonl")
    seen_timeouts: list[float] = []

    def fake_run(*_args, **kwargs):
        seen_timeouts.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(cmd=["agentapi"], timeout=kwargs["timeout"])

    monkeypatch.setattr("subprocess.run", fake_run)
    sha = hashlib.sha256(b"timeout-test").hexdigest()
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=sha,
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
        timeout_seconds=999.0,
    )
    assert seen_timeouts == [30.0]
    assert res["status"] == "error"
    assert res["woken"] is False
    assert not ledger.exists()


# --- FR-P5D-06: Safe non-enabling G14 installer ---


def test_p5d_install_sidecar_archives_to_old_and_never_touches_config_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/uv" if name == "uv" else None)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.json"
    user_cfg_file = cfg_dir / "user_config.json"
    cfg_bytes = b'{"sidecars": {"other": {"enabled": true}}}\n'
    user_bytes = b'{"theme": "dark"}\n'
    cfg_file.write_bytes(cfg_bytes)
    user_cfg_file.write_bytes(user_bytes)

    payload1 = scheduler.render_schedule("antigravity-sidecar", repo_path=str(tmp_path), wake="none")
    res1 = scheduler.install_antigravity_sidecar(payload_json=payload1, config_dir=cfg_dir)
    assert res1["archived_previous"] is None
    assert res1["requires_project_id"] is False
    assert res1["display_name"] == "Better Call Bot Auto-Sync"
    assert res1["dashboard_link"] == "[Open Automations Dashboard](sidecar://dashboard)"
    assert Path(res1["sidecar_path"]).is_file()

    # Second install archives first into old/sidecar-<ts>.json without deletion
    payload2 = scheduler.render_schedule(
        "antigravity-sidecar", repo_path=str(tmp_path), wake="review", tz="Asia/Manila"
    )
    res2 = scheduler.install_antigravity_sidecar(payload_json=payload2, config_dir=cfg_dir)
    assert res2["archived_previous"] is not None
    arch1 = Path(res2["archived_previous"])
    assert arch1.is_file() and arch1.parent.name == "old"
    assert json.loads(arch1.read_text(encoding="utf-8"))["display_name"] == "Better Call Bot Auto-Sync"
    assert res2["requires_project_id"] is True
    assert "projectId" in res2["config_snippet"]

    # Third install tests collision-safe archiving within same second
    res3 = scheduler.install_antigravity_sidecar(payload_json=payload2, config_dir=cfg_dir)
    assert res3["archived_previous"] is not None
    assert Path(res3["archived_previous"]) != arch1
    assert len(list((cfg_dir / "sidecars" / "better-call-bot-watch" / "old").glob("sidecar-*.json"))) == 2

    # G14: config.json & user_config.json 100% byte-identical untouched
    assert cfg_file.read_bytes() == cfg_bytes
    assert user_cfg_file.read_bytes() == user_bytes


def test_p5d_install_sidecar_rejects_symlinks_invalid_id_and_wildcard_payload(tmp_path: Path) -> None:
    valid_payload = scheduler.render_schedule("antigravity-sidecar", repo_path=str(tmp_path), wake="review")

    for bad_id in ("", "old", "../evil", "BAD_ID", "a" * 65, "id with space"):
        with pytest.raises(ValueError):
            scheduler.install_antigravity_sidecar(
                payload_json=valid_payload, config_dir=tmp_path / "cfg", sidecar_id=bad_id
            )

    # Symlinked config_dir rejected before creating anything
    real_dir = tmp_path / "real-cfg"
    real_dir.mkdir()
    sym_cfg = tmp_path / "sym-cfg"
    sym_cfg.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        scheduler.install_antigravity_sidecar(payload_json=valid_payload, config_dir=sym_cfg)
    assert not (real_dir / "sidecars").exists()

    # Symlinked sidecars dir rejected
    cfg2 = tmp_path / "cfg2"
    cfg2.mkdir()
    (cfg2 / "sidecars").symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        scheduler.install_antigravity_sidecar(payload_json=valid_payload, config_dir=cfg2)

    # Wildcard payload rejected before writing
    bad_doc = json.loads(valid_payload)
    bad_doc["agent_permissions"]["access_grants"].append("command(*)")
    with pytest.raises(ValueError, match="wildcards"):
        scheduler.install_antigravity_sidecar(payload_json=json.dumps(bad_doc), config_dir=tmp_path / "cfg3")
    assert not (tmp_path / "cfg3").exists()


def test_p5d_install_sidecar_cli_rejects_non_sidecar_and_installs_sidecar(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/uv" if name == "uv" else None)
    capsys.readouterr()

    assert cli.main(["schedule", "--render", "systemd", "--install", "--repo", str(tmp_path)]) == 1
    capsys.readouterr()

    cfg_dir = tmp_path / "ag-cfg"
    rc = cli.main(
        [
            "schedule",
            "--render",
            "antigravity-sidecar",
            "--wake",
            "review",
            "--tz",
            "Asia/Manila",
            "--adapter",
            "standalone",
            "--install",
            "--config-dir",
            str(cfg_dir),
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["display_name"] == "Better Call Bot Auto-Handoff"
    assert out["dashboard_link"] == "[Open Automations Dashboard](sidecar://dashboard)"
    assert "projectId" in out["config_snippet"]
    assert Path(out["sidecar_path"]).is_file()
    assert not (cfg_dir / "config.json").exists()


# --- FR-P5D-07: Read-only bcb doctor sidecar inspection ---


def test_p5d_doctor_sidecar_valid_clean_and_missing_project_id_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    capsys.readouterr()

    uv_bin = tmp_path / "uv"
    uv_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv_bin.chmod(stat.S_IRWXU)
    monkeypatch.setattr("shutil.which", lambda name: str(uv_bin) if name == "uv" else None)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

    cfg_dir = tmp_path / "ag-cfg"
    payload = scheduler.render_schedule(
        "antigravity-sidecar", repo_path=str(repo), wake="review", tz="Asia/Manila"
    )
    scheduler.install_antigravity_sidecar(payload_json=payload, config_dir=cfg_dir)
    before_cfg = _snapshot_tree_sha256(cfg_dir)

    rc = cli.main(["doctor", "--repo", str(repo), "--sidecar-dir", str(cfg_dir)])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    sc = report["sidecar_checks"]
    assert sc["sidecars_checked"] == 1
    assert sc["errors"] == []
    assert any("projectId" in w for w in sc["warnings"])
    assert any("not enabled" in w for w in sc["warnings"])
    assert _snapshot_tree_sha256(cfg_dir) == before_cfg


def test_p5d_doctor_sidecar_fails_on_wildcard_legacy_keys_bad_tz_or_symlink(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    capsys.readouterr()

    # 1. Wildcard grant fails doctor
    sc_dir = tmp_path / "bad-sidecars"
    bad_sc = sc_dir / "better-call-bot-watch"
    bad_sc.mkdir(parents=True)
    (bad_sc / "sidecar.json").write_text(
        json.dumps(
            {
                "display_name": "Better Call Bot Auto-Handoff",
                "builtin": "schedule",
                "restart_policy": "always",
                "args": ["CRON_TZ=+08:00 */5 * * * *", "/nonexistent/uv", "run", "bcb", "watch"],
                "agent_permissions": {
                    "mode": "review",
                    "workspace_uris": [repo.resolve().as_uri()],
                    "access_grants": ["command(*)"],
                },
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["doctor", "--repo", str(repo), "--sidecar-dir", str(sc_dir)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert len(report["sidecar_checks"]["errors"]) >= 2

    # 2. Symlinked sidecar directory fails doctor
    sym_root = tmp_path / "sym-sidecars"
    sym_root.mkdir()
    real_target = tmp_path / "real-target"
    real_target.mkdir()
    (sym_root / "better-call-bot-watch").symlink_to(real_target)
    assert cli.main(["doctor", "--repo", str(repo), "--sidecar-dir", str(sym_root)]) == 1
    sym_rep = json.loads(capsys.readouterr().out)
    assert any("symlink" in err.lower() for err in sym_rep["sidecar_checks"]["errors"])


def test_p5d_doctor_sidecar_passes_when_project_id_and_enabled_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv_bin = tmp_path / "uv"
    uv_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uv_bin.chmod(stat.S_IRWXU)
    ag_bin = tmp_path / "agentapi"
    ag_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ag_bin.chmod(stat.S_IRWXU)
    monkeypatch.setattr(
        "shutil.which",
        lambda name: str(uv_bin) if name == "uv" else (str(ag_bin) if name == "agentapi" else None),
    )

    cfg_dir = tmp_path / "cfg"
    payload = scheduler.render_schedule("antigravity-sidecar", repo_path=str(tmp_path), wake="ide")
    scheduler.install_antigravity_sidecar(payload_json=payload, config_dir=cfg_dir)
    (cfg_dir / "config.json").write_text(
        json.dumps({"sidecars": {"better-call-bot-watch": {"enabled": True, "projectId": "proj-1"}}}),
        encoding="utf-8",
    )
    res = scheduler.inspect_antigravity_sidecars(config_dir=cfg_dir)
    assert res["sidecars_checked"] == 1
    assert res["errors"] == []
    assert res["warnings"] == []
    assert res["agentapi_bin"] == str(ag_bin)


# --- FR-P5D-08: Security & surface invariants ---


def test_p5d_no_shell_true_and_mcp_7_tool_lock_preserved() -> None:
    import ast
    import asyncio
    from fastmcp import Client

    src_root = Path(__file__).resolve().parents[1] / "src" / "better_call_bot"
    for py_file in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        raise AssertionError(f"shell=True forbidden in {py_file}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("google.auth", "google.cloud"))
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("google.auth", "google.cloud"))

    async def _list():
        async with Client(mcp_server.mcp) as client:
            return await client.list_tools()

    tools = asyncio.run(_list())
    assert len(tools) == 7
    visible = [t.name for t in tools if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]]
    assert visible == ["open_bcb_dashboard"]


def test_p5d_docs_and_specs_zero_banned_words_or_dot_gemini_in_prose() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    for rel in (
        "README.md",
        "docs/ARCHITECTURE.md",
        "skills/better-call-bot/SKILL.md",
        "docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md",
        "docs/specs/README.md",
    ):
        text = (repo_root / rel).read_text(encoding="utf-8")
        validate_markdown_note(text, field_name=rel)
        assert ".gemini" not in text, f"Use <config_dir> instead of '.gemini' in prose: {rel}"


def test_p5d_resolve_antigravity_config_dir_default_and_symlink_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert scheduler.resolve_antigravity_config_dir() == (tmp_path / ".gemini" / "config").resolve()

    for bad in ("", "bad\npath", str(tmp_path / ".." / "escape")):
        with pytest.raises(ValueError):
            scheduler.resolve_antigravity_config_dir(bad)

    real_d = tmp_path / "real"
    real_d.mkdir()
    sym_d = tmp_path / "sym"
    sym_d.symlink_to(real_d)
    with pytest.raises(ValueError, match="symlink"):
        scheduler.resolve_antigravity_config_dir(sym_d)


def test_p5d_audit_nonstring_args_and_wake_smuggling_in_sidecar_inspection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    capsys.readouterr()

    sc_root = tmp_path / "sidecars"
    sc_dir = sc_root / "better-call-bot-watch"
    sc_dir.mkdir(parents=True)

    # 1. Non-string element in args must report error cleanly without AttributeError
    (sc_dir / "sidecar.json").write_text(
        json.dumps(
            {
                "display_name": "Better Call Bot Auto-Sync",
                "builtin": "schedule",
                "restart_policy": "always",
                "args": ["CRON_TZ=UTC */5 * * * *", sys.executable, 123],
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["doctor", "--repo", str(repo), "--sidecar-dir", str(sc_root)]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is False
    assert rep["sidecar_checks"]["sidecars"][0]["wake"] == "unknown"

    # 2. Dangling --wake and duplicate/conflicting --wake flags rejected
    for bad_args in (
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--wake"],
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--wake", "none", "--wake", "review"],
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--wake=none", "--wake=ide"],
    ):
        (sc_dir / "sidecar.json").write_text(
            json.dumps(
                {
                    "display_name": "Better Call Bot Auto-Sync",
                    "builtin": "schedule",
                    "restart_policy": "always",
                    "args": bad_args,
                }
            ),
            encoding="utf-8",
        )
        res = scheduler.inspect_antigravity_sidecars(sidecar_dir=sc_root)
        assert res["errors"]


def test_p5d_audit_root_equivalent_grants_and_bad_file_uris_rejected(tmp_path: Path) -> None:
    for bad_grant in (
        "read_file(///)",
        "read_file(//)",
        "read_file(/.)",
        "read_file(C://)",
        "read_file(C:/.)",
        "read_file(/tmp/a)(b)",
        "read_file(/tmp/a)extra",
    ):
        with pytest.raises(ValueError):
            scheduler._validate_access_grants([bad_grant])

    base = json.loads(
        scheduler.render_schedule("antigravity-sidecar", repo_path=str(tmp_path), wake="review")
    )
    for bad_uri in (
        "file://",
        "file:///",
        "file:////",
        "file://evil.com/tmp/repo",
        "file:///tmp/../etc",
        "file:///tmp/repo?x=1",
    ):
        doc = json.loads(json.dumps(base))
        doc["agent_permissions"]["workspace_uris"] = [bad_uri]
        with pytest.raises(ValueError):
            scheduler.install_antigravity_sidecar(
                payload_json=json.dumps(doc), config_dir=tmp_path / "cfg"
            )


def test_p5d_audit_symlink_repo_rejected_before_resolve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real_repo = tmp_path / "real-repo"
    _init_git_repo(real_repo)
    sym_repo = tmp_path / "sym-repo"
    sym_repo.symlink_to(real_repo)

    with pytest.raises(ValueError, match="symlink"):
        scheduler.render_schedule("antigravity-sidecar", repo_path=str(sym_repo), wake="review")

    capsys.readouterr()
    assert (
        cli.main(
            [
                "schedule",
                "--render",
                "antigravity-sidecar",
                "--repo",
                str(sym_repo),
                "--adapter",
                "standalone",
            ]
        )
        == 1
    )
    capsys.readouterr()

    assert cli.main(["watch", "--repo", str(sym_repo), "--dry-run"]) == 1
    capsys.readouterr()


def test_p5d_audit_watch_all_repos_unavailable_not_masked_as_idle_and_symlink_bcb_with_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-unavail")

    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr("shutil.which", lambda _name: None)

    res = watcher.run_watch_all_repos(repo, wake="review", adapter_mode="standalone")
    assert res["status"] == "error"
    assert res["results"][0]["status"] == "unavailable"

    capsys.readouterr()
    rc = cli.main(["watch", "--repo", str(repo), "--all-repos", "--wake", "review", "--adapter", "standalone"])
    assert rc == 1
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "error"

    # Symlinked root_hint/.bcb with hub_repo set returns structured error JSON (no unhandled LintError)
    bad_repo = tmp_path / "bad-repo"
    _init_git_repo(bad_repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (bad_repo / ".bcb").symlink_to(outside)

    err_res = watcher.run_watch_all_repos(
        bad_repo,
        wake="none",
        hub_repo="org/hub",
        allow_public_hub=True,
        adapter_mode="standalone",
        etag_request_fn=lambda *_a: (200, {"ETag": '"e1"'}, b"{}"),
    )
    assert err_res["status"] == "error"
    assert err_res["woken_count"] == 0
    assert "symlink" in err_res["detail"].lower()



