"""Phase 6 tests (>= 22) for single rolling conversation per repo (`v1.2.0` / FR-P6-01..08)."""

from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tomllib
import pytest

from fastmcp import Client

from better_call_bot import __version__, cli, mcp_server, scheduler, watcher
from better_call_bot.linter import LintError, validate_markdown_note
from better_call_bot.storage import locking

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _stage_minimal_proposal(repo: Path, proposal_id: str = "prop-p6-1", payload: bytes = b"diff") -> Path:
    b_dir = repo / ".bot-proposals" / proposal_id
    b_dir.mkdir(parents=True, exist_ok=True)
    locking.atomic_write_json(
        b_dir / "state-packet.v1.json",
        {
            "proposal_id": proposal_id,
            "bot_name": "bug-hunter",
            "role": "bug_hunter",
            "patch_sha256": hashlib.sha256(payload).hexdigest(),
            "rebase_status": "CLEAN",
        },
    )
    locking.atomic_write_json(b_dir / "judge.json", {"q_score": 0.9, "quarantined": False})
    locking.atomic_write_json(b_dir / "oracle.json", {"s_test": 1})
    return b_dir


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


def _write_scripted_agentapi(
    bin_path: Path,
    capture_file: Path,
    *,
    behavior_script: str,
) -> Path:
    """Create a fake executable `agentapi` script that logs argv/cwd and runs custom Python logic."""
    script = (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"capture = {str(capture_file)!r}\n"
        "argv = sys.argv[1:]\n"
        "with open(capture, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'argv': argv, 'cwd': os.getcwd()}) + '\\n')\n"
        "subcmd = argv[0] if argv else ''\n"
        f"{behavior_script}\n"
    )
    bin_path.write_text(script, encoding="utf-8")
    bin_path.chmod(stat.S_IRWXU)
    return bin_path


# --- FR-P6-01: wake-thread.json atomic store, history archive, symlink & repo_path checks ---


def test_validate_conversation_id_accepts_valid_and_rejects_flags_whitespace_control_bool() -> None:
    valid_ids = (
        "7b425c5b-e503-4d31-8234-29c40db1ee4e",
        "conv_12345678",
        "A0.b-c_123",
        "a" * 128,
    )
    for cid in valid_ids:
        assert watcher.validate_conversation_id(cid) == cid

    invalid_ids: list[object] = [
        True,
        False,
        12345678,
        None,
        "",
        "short7",
        "a" * 129,
        "-leading-dash",
        "--help",
        "abc 12345",
        "7b425c5b-e503-4d31-8234-29c40db1ee4e\n",
        " 7b425c5b-e503-4d31-8234-29c40db1ee4e",
        "conv\x001234",
        "conv\t1234",
        "dir/conv1234",
        "dir\\conv1234",
        "conv..1234",
    ]
    for bad in invalid_ids:
        with pytest.raises(ValueError):
            watcher.validate_conversation_id(bad)  # type: ignore[arg-type]


def test_wake_thread_store_atomic_write_and_history_archive_on_rotation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    capture = tmp_path / "calls.jsonl"
    cid1 = "11111111-1111-4111-8111-111111111111"
    cid2 = "22222222-2222-4222-8222-222222222222"

    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'new-conversation':
    # Emit cid1 on first call, cid2 on second call
    count = sum(1 for _ in open(capture, encoding='utf-8'))
    cid = {cid1!r} if count == 1 else {cid2!r}
    print(json.dumps({{'conversationId': cid}}))
    sys.exit(0)
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{}}, 'error': 'rpc error: code = NotFound'}}))
    sys.exit(1)
