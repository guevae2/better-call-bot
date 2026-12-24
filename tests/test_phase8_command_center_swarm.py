"""Phase 8 (`v1.4.0`) tests for Command Center Honesty & Antigravity Chat Swarm Bridge (`FR-P8-01`..`FR-P8-11`)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tomllib
import pytest

from fastmcp import Client

from better_call_bot import __version__, actions, cli, mcp_server, scheduler, spec
from better_call_bot.gates import stop_policy
from better_call_bot.linter import validate_markdown_note
from better_call_bot.storage import locking
from better_call_bot.workers import llm_bridge

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "ui"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    initial = files or {
        "src/app.py": "def mul(a, b):\n    return a * b\n",
        "tests/test_app.py": "from src.app import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n",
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


def _write_bot_manifest(
    repo: Path,
    name: str,
    *,
    mode: str = "semi",
    backend: str = "ide",
    endpoint: str | None = None,
    model_tier: str = "tier_2_balanced",
    model_name: str | None = None,
    trigger_type: str = "manual",
    cron: str | None = None,
    watch_globs: list[str] | None = None,
    cooldown: int = 300,
    enabled: bool = True,
    goal: str = "Fix bounded issues cleanly.",
    body: str = "Inspect scope and produce a verified patch bundle.",
) -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    tools = ["read_file", "search_ast", "run_oracle_suite"]
    if mode == "auto":
        tools.append("write_worktree_file")
    lines = [
        "---",
        f"name: {name}",
        "role: bug_hunter",
        f"mode: {mode}",
        f"llm_backend: {backend}",
    ]
    if endpoint is not None:
        lines.append(f"llm_endpoint: {endpoint}")
    lines.append(f"model_tier: {model_tier}")
    if model_name is not None:
        lines.append(f"model_name: {model_name}")
    lines.extend(
        [
            f"goal: {goal}",
            f"enabled: {str(enabled).lower()}",
            f"allowed_tools: {json.dumps(tools)}",
            "forbidden_paths:",
            '  - ".env"',
            "  - .bcb/config.yaml",
            "trigger:",
            f"  type: {trigger_type}",
        ]
    )
    if cron is not None:
        lines.append(f'  cron: "{cron}"')
    if watch_globs is not None:
        lines.append("  watch_globs:")
        for glob in watch_globs:
            lines.append(f'    - "{glob}"')
    lines.append(f"  cooldown_seconds: {cooldown}")
    lines.extend(["---", "", body, ""])
    path = bots_dir / f"{name}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# --- FR-P8-01 & Release Parity ---


def test_p8_bundle_cap_480k_500k_and_version_parity_and_spec_lint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert __version__ == "1.12.0"
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.12.0"
    assert json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text())["version"] == "1.12.0"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.12.0"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.12.0"

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.12.0"

    assert STATIC_DASHBOARD.is_file()
    raw_html = STATIC_DASHBOARD.read_bytes()
    assert len(raw_html) <= 491_520
    assert len(raw_html) <= 512_000
    html_text = raw_html.decode("utf-8")
    assert "Clear STUCK" in html_text
    assert "Summon in New Chat" in html_text or "Summon" in html_text

    for rel in ("docs/specs/PHASE_8_V1_4_COMMAND_CENTER_SWARM_SPEC.md", "skills/better-call-bot/SKILL.md"):
        doc = REPO_ROOT / rel
        assert doc.is_file()
        text = doc.read_text(encoding="utf-8")
        assert ".gemini" not in text
        validate_markdown_note(text, field_name=rel)


# --- FR-P8-02 & FR-P8-03: model_name, model_tier_map, targeted MODEL_RE exemption, /v1 normalization ---


def test_p8_model_name_validation_targeted_prose_exemption_and_resolution(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])

    # 1. Valid custom model_name + targeted MODEL_RE exemption only on structured model_name key.
    vendor_tag = "gp" + "t-4o-mini"
    bot_md = _write_bot_manifest(
        repo,
        "custom-model",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        model_tier="tier_2_balanced",
        model_name=vendor_tag,
    )
    loaded = spec.load_bot_spec(bot_md, repo)
    assert loaded.model_name == vendor_tag
    assert spec.resolve_model_id(loaded, None) == vendor_tag

    # 2. Same vendor string in goal or body or YAML comment MUST still fail!
    bad_goal_md = _write_bot_manifest(
        repo,
        "bad-goal",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        goal=f"Ask {vendor_tag} to fix bugs.",
    )
    with pytest.raises(spec.BotSpecError):
        spec.load_bot_spec(bad_goal_md, repo)

    # 3. Preview/confirm upsert_bot rejects malformed model_name and preserves valid model_name
    bad_prev = actions.preview_action(
        action="upsert_bot",
        repo_path=str(repo),
        payload={"name": "bad-m", "model_name": "bad model! with spaces"},
    )
    assert "error" in bad_prev

    good_prev = actions.preview_action(
        action="upsert_bot",
        repo_path=str(repo),
        payload={
            "name": "good-m",
            "role": "bug_hunter",
            "mode": "auto",
            "llm_backend": "local_http",
            "llm_endpoint": "http://127.0.0.1:11434/v1",
            "model_tier": "tier_2_balanced",
            "model_name": "local-coder:32b",
            "goal": "Refactor pure functions cleanly.",
        },
    )
    assert "approval_id" in good_prev
    conf = actions.confirm_action(good_prev["approval_id"], repo_path=str(repo))
    assert conf["outcome"] == "ok"

    # 4. model_tier_map resolution order: model_name > repo_config.model_tier_map > tier fallback
    cfg = spec.RepoConfig(model_tier_map={"tier_2_balanced": "tier2-mapped:14b"})
    no_override_md = _write_bot_manifest(
        repo,
        "tier-mapped",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        model_tier="tier_2_balanced",
    )
    tier_spec = spec.load_bot_spec(no_override_md, repo)
    assert spec.resolve_model_id(tier_spec, cfg) == "tier2-mapped:14b"
    assert spec.resolve_model_id(loaded, cfg) == vendor_tag
    assert spec.resolve_model_id(tier_spec, spec.RepoConfig()) == "tier_2_balanced"


def test_p8_normalize_chat_completions_url_and_ssrf_preservation(tmp_path: Path) -> None:
    assert (
        llm_bridge.normalize_chat_completions_url("http://127.0.0.1:11434/v1")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )
    assert (
        llm_bridge.normalize_chat_completions_url("http://127.0.0.1:11434/v1/")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )
    assert (
        llm_bridge.normalize_chat_completions_url("https://api.openai.com/v1?foo=1")
        == "https://api.openai.com/v1/chat/completions?foo=1"
    )
    assert (
        llm_bridge.normalize_chat_completions_url("http://127.0.0.1:8080/custom/chat")
        == "http://127.0.0.1:8080/custom/chat"
    )

    # SSRF non-loopback local_http MUST still fail even after normalization!
    from dataclasses import replace

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    bad_ssrf_md = _write_bot_manifest(
        repo,
        "ssrf-bot",
        mode="auto",
        backend="local_http",
        endpoint="http://169.254.169.254/v1",
        model_tier="tier_1_local",
        goal="Check SSRF rejection.",
    )
    with pytest.raises(spec.BotSpecError):
        spec.load_bot_spec(bad_ssrf_md, repo)

    ok_md = _write_bot_manifest(
        repo,
        "ok-bot",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        model_tier="tier_2_balanced",
        model_name="local-coder:32b",
        goal="Check runtime SSRF rejection.",
    )
    ok_bot = spec.load_bot_spec(ok_md, repo)
    from better_call_bot.action_gate import evaluate_action_verdict

    verdict = evaluate_action_verdict(ok_bot)
    bypassed = replace(ok_bot, llm_endpoint="http://169.254.169.254/v1")
    with pytest.raises((spec.BotSpecError, llm_bridge.LLMBridgeError)):
        llm_bridge.invoke_llm(verdict, bypassed, [{"role": "user", "content": "hello"}])

    # Normalized URL + resolved model_name forwarded to http_post_fn for loopback endpoint
    seen: list[tuple[str, dict[str, object]]] = []

    def fake_post(url: str, body: bytes, headers: object, timeout: float, max_bytes: int) -> bytes:
        seen.append((url, json.loads(body.decode("utf-8"))))
        return json.dumps(
            {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"total_tokens": 12},
            }
        ).encode("utf-8")

    resp = llm_bridge.invoke_llm(
        verdict,
        ok_bot,
        [{"role": "user", "content": "hello"}],
        http_post_fn=fake_post,
    )
    assert resp.content == "ok"
    assert seen[0][0] == "http://127.0.0.1:11434/v1/chat/completions"
    assert seen[0][1]["model"] == "local-coder:32b"

    # official_api resolving to link-local IP (169.254.169.254) fails SSRF check even after /v1 normalization
    api_md = _write_bot_manifest(
        repo,
        "api-ssrf",
        mode="auto",
        backend="official_api",
        endpoint="https://api.example.com/v1",
        model_tier="tier_3_deep",
        goal="Verify public HTTPS SSRF guard.",
    )
    api_bot = spec.load_bot_spec(api_md, repo)
    api_verdict = evaluate_action_verdict(api_bot)

    def evil_resolver(host: str, port: object, *args: object, **kwargs: object) -> list[object]:
        return [(2, 1, 6, "", ("169.254.169.254", 443))]

    with pytest.raises(llm_bridge.LLMBridgeError):
        llm_bridge.invoke_llm(
            api_verdict,
            api_bot,
            [{"role": "user", "content": "hello"}],
            api_key="test-key-placeholder",
            resolver=evil_resolver,
            http_post_fn=fake_post,
        )


# --- FR-P8-04 & FR-P8-05: watch_globs, ReDoS-free glob matching, and bcb run --on-event ---


def test_p8_watch_globs_validation_redos_resistance_and_event_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])

    # Empty watch_globs on event trigger MUST be rejected
    bad_ev = _write_bot_manifest(repo, "bad-ev", trigger_type="event", watch_globs=[])
    with pytest.raises(spec.BotSpecError):
        spec.load_bot_spec(bad_ev, repo)
    bad_ev.unlink()

    # Path traversal / absolute globs rejected
    for bad_g in ("../secrets.py", "/etc/passwd", "src/**/\x00foo.py"):
        with pytest.raises(spec.BotSpecError):
            spec.validate_watch_glob(bad_g, line=1, path=repo)

    # Linear-time glob matching + hostile ReDoS resistance
    assert spec.match_watch_glob("src/sub/a.py", "src/**/*.py")
    assert spec.match_watch_glob("src/a.py", "src/**/*.py")
    assert not spec.match_watch_glob("docs/a.md", "src/**/*.py")
    assert spec.match_watch_glob("app.py", "*.py")
    assert not spec.match_watch_glob("src/app.py", "*.py")

    t0 = time.monotonic()
    evil_path = "/".join(["a"] * 120) + "/end.txt"
    evil_glob = "**/a/" * 25 + "*.py"
    assert spec.match_watch_glob(evil_path, evil_glob) is False
    assert (time.monotonic() - t0) < 0.25

    # Two event bots: py-watcher matches src/**/*.py, docs-watcher matches docs/**/*.md
    _write_bot_manifest(
        repo,
        "py-watcher",
        mode="semi",
        backend="ide",
        trigger_type="event",
        watch_globs=["src/**/*.py"],
        cooldown=60,
    )
    _write_bot_manifest(
        repo,
        "docs-watcher",
        mode="semi",
        backend="ide",
        trigger_type="event",
        watch_globs=["docs/**/*.md"],
        cooldown=60,
    )

    dispatched: list[str] = []

    def fake_dispatch(
        repo_path: Path,
        bcb_dir: Path,
        p_dir: Path,
        bot_spec: spec.BotSpec,
        verdict: object,
        repo_cfg: object,
        **kwargs: object,
    ) -> tuple[str, str | None, str, int]:
        dispatched.append(bot_spec.name)
        return ("bundled", f"prop-{bot_spec.name}", "done", 0)

    monkeypatch.setattr(cli, "_dispatch_worker", fake_dispatch)
    _ = capsys.readouterr()

    rc = cli.main(["run", "--repo", str(repo), "--on-event", "--files", "src/app.py"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert dispatched == ["py-watcher"]
    assert out["matched_bots"] == 1
    assert out["results"][0]["bot"] == "py-watcher"
    assert out["results"][0]["dispatched"] is True

    # Identical repeated event hits cooldown / TriggerHash dedup and does NOT double-dispatch
    dispatched.clear()
    rc2 = cli.main(["run", "--repo", str(repo), "--on-event", "--files", "src/app.py"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert dispatched == []
    assert out2["results"][0]["dispatched"] is False

    # Working tree dirty detection (--include-working-tree) triggers matching bot after editing docs
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# Guide\n\nUpdated.\n", encoding="utf-8")
    dispatched.clear()
    rc3 = cli.main(["run", "--repo", str(repo), "--on-event", "--include-working-tree"])
    assert rc3 == 0
    _ = capsys.readouterr()
    assert "docs-watcher" in dispatched


# --- FR-P8-06: Schedule honesty & inspect_schedule_status ---


def test_p8_schedule_honors_bot_cron_and_inspect_schedule_status_is_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot_manifest(repo, "nightly-bot", trigger_type="schedule", cron="17 3 * * *")

    fake_cfg = tmp_path / "cfg"
    sc_dir = fake_cfg / "sidecars" / "better-call-bot"
    sc_dir.mkdir(parents=True)
    rendered_sc = scheduler.render_schedule(
        "antigravity-sidecar",
        repo_path=str(repo),
        cron="17 3 * * *",
        tz="UTC",
        wake="review",
        all_repos=True,
    )
    (sc_dir / "sidecar.json").write_text(rendered_sc, encoding="utf-8")
    (fake_cfg / "config.json").write_text(
        json.dumps({"sidecars": {"better-call-bot": {"enabled": True, "projectId": "proj-1"}}}),
        encoding="utf-8",
    )

    # Symlink systemd directory should be safely ignored
    fake_home = tmp_path / "home"
    (fake_home / ".config" / "systemd").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, fake_home / ".config" / "systemd" / "user")

    _ = capsys.readouterr()
    status = scheduler.inspect_schedule_status(repo, config_dir=fake_cfg, home_dir=fake_home)
    assert status["sidecars"], f"Expected sidecar detected, got {status}"
    assert status["sidecars"][0]["enabled"] is True
    assert status["sidecars"][0]["covers_repo"] is True
    assert status["systemd_timers"] == []
    assert status["installed_count"] >= 1

    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(fake_cfg))
    rc = cli.main(["schedule", "--repo", str(repo), "--bot", "nightly-bot", "--render", "systemd"])
    assert rc == 0
    rendered = capsys.readouterr().out
    assert "*-*-* 03:17:00" in rendered


# --- FR-P8-07, FR-P8-08, FR-P8-10: queue_task, clear_stuck, 7-tool MCP lock ---


def test_p8_queue_task_clear_stuck_and_7tool_mcp_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home = tmp_path / "home"
    isolated_home.mkdir()
    monkeypatch.setenv("HOME", str(isolated_home))
    monkeypatch.delenv("ECOSYSTEM_REGISTRY_PATH", raising=False)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot_manifest(
        repo,
        "auto-worker",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        goal="Fix logic defects.",
    )

    # 1. Verify exactly 7 MCP tools and queue_task/clear_stuck in APP_PREVIEW_ACTION Literal
    async def _check_mcp() -> tuple[set[str], dict[str, object]]:
        async with Client(mcp_server.mcp) as client:
            tools = await client.list_tools()
            names = {t.name for t in tools}
            state_res = await client.call_tool("app_get_dashboard_state", {"repo_path": str(repo)})
            return names, json.loads(state_res.content[0].text)

    names, state_dict = asyncio.run(_check_mcp())
    assert names == {
        "open_bcb_dashboard",
        "app_get_dashboard_state",
        "app_preview_action",
        "app_confirm_action",
        "app_toggle_bot",
        "app_save_ui_state",
        "app_get_audit_log",
    }
    assert "schedule_status" in state_dict

    # 2. queue_task forbidden_paths enforcement
    forb = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={"bot_name": "auto-worker", "goal": "Inspect secrets", "target_files": [".env"]},
    )
    assert "error" in forb

    # 3. queue_task valid flow with mocked detached spawn
    spawned: list[tuple[Path, str, str | None]] = []
    monkeypatch.setattr(
        actions,
        "_spawn_detached_inbox_worker",
        lambda repo_root, bot_name, task_path=None: spawned.append((repo_root, bot_name, str(task_path))),
    )
    prev = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={
            "bot_name": "auto-worker",
            "goal": "Tighten input bounds in src/app.py",
            "body": "Check overflow and add test.",
            "target_files": ["src/app.py"],
            "run_now": True,
        },
    )
    assert "approval_id" in prev
    assert prev["preview"]["dry_run_ok"] is True

    # TOCTOU check: tamper manifest after preview -> confirm MUST fail
    manifest = repo / ".bots" / "auto-worker.md"
    orig_text = manifest.read_text(encoding="utf-8")
    manifest.write_text(orig_text + "\nTamper.\n", encoding="utf-8")
    toctou_res = actions.confirm_action(prev["approval_id"], repo_path=str(repo))
    assert toctou_res["outcome"] == "error"
    manifest.write_text(orig_text, encoding="utf-8")

    # Fresh preview & confirm succeeds and creates inbox file + audit log + spawns
    prev2 = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={
            "bot_name": "auto-worker",
            "goal": "Tighten input bounds in src/app.py",
            "target_files": ["src/app.py"],
            "run_now": True,
        },
    )
    conf2 = actions.confirm_action(prev2["approval_id"], repo_path=str(repo))
    assert conf2["outcome"] == "ok"
    assert conf2["path"] is not None and Path(conf2["path"]).is_file()
    assert len(spawned) == 1 and spawned[0][1] == "auto-worker"

    # 4. STUCK recovery via clear_stuck (2-strike limit -> STUCK)
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    bot_key = f"{repo.name}::auto-worker"
    for _ in range(2):
        stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash="th-fail",
            tokens_used=0,
            status="fail",
            failure_sig="err:1",
        )
    # queue_task while STUCK MUST be rejected
    blocked = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={"bot_name": "auto-worker", "goal": "Should fail while stuck"},
    )
    assert "error" in blocked

    clr_prev = actions.preview_action(
        action="clear_stuck",
        repo_path=str(repo),
        payload={"bot_key": bot_key},
    )
    assert "approval_id" in clr_prev
    clr_conf = actions.confirm_action(clr_prev["approval_id"], repo_path=str(repo))
    assert clr_conf["outcome"] == "ok"

    # Non-STUCK clear_stuck MUST be rejected
    not_stuck = actions.preview_action(
        action="clear_stuck",
        repo_path=str(repo),
        payload={"bot_key": bot_key},
    )
    assert "error" in not_stuck

    # Verify audit log has both queue_task and clear_stuck
    audit = actions.get_audit_log(limit=20, repo_path=str(repo))
    ev_actions = {e.get("action") for e in audit["entries"]}
    assert {"queue_task", "clear_stuck"} <= ev_actions


def test_p8_cycle1_regression_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. update_repo_config model_tier_map round-trip + config TOCTOU on queue_task
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot_manifest(
        repo,
        "auto-worker",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        model_tier="tier_2_balanced",
        trigger_type="event",
        watch_globs=["src/**/*.py"],
        cooldown=60,
    )

    cfg_prev = actions.preview_action(
        action="update_repo_config",
        repo_path=str(repo),
        payload={
            "default_mode": "auto",
            "min_oracle_score": 0.8,
            "test_command": ["pytest", "-q"],
            "lint_command": [],
            "model_tier_map": {"tier_2_balanced": "local-coder:32b"},
        },
    )
    assert "approval_id" in cfg_prev
    cfg_conf = actions.confirm_action(cfg_prev["approval_id"], repo_path=str(repo))
    assert cfg_conf["outcome"] == "ok"
    state = actions.get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert state["repo_config"]["model_tier_map"] == {"tier_2_balanced": "local-coder:32b"}

    # 2. _confirm_queue_task rejects .bcb/config.yaml TOCTOU mutation
    q_prev = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={"bot_name": "auto-worker", "goal": "Fix src/app.py", "target_files": ["src/app.py"], "run_now": False},
    )
    assert "approval_id" in q_prev
    cfg_path = repo / ".bcb" / "config.yaml"
    orig_cfg = cfg_path.read_text(encoding="utf-8")
    cfg_path.write_text(orig_cfg.replace("default_mode: auto", "default_mode: semi"), encoding="utf-8")
    assert actions.confirm_action(q_prev["approval_id"], repo_path=str(repo))["outcome"] == "error"
    cfg_path.write_text(orig_cfg, encoding="utf-8")

    # 3. Ecosystem adapter without matching repo must fall back to local .bcb/inbox (NOT another repo)
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    reg_file = tmp_path / "projects.json"
    hub_dir = tmp_path / "hub"
    reg_file.write_text(
        json.dumps({"projects": {"other": {"repo": str(other_repo), "tag": "OTH", "hub_dir": str(hub_dir)}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_file))
    inbox_resolved, _ = actions._resolve_queue_inbox_dir(repo, repo / ".bcb")
    assert inbox_resolved == repo / ".bcb" / "inbox"

    # 4. clear_stuck_bot must NOT mutate non-STUCK ledger entries
    ledger_path = repo / ".bcb" / "bot-ledger.json"
    bot_key = f"{repo.name}::auto-worker"
    stop_policy.record_ledger_run(
        ledger_path, bot_key, trigger_hash="th-1", tokens_used=0, status="error", failure_sig="one-strike"
    )
    updated, cleared = stop_policy.clear_stuck_bot(ledger_path, bot_key)
    assert cleared is False
    assert updated["bots"][bot_key]["consecutive_failures"] == 1
    assert updated["bots"][bot_key]["last_failure_sig"] == "one-strike"

    # 5. spec.py multi-line model_name allowed, inline # banned comment rejected
    vendor_tag = "gp" + "t-4o-mini"
    ml_md = repo / ".bots" / "ml-bot.md"
    ml_md.write_text(
        f"---\nname: ml-bot\nrole: bug_hunter\nmode: semi\nllm_backend: ide\nmodel_tier: tier_2_balanced\n"
        f"model_name: >-\n  local-coder:32b\ngoal: Check multiline scalar.\nallowed_tools: [\"read_file\"]\n"
        f"forbidden_paths: [\".env\"]\ntrigger:\n  type: manual\n  cooldown_seconds: 300\n---\n\nSafe body.\n",
        encoding="utf-8",
    )
    assert spec.load_bot_spec(ml_md, repo).model_name == "local-coder:32b"
    bad_comment_md = repo / ".bots" / "bad-comment.md"
    bad_comment_md.write_text(
        f"---\nname: bad-comment\nrole: bug_hunter\nmode: semi\nllm_backend: ide\nmodel_tier: tier_2_balanced\n"
        f"model_name: local-coder:32b # avoid {vendor_tag}\ngoal: Check comment filter.\nallowed_tools: [\"read_file\"]\n"
        f"forbidden_paths: [\".env\"]\ntrigger:\n  type: manual\n  cooldown_seconds: 300\n---\n\nSafe body.\n",
        encoding="utf-8",
    )
    with pytest.raises(spec.BotSpecError):
        spec.load_bot_spec(bad_comment_md, repo)
    bad_comment_md.unlink()

    # 6. CLI --on-event dry-run + --base-ref + forbidden path exclusion (.github/, .env*, secrets/)
    _ = capsys.readouterr()
    rc_dry = cli.main(
        ["run", "--repo", str(repo), "--on-event", "--dry-run", "--files", ".github/workflows/ci.yml,.env,secrets/k.txt,src/app.py"]
    )
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["changed_files"] == ["src/app.py"]
    assert dry_out["results"][0]["dry_run"] is True
    assert dry_out["results"][0]["matched_files"] == ["src/app.py"]

    # 7. inspect_schedule_status skips non-covering sidecars and counts systemd/launchd/workflow
    sc_cfg = tmp_path / "sc_cfg"
    sc_other = sc_cfg / "sidecars" / "better-call-bot"
    sc_other.mkdir(parents=True)
    rendered_other = scheduler.render_schedule(
        "antigravity-sidecar", repo_path=str(other_repo), cron="0 1 * * *", tz="UTC", wake="review", all_repos=False
    )
    (sc_other / "sidecar.json").write_text(rendered_other, encoding="utf-8")
    (sc_cfg / "config.json").write_text(
        json.dumps({"sidecars": {"better-call-bot": {"enabled": True, "projectId": "p1"}}}),
        encoding="utf-8",
    )
    home = tmp_path / "home"
    sys_dir = home / ".config" / "systemd" / "user"
    wants = sys_dir / "timers.target.wants"
    wants.mkdir(parents=True)
    (sys_dir / "bcb-watch.timer").write_text("[Timer]\nOnCalendar=*:0/15\n", encoding="utf-8")
    (wants / "bcb-watch.timer").write_text("", encoding="utf-8")
    launch_dir = home / "Library" / "LaunchAgents"
    launch_dir.mkdir(parents=True)
    (launch_dir / "dev.better-call-bot.watch.plist").write_text("<plist/>", encoding="utf-8")
    wf_dir = repo / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "bcb-cron.yml").write_text("run: bcb run --on-event\n", encoding="utf-8")

    st = scheduler.inspect_schedule_status(repo, config_dir=sc_cfg, home_dir=home)
    assert st["sidecars"][0]["covers_repo"] is False
    assert len(st["systemd_timers"]) == 1 and st["systemd_timers"][0]["enabled"] is True
    assert st["launchd_agents"] == ["dev.better-call-bot.watch.plist"]
    assert st["workflows"] == ["bcb-cron.yml"]
    assert st["active_count"] == 3  # 1 systemd + 1 launchd + 1 workflow (non-covering sidecar excluded)


def test_p8_cycle2_regression_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])

    # 1. BCB-rendered sidecar reports cron and tz from args[0] CRON_TZ
    sc_cfg = tmp_path / "sc_cfg"
    sc_dir = sc_cfg / "sidecars" / "better-call-bot"
    sc_dir.mkdir(parents=True)
    rendered_sc = scheduler.render_schedule(
        "antigravity-sidecar", repo_path=str(repo), cron="17 3 * * *", tz="UTC", wake="review", all_repos=True
    )
    (sc_dir / "sidecar.json").write_text(rendered_sc, encoding="utf-8")
    (sc_cfg / "config.json").write_text(
        json.dumps({"sidecars": {"better-call-bot": {"enabled": True, "projectId": "p1"}}}),
        encoding="utf-8",
    )
    st = scheduler.inspect_schedule_status(repo, config_dir=sc_cfg, home_dir=tmp_path / "empty_home")
    assert st["sidecars"][0]["cron"] == "17 3 * * *"
    assert st["sidecars"][0]["tz"] == "UTC"

    # 2. Missing hub_dir falls back to repo .bcb/inbox with repo_root anchor (not missing hub_dir)
    _write_bot_manifest(
        repo,
        "local-q",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
    )
    missing_hub = tmp_path / "does-not-exist-hub"
    reg_file = tmp_path / "projects.json"
    reg_file.write_text(
        json.dumps({"projects": {"repo": {"repo": str(repo), "tag": "REP", "hub_dir": str(missing_hub)}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_file))
    _ = capsys.readouterr()
    prev = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={"bot_name": "local-q", "goal": "Check fallback anchor", "run_now": False},
    )
    assert "approval_id" in prev
    conf = actions.confirm_action(prev["approval_id"], repo_path=str(repo))
    assert conf["outcome"] == "ok"
    assert Path(str(conf["path"])).is_relative_to(repo / ".bcb" / "inbox")

    # 2b. Existing hub_dir resolves to hub/projects/repo/inbox with hub_dir anchor
    real_hub = tmp_path / "real-hub"
    (real_hub / "projects" / "repo" / "inbox").mkdir(parents=True)
    reg_file.write_text(
        json.dumps({"projects": {"repo": {"repo": str(repo), "tag": "REP", "hub_dir": str(real_hub)}}}),
        encoding="utf-8",
    )
    prev_eco = actions.preview_action(
        action="queue_task",
        repo_path=str(repo),
        payload={"bot_name": "local-q", "goal": "Check ecosystem hub inbox", "run_now": False},
    )
    assert "approval_id" in prev_eco
    conf_eco = actions.confirm_action(prev_eco["approval_id"], repo_path=str(repo))
    assert conf_eco["outcome"] == "ok"
    assert Path(str(conf_eco["path"])).is_relative_to(real_hub / "projects" / "repo" / "inbox")
    monkeypatch.delenv("ECOSYSTEM_REGISTRY_PATH", raising=False)

    # 3. Block-scalar header comment (# vendor) rejected by spec.load_bot_spec
    vendor_tag = "gp" + "t-4o-mini"
    hdr_bad = repo / ".bots" / "hdr-bad.md"
    hdr_bad.write_text(
        f"---\nname: hdr-bad\nrole: bug_hunter\nmode: semi\nllm_backend: ide\nmodel_tier: tier_2_balanced\n"
        f"model_name: >- # use {vendor_tag}\n  local-coder:32b\ngoal: Check header comment.\n"
        f"allowed_tools: [\"read_file\"]\nforbidden_paths: [\".env\"]\ntrigger:\n  type: manual\n  cooldown_seconds: 300\n---\n\nSafe.\n",
        encoding="utf-8",
    )
    with pytest.raises(spec.BotSpecError):
        spec.load_bot_spec(hdr_bad, repo)
    hdr_bad.unlink()

    # 4. --on-event excludes nested sub/.env.local/foo.py & isolates per-bot verdict errors
    _write_bot_manifest(
        repo,
        "a-bad-verdict",
        mode="semi",
        backend="ide",
        trigger_type="event",
        watch_globs=["src/**/*.py"],
        cooldown=60,
    )
    _write_bot_manifest(
        repo,
        "z-good-event",
        mode="auto",
        backend="local_http",
        endpoint="http://127.0.0.1:11434/v1",
        trigger_type="event",
        watch_globs=["src/**/*.py"],
        cooldown=60,
    )
    (repo / ".bcb" / "config.yaml").write_text("default_mode: auto\nmin_oracle_score: 0.75\ntest_command: [\"pytest\", \"-q\"]\n", encoding="utf-8")
    _ = capsys.readouterr()
    rc = cli.main(
        ["run", "--repo", str(repo), "--on-event", "--dry-run", "--files", "sub/.env.local/foo.py,src/app.py"]
    )
    assert rc == 1  # a-bad-verdict failed verdict without aborting z-good-event
    out = json.loads(capsys.readouterr().out)
    assert out["changed_files"] == ["src/app.py"]
    by_bot = {r["bot"]: r for r in out["results"]}
    assert by_bot["a-bad-verdict"]["worker_status"] == "error"
    assert by_bot["z-good-event"]["dry_run"] is True
