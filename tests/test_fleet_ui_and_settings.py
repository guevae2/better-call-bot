"""Phase 5C tests (>= 16) for stage telemetry, 120s auto-heal, Fleet UI, G13 config, and v1.1.0 parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import pytest

from fastmcp import Client

from better_call_bot import __version__, actions, cli, mcp_server, spec
from better_call_bot.gates import stop_policy
from better_call_bot.linter import validate_markdown_note
from better_call_bot.storage import locking

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "ui"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    initial = files or {
        "app.py": "def mul(a, b):\n    return a + b\n",
        "test_app.py": "from app import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
    }
    for rel, content in initial.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write_sample_bot(repo: Path, name: str = "bug-hunter", *, mode: str = "semi") -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    tools = ["read_file", "search_ast", "run_oracle_suite"]
    if mode == "auto":
        tools.append("write_worktree_file")
    backend = "ide" if mode == "semi" else "local_http"
    endpoint_line = "llm_endpoint: http://127.0.0.1:8080/v1/chat/completions\n" if mode == "auto" else ""
    p = bots_dir / f"{name}.md"
    p.write_text(
        f"---\n"
        f"name: {name}\n"
        f"role: bug_hunter\n"
        f"mode: {mode}\n"
        f"enabled: true\n"
        f"version: \"1.1.0\"\n"
        f"model_tier: tier_2_balanced\n"
        f"llm_backend: {backend}\n"
        f"{endpoint_line}"
        f"goal: Fix bounded bugs cleanly.\n"
        f"trigger:\n"
        f"  type: manual\n"
        f"  cooldown_seconds: 300\n"
        f"allowed_tools: [{', '.join(tools)}]\n"
        f"---\n\n"
        f"Follow G4 test immutability.\n",
        encoding="utf-8",
    )
    return p


# --- FR-P5C-01: Stage Telemetry & 120s Dead-Lease Auto-Heal ---


def test_stage_record_all_7_stages_atomic_and_preserves_ledger(tmp_path: Path) -> None:
    ledger_path = tmp_path / ".bcb" / "bot-ledger.json"
    bot_key = "repo::bug-hunter"
    t0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)

    assert stop_policy.VALID_BOT_STAGES == (
        "idle",
        "pulling_inbox",
        "worktree",
        "running_tests",
        "scoring",
        "ready",
        "stuck",
    )
    assert stop_policy.ACTIVE_BOT_STAGES == frozenset(
        {"pulling_inbox", "worktree", "running_tests", "scoring"}
    )

    for idx, st in enumerate(stop_policy.VALID_BOT_STAGES):
        state = stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage=st,
            active_task_id=f"task-{idx}" if st in stop_policy.ACTIVE_BOT_STAGES else None,
            now=t0 + timedelta(seconds=idx * 5),
        )
        entry = state["bots"][bot_key]
        assert entry["stage"] == st
        assert entry["stage_updated_at"] == (t0 + timedelta(seconds=idx * 5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # record_ledger_run preserves stage metadata
    stop_policy.record_ledger_run(
        ledger_path,
        bot_key,
        trigger_hash="th-1",
        tokens_used=50,
        status="ok",
        now=t0 + timedelta(seconds=40),
    )
    reloaded = locking.read_json_locked(ledger_path)
    assert reloaded["bots"][bot_key]["stage"] == "stuck"

    with pytest.raises(ValueError, match="Invalid bot stage"):
        stop_policy.record_bot_stage(ledger_path, bot_key, stage="bogus")

    sym_ledger = tmp_path / "sym-ledger.json"
    sym_ledger.symlink_to(ledger_path)
    with pytest.raises(ValueError, match="symlink"):
        stop_policy.record_bot_stage(sym_ledger, bot_key, stage="idle")


def test_stage_120s_dead_lease_auto_heal_vs_live_lease_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_sample_bot(repo, "bug-hunter")
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    ledger_path = repo / ".bcb" / "bot-ledger.json"
    now_dt = datetime(2026, 12, 4, 15, 0, 0, tzinfo=timezone.utc)

    # 1. Stale transient stage (> 300s, no live lease) -> auto-heals to idle; < 300s stays active
    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="running_tests",
        active_task_id="task-recent",
        stage_note="Checking 240s window",
        now=now_dt - timedelta(seconds=240),
    )
    still_active = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    assert still_active["bots"][0]["stage"] == "running_tests"
    assert still_active["bots"][0]["stage_note"] == "Checking 240s window"

    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="running_tests",
        active_task_id="task-crashed",
        stage_note="Should decay",
        now=now_dt - timedelta(seconds=305),
    )
    healed = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    bot_item = healed["bots"][0]
    assert bot_item["stage"] == "idle"
    assert bot_item["active_task_id"] is None
    assert bot_item["stage_note"] is None

    # 2. Stale transient stage with status == STUCK -> auto-heals to stuck
    stop_policy.record_ledger_run(
        ledger_path,
        "repo::bug-hunter",
        trigger_hash="th-s",
        tokens_used=0,
        status="STUCK",
        now=now_dt - timedelta(seconds=350),
    )
    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="worktree",
        active_task_id="task-stuck",
        now=now_dt - timedelta(seconds=305),
    )
    healed_stuck = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    assert healed_stuck["bots"][0]["stage"] == "stuck"

    # 3. Reset status to ok, keep transient stage <= 120s -> NOT healed
    stop_policy.record_ledger_run(
        ledger_path,
        "repo::bug-hunter",
        trigger_hash="th-ok",
        tokens_used=0,
        status="ok",
        now=now_dt - timedelta(seconds=100),
    )
    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="scoring",
        active_task_id="task-fresh",
        now=now_dt - timedelta(seconds=60),
    )
    fresh_state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    assert fresh_state["bots"][0]["stage"] == "scoring"
    assert fresh_state["bots"][0]["active_task_id"] == "task-fresh"

    # 4. > 120s BUT active live PID lease exists -> NOT healed
    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="running_tests",
        active_task_id="task-long-test",
        now=now_dt - timedelta(seconds=180),
    )
    reg = locking.ProcessLeaseRegistry(repo / ".bcb" / "leases.json")
    reg.acquire("task-long-test", pid=os.getpid(), now=now_dt.timestamp() - 180)
    live_state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    assert live_state["bots"][0]["stage"] == "running_tests"
    assert live_state["bots"][0]["active_task_id"] == "task-long-test"

    # 5. Malformed leases.json (acquired_at: null -> TypeError) + malformed/missing stage_updated_at degrade cleanly
    (repo / ".bcb" / "leases.json").write_text(
        json.dumps({"version": 1, "leases": {"bad-lease": {"pid": 12345, "acquired_at": None}}}),
        encoding="utf-8",
    )
    for bad_ts in (123, "not-a-date", None):
        ledger_data = locking.read_json_locked(ledger_path)
        ledger_data["bots"]["repo::bug-hunter"]["stage"] = "worktree"
        ledger_data["bots"]["repo::bug-hunter"]["active_task_id"] = "task-corrupt"
        if bad_ts is None:
            ledger_data["bots"]["repo::bug-hunter"].pop("stage_updated_at", None)
        else:
            ledger_data["bots"]["repo::bug-hunter"]["stage_updated_at"] = bad_ts
        locking.atomic_write_json(ledger_path, ledger_data)

        corrupt_state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
        assert corrupt_state["bots"][0]["stage"] == "idle"
        assert corrupt_state["bots"][0]["active_task_id"] is None


def test_stage_cli_lifecycle_transitions_inbox_and_direct_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_sample_bot(repo, "bug-hunter", mode="semi")

    inbox = repo / ".bcb" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "fix-task-20261204-1200.md").write_text(
        "---\ntitle: Fix calc\nstatus: approved\ntarget_bot: bug-hunter\n---\n\nFix calc bug.\n",
        encoding="utf-8",
    )

    recorded_stages: list[str] = []
    orig_record = stop_policy.record_bot_stage

    def spy_record(ledger_path, bot_key, *, stage, active_task_id=None, now=None):
        recorded_stages.append(stage)
        return orig_record(ledger_path, bot_key, stage=stage, active_task_id=active_task_id, now=now)

    monkeypatch.setattr(stop_policy, "record_bot_stage", spy_record)
    monkeypatch.setattr(cli, "_dispatch_worker", lambda *_a, **_kw: ("bundled", "prop-stage-1", "promoted", 10))

    capsys.readouterr()
    rc = cli.main(["run", "--from-inbox", "--all", "--repo", str(repo), "--adapter", "standalone"])
    assert rc == 0
    capsys.readouterr()
    assert recorded_stages == ["pulling_inbox", "worktree", "scoring", "ready"]

    ledger = locking.read_json_locked(repo / ".bcb" / "bot-ledger.json")
    assert ledger["bots"]["repo::bug-hunter"]["stage"] == "ready"
    assert ledger["bots"]["repo::bug-hunter"]["active_task_id"] == "prop-stage-1"


# --- FR-P5C-03: Locked 7-Tool MCP Surface & Extended Payload Contract ---


def test_dashboard_state_populates_bot_spec_metadata_and_repo_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_sample_bot(repo, "bug-hunter", mode="auto")
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    state = mcp_server.app_get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert state["repo_config"] == {
        "default_mode": "semi",
        "default_model": None,
        "default_thinking_effort": None,
        "min_oracle_score": 0.75,
        "test_command": ["pytest", "-q"],
        "lint_command": [],
        "model_tier_map": {},
        "handoff_mode": "full_file",
        "max_diff_loc_per_submit": 3000,
        "max_changed_files_per_submit": 50,
    }
    assert len(state["bots"]) == 1
    bot = state["bots"][0]
    assert bot["name"] == "bug-hunter"
    assert bot["role"] == "bug_hunter"
    assert bot["mode"] == "auto"
    assert bot["llm_backend"] == "local_http"
    assert bot["llm_endpoint"] == "http://127.0.0.1:8080/v1/chat/completions"
    assert bot["model_tier"] == "tier_2_balanced"
    assert bot["goal"] == "Fix bounded bugs cleanly."
    assert "G4 test immutability" in bot["instructions"]
    assert bot["trigger_type"] == "manual"
    assert bot["cooldown_seconds"] == 300
    assert bot["stage"] == "idle"


def test_mcp_surface_locked_at_7_tools_and_extended_preview_schema(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    async def _inspect():
        async with Client(mcp_server.mcp) as client:
            tools = await client.list_tools()
            prev = await client.call_tool(
                "app_preview_action",
                {
                    "proposal_id": "",
                    "action": "upsert_bot",
                    "repo_path": str(tmp_path),
                    "payload": {
                        "name": "sec-watch",
                        "role": "security_hunter",
                        "mode": "semi",
                        "llm_backend": "ide",
                        "goal": "Scan auth modules.",
                        "create_only": True,
                    },
                },
            )
            return tools, prev

    tools, preview_res = asyncio.run(_inspect())
    assert len(tools) == 7
    model_visible = [t.name for t in tools if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]]
    assert model_visible == ["open_bcb_dashboard"]
    assert preview_res.structured_content["action"] == "upsert_bot"
    assert "approval_id" in preview_res.structured_content


# --- FR-P5C-04: upsert_bot Security, TOCTOU & .bcb/spec-history/old/ Archival ---


def test_upsert_bot_create_new_preview_diff_confirm_and_ledger_sync(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])

    payload = {
        "name": "auto-fixer",
        "role": "bug_hunter",
        "mode": "auto",
        "llm_backend": "local_http",
        "llm_endpoint": "http://127.0.0.1:8080/v1/chat/completions",
        "model_tier": "tier_2_balanced",
        "goal": "Fix failing unit tests safely.",
        "instructions": "Keep diffs minimal and preserve test assertions.",
        "trigger_type": "schedule",
        "cron": "*/15 * * * *",
        "cooldown_seconds": 300,
        "enabled": True,
        "create_only": True,
    }
    preview = mcp_server.app_preview_action(
        proposal_id="", action="upsert_bot", repo_path=str(repo), payload=payload
    )
    assert "approval_id" in preview
    assert preview["preview"]["dry_run_ok"] is True
    assert "+name: auto-fixer" in preview["preview"]["detail"]

    confirm = mcp_server.app_confirm_action(preview["approval_id"], repo_path=str(repo))
    assert confirm["outcome"] == "ok"
    assert confirm["action"] == "upsert_bot"
    assert confirm["proposal_id"] == ""
    manifest_path = repo / ".bots" / "auto-fixer.md"
    assert manifest_path.is_file()

    loaded = spec.load_bot_spec(manifest_path, repo / ".bots")
    assert loaded.enabled is True
    assert loaded.trigger.cron == "*/15 * * * *"
    assert "write_worktree_file" in loaded.allowed_tools

    ledger = locking.read_json_locked(repo / ".bcb" / "bot-ledger.json")
    assert ledger["bots"]["repo::auto-fixer"]["enabled"] is True

    audit = actions.get_audit_log(repo_path=repo)["entries"]
    assert audit[0]["action"] == "upsert_bot"
    assert audit[0]["bot_name"] == "auto-fixer"

    # create_only=True rejects overwriting existing bot
    dup_preview = mcp_server.app_preview_action(
        proposal_id="", action="upsert_bot", repo_path=str(repo), payload=payload
    )
    assert "error" in dup_preview and "already exists" in dup_preview["error"]


def test_upsert_bot_edit_archives_to_spec_history_old_zero_deletes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_sample_bot(repo, "bug-hunter", mode="auto")

    # Edit existing bot switching mode: auto -> semi + ide (strips write_worktree_file)
    preview = mcp_server.app_preview_action(
        proposal_id="",
        action="upsert_bot",
        repo_path=str(repo),
        payload={
            "name": "bug-hunter",
            "role": "bug_hunter",
            "mode": "semi",
            "llm_backend": "ide",
            "llm_endpoint": None,
            "goal": "Investigate failures read-only.",
            "enabled": False,
            "create_only": False,
        },
    )
    assert "approval_id" in preview
    confirm = mcp_server.app_confirm_action(preview["approval_id"], repo_path=str(repo))
    assert confirm["outcome"] == "ok"

    old_dir = repo / ".bcb" / "spec-history" / "old"
    archived = list(old_dir.glob("bug-hunter*.md"))
    assert len(archived) == 1
    assert "mode: auto" in archived[0].read_text(encoding="utf-8")

    updated = spec.load_bot_spec(repo / ".bots" / "bug-hunter.md", repo / ".bots")
    assert updated.mode == "semi"
    assert updated.enabled is False
    assert "write_worktree_file" not in updated.allowed_tools


def test_upsert_bot_rejects_unexpected_keys_secrets_prose_and_tos(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    for bad_key in ("api_key", "token", "secret", "password", "credentials"):
        res = actions.preview_action(
            "",
            "upsert_bot",
            repo_path=repo,
            payload={
                "name": "sec-bot",
                "role": "bug_hunter",
                "mode": "semi",
                "llm_backend": "ide",
                "goal": "Fix bugs.",
                bad_key: "val",
            },
        )
        assert "error" in res and "Unexpected" in res["error"]

    for bad_goal, bad_inst in (
        ("Fix with ghp_" + "A1b2C3d4E5" * 3, "Clean."),
        ("Fix bugs.", "Ask Claude Sonnet to help."),
        ("Fix bugs.", "Use https://colab.research.google.com/drive/1"),
    ):
        res = actions.preview_action(
            "",
            "upsert_bot",
            repo_path=repo,
            payload={
                "name": "bad-bot",
                "role": "bug_hunter",
                "mode": "semi",
                "llm_backend": "ide",
                "goal": bad_goal,
                "instructions": bad_inst,
            },
        )
        assert "error" in res
        assert "approval_id" not in res
    assert not (repo / ".bots" / "bad-bot.md").exists()


def test_upsert_bot_rejects_ide_auto_bad_cron_bad_endpoint_and_bad_name(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    bad_payloads = [
        {"name": "../evil", "role": "bug_hunter", "mode": "semi", "llm_backend": "ide", "goal": "Fix."},
        {"name": "BAD_NAME", "role": "bug_hunter", "mode": "semi", "llm_backend": "ide", "goal": "Fix."},
        {"name": "bot-1", "role": "bug_hunter", "mode": "auto", "llm_backend": "ide", "goal": "Fix."},
        {"name": "bot-1", "role": "bug_hunter", "mode": "auto", "llm_backend": "local_http", "goal": "Fix."},
        {
            "name": "bot-1",
            "role": "bug_hunter",
            "mode": "auto",
            "llm_backend": "local_http",
            "llm_endpoint": "https://10.0.0.1/v1",
            "goal": "Fix.",
        },
        {
            "name": "bot-1",
            "role": "bug_hunter",
            "mode": "auto",
            "llm_backend": "official_api",
            "llm_endpoint": "http://api.example.com/v1",
            "goal": "Fix.",
        },
        {
            "name": "bot-1",
            "role": "bug_hunter",
            "mode": "semi",
            "llm_backend": "ide",
            "goal": "Fix.",
            "trigger_type": "schedule",
            "cron": "99 * * * *",
        },
        {
            "name": "bot-1",
            "role": "bug_hunter",
            "mode": "semi",
            "llm_backend": "ide",
            "goal": "Fix.",
            "cooldown_seconds": 30,
        },
    ]
    for p in bad_payloads:
        res = actions.preview_action("", "upsert_bot", repo_path=repo, payload=p)
        assert "error" in res, f"Expected error for {p!r}"


def test_upsert_bot_toctou_symlink_and_ttl_fail_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    bot_path = _write_sample_bot(repo, "bug-hunter", mode="semi")

    t0 = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    preview = actions.preview_action(
        "",
        "upsert_bot",
        repo_path=repo,
        payload={
            "name": "bug-hunter",
            "role": "bug_hunter",
            "mode": "semi",
            "llm_backend": "ide",
            "goal": "Updated goal.",
        },
        now=t0,
    )
    assert "approval_id" in preview

    # External edit on disk between preview & confirm triggers TOCTOU fail-closed
    bot_path.write_text(bot_path.read_text(encoding="utf-8") + "\n# external edit\n", encoding="utf-8")
    toctou_res = actions.confirm_action(preview["approval_id"], repo_path=repo, now=t0 + timedelta(seconds=10))
    assert toctou_res["outcome"] == "error"
    assert "TOCTOU" in toctou_res["detail"]
    assert "Updated goal." not in bot_path.read_text(encoding="utf-8")

    # Expired token fails closed
    preview2 = actions.preview_action(
        "",
        "upsert_bot",
        repo_path=repo,
        payload={"name": "bug-hunter", "role": "bug_hunter", "mode": "semi", "llm_backend": "ide", "goal": "G2."},
        now=t0,
    )
    expired = actions.confirm_action(preview2["approval_id"], repo_path=repo, now=t0 + timedelta(seconds=301))
    assert expired == {"error": "invalid_or_expired_approval_id"}

    # Symlinked .bots/<name>.md rejected
    outside = tmp_path / "outside.md"
    outside.write_text("evil", encoding="utf-8")
    sym_bot = repo / ".bots" / "sym-bot.md"
    sym_bot.symlink_to(outside)
    sym_prev = actions.preview_action(
        "",
        "upsert_bot",
        repo_path=repo,
        payload={"name": "sym-bot", "role": "bug_hunter", "mode": "semi", "llm_backend": "ide", "goal": "G3."},
    )
    assert "error" in sym_prev and "symlink" in sym_prev["error"].lower()


# --- FR-P5C-05: update_repo_config Validation, TOCTOU & Archival ---


def test_repo_config_update_preview_diff_confirm_and_archive(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    # Seed extra field in config.yaml to verify preservation
    cfg_path = repo / ".bcb" / "config.yaml"
    cfg_path.write_text(
        "version: 1\n"
        "default_mode: semi\n"
        "worker_overrides:\n"
        "  bug-hunter: semi\n"
        "github_allow_member: true\n"
        "oracle:\n"
        "  test_command: [\"pytest\", \"-q\"]\n"
        "  lint_command: []\n"
        "judge:\n"
        "  min_oracle_score: 0.75\n"
        "  borderline_critique_enabled: false\n",
        encoding="utf-8",
    )

    preview = mcp_server.app_preview_action(
        proposal_id="",
        action="update_repo_config",
        repo_path=str(repo),
        payload={
            "default_mode": "auto",
            "min_oracle_score": 0.85,
            "test_command": ["pytest", "-q", "-x"],
            "lint_command": ["ruff", "check", "."],
        },
    )
    assert "approval_id" in preview
    assert "+default_mode: auto" in preview["preview"]["detail"]

    confirm = mcp_server.app_confirm_action(preview["approval_id"], repo_path=str(repo))
    assert confirm["outcome"] == "ok"
    assert confirm["action"] == "update_repo_config"

    archived = list((repo / ".bcb" / "spec-history" / "old").glob("config*.yaml"))
    assert len(archived) == 1

    reloaded = spec.load_repo_config(cfg_path, repo_root=repo)
    assert reloaded.default_mode == "auto"
    assert reloaded.min_oracle_score == 0.85
    assert reloaded.test_command == ("pytest", "-q", "-x")
    assert reloaded.lint_command == ("ruff", "check", ".")
    assert reloaded.worker_overrides == {"bug-hunter": "semi"}
    assert reloaded.github_allow_member is True

    state = mcp_server.app_get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert state["repo_config"] == {
        "default_mode": "auto",
        "default_model": None,
        "default_thinking_effort": None,
        "min_oracle_score": 0.85,
        "test_command": ["pytest", "-q", "-x"],
        "lint_command": ["ruff", "check", "."],
        "model_tier_map": {},
        "handoff_mode": "full_file",
        "max_diff_loc_per_submit": 3000,
        "max_changed_files_per_submit": 50,
    }


def test_repo_config_rejects_bad_score_shell_string_unexpected_keys_and_secrets(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])

    bad_payloads = [
        {"default_mode": "turbo"},
        {"min_oracle_score": True},
        {"min_oracle_score": 0.49},
        {"min_oracle_score": 1.01},
        {"min_oracle_score": math.nan},
        {"min_oracle_score": math.inf},
        {"test_command": "pytest -q"},
        {"test_command": []},
        {"test_command": ["pytest;rm -rf /"]},
        {"test_command": ["pytest\n-q"]},
        {"lint_command": "ruff check ."},
        {"lint_command": ["ruff | cat"]},
        {"test_command": ["pytest", "ghp_" + "A1b2C3d4E5" * 3]},
        {"github_allow_member": True},
        {"api_key": "secret"},
    ]
    for bad in bad_payloads:
        res = actions.preview_action("", "update_repo_config", repo_path=repo, payload=bad)
        assert "error" in res, f"Expected error for {bad!r}"


def test_repo_config_toctou_and_symlink_guard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    cfg_path = repo / ".bcb" / "config.yaml"

    preview = actions.preview_action(
        "",
        "update_repo_config",
        repo_path=repo,
        payload={"default_mode": None, "min_oracle_score": 0.80},
    )
    assert "approval_id" in preview

    cfg_path.write_text(cfg_path.read_text(encoding="utf-8") + "\n# mutated\n", encoding="utf-8")
    toctou = actions.confirm_action(preview["approval_id"], repo_path=repo)
    assert toctou["outcome"] == "error"
    assert "TOCTOU" in toctou["detail"]

    # Symlinked config.yaml fails closed
    cfg_path.unlink()
    outside_cfg = tmp_path / "outside.yaml"
    outside_cfg.write_text("version: 1\n", encoding="utf-8")
    cfg_path.symlink_to(outside_cfg)
    sym_res = actions.preview_action("", "update_repo_config", repo_path=repo, payload={"min_oracle_score": 0.80})
    assert "error" in sym_res and "symlink" in sym_res["error"].lower()


# --- FR-P5C-02 & FR-P5C-06: Bundle Budget, DOM Safety, Polling/Motion, & v1.1.0 Parity ---


def test_ui_bundle_size_csp_dom_safety_and_reduced_motion() -> None:
    assert STATIC_DASHBOARD.is_file()
    raw = STATIC_DASHBOARD.read_bytes()
    assert len(raw) <= 491_520, f"dashboard.html exceeded 480 KiB soft cap: {len(raw)} B"
    assert len(raw) <= 512_000, f"dashboard.html exceeded 500 KiB hard cap: {len(raw)} B"

    html = STATIC_DASHBOARD.read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "localStorage", "sessionStorage", 'type="password"', "type='password'"):
        assert forbidden not in html, f"Forbidden token {forbidden!r} in dashboard.html"
    assert not re.search(r"\beval\s*\(", html)
    assert not re.search(r"\bfetch\s*\(", html)

    css = (UI_DIR / "src" / "styles.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in css

    app_ts = (UI_DIR / "src" / "app.ts").read_text(encoding="utf-8")
    assert "createElementNS" in app_ts
    assert "run_conflict_tagger: false" in app_ts
    assert "2500" in app_ts and "6000" in app_ts
    assert "document.hidden" in app_ts
    assert "upsert_bot" in app_ts
    assert "update_repo_config" in app_ts

    tc_proc = subprocess.run(
        ["npm", "--prefix", str(UI_DIR), "run", "typecheck"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert tc_proc.returncode == 0, f"npm typecheck failed: {tc_proc.stdout}\n{tc_proc.stderr}"

    chk_proc = subprocess.run(
        ["node", str(UI_DIR / "build.mjs"), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert chk_proc.returncode == 0, f"ui/build.mjs --check failed: {chk_proc.stdout}\n{chk_proc.stderr}"


def test_ui_fleet_polling_guard_and_ide_auto_switch_in_source() -> None:
    src_texts = "\n".join(p.read_text(encoding="utf-8") for p in sorted((UI_DIR / "src").rglob("*.ts")))
    assert 'type="password"' not in src_texts
    assert "visibilitychange" in src_texts
    assert "local_http" in src_texts
    assert "BCB_API_KEY" in src_texts


def test_v1_1_0_version_parity_uv_lock_and_docs_lint(capsys: pytest.CaptureFixture[str]) -> None:
    assert __version__ == "1.12.1"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.12.1"
    assert pyproject["project"]["dependencies"] == ["fastmcp>=2.12.0", "pyyaml>=6.0"]

    plugin_json = json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["version"] == "1.12.1"

    ui_pkg = json.loads((UI_DIR / "package.json").read_text(encoding="utf-8"))
    assert ui_pkg["version"] == "1.12.1"
    ui_lock = json.loads((UI_DIR / "package-lock.json").read_text(encoding="utf-8"))
    assert ui_lock["version"] == "1.12.1"

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.12.1"

    for doc_rel in (
        "README.md",
        "docs/ARCHITECTURE.md",
        "skills/better-call-bot/SKILL.md",
        "docs/specs/PHASE_5C_SPEC.md",
        "docs/specs/PHASE_5D_SIDECAR_WAKE_SPEC.md",
        "docs/specs/PHASE_6_V1_2_ROLLING_THREAD_SPEC.md",
        "docs/specs/PHASE_7_V1_3_PIXEL_WORKSHOP_SPEC.md",
        "docs/specs/README.md",
    ):
        doc_path = REPO_ROOT / doc_rel
        assert doc_path.is_file()
        validate_markdown_note(doc_path.read_text(encoding="utf-8"), field_name=doc_rel)


def test_corrupt_lease_entry_does_not_hide_live_leases_or_crash_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_sample_bot(repo, "bug-hunter", mode="semi")

    now_dt = datetime.now(timezone.utc)
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    stop_policy.record_ledger_run(
        ledger_path,
        "repo::bug-hunter",
        trigger_hash="th-live",
        tokens_used=0,
        status="ok",
        now=now_dt - timedelta(seconds=200),
    )
    stop_policy.record_bot_stage(
        ledger_path,
        "repo::bug-hunter",
        stage="running_tests",
        active_task_id="task-live",
        now=now_dt - timedelta(seconds=180),
    )

    leases_path = repo / ".bcb" / "leases.json"
    reg = locking.ProcessLeaseRegistry(leases_path)
    reg.acquire("live-lease", pid=os.getpid(), now=now_dt.timestamp() - 10)
    raw = json.loads(leases_path.read_text(encoding="utf-8"))
    raw["leases"]["aaa-corrupt"] = {"pid": 123, "acquired_at": None}
    raw["leases"]["aab-bad-type"] = "not-a-dict"
    leases_path.write_text(json.dumps(raw), encoding="utf-8")

    # 1. Corrupt entry must NOT hide the live lease in list_active() or get_dashboard_state()
    active = reg.list_active()
    assert len(active) == 1 and active[0].lease_id == "live-lease"

    state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False, now=now_dt)
    assert state["bots"][0]["stage"] == "running_tests"
    assert state["bots"][0]["active_task_id"] == "task-live"

    # 2. bcb status and bcb doctor must not crash on corrupt lease entries
    capsys.readouterr()
    assert cli.main(["status", "--repo", str(repo), "--json"]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert len(status_out["active_leases"]) == 1

    assert cli.main(["doctor", "--repo", str(repo)]) == 1
    doc_corrupt = json.loads(capsys.readouterr().out)
    assert any("leases.json error:" in item for item in doc_corrupt["issues"])

    # 3. reclaim_stale purges corrupt entries without touching live lease
    reg.reclaim_stale(now=now_dt.timestamp())
    assert [r.lease_id for r in reg.list_active()] == ["live-lease"]
    assert cli.main(["doctor", "--repo", str(repo)]) == 0
    capsys.readouterr()


def test_validate_backend_config_rejects_invalid_ports_and_control_chars(tmp_path: Path) -> None:
    from better_call_bot.workers import llm_bridge

    repo = tmp_path / "repo"
    _init_git_repo(repo)

    bad_endpoints = [
        "https://api.openai.com:99999/v1",
        "https://api.openai.com:0/v1",
        "https://api.openai.com:abc/v1",
        "https://api.openai.com/v1\nEvil: 1",
        "https://api.openai.com/v1\r\nX: 1",
        "https://api.openai.com/v1\t",
        "https://api.openai.com/v 1",
    ]
    for bad in bad_endpoints:
        with pytest.raises(spec.BotSpecError):
            spec.validate_backend_config("official_api", "auto", llm_endpoint=bad)
        res = actions.preview_action(
            "",
            "upsert_bot",
            repo_path=repo,
            payload={
                "name": "bot-ep",
                "role": "bug_hunter",
                "mode": "auto",
                "llm_backend": "official_api",
                "llm_endpoint": bad,
                "goal": "Fix.",
            },
        )
        assert "error" in res, f"Expected error for endpoint {bad!r}"
        with pytest.raises(llm_bridge.SecurityError):
            llm_bridge._resolve_pinned_ips(
                bad,
                require_scheme="https",
                policy="public",
                resolver=lambda *_a, **_kw: [],
            )


def test_ui_poll_epoch_guard_and_strict_score_parse_in_source() -> None:
    app_ts = (UI_DIR / "src" / "app.ts").read_text(encoding="utf-8")
    assert "pollSeq" in app_ts
    assert "loadSeq" in app_ts
    assert "seq !== pollSeq || !shouldPoll() || disposed" in app_ts
    assert "myLoadSeq !== loadSeq || disposed" in app_ts
    assert "Number(d.min_oracle_score.trim())" in app_ts
    assert "Number.parseFloat(d.min_oracle_score)" not in app_ts


def test_toggle_bot_and_fleet_sync_respect_manifest_enabled_false(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    _init_git_repo(repo)
    md = _write_sample_bot(repo, "bug-hunter", mode="semi")
    md.write_text(md.read_text(encoding="utf-8").replace("enabled: true", "enabled: false"), encoding="utf-8")

    # Even if bot-ledger.json records enabled: true (e.g. from stage telemetry), Fleet UI reports False.
    stop_policy.record_bot_stage(repo / ".bcb" / "bot-ledger.json", f"{repo.name}::bug-hunter", stage="idle")
    dash = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    bot_row = next(b for b in dash["bots"] if b["name"] == "bug-hunter")
    assert bot_row["enabled"] is False

    # Toggling enabled=True fails closed while manifest has enabled: false.
    res = mcp_server.app_toggle_bot(f"{repo.name}::bug-hunter", True, repo_path=str(repo))
    assert "error" in res
    assert "enabled: false" in res["error"]

    # Ledger remains safe and Fleet still reports disabled.
    dash_after = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    bot_row_after = next(b for b in dash_after["bots"] if b["name"] == "bug-hunter")
    assert bot_row_after["enabled"] is False


def test_ui_stale_filter_role_syncs_with_all_roles() -> None:
    app_ts = (UI_DIR / "src" / "app.ts").read_text(encoding="utf-8")
    assert "function effectiveFilterRole()" in app_ts
    assert "const filter = effectiveFilterRole();" in app_ts
    assert "s.uiState.filter_role = effectiveFilterRole();" in app_ts

