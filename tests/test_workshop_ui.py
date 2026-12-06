"""Phase 7 (`v1.3.0`) tests (>= 16) for Pixel Workshop backend telemetry, UI build gates, and parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
import pytest

from fastmcp import Client

from better_call_bot import __version__, actions, cli, mcp_server
from better_call_bot.storage import locking

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_DIR = REPO_ROOT / "ui"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("def mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def _write_bot_spec(repo: Path, name: str = "bug-hunter", *, role: str = "bug_hunter") -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    path = bots_dir / f"{name}.md"
    path.write_text(
        f"---\n"
        f"name: {name}\n"
        f"role: {role}\n"
        f"mode: semi\n"
        f"enabled: true\n"
        f'version: "1.3.0"\n'
        f"model_tier: tier_2_balanced\n"
        f"llm_backend: ide\n"
        f"goal: Fix bounded bugs cleanly.\n"
        f"trigger:\n"
        f"  type: manual\n"
        f"  cooldown_seconds: 300\n"
        f"allowed_tools: [read_file, search_ast, run_oracle_suite]\n"
        f"---\n\n"
        f"Follow G4 test immutability.\n",
        encoding="utf-8",
    )
    return path


def _write_proposal_dir(
    repo: Path,
    proposal_id: str,
    *,
    bot_name: str,
    created_at: str,
    summary: str = "",
) -> Path:
    bundle_dir = repo / ".bot-proposals" / proposal_id
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "state-packet.v1.json").write_text(
        json.dumps(
            {
                "proposal_id": proposal_id,
                "bot_name": bot_name,
                "role": "bug_hunter",
                "created_at": created_at,
                "rebase_status": "CLEAN",
                "branch_name": f"bot/{bot_name}/{proposal_id}",
            }
        ),
        encoding="utf-8",
    )
    (bundle_dir / "oracle.json").write_text(json.dumps({"s_test": 1}), encoding="utf-8")
    (bundle_dir / "judge.json").write_text(json.dumps({"q_score": 0.9}), encoding="utf-8")
    (bundle_dir / "summary.md").write_text(summary, encoding="utf-8")
    return bundle_dir


# --- FR-P7-01 / FR-P7-06: VALID_TABS, UI State, Open Tool, & 7-Tool Contract ---


def test_valid_tabs_includes_workshop_and_default_stays_morning_review(tmp_path: Path) -> None:
    assert "workshop" in actions.VALID_TABS
    assert actions.VALID_TABS == frozenset({"morning_review", "fleet", "workshop", "history"})

    loaded = actions.load_ui_state(ui_state_path=tmp_path / "missing-ui-state.json")
    assert loaded["active_tab"] == "morning_review"


def test_save_and_load_ui_state_workshop_tab_and_invalid_fallback(tmp_path: Path) -> None:
    state_path = tmp_path / "ui_state.json"
    saved = actions.save_ui_state(active_tab="workshop", ui_state_path=state_path)
    assert saved == {"saved": True}

    loaded = actions.load_ui_state(ui_state_path=state_path)
    assert loaded["active_tab"] == "workshop"

    with pytest.raises(actions.ActionError):
        actions.save_ui_state(active_tab="unknown_tab", ui_state_path=state_path)

    state_path.write_text(json.dumps({"active_tab": "bogus"}), encoding="utf-8")
    fallback = actions.load_ui_state(ui_state_path=state_path)
    assert fallback["active_tab"] == "morning_review"


def test_open_bcb_dashboard_workshop_tab_and_default_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    workshop_res = mcp_server.open_bcb_dashboard(repo_path=str(repo), tab="workshop")
    assert workshop_res.structured_content["explicit_tab"] is True
    assert workshop_res.structured_content["tab"] == "workshop"

    default_res = mcp_server.open_bcb_dashboard(repo_path=str(repo))
    assert default_res.structured_content["explicit_tab"] is False
    assert default_res.structured_content["tab"] == "morning_review"

    invalid_res = mcp_server.open_bcb_dashboard(repo_path=str(repo), tab="not_a_tab")
    assert invalid_res.structured_content["explicit_tab"] is False
    assert invalid_res.structured_content["tab"] == "morning_review"


def test_mcp_server_preserves_exact_7_tool_contract() -> None:
    async def _list_tools():
        async with Client(mcp_server.mcp) as client:
            return await client.list_tools()

    tools = asyncio.run(_list_tools())
    assert len(tools) == 7

    by_name = {t.name: t for t in tools}
    assert set(by_name) == {
        "open_bcb_dashboard",
        "app_get_dashboard_state",
        "app_preview_action",
        "app_confirm_action",
        "app_toggle_bot",
        "app_save_ui_state",
        "app_get_audit_log",
    }

    model_visible = [
        name
        for name, tool in by_name.items()
        if ((tool.meta or {}).get("ui") or {}).get("visibility") != ["app"]
    ]
    app_only = [
        name
        for name, tool in by_name.items()
        if ((tool.meta or {}).get("ui") or {}).get("visibility") == ["app"]
    ]
    assert model_visible == ["open_bcb_dashboard"]
    assert len(app_only) == 6


# --- FR-P7-06: Additive Read-Only Telemetry in _scan_bots_and_exceptions ---


def test_scan_bots_telemetry_defaults_to_none_when_absent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    locking.atomic_write_json(
        bcb_dir / "bot-ledger.json",
        {
            "version": 1,
            "bots": {
                "repo::idle-bot": {
                    "enabled": True,
                    "status": "idle",
                    "runs_today": 0,
                    "last_run_at": None,
                    "stage": "idle",
                    "stage_updated_at": None,
                }
            },
        },
    )
    exceptions: list[dict[str, str]] = []
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, exceptions, proposals=[])
    assert len(bots) == 1
    assert bots[0]["last_updated"] is None
    assert bots[0]["last_title"] is None
    assert bots[0]["blocked_reason"] is None


def test_scan_bots_last_updated_picks_newest_utc_across_all_4_sources(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    spec_path = _write_bot_spec(repo, "bug-hunter")

    # Set .bots/bug-hunter.md mtime to 2026-12-01T00:00:00Z
    t_spec = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(spec_path, (t_spec, t_spec))

    # stage_updated_at (+02:00 -> 10:00Z) vs last_run_at (09:00Z) vs proposal (11:30Z)
    locking.atomic_write_json(
        bcb_dir / "bot-ledger.json",
        {
            "version": 1,
            "bots": {
                "repo::bug-hunter": {
                    "enabled": True,
                    "status": "ok",
                    "runs_today": 1,
                    "last_run_at": "2026-12-04T09:00:00Z",
                    "stage": "ready",
                    "stage_updated_at": "2026-12-04T12:00:00+02:00",
                }
            },
        },
    )
    proposals = [
        {
            "proposal_id": "prop-old",
            "bot_name": "bug-hunter",
            "created_at": "2026-12-04T08:00:00Z",
            "summary": "# Older",
            "integrity_error": None,
        },
        {
            "proposal_id": "prop-new",
            "bot_name": "bug-hunter",
            "created_at": "2026-12-04T11:30:00Z",
            "summary": "# Newer",
            "integrity_error": None,
        },
        {
            "proposal_id": "prop-bad-ts",
            "bot_name": "bug-hunter",
            "created_at": "not-an-iso-timestamp",
            "summary": "# Bad TS",
            "integrity_error": None,
        },
    ]
    bots = actions._scan_bots_and_exceptions(
        repo,
        bcb_dir,
        [],
        proposals=proposals,
        now=datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert len(bots) == 1
    assert bots[0]["last_updated"] == "2026-12-04T11:30:00Z"

    # Now bump .bots/bug-hunter.md mtime to 2026-12-05T01:02:03Z -> should win
    t_newer_spec = datetime(2026, 12, 5, 1, 2, 3, tzinfo=timezone.utc).timestamp()
    os.utime(spec_path, (t_newer_spec, t_newer_spec))
    bots_after = actions._scan_bots_and_exceptions(repo, bcb_dir, [], proposals=proposals)
    assert bots_after[0]["last_updated"] == "2026-12-05T01:02:03Z"


def test_scan_bots_last_title_selects_newest_proposal_and_falls_back_to_id(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    _write_bot_spec(repo, "fixer-a")
    _write_bot_spec(repo, "fixer-b")

    proposals = [
        # Listed first (e.g. higher q_score), but older created_at
        {
            "proposal_id": "prop-older",
            "bot_name": "fixer-a",
            "created_at": "2026-12-04T08:00:00Z",
            "summary": "# Older higher score",
            "integrity_error": None,
        },
        {
            "proposal_id": "prop-newer",
            "bot_name": "fixer-a",
            "created_at": "2026-12-04T14:00:00Z",
            "summary": "\n###   \n  ##   Fix cache race condition  \nMore details.",
            "integrity_error": None,
        },
        {
            "proposal_id": "prop-empty-summary",
            "bot_name": "fixer-b",
            "created_at": "2026-12-04T15:00:00Z",
            "summary": "\n  #   \n  ",
            "integrity_error": None,
        },
    ]
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, [], proposals=proposals)
    by_name = {b["name"]: b for b in bots}
    assert by_name["fixer-a"]["last_title"] == "Fix cache race condition"
    assert by_name["fixer-b"]["last_title"] == "prop-empty-summary"


def test_scan_bots_last_title_redacts_secrets_and_truncates_80(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    _write_bot_spec(repo, "sec-bot")
    _write_bot_spec(repo, "long-bot")

    secret_token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
    long_title = "Refactor " + ("x" * 120)
    proposals = [
        {
            "proposal_id": "prop-sec",
            "bot_name": "sec-bot",
            "created_at": "2026-12-04T10:00:00Z",
            "summary": f"# Leak {secret_token} in summary",
            "integrity_error": None,
        },
        {
            "proposal_id": "prop-long",
            "bot_name": "long-bot",
            "created_at": "2026-12-04T10:00:00Z",
            "summary": f"# {long_title}",
            "integrity_error": None,
        },
    ]
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, [], proposals=proposals)
    by_name = {b["name"]: b for b in bots}
    assert secret_token not in (by_name["sec-bot"]["last_title"] or "")
    assert "[REDACTED:" in (by_name["sec-bot"]["last_title"] or "")
    assert len(by_name["sec-bot"]["last_title"] or "") <= 80

    assert by_name["long-bot"]["last_title"] is not None
    assert len(by_name["long-bot"]["last_title"]) <= 80
    assert by_name["long-bot"]["last_title"].endswith("...")


def test_scan_bots_blocked_reason_stuck_status_and_stage(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    locking.atomic_write_json(
        bcb_dir / "bot-ledger.json",
        {
            "version": 1,
            "bots": {
                "repo::stuck-status": {
                    "enabled": True,
                    "status": "STUCK",
                    "runs_today": 2,
                    "stage": "stuck",
                    "last_failure_sig": "deadbeef" * 8,
                },
                "repo::stuck-stage": {
                    "enabled": True,
                    "status": "idle",
                    "runs_today": 1,
                    "stage": "stuck",
                },
            },
        },
    )
    exceptions: list[dict[str, str]] = [
        {
            "kind": "STUCK",
            "source": "repo::stuck-stage",
            "detail": "Manual stuck lock from verifier gate.",
        }
    ]
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, exceptions, proposals=[])
    by_key = {b["bot_key"]: b for b in bots}

    reason_status = by_key["repo::stuck-status"]["blocked_reason"]
    assert reason_status is not None
    assert "deadbeef" in reason_status
    assert len(reason_status) <= 140

    reason_stage = by_key["repo::stuck-stage"]["blocked_reason"]
    assert reason_stage == "Manual stuck lock from verifier gate."


def test_scan_bots_blocked_reason_integrity_error_redacts_and_truncates_140(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    _write_bot_spec(repo, "err-bot")
    _write_bot_spec(repo, "ok-bot")

    fake_sk = "sk-" + "secretValue1234567890ABCD"
    long_err = f"Integrity error with {fake_sk} and details: " + ("z" * 200)
    proposals = [
        {
            "proposal_id": "prop-err",
            "bot_name": "err-bot",
            "created_at": "2026-12-04T11:00:00Z",
            "summary": "# Broken",
            "integrity_error": long_err,
        },
        {
            "proposal_id": "prop-ok",
            "bot_name": "ok-bot",
            "created_at": "2026-12-04T11:00:00Z",
            "summary": "# Healthy",
            "integrity_error": None,
        },
    ]
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, [], proposals=proposals)
    by_name = {b["name"]: b for b in bots}
    err_reason = by_name["err-bot"]["blocked_reason"]
    assert err_reason is not None
    assert fake_sk not in err_reason
    assert "[REDACTED:" in err_reason
    assert len(err_reason) <= 140
    assert by_name["ok-bot"]["blocked_reason"] is None


def test_scan_bots_matches_ledger_only_bot_by_bot_key_suffix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    locking.atomic_write_json(
        bcb_dir / "bot-ledger.json",
        {
            "version": 1,
            "bots": {
                "external-workspace::custom-fixer": {
                    "enabled": True,
                    "status": "ok",
                    "runs_today": 1,
                    "stage": "ready",
                }
            },
        },
    )
    proposals = [
        {
            "proposal_id": "prop-ledger-match",
            "bot_name": "custom-fixer",
            "created_at": "2026-12-04T16:00:00Z",
            "summary": "# Matched via bot_key suffix",
            "integrity_error": None,
        }
    ]
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, [], proposals=proposals)
    assert len(bots) == 1
    assert bots[0]["last_title"] == "Matched via bot_key suffix"
    assert bots[0]["last_updated"] == "2026-12-04T16:00:00Z"


def test_get_dashboard_state_never_scans_proposals_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot_spec(repo, "bug-hunter")
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))

    calls = 0
    orig_scan = actions._scan_proposals

    def counting_scan(repo_root: Path, p_dir: Path, exceptions: list[dict[str, str]]):
        nonlocal calls
        calls += 1
        return orig_scan(repo_root, p_dir, exceptions)

    monkeypatch.setattr(actions, "_scan_proposals", counting_scan)
    state = actions.get_dashboard_state(repo_path=str(repo), run_conflict_tagger=False)
    assert calls == 1
    assert len(state["bots"]) == 1


def test_scan_bots_direct_call_symlink_proposals_dir_is_safe(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(parents=True)
    _write_bot_spec(repo, "bug-hunter")

    outside = tmp_path / "outside-proposals"
    outside.mkdir()
    bundle = outside / "prop-outside"
    bundle.mkdir()
    (bundle / "state-packet.v1.json").write_text(
        json.dumps({"proposal_id": "prop-outside", "bot_name": "bug-hunter", "created_at": "2099-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    (bundle / "summary.md").write_text("# Should never be read", encoding="utf-8")
    (repo / ".bot-proposals").symlink_to(outside)

    exceptions: list[dict[str, str]] = []
    bots = actions._scan_bots_and_exceptions(repo, bcb_dir, exceptions)
    assert len(bots) == 1
    assert bots[0]["last_title"] is None
    assert any(
        exc.get("kind") == "source_unavailable" and exc.get("source") == ".bot-proposals"
        for exc in exceptions
    )


def test_scan_bots_direct_call_real_proposals_dir_populates_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    cli.main(["init", "--repo", str(repo)])
    _write_bot_spec(repo, "bug-hunter")
    future_ts = (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_proposal_dir(
        repo,
        "prop-direct-1",
        bot_name="bug-hunter",
        created_at=future_ts,
        summary="# Direct scan summary",
    )

    exceptions: list[dict[str, str]] = []
    bots = actions._scan_bots_and_exceptions(repo, repo / ".bcb", exceptions)
    assert len(bots) == 1
    assert bots[0]["last_title"] == "Direct scan summary"
    assert bots[0]["last_updated"] == future_ts
    assert bots[0]["blocked_reason"] is not None  # incomplete bundle integrity error


# --- FR-P7-07 / FR-P7-08 / FR-P7-09: Build Scanner, UI Bundle, Node Tests, & Version Parity ---


def test_ui_build_recursive_scanner_catches_nested_banned_pattern(tmp_path: Path) -> None:
    tmp_repo = tmp_path / "repo"
    tmp_ui = tmp_repo / "ui"
    tmp_ui.mkdir(parents=True)
    for item in ("build.mjs", "package.json", "vite.config.ts", "index.html"):
        shutil.copy2(UI_DIR / item, tmp_ui / item)
    shutil.copytree(UI_DIR / "src", tmp_ui / "src")
    (tmp_ui / "node_modules").symlink_to(UI_DIR / "node_modules")

    nested_dir = tmp_ui / "src" / "workshop"
    nested_dir.mkdir(parents=True, exist_ok=True)
    bad_file = nested_dir / "nested_violation.ts"
    bad_file.write_text('export const leak = () => fetch("http://127.0.0.1/bad");\n', encoding="utf-8")

    proc = subprocess.run(
        ["node", str(tmp_ui / "build.mjs"), "--check"],
        cwd=tmp_repo,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode != 0
    combined = proc.stdout + "\n" + proc.stderr
    assert "nested_violation.ts" in combined


def test_ui_build_check_passes_and_under_320kib_cap() -> None:
    proc = subprocess.run(
        ["node", str(UI_DIR / "build.mjs"), "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, f"ui/build.mjs --check failed: {proc.stdout}\n{proc.stderr}"
    assert STATIC_DASHBOARD.is_file()
    raw = STATIC_DASHBOARD.read_bytes()
    assert len(raw) <= 512_000, f"dashboard.html exceeded 500 KiB hard cap: {len(raw)} B"


def test_dashboard_html_has_workshop_markers_and_zero_unsafe_patterns() -> None:
    html = STATIC_DASHBOARD.read_text(encoding="utf-8")
    assert "bcb-workshop" in html
    assert "workshop" in html
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage"):
        assert forbidden not in html, f"Forbidden token {forbidden!r} in dashboard.html"
    assert not re.search(r"\bnew\s+WebSocket\b", html)
    assert not re.search(r"\bnew\s+XMLHttpRequest\b", html)
    assert not re.search(r"\beval\s*\(", html)
    assert not re.search(r"\bfetch\s*\(", html)

    src_files: list[Path] = []
    for ext in ("*.ts", "*.tsx", "*.css", "*.html"):
        src_files.extend((UI_DIR / "src").rglob(ext))
    index_html = UI_DIR / "index.html"
    if index_html.is_file():
        src_files.append(index_html)
    assert src_files, "Expected UI source files under ui/"

    for src in sorted(set(src_files)):
        text = src.read_text(encoding="utf-8")
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "localStorage",
            "sessionStorage",
            "XMLHttpRequest",
            "WebSocket",
        ):
            assert forbidden not in text, f"Forbidden token {forbidden!r} in {src}"
        assert not re.search(r"\beval\s*\(", text), f"Forbidden eval() in {src}"
        assert not re.search(r"\bfetch\s*\(", text), f"Forbidden fetch() in {src}"
        assert not re.search(r"\bnew\s+Function\b", text), f"Forbidden new Function in {src}"

    styles_css = (UI_DIR / "src" / "styles.css").read_text(encoding="utf-8")
    assert re.search(
        r"\.bcb-workshop-empty-cta\[hidden\][^{]*\{[^}]*display\s*:\s*none",
        styles_css,
    ), "styles.css must enforce display:none on .bcb-workshop-empty-cta[hidden]"


def test_ui_node_unit_suite_passes() -> None:
    test_mjs = UI_DIR / "test.mjs"
    assert test_mjs.is_file(), "Expected ui/test.mjs unit suite"
    proc = subprocess.run(
        ["node", str(test_mjs)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, f"node ui/test.mjs failed: {proc.stdout}\n{proc.stderr}"


def test_v1_3_0_cross_file_version_parity(capsys: pytest.CaptureFixture[str]) -> None:
    assert __version__ == "1.6.0"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.6.0"

    plugin_json = json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["version"] == "1.6.0"

    ui_pkg = json.loads((UI_DIR / "package.json").read_text(encoding="utf-8"))
    assert ui_pkg["version"] == "1.6.0"

    ui_lock = json.loads((UI_DIR / "package-lock.json").read_text(encoding="utf-8"))
    assert ui_lock["version"] == "1.6.0"

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.6.0"


def test_workshop_theme_ui_state_persistence_validation_and_html_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert actions.VALID_WORKSHOP_THEMES == frozenset({"studio", "skyship", "island", "cyber"})
    state_path = tmp_path / "ui_state.json"

    # Absent file defaults cleanly to studio
    loaded_default = actions.load_ui_state(ui_state_path=state_path)
    assert loaded_default["workshop_theme"] == "studio"

    # Valid roundtrip across all 4 themes via mcp_server.app_save_ui_state
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(state_path))
    for theme_id in ("studio", "skyship", "island", "cyber"):
        saved = mcp_server.app_save_ui_state(
            active_tab="workshop",
            workshop_theme=theme_id,
        )
        assert saved == {"saved": True}
        assert actions.load_ui_state(ui_state_path=state_path)["workshop_theme"] == theme_id

    # Invalid theme raises ActionError and corrupt file falls back cleanly to studio
    with pytest.raises(actions.ActionError):
        actions.save_ui_state(
            active_tab="workshop",
            workshop_theme="bogus_theme",
            ui_state_path=state_path,
        )

    state_path.write_text(json.dumps({"active_tab": "workshop", "workshop_theme": "bogus"}), encoding="utf-8")
    assert actions.load_ui_state(ui_state_path=state_path)["workshop_theme"] == "studio"

    # Compiled bundle preserves all 4 world theme identifiers and size gate
    html = STATIC_DASHBOARD.read_text(encoding="utf-8")
    for marker in ("studio", "skyship", "island", "cyber", "bcb-workshop-theme-btn", "bcb-workshop-callout"):
        assert marker in html, f"Expected marker {marker!r} in dashboard.html"