sys.exit(0)
""",
    )

    res1 = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"b1").hexdigest(),
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert res1["status"] == "woken"
    assert res1["delivery"] == "new"
    assert res1["conversation_id"] == cid1
    assert res1["turn_count"] == 1

    thread_path = repo / ".bcb" / "wake-thread.json"
    saved = json.loads(thread_path.read_text(encoding="utf-8"))
    assert saved["version"] == 1
    assert saved["project_slug"] == "repo"
    assert saved["repo_path"] == str(repo.resolve())
    assert saved["conversation_id"] == cid1
    assert saved["turn_count"] == 1
    assert saved["last_kind"] == "review"

    # Second tick hits NotFound on metadata -> rotates to cid2 and archives cid1
    res2 = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p2"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"b2").hexdigest(),
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert res2["status"] == "woken"
    assert res2["delivery"] == "rotated"
    assert res2["rotation_reason"] == "not_found_or_archived"
    assert res2["conversation_id"] == cid2
    assert res2["turn_count"] == 1

    saved2 = json.loads(thread_path.read_text(encoding="utf-8"))
    assert saved2["conversation_id"] == cid2

    history_lines = [
        json.loads(line)
        for line in (repo / ".bcb" / "wake-thread-history.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(history_lines) == 1
    assert history_lines[0]["conversation_id"] == cid1
    assert history_lines[0]["rotation_reason"] == "not_found_or_archived"
    assert "rotated_at" in history_lines[0]


def test_wake_thread_symlink_containment_rejected_fail_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".bcb").mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")

    # 1. Symlinked wake-thread.json rejected across inspect, reset, and invoke
    thread_file = repo / ".bcb" / "wake-thread.json"
    thread_file.symlink_to(outside)
    with pytest.raises((LintError, ValueError)):
        watcher.inspect_watch_thread(repo)
    with pytest.raises((LintError, ValueError)):
        watcher.reset_watch_thread(repo)
    with pytest.raises((LintError, ValueError)):
        watcher.invoke_agentapi_wake(
            repo,
            [".bot-proposals/p1"],
            project_slug="repo",
            content_sha256=hashlib.sha256(b"x").hexdigest(),
            ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
            dry_run=True,
        )

    # 2. Symlinked wake-thread-history.jsonl rejected in reset & invoke
    thread_file.unlink()
    history_file = repo / ".bcb" / "wake-thread-history.jsonl"
    history_file.symlink_to(outside)
    with pytest.raises((LintError, ValueError)):
        watcher.reset_watch_thread(repo)
    with pytest.raises((LintError, ValueError)):
        watcher.invoke_agentapi_wake(
            repo,
            [".bot-proposals/p1"],
            project_slug="repo",
            content_sha256=hashlib.sha256(b"x").hexdigest(),
            ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
            dry_run=True,
        )


def test_wake_thread_repo_path_mismatch_rotates_and_never_appends(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)
    (repo_b / ".bcb").mkdir()

    cid_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    cid_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    locking.atomic_write_json(
        repo_b / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo-a",
            "repo_path": str(repo_a.resolve()),
            "conversation_id": cid_a,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_woken_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 2,
        },
    )

    insp = watcher.inspect_watch_thread(repo_b)
    assert insp["needs_rotation"] is True
    assert insp["rotation_reason"] == "repo_mismatch"

    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'new-conversation':
    print(json.dumps({{'conversationId': {cid_b!r}}}))
    sys.exit(0)
sys.exit(99)
""",
    )

    res = watcher.invoke_agentapi_wake(
        repo_b,
        [".bot-proposals/p1"],
        project_slug="repo-b",
        content_sha256=hashlib.sha256(b"b").hexdigest(),
        ledger_path=repo_b / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "rotated"
    assert res["rotation_reason"] == "repo_mismatch"
    assert res["conversation_id"] == cid_b

    # Only new-conversation was called (never get-conversation-metadata or send-message into repo A's thread)
    calls = [json.loads(line)["argv"] for line in capture.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1 and calls[0][0] == "new-conversation"


def test_wake_thread_invalid_stored_id_and_corrupt_json_recover_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"

    # 1. Flag-like conversation_id -> invalid_id
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": "--evil-flag-id",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 1,
        },
    )
    insp_bad_id = watcher.inspect_watch_thread(repo)
    assert insp_bad_id["needs_rotation"] is True
    assert insp_bad_id["rotation_reason"] == "invalid_id"

    # 2. Corrupt JSON -> corrupt -> rotates cleanly & records history
    thread_file.write_text("{corrupt-json!!!", encoding="utf-8")
    insp_corrupt = watcher.inspect_watch_thread(repo)
    assert insp_corrupt["status"] == "corrupt"
    assert insp_corrupt["needs_rotation"] is True
    assert insp_corrupt["rotation_reason"] == "corrupt"

    cid_clean = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"print(json.dumps({{'id': {cid_clean!r}}}))\nsys.exit(0)\n",
    )
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"recover").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "rotated"
    assert res["rotation_reason"] == "corrupt"
    assert res["conversation_id"] == cid_clean
    assert json.loads(thread_file.read_text(encoding="utf-8"))["conversation_id"] == cid_clean
    hist = [json.loads(l) for l in (repo / ".bcb" / "wake-thread-history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert hist[0]["rotation_reason"] == "corrupt"


# --- FR-P6-02: extract_conversation_id & unparsed stdout fallback ---


def test_extract_conversation_id_json_variants_and_uuid_fallback() -> None:
    u1 = "7b425c5b-e503-4d31-8234-29c40db1ee4e"
    assert watcher.extract_conversation_id(json.dumps({"conversationId": u1})) == u1
    assert watcher.extract_conversation_id(json.dumps({"conversation_id": "conv_alpha_123"})) == "conv_alpha_123"
    assert watcher.extract_conversation_id(json.dumps({"rootConversationId": "root_conv_999"})) == "root_conv_999"
    assert watcher.extract_conversation_id(json.dumps({"id": "id_valid_12345"})) == "id_valid_12345"
    assert watcher.extract_conversation_id(json.dumps({"response": {"conversationId": "resp_cid_123"}})) == "resp_cid_123"
    assert (
        watcher.extract_conversation_id(
            json.dumps({"response": {"conversationMetadata": {"metadata": {"rootConversationId": u1}}}})
        )
        == u1
    )
    assert watcher.extract_conversation_id(f"Log line...\nCreated conversation: {u1}\n") == u1
    assert watcher.extract_conversation_id("Created:\n" + json.dumps({"conversationId": "line_json_123"})) == "line_json_123"

    # Malformed/flag-like JSON IDs are skipped safely
    assert watcher.extract_conversation_id(json.dumps({"conversationId": "--bad-flag"})) is None
    assert watcher.extract_conversation_id(json.dumps({"id": "bad id spaces", "conversationId": u1})) == u1
    assert watcher.extract_conversation_id("") is None
    assert watcher.extract_conversation_id("OK done without any id") is None

    # Non-UUID IDs in response.conversationMetadata, top-level conversationMetadata, and metadata
    assert (
        watcher.extract_conversation_id(
            json.dumps({"response": {"conversationMetadata": {"conversationId": "conv-12345678"}}})
        )
        == "conv-12345678"
    )
    assert (
        watcher.extract_conversation_id(
            json.dumps({"conversationMetadata": {"conversationId": "conv-top-87654321"}})
        )
        == "conv-top-87654321"
    )
    assert (
        watcher.extract_conversation_id(json.dumps({"metadata": {"conversationId": "conv-meta-9999"}}))
        == "conv-meta-9999"
    )


def test_invoke_agentapi_wake_unparsed_stdout_logs_ledger_without_crashing_or_double_wake(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script="print('Started conversation successfully (no id emitted)')\nsys.exit(0)\n",
    )

    sha = hashlib.sha256(b"unparsed").hexdigest()
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=sha,
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["woken"] is True
    assert res["conversation_id"] is None
    assert res["warning"] == "conversation_id_unparsed"
    assert not (repo / ".bcb" / "wake-thread.json").exists()

    ledger_entries = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(ledger_entries) == 1
    assert ledger_entries[0]["status"] == "woken"
    assert ledger_entries[0]["warning"] == "conversation_id_unparsed"

    # Second wake with identical SHA-256 deduplicates with 0 calls
    dedup = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=sha,
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert dedup["status"] == "deduplicated"
    assert len(capture.read_text(encoding="utf-8").splitlines()) == 1


def test_unparsed_stdout_on_rotation_archives_and_clears_stale_thread(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    old_cid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": old_cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 20,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script="print('ok')\nsys.exit(0)\n",
    )
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p2"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"rot-unparsed").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "rotated"
    assert res["warning"] == "conversation_id_unparsed"
    assert not thread_file.exists()
    hist = [json.loads(l) for l in (repo / ".bcb" / "wake-thread-history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert hist[0]["conversation_id"] == old_cid
    assert hist[0]["rotation_reason"] == "max_turns"


# --- FR-P6-03: check_agentapi_conversation_alive() metadata probe ---


def test_metadata_probe_alive_live_schema_and_workspace_match(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "7b425c5b-e503-4d31-8234-29c40db1ee4e"
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
print(json.dumps({{
    'response': {{
        'conversationMetadata': {{
            'metadata': {{
                'rootConversationId': {cid!r},
                'workspaceUris': [{repo.resolve().as_uri()!r}],
                'projectId': 'proj-1',
                'createdAt': '2026-12-04T00:00:00Z'
            }}
        }}
    }}
}}))
sys.exit(0)
""",
    )
    probe = watcher.check_agentapi_conversation_alive(str(fake_bin), cid, expected_repo=repo)
    assert probe["alive"] is True
    assert probe["reason"] == "ok"
    assert probe["transient_error"] is False
    assert probe["metadata"]["rootConversationId"] == cid
    calls = [json.loads(l)["argv"] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert calls == [["get-conversation-metadata", cid]]


def test_metadata_probe_not_found_archived_and_workspace_mismatch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    other_repo = tmp_path / "other"
    _init_git_repo(repo)
    _init_git_repo(other_repo)
    cid = "7b425c5b-e503-4d31-8234-29c40db1ee4e"

    # 1. NotFound exit 1
    nf_bin = _write_scripted_agentapi(
        tmp_path / "nf-agentapi",
        tmp_path / "nf.jsonl",
        behavior_script="""print(json.dumps({'response': {}, 'error': 'rpc error: code = NotFound desc = missing'}))\nsys.exit(1)\n""",
    )
    nf_res = watcher.check_agentapi_conversation_alive(str(nf_bin), cid, expected_repo=repo)
    assert nf_res["alive"] is False
    assert nf_res["reason"] == "not_found_or_archived"
    assert nf_res["transient_error"] is False

    # 2. Archived JSON exit 0
    arch_bin = _write_scripted_agentapi(
        tmp_path / "arch-agentapi",
        tmp_path / "arch.jsonl",
        behavior_script="""print(json.dumps({'response': {'conversationMetadata': {'metadata': {'isArchived': True}}}}))\nsys.exit(0)\n""",
    )
    arch_res = watcher.check_agentapi_conversation_alive(str(arch_bin), cid, expected_repo=repo)
    assert arch_res["alive"] is False
    assert arch_res["reason"] == "not_found_or_archived"
    assert arch_res["transient_error"] is False

    # 3. Mismatched workspaceUris
    ws_bin = _write_scripted_agentapi(
        tmp_path / "ws-agentapi",
        tmp_path / "ws.jsonl",
        behavior_script=f"""print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{other_repo.resolve().as_uri()!r}]}}}}}}}}))\nsys.exit(0)\n""",
    )
    ws_res = watcher.check_agentapi_conversation_alive(str(ws_bin), cid, expected_repo=repo)
    assert ws_res["alive"] is False
    assert ws_res["reason"] == "workspace_mismatch"
    assert ws_res["transient_error"] is False


def test_metadata_probe_timeout_clamped_and_transient_errors_preserve_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "7b425c5b-e503-4d31-8234-29c40db1ee4e"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    thread_payload = {
        "version": 1,
        "project_slug": "repo",
        "repo_path": str(repo.resolve()),
        "conversation_id": cid,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_woken_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "turn_count": 3,
    }
    locking.atomic_write_json(thread_file, thread_payload)
    before_bytes = thread_file.read_bytes()

    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        tmp_path / "calls.jsonl",
        behavior_script="print(json.dumps({'response': {}, 'error': 'rpc error: code = Unavailable'}))\nsys.exit(1)\n",
    )

    # Non-NotFound exit 1 -> transient_error=True
    err_probe = watcher.check_agentapi_conversation_alive(str(fake_bin), cid, expected_repo=repo)
    assert err_probe["alive"] is False
    assert err_probe["transient_error"] is True

    # Transient metadata failure during invoke_agentapi_wake preserves healthy thread & writes 0 ledger rows
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    wake_err = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"t").hexdigest(),
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert wake_err["status"] == "error"
    assert wake_err["woken"] is False
    assert thread_file.read_bytes() == before_bytes
    assert not ledger.exists()

    # Timeout clamped to 15.0s and classified as transient_error=True
    seen_timeouts: list[float] = []

    def fake_timeout(*_a, **kwargs):
        seen_timeouts.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(cmd=["agentapi"], timeout=kwargs["timeout"])

    monkeypatch.setattr("subprocess.run", fake_timeout)
    t_probe = watcher.check_agentapi_conversation_alive(
        str(fake_bin), cid, expected_repo=repo, timeout_seconds=999.0
    )
    assert seen_timeouts == [15.0]
    assert t_probe["alive"] is False
    assert t_probe["reason"] == "metadata_timeout"
    assert t_probe["transient_error"] is True


# --- FR-P6-04: Rolling append, Q3 --as-user retry, 1-shot terminal fallback, transient isolation ---


def test_rolling_append_increments_turn_count_atomically_and_updates_ledger(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_woken_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 1,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    sys.exit(0)
sys.exit(99)
""",
    )
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p2"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"append1").hexdigest(),
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["woken"] is True
    assert res["delivery"] == "append"
    assert res["conversation_id"] == cid
    assert res["turn_count"] == 2
    assert res["used_as_user"] is True

    calls = [json.loads(l)["argv"] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert calls[0] == ["get-conversation-metadata", cid]
    assert calls[1][0:3] == ["send-message", "--as-user", cid]
    assert not any(arg.startswith("--title") for arg in calls[1])

    updated = json.loads(thread_file.read_text(encoding="utf-8"))
    assert updated["turn_count"] == 2
    assert updated["conversation_id"] == cid
    ledger_row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
    assert ledger_row["delivery"] == "append"
    assert ledger_row["conversation_id"] == cid


def test_rolling_append_q3_retries_without_as_user_on_non_sidecar_error(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    (repo / ".bcb").mkdir()
    locking.atomic_write_json(
        repo / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 4,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    if '--as-user' in argv:
        sys.stderr.write('Error: --as-user is only available to sidecars\\n')
        sys.exit(1)
    sys.exit(0)
sys.exit(99)
""",
    )
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p5"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"q3").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "append"
    assert res["used_as_user"] is False
    assert res["turn_count"] == 5

    calls = [json.loads(l)["argv"] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 3
    assert calls[1][0] == "send-message" and "--as-user" in calls[1]
    assert not any(arg.startswith("--title") for arg in calls[1])
    assert calls[2][0] == "send-message" and "--as-user" not in calls[2]
    assert any(arg.startswith("--title=") for arg in calls[2])


def test_rolling_append_terminal_fallback_bounded_at_one_rotation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    old_cid = "12121212-1212-4121-8121-121212121212"
    new_cid = "34343434-3434-4343-8343-343434343434"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": old_cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 2,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    sys.stderr.write('rpc error: code = NotFound desc = conversation deleted during race\\n')
    sys.exit(1)
if subcmd == 'new-conversation':
    print(json.dumps({{'conversationId': {new_cid!r}}}))
    sys.exit(0)
sys.exit(99)
""",
    )

    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p-race"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"race").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "rotated"
    assert res["rotation_reason"] == "send_failed_terminal"
    assert res["conversation_id"] == new_cid
    assert res["turn_count"] == 1

    calls = [json.loads(l)["argv"][0] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert calls == ["get-conversation-metadata", "send-message", "new-conversation"]
    assert json.loads(thread_file.read_text(encoding="utf-8"))["conversation_id"] == new_cid


def test_rolling_append_q3_retry_followed_by_terminal_rotates_once(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    old_cid = "56565656-5656-4565-8565-565656565656"
    new_cid = "78787878-7878-4787-8787-787878787878"
    (repo / ".bcb").mkdir()
    locking.atomic_write_json(
        repo / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": old_cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 2,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    if '--as-user' in argv:
        sys.stderr.write('--as-user only available to sidecars\\n')
        sys.exit(1)
    sys.stderr.write('conversation archived\\n')
    sys.exit(1)
if subcmd == 'new-conversation':
    print(json.dumps({{'conversationId': {new_cid!r}}}))
    sys.exit(0)
sys.exit(99)
""",
    )
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p-race2"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"race2").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "rotated"
    assert res["rotation_reason"] == "send_failed_terminal"
    assert res["conversation_id"] == new_cid


def test_rolling_append_transient_send_error_preserves_thread_and_withholds_ledger(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "90909090-9090-4909-8909-909090909090"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 3,
        },
    )
    before = thread_file.read_bytes()
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    sys.stderr.write('rpc error: code = DeadlineExceeded desc = daemon busy\\n')
    sys.exit(1)
sys.exit(99)
""",
    )
    ledger = repo / ".bcb" / "wake-ledger.jsonl"
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p-trans"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"trans").hexdigest(),
        ledger_path=ledger,
        agentapi_bin=str(fake_bin),
    )
    assert res["status"] == "error"
    assert res["woken"] is False
    assert thread_file.read_bytes() == before
    assert not ledger.exists()
    calls = [json.loads(l)["argv"][0] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert calls == ["get-conversation-metadata", "send-message"]


# --- FR-P6-05: Rotation caps, bounds validation, fresh mode, zero-write dry-run ---


def test_rotation_at_max_thread_turns_and_max_thread_age_days(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    old_cid = "aaaa1111-1111-4111-8111-111111111111"
    cid_turns = "bbbb2222-2222-4222-8222-222222222222"
    cid_age = "cccc3333-3333-4333-8333-333333333333"

    # 1. max_turns hit -> rotates without probing metadata
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": old_cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 5,
        },
    )
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'new-conversation':
    count = sum(1 for _ in open(capture, encoding='utf-8'))
    cid = {cid_turns!r} if count == 1 else {cid_age!r}
    print(json.dumps({{'conversationId': cid}}))
    sys.exit(0)
sys.exit(99)
""",
    )
    r_turns = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p1"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"turns").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
        max_thread_turns=5,
    )
    assert r_turns["delivery"] == "rotated"
    assert r_turns["rotation_reason"] == "max_turns"
    assert r_turns["conversation_id"] == cid_turns

    # 2. max_age hit -> rotates without probing metadata
    old_ts = (datetime.now(timezone.utc) - timedelta(days=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid_turns,
            "created_at": old_ts,
            "turn_count": 1,
        },
    )
    r_age = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p2"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"age").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
        max_thread_age_days=14,
    )
    assert r_age["delivery"] == "rotated"
    assert r_age["rotation_reason"] == "max_age"
    assert r_age["conversation_id"] == cid_age


def test_thread_bounds_validation_rejects_booleans_and_out_of_range(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    sha = hashlib.sha256(b"bounds").hexdigest()
    ledger = repo / ".bcb" / "wake-ledger.jsonl"

    for bad_kw in (
        {"thread_mode": "append"},
        {"max_thread_turns": True},
        {"max_thread_turns": 0},
        {"max_thread_turns": 101},
        {"max_thread_age_days": False},
        {"max_thread_age_days": 0},
        {"max_thread_age_days": 91},
        {"metadata_timeout_seconds": True},
    ):
        with pytest.raises(ValueError):
            watcher.invoke_agentapi_wake(
                repo,
                [".bot-proposals/p1"],
                project_slug="repo",
                content_sha256=sha,
                ledger_path=ledger,
                dry_run=True,
                **bad_kw,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError):
        watcher.inspect_watch_thread(repo, max_thread_turns=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        watcher.check_agentapi_conversation_alive("agentapi", "conv_12345678", expected_repo=repo, timeout_seconds=False)  # type: ignore[arg-type]


def test_fresh_mode_skips_metadata_probe_and_preserves_prior_rolling_state(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".bcb").mkdir()
    rolling_cid = "abababab-abab-4aba-8aba-abababababab"
    fresh_cid = "cdcdcdcd-cdcd-4cdc-8cdc-cdcdcdcdcdcd"
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": rolling_cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 3,
        },
    )
    before = thread_file.read_bytes()
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'new-conversation':
    print(json.dumps({{'conversationId': {fresh_cid!r}}}))
    sys.exit(0)
sys.exit(99)
""",
    )
    res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p-fresh"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"fresh").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(fake_bin),
        thread_mode="fresh",
    )
    assert res["status"] == "woken"
    assert res["delivery"] == "new"
    assert res["thread_mode"] == "fresh"
    assert res["conversation_id"] == fresh_cid
    assert thread_file.read_bytes() == before
    calls = [json.loads(l)["argv"][0] for l in capture.read_text(encoding="utf-8").splitlines()]
    assert calls == ["new-conversation"]


def test_dry_run_zero_disk_writes_and_planned_actions_new_append_rotate(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _stage_minimal_proposal(repo, "prop-dry")
    capture = tmp_path / "calls.jsonl"
    cid = "13572468-1357-4135-8135-135724681357"

    # 1. Missing wake-thread.json -> planned_action == "new", 0 disk writes
    snap_missing = _snapshot_tree_sha256(repo)
    dry_new = watcher.run_watch_tick(
        repo, wake="review", dry_run=True, adapter_mode="standalone", agentapi_bin="agentapi"
    )
    assert dry_new["status"] == "dry_run"
    assert dry_new["wake_result"]["planned_action"] == "new"
    assert dry_new["wake_result"]["cmd"][1] == "new-conversation"
    assert _snapshot_tree_sha256(repo) == snap_missing

    # 2. Healthy wake-thread.json + alive probe -> planned_action == "append", 0 disk writes
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 2,
        },
    )
    alive_bin = _write_scripted_agentapi(
        tmp_path / "alive-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
sys.exit(99)
""",
    )
    snap_active = _snapshot_tree_sha256(repo)
    dry_append = watcher.run_watch_tick(
        repo, wake="review", dry_run=True, adapter_mode="standalone", agentapi_bin=str(alive_bin)
    )
    assert dry_append["wake_result"]["planned_action"] == "append"
    assert dry_append["wake_result"]["conversation_id"] == cid
    assert dry_append["wake_result"]["cmd"][1:3] == ["send-message", "--as-user"]
    assert not any(arg.startswith("--title") for arg in dry_append["wake_result"]["cmd"])
    assert _snapshot_tree_sha256(repo) == snap_active

    # 3. NotFound probe -> planned_action == "rotate", 0 disk writes
    dead_bin = _write_scripted_agentapi(
        tmp_path / "dead-agentapi",
        capture,
        behavior_script="if subcmd == 'get-conversation-metadata':\n    print(json.dumps({'error': 'code = NotFound'}))\n    sys.exit(1)\nsys.exit(99)\n",
    )
    dry_rotate = watcher.run_watch_tick(
        repo, wake="review", dry_run=True, adapter_mode="standalone", agentapi_bin=str(dead_bin)
    )
    assert dry_rotate["wake_result"]["planned_action"] == "rotate"
    assert dry_rotate["wake_result"]["rotation_reason"] == "not_found_or_archived"
    assert dry_rotate["wake_result"]["cmd"][1] == "new-conversation"
    assert _snapshot_tree_sha256(repo) == snap_active


# --- FR-P6-06: --reset-thread & run_watch_all_repos() isolation ---


def test_reset_thread_cli_and_dry_run_archives_to_history_and_unlinks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cid = "24681357-2468-4246-8246-246813572468"
    (repo / ".bcb").mkdir()
    thread_file = repo / ".bcb" / "wake-thread.json"
    locking.atomic_write_json(
        thread_file,
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 7,
        },
    )
    snap_before = _snapshot_tree_sha256(repo)

    # 1. --reset-thread --dry-run is strictly read-only
    capsys.readouterr()
    assert cli.main(["watch", "--repo", str(repo), "--reset-thread", "--dry-run"]) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["status"] == "dry_run"
    assert dry_out["reset"] is False
    assert dry_out["had_active_thread"] is True
    assert dry_out["active_conversation_id"] == cid
    assert _snapshot_tree_sha256(repo) == snap_before

    # 2. Live --reset-thread archives to wake-thread-history.jsonl and unlinks wake-thread.json
    assert cli.main(["watch", "--repo", str(repo), "--reset-thread"]) == 0
    live_out = json.loads(capsys.readouterr().out)
    assert live_out["status"] == "reset"
    assert live_out["reset"] is True
    assert live_out["active_conversation_id"] == cid
    assert not thread_file.exists()

    hist = [
        json.loads(l)
        for l in (repo / ".bcb" / "wake-thread-history.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(hist) == 1
    assert hist[0]["conversation_id"] == cid
    assert hist[0]["rotation_reason"] == "manual_reset"
    assert "rotated_at" in hist[0]

    # 3. Second reset when absent returns noop cleanly
    assert cli.main(["watch", "--repo", str(repo), "--reset-thread"]) == 0
    noop_out = json.loads(capsys.readouterr().out)
    assert noop_out["status"] == "noop"
    assert noop_out["reset"] is False


def test_watch_all_repos_maintains_isolated_rolling_threads_and_reset_all_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    r1 = tmp_path / "repo-one"
    r2 = tmp_path / "repo-two"
    _init_git_repo(r1)
    _init_git_repo(r2)
    _stage_minimal_proposal(r1, "prop-r1-a", b"r1a")
    _stage_minimal_proposal(r2, "prop-r2-a", b"r2a")

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "projects": {
                    "repo-one": {"tag": "RA", "repo": str(r1)},
                    "repo-two": {"tag": "RB", "repo": str(r2)},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg))

    cid_r1 = "1111aaaa-1111-4111-8111-111111111111"
    cid_r2 = "2222bbbb-2222-4222-8222-222222222222"
    capture = tmp_path / "calls.jsonl"
    fake_bin = _write_scripted_agentapi(
        tmp_path / "fake-agentapi",
        capture,
        behavior_script=f"""
if subcmd == 'new-conversation':
    cid = {cid_r1!r} if 'repo-one' in os.getcwd() else {cid_r2!r}
    print(json.dumps({{'conversationId': cid}}))
    sys.exit(0)
if subcmd == 'get-conversation-metadata':
    ws = {r1.resolve().as_uri()!r} if 'repo-one' in os.getcwd() else {r2.resolve().as_uri()!r}
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [ws]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message':
    sys.exit(0)
sys.exit(99)
""",
    )

    res1 = watcher.run_watch_all_repos(r1, wake="review", agentapi_bin=str(fake_bin))
    assert res1["status"] == "ok"
    assert res1["woken_count"] == 2
    assert json.loads((r1 / ".bcb" / "wake-thread.json").read_text(encoding="utf-8"))["conversation_id"] == cid_r1
    assert json.loads((r2 / ".bcb" / "wake-thread.json").read_text(encoding="utf-8"))["conversation_id"] == cid_r2

    # Tick 2 with new proposals appends to each repo's own isolated rolling thread
    _stage_minimal_proposal(r1, "prop-r1-b", b"r1b")
    _stage_minimal_proposal(r2, "prop-r2-b", b"r2b")
    res2 = watcher.run_watch_all_repos(r1, wake="review", agentapi_bin=str(fake_bin))
    assert res2["woken_count"] == 2
    for item in res2["results"]:
        assert item["wake_result"]["delivery"] == "append"
        assert item["wake_result"]["turn_count"] == 2

    # Reset all repos via CLI
    capsys.readouterr()
    assert cli.main(["watch", "--repo", str(r1), "--all-repos", "--reset-thread"]) == 0
    reset_all = json.loads(capsys.readouterr().out)
    assert reset_all["status"] == "ok"
    assert reset_all["reset_count"] == 2
    assert not (r1 / ".bcb" / "wake-thread.json").exists()
    assert not (r2 / ".bcb" / "wake-thread.json").exists()


# --- FR-P6-07: bcb doctor, bcb status wake_thread & sidecar --thread-mode ---


def test_cli_doctor_and_status_expose_readonly_wake_thread_diagnostics(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    capsys.readouterr()

    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

    # 1. Missing wake-thread.json
    assert cli.main(["status", "--repo", str(repo), "--adapter", "standalone", "--json"]) == 0
    st_missing = json.loads(capsys.readouterr().out)
    assert st_missing["wake_thread"]["status"] == "missing"

    assert cli.main(["doctor", "--repo", str(repo), "--adapter", "standalone", "--sidecar-dir", str(tmp_path / "no-sc")]) == 0
    doc_missing = json.loads(capsys.readouterr().out)
    assert doc_missing["wake_thread"]["status"] == "missing"

    # 2. Active wake-thread.json
    cid = "3333cccc-3333-4333-8333-333333333333"
    locking.atomic_write_json(
        repo / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 4,
        },
    )
    snap_active = _snapshot_tree_sha256(repo)
    assert cli.main(["status", "--repo", str(repo), "--adapter", "standalone", "--json"]) == 0
    st_active = json.loads(capsys.readouterr().out)
    assert st_active["wake_thread"]["status"] == "active"
    assert st_active["wake_thread"]["conversation_id"] == cid
    assert st_active["wake_thread"]["turn_count"] == 4

    assert cli.main(["doctor", "--repo", str(repo), "--adapter", "standalone", "--sidecar-dir", str(tmp_path / "no-sc")]) == 0
    doc_active = json.loads(capsys.readouterr().out)
    assert doc_active["wake_thread"]["status"] == "active"
    assert doc_active["wake_thread"]["conversation_id"] == cid
    assert _snapshot_tree_sha256(repo) == snap_active

    # 3. Corrupt wake-thread.json degrades cleanly without crashing
    (repo / ".bcb" / "wake-thread.json").write_text("{broken-json", encoding="utf-8")
    assert cli.main(["status", "--repo", str(repo), "--adapter", "standalone", "--json"]) == 0
    st_corrupt = json.loads(capsys.readouterr().out)
    assert st_corrupt["wake_thread"]["status"] == "corrupt"
    assert st_corrupt["wake_thread"]["warning"]

    assert cli.main(["doctor", "--repo", str(repo), "--adapter", "standalone", "--sidecar-dir", str(tmp_path / "no-sc")]) == 0
    doc_corrupt = json.loads(capsys.readouterr().out)
    assert doc_corrupt["ok"] is True
    assert doc_corrupt["wake_thread"]["status"] == "corrupt"
    assert doc_corrupt["wake_thread"]["warning"]


def test_sidecar_render_and_inspection_thread_mode_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/uv" if name == "uv" else None)
    capsys.readouterr()

    # Default --wake review emits --thread-mode rolling
    assert (
        cli.main(
            [
                "schedule",
                "--render",
                "antigravity-sidecar",
                "--repo",
                str(tmp_path),
                "--wake",
                "review",
                "--adapter",
                "standalone",
            ]
        )
        == 0
    )
    rolling_doc = json.loads(capsys.readouterr().out)
    tm_idx = rolling_doc["args"].index("--thread-mode")
    assert rolling_doc["args"][tm_idx + 1] == "rolling"

    # Explicit --thread-mode fresh
    assert (
        cli.main(
            [
                "schedule",
                "--render",
                "antigravity-sidecar",
                "--repo",
                str(tmp_path),
                "--wake",
                "ide",
                "--thread-mode",
                "fresh",
                "--adapter",
                "standalone",
            ]
        )
        == 0
    )
    fresh_doc = json.loads(capsys.readouterr().out)
    tm_idx2 = fresh_doc["args"].index("--thread-mode")
    assert fresh_doc["args"][tm_idx2 + 1] == "fresh"

    # --wake none omits --thread-mode
    none_doc = json.loads(
        scheduler.render_schedule("antigravity-sidecar", repo_path=str(tmp_path), wake="none")
    )
    assert "--thread-mode" not in none_doc["args"]

    with pytest.raises(ValueError, match="thread_mode"):
        scheduler.render_schedule(
            "antigravity-sidecar", repo_path=str(tmp_path), wake="review", thread_mode="bogus"  # type: ignore[arg-type]
        )

    # Validation in inspect_antigravity_sidecars rejects dangling, duplicate, invalid, and handles non-str tokens
    sc_root = tmp_path / "sidecars"
    sc_dir = sc_root / "better-call-bot-watch"
    sc_dir.mkdir(parents=True)

    for bad_args in (
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--wake", "review", "--thread-mode"],
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--thread-mode", "rolling", "--thread-mode", "fresh"],
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--thread-mode=turbo"],
        ["CRON_TZ=UTC */5 * * * *", sys.executable, "--thread-mode", 123],
    ):
        (sc_dir / "sidecar.json").write_text(
            json.dumps(
                {
                    "display_name": "Better Call Bot Auto-Handoff",
                    "builtin": "schedule",
                    "restart_policy": "always",
                    "args": bad_args,
                }
            ),
            encoding="utf-8",
        )
        rep = scheduler.inspect_antigravity_sidecars(sidecar_dir=sc_root)
        assert rep["errors"], f"Expected validation error for {bad_args!r}"

    # Valid --thread-mode=fresh passes inspection cleanly
    (sc_dir / "sidecar.json").write_text(
        json.dumps(
            {
                "display_name": "Better Call Bot Auto-Handoff",
                "builtin": "schedule",
                "restart_policy": "always",
                "args": ["CRON_TZ=UTC */5 * * * *", sys.executable, "--wake", "none", "--thread-mode=fresh"],
            }
        ),
        encoding="utf-8",
    )
    ok_rep = scheduler.inspect_antigravity_sidecars(sidecar_dir=sc_root)
    assert ok_rep["errors"] == []
    assert ok_rep["sidecars"][0]["thread_mode"] == "fresh"


# --- FR-P6-08: 1.2.0 Release Parity, Bundle Cap, MCP 7-Tool Lock, Docs Lint ---

def test_p6_v1_2_0_release_parity_and_mcp_lock_and_docs(capsys: pytest.CaptureFixture[str]) -> None:
    assert __version__ == "1.12.1"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.12.1"
    assert pyproject["project"]["dependencies"] == ["fastmcp>=2.12.0", "pyyaml>=6.0"]

    plugin_json = json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["version"] == "1.12.1"

    ui_pkg = json.loads((REPO_ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    assert ui_pkg["version"] == "1.12.1"
    ui_lock = json.loads((REPO_ROOT / "ui" / "package-lock.json").read_text(encoding="utf-8"))
    assert ui_lock["version"] == "1.12.1"

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.12.1"

    assert STATIC_DASHBOARD.is_file()
    assert len(STATIC_DASHBOARD.read_bytes()) <= 512_000

    src_root = REPO_ROOT / "src" / "better_call_bot"
    for py_file in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        raise AssertionError(f"shell=True forbidden in {py_file}")

    async def _list_tools():
        async with Client(mcp_server.mcp) as client:
            return await client.list_tools()

    tools = asyncio.run(_list_tools())
    assert len(tools) == 7

    for rel in (
        "README.md",
        "docs/ARCHITECTURE.md",
        "skills/better-call-bot/SKILL.md",
        "docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md",
        "docs/specs/README.md",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        validate_markdown_note(text, field_name=rel)
        assert ".gemini" not in text, f"Use <config_dir> instead of '.gemini' in {rel}"


def test_p6_audit_stdout_with_whitespace_stderr_state_archived_and_relative_repo_spoof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    other = tmp_path / "other"
    _init_git_repo(repo)
    _init_git_repo(other)
    cid = "4444dddd-4444-4444-8444-444444444444"

    # 1. Whitespace/noise stderr must not mask NotFound or --as-user rejection on stdout
    nf_stdout_bin = _write_scripted_agentapi(
        tmp_path / "nf-stdout-agentapi",
        tmp_path / "nf-stdout.jsonl",
        behavior_script=(
            "sys.stderr.write('\\n')\n"
            "sys.stdout.write('rpc error: code = NotFound desc = missing\\n')\n"
            "sys.exit(1)\n"
        ),
    )
    nf_probe = watcher.check_agentapi_conversation_alive(str(nf_stdout_bin), cid, expected_repo=repo)
    assert nf_probe["alive"] is False
    assert nf_probe["reason"] == "not_found_or_archived"
    assert nf_probe["transient_error"] is False

    (repo / ".bcb").mkdir()
    locking.atomic_write_json(
        repo / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": str(repo.resolve()),
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 1,
        },
    )
    q3_stdout_bin = _write_scripted_agentapi(
        tmp_path / "q3-stdout-agentapi",
        tmp_path / "q3-stdout.jsonl",
        behavior_script=f"""
if subcmd == 'get-conversation-metadata':
    print(json.dumps({{'response': {{'conversationMetadata': {{'metadata': {{'workspaceUris': [{repo.resolve().as_uri()!r}]}}}}}}}}))
    sys.exit(0)
if subcmd == 'send-message' and '--as-user' in argv:
    sys.stderr.write('\\n')
    sys.stdout.write('Error: --as-user is only available to sidecars\\n')
    sys.exit(1)
if subcmd == 'send-message':
    sys.exit(0)
sys.exit(99)
""",
    )
    q3_res = watcher.invoke_agentapi_wake(
        repo,
        [".bot-proposals/p-q3"],
        project_slug="repo",
        content_sha256=hashlib.sha256(b"q3-stdout").hexdigest(),
        ledger_path=repo / ".bcb" / "wake-ledger.jsonl",
        agentapi_bin=str(q3_stdout_bin),
    )
    assert q3_res["status"] == "woken"
    assert q3_res["delivery"] == "append"
    assert q3_res["used_as_user"] is False

    # 2. Sibling conversationMetadata.isArchived and metadata.state="CONVERSATION_STATE_ARCHIVED"
    state_bin = _write_scripted_agentapi(
        tmp_path / "state-agentapi",
        tmp_path / "state.jsonl",
        behavior_script="""
print(json.dumps({
    'response': {
        'conversationMetadata': {
            'metadata': {'state': 'CONVERSATION_STATE_ARCHIVED'}
        }
    }
}))
sys.exit(0)
""",
    )
    state_probe = watcher.check_agentapi_conversation_alive(str(state_bin), cid, expected_repo=repo)
    assert state_probe["alive"] is False
    assert state_probe["reason"] == "not_found_or_archived"
    assert state_probe["transient_error"] is False

    sib_arch_bin = _write_scripted_agentapi(
        tmp_path / "sib-arch-agentapi",
        tmp_path / "sib-arch.jsonl",
        behavior_script="""
print(json.dumps({
    'response': {
        'conversationMetadata': {
            'isArchived': True,
            'metadata': {}
        }
    }
}))
sys.exit(0)
""",
    )
    sib_arch_probe = watcher.check_agentapi_conversation_alive(str(sib_arch_bin), cid, expected_repo=repo)
    assert sib_arch_probe["alive"] is False
    assert sib_arch_probe["reason"] == "not_found_or_archived"
    assert sib_arch_probe["transient_error"] is False

    # Sibling conversationMetadata.workspaceUris mismatch
    sibling_ws_bin = _write_scripted_agentapi(
        tmp_path / "sib-ws-agentapi",
        tmp_path / "sib-ws.jsonl",
        behavior_script=f"""
print(json.dumps({{'response': {{'conversationMetadata': {{'workspaceUris': [{other.resolve().as_uri()!r}], 'metadata': {{}}}}}}}}))
sys.exit(0)
""",
    )
    sib_probe = watcher.check_agentapi_conversation_alive(str(sibling_ws_bin), cid, expected_repo=repo)
    assert sib_probe["alive"] is False
    assert sib_probe["reason"] == "workspace_mismatch"
    assert sib_probe["transient_error"] is False

    # 3. Relative repo_path "." and relative workspaceUris "." must not spoof match when cwd == repo
    monkeypatch.chdir(repo)
    locking.atomic_write_json(
        repo / ".bcb" / "wake-thread.json",
        {
            "version": 1,
            "project_slug": "repo",
            "repo_path": ".",
            "conversation_id": cid,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn_count": 1,
        },
    )
    rel_insp = watcher.inspect_watch_thread(repo)
    assert rel_insp["needs_rotation"] is True
    assert rel_insp["rotation_reason"] == "repo_mismatch"

    rel_ws_bin = _write_scripted_agentapi(
        tmp_path / "rel-ws-agentapi",
        tmp_path / "rel-ws.jsonl",
        behavior_script="""
print(json.dumps({'response': {'conversationMetadata': {'metadata': {'workspaceUris': ['.']}}}}))
sys.exit(0)
""",
    )
    rel_probe = watcher.check_agentapi_conversation_alive(str(rel_ws_bin), cid, expected_repo=repo)
    assert rel_probe["alive"] is False
    assert rel_probe["reason"] == "workspace_mismatch"
    assert rel_probe["transient_error"] is False

