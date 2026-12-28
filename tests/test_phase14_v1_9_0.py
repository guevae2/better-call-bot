"""Phase 14 (v1.9.0) comprehensive verification suite covering FR-P14-01 through FR-P14-21."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tomllib

from fastmcp import Client
import pytest

from better_call_bot import __version__, actions, cli, mcp_server, spec, sprint
from better_call_bot.action_gate import evaluate_action_verdict
from better_call_bot.gates import judge, stop_policy
from better_call_bot.intelligence import (
    _validate_gemini_url,
    decide_action,
    index_workspace_memory,
    probe_intelligence_connection,
    query_workspace_memory,
    resolve_gemini_api_key,
)
from better_call_bot.linter import LintError, redact_secrets, validate_markdown_note
from better_call_bot.skills import SkillError, SkillMetadata, discover_skills, match_skills, read_skill_body
from better_call_bot.storage import bundler
from better_call_bot.workers.llm_bridge import invoke_llm

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
UI_DIR = REPO_ROOT / "ui"
STATIC_DASHBOARD = REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def _write_bot_manifest(
    repo: Path,
    name: str,
    *,
    role: str = "custom",
    department: str = "build",
    mode: str = "semi",
    enabled: bool = True,
    model_name: str | None = None,
    thinking_effort: str | None = None,
    ephemeral: bool = False,
    sprint_id: str | None = None,
    skills: tuple[str, ...] = (),
) -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        f"role: {role}",
        f"department: {department}",
        f"mode: {mode}",
        f"enabled: {'true' if enabled else 'false'}",
        'version: "1.12.1"',
        "model_tier: tier_2_balanced",
    ]
    if model_name is not None:
        lines.append(f"model_name: {model_name}")
    if thinking_effort is not None:
        lines.append(f"thinking_effort: {thinking_effort}")
    if ephemeral:
        lines.append("ephemeral: true")
    if sprint_id:
        lines.append(f"ephemeral_sprint_id: {sprint_id}")
    if skills:
        lines.append("skills:")
        for s in skills:
            lines.append(f"  - {s}")
    tools = ["read_file", "search_ast", "git_diff_readonly", "run_oracle_suite"]
    if mode == "auto" and department == "build":
        tools.append("write_worktree_file")
    lines.extend([
        "llm_backend: ide",
        f"goal: Goal for {name}",
        "trigger:",
        "  type: manual",
        "  cooldown_seconds: 300",
        "allowed_tools:",
        *[f"  - {t}" for t in tools],
        "---",
        f"Run safely as {name}.",
    ])
    p = bots_dir / f"{name}.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_p14_ui_labels_office_geometry_and_mcp_invariants(tmp_path: Path) -> None:
    """FR-P14-01, FR-P14-03, FR-P14-18, FR-P14-21: Sample A UI bundle markers, Office walls/desks, 7 MCP tools, 5 ui_state keys."""
    async def _list_mcp_tool_names() -> list[str]:
        async with Client(mcp_server.mcp) as client:
            tools = await client.list_tools()
            return [t.name for t in tools]

    assert len(asyncio.run(_list_mcp_tool_names())) == 7
    assert actions.DEFAULT_ACTIVE_TAB == "workshop"
    ui_state = actions.load_ui_state(ui_state_path=tmp_path / "ui_state.json")
    assert set(ui_state.keys()) == {"selected_repo", "active_tab", "expanded_id", "filter_role", "workshop_theme"}
    assert ui_state["active_tab"] == "workshop"

    assert STATIC_DASHBOARD.is_file()
    raw_html = STATIC_DASHBOARD.read_bytes()
    assert len(raw_html) <= 491_520
    html_txt = raw_html.decode("utf-8")
    for marker in ("For Review", "Bots-Profile", "Bot Desks", "Build 1", "Better Call Bot Guide", "Priority Order:", "1.12.1"):
        assert marker in html_txt
    for legacy in ("\"Morning Review\"", "\"Waiting Couch\"", "\"Workspace Settings\"", "\"Open in Fleet\"", "\"Bot Fleet\""):
        assert legacy not in html_txt

    geom_src = (UI_DIR / "src" / "workshop" / "geometry.ts").read_text(encoding="utf-8")
    assert "BOT_HOME_DESKS" in geom_src and "OFFICE_WALLS" in geom_src
    # Built aux pane uses BCB For Review title
    mcp_src = (REPO_ROOT / "src" / "better_call_bot" / "mcp_server.py").read_text(encoding="utf-8")
    assert "BCB For Review" in mcp_src and "Morning Review" not in mcp_src


def test_p14_base_models_effort_clamping_3tier_precedence_and_legacy_parse(tmp_path: Path) -> None:
    """FR-P14-02, FR-P14-20: Base models + 6-level effort clamping, 3-tier hierarchy, lossless legacy parse."""
    # Clamping ceilings
    assert spec.resolve_model_and_effort("gemini-4-hydrogen", "max") == ("gemini-4-hydrogen", "max", "xhigh", 32768, True)
    assert spec.resolve_model_and_effort("gemini-4-neon", "max") == ("gemini-4-neon", "max", "xhigh", 32768, True)
    assert spec.resolve_model_and_effort("gemini-4-argon", "xhigh") == ("gemini-4-argon", "xhigh", "high", 16384, True)
    assert spec.resolve_model_and_effort("gemini-4-carbon", "max") == ("gemini-4-carbon", "max", "max", 65536, False)
    assert spec.resolve_model_and_effort("gemini-4-hydrogen", "off") == ("gemini-4-hydrogen", "off", "off", 0, False)

    # Lossless legacy manifest decompose
    assert spec.split_legacy_model_effort("gemini-4-hydrogen-xhigh") == ("gemini-4-hydrogen", "xhigh")
    assert spec.split_legacy_model_effort("gemini-4-neon-high") == ("gemini-4-neon", "high")

    _init_git_repo(tmp_path)
    legacy_path = _write_bot_manifest(tmp_path, "legacy-fixer", model_name="gemini-4-hydrogen-xhigh")
    inherited_path = _write_bot_manifest(tmp_path, "plain-worker")
    explicit_path = _write_bot_manifest(tmp_path, "planner", department="command", model_name="gemini-4-argon", thinking_effort="low")

    legacy_spec = spec.load_bot_spec(legacy_path, tmp_path / ".bots")
    inherited_spec = spec.load_bot_spec(inherited_path, tmp_path / ".bots")
    explicit_spec = spec.load_bot_spec(explicit_path, tmp_path / ".bots")

    cfg_ws = spec.RepoConfig(default_model="gemini-4-carbon", default_thinking_effort="max")
    # Tier 1 explicit wins over Workspace 1. Defaults
    eff_explicit = spec.resolve_effective_bot_config(explicit_spec, cfg_ws)
    assert eff_explicit["model_name"] == "gemini-4-argon"
    assert eff_explicit["effective_effort"] == "low"
    assert eff_explicit["model_source"] == "bot_profile"
    assert eff_explicit["effort_source"] == "bot_profile"

    # Tier 2 Workspace 1. Defaults applies when bot leaves unset
    eff_inherited = spec.resolve_effective_bot_config(inherited_spec, cfg_ws)
    assert eff_inherited["model_name"] == "gemini-4-carbon"
    assert eff_inherited["effective_effort"] == "max"
    assert eff_inherited["model_source"] == "workspace_default"
    assert eff_inherited["effort_source"] == "workspace_default"

    # Legacy suffixed model parses cleanly
    eff_legacy = spec.resolve_effective_bot_config(legacy_spec, cfg_ws)
    assert eff_legacy["model_name"] == "gemini-4-hydrogen"
    assert eff_legacy["requested_effort"] == "xhigh"
    assert eff_legacy["thinking_budget_tokens"] == 32768

    # Tier 3 Role fallback when neither Bot nor Workspace sets model/effort
    eff_role = spec.resolve_effective_bot_config(inherited_spec, spec.RepoConfig())
    assert eff_role["model_name"] == "gemini-4-hydrogen"
    assert eff_role["model_source"] == "role_fallback"


def test_p14_progressive_skill_discovery_and_symlink_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """FR-P14-05: Progressive frontmatter-only scan, repo overrides user, symlink containment, CLI list."""
    repo = tmp_path / "repo"
    user_skills = tmp_path / "user-skills"
    _init_git_repo(repo)
    (repo / "skills" / "audit-check").mkdir(parents=True)
    (repo / "skills" / "audit-check" / "SKILL.md").write_text(
        "---\nname: audit-check\ndescription: Repository override audit checklist\n---\nFULL REPO BODY SECRET_MARKER_1\n",
        encoding="utf-8",
    )
    (user_skills / "audit-check").mkdir(parents=True)
    (user_skills / "audit-check" / "SKILL.md").write_text(
        "---\nname: audit-check\ndescription: User skill overridden by repo\n---\nUSER BODY\n",
        encoding="utf-8",
    )
    (user_skills / "ui-helper").mkdir(parents=True)
    (user_skills / "ui-helper" / "SKILL.md").write_text(
        "---\nname: ui-helper\ndescription: Helps polish responsive dashboards\n---\nUI BODY\n",
        encoding="utf-8",
    )
    # Escaping symlink must be ignored/rejected
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: evil\ndescription: escape\n---\nEVIL", encoding="utf-8")
    (repo / "skills" / "evil-link").mkdir(parents=True)
    (repo / "skills" / "evil-link" / "SKILL.md").symlink_to(outside)

    found = discover_skills(repo, user_skill_roots=(user_skills,))
    names = {s.name: s for s in found}
    assert "audit-check" in names and "ui-helper" in names
    assert "evil" not in names and "evil-link" not in names
    assert names["audit-check"].scope == "repo"
    assert names["audit-check"].description == "Repository override audit checklist"

    matched = match_skills(repo, "Run security audit checklist", top_k=1, user_skill_roots=(user_skills,))
    assert len(matched) == 1 and matched[0].name == "audit-check"
    body = read_skill_body(matched[0])
    assert "FULL REPO BODY SECRET_MARKER_1" in body

    with pytest.raises(SkillError):
        read_skill_body(
            SkillMetadata(
                name="evil-link",
                description="escape",
                scope="repo",
                path=repo / "skills" / "evil-link" / "SKILL.md",
                root_dir=repo / "skills",
            )
        )

    assert cli.main(["skills", "list", "--repo", str(repo), "--match", "audit", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["skills"][0]["name"] == "audit-check"


def test_p14_ephemeral_create_and_zero_delete_retire_lifecycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """FR-P14-06, FR-P14-07: Ephemeral create, permanent overwrite guard, bcb bot retire, auto-retire on sprint complete."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_bot_manifest(repo, "perm-bot", department="build", enabled=True, ephemeral=False)

    assert cli.main(["sprint", "init", "sp-eph", "--repo", str(repo), "--goal", "Ephemeral test", "--auto-stage", "--json"]) == 0
    capsys.readouterr()

    # Overwriting permanent bot with --ephemeral fails closed (exit 2)
    rc_perm = cli.main([
        "bot", "create", "perm-bot", "--repo", str(repo), "--department", "build",
        "--ephemeral", "--sprint-id", "sp-eph", "--goal", "Steal permanent", "--json",
    ])
    assert rc_perm == 2
    capsys.readouterr()
    assert spec.load_bot_spec(repo / ".bots" / "perm-bot.md", repo / ".bots").ephemeral is False

    # Create temporary specialist with skills and effort
    assert cli.main([
        "bot", "create", "temp-css", "--repo", str(repo), "--department", "build",
        "--thinking-effort", "xhigh", "--ephemeral", "--sprint-id", "sp-eph",
        "--skill", "a11y-debugging", "--goal", "Polish layout", "--json",
    ]) == 0
    created_out = json.loads(capsys.readouterr().out)
    assert created_out["ephemeral"] is True
    loaded_temp = spec.load_bot_spec(repo / ".bots" / "temp-css.md", repo / ".bots")
    assert loaded_temp.thinking_effort == "xhigh"
    assert loaded_temp.skills == ("a11y-debugging",)

    # Create manual-retired temporary bot too
    assert cli.main([
        "bot", "create", "temp-manual", "--repo", str(repo), "--department", "audit",
        "--ephemeral", "--sprint-id", "sp-eph", "--goal", "One-off check", "--json",
    ]) == 0
    capsys.readouterr()
    assert cli.main(["bot", "retire", "temp-manual", "--repo", str(repo), "--reason", "Manual cleanup", "--json"]) == 0
    capsys.readouterr()
    assert not (repo / ".bots" / "temp-manual.md").exists()
    retired_files = list((repo / ".bots" / "retired").glob("temp-manual-*.md"))
    assert len(retired_files) == 1

    # Completing sprint auto-retires matching ephemeral temp-css while preserving perm-bot
    assert cli.main(["sprint", "complete", "sp-eph", "--repo", str(repo), "--auto-stage", "--json"]) == 0
    capsys.readouterr()
    assert (repo / ".bots" / "perm-bot.md").exists()
    assert not (repo / ".bots" / "temp-css.md").exists()
    assert len(list((repo / ".bots" / "retired").glob("temp-css-*.md"))) == 1
    audit_actions = [row.get("action") for row in actions.get_audit_log(repo_path=repo)["entries"]]
    assert "retire_bot" in audit_actions


def test_p14_intelligence_decisions_fallback_probe_and_memory_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-P14-08..12: /v1beta/decisions, key fallback, degraded/live probe, memory circuit breaker & containment."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_bot_manifest(repo, "logic-auditor", department="audit", enabled=True)
    # Seed sanitized chunk in README.md with AQ. fake secret to confirm index redaction
    (repo / "README.md").write_text("Leaked key sample AQ.AbCdEfGhIjKlMnOpQrStUvWxYz012345\n", encoding="utf-8")

    # Key resolution: GEMINI_API_KEY fallback -> BCB_GEMINI_API_KEY priority -> CRLF reject
    monkeypatch.delenv("BCB_GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "AQ.FallbackKey1234567890123456789012345")
    key, env_name = resolve_gemini_api_key("BCB_GEMINI_API_KEY")
    assert env_name == "GEMINI_API_KEY" and key.startswith("AQ.")
    monkeypatch.setenv("BCB_GEMINI_API_KEY", "AQ.PrimaryKey12345678901234567890123456")
    key2, env_name2 = resolve_gemini_api_key("BCB_GEMINI_API_KEY")
    assert env_name2 == "BCB_GEMINI_API_KEY" and "Primary" in key2
    monkeypatch.setenv("BCB_GEMINI_API_KEY", "bad\r\nkey")
    with pytest.raises(ValueError):
        resolve_gemini_api_key("BCB_GEMINI_API_KEY")
    # Dashboard summary must fail-open rather than crashing on malformed key env var
    dash_bad_env = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    assert dash_bad_env["intelligence_config"]["api_key_detected"] is False
    monkeypatch.setenv("BCB_GEMINI_API_KEY", "AQ.Space TestKey1234567890123456789012345")
    with pytest.raises(ValueError):
        resolve_gemini_api_key("BCB_GEMINI_API_KEY")
    monkeypatch.setenv("BCB_GEMINI_API_KEY", "AQ.TestKey123456789012345678901234567890")

    # URL validation blocks matrix params, encoded semicolons, dot segments, backslashes, nested encoding, and CRLF
    for bad_url in (
        "https://generativelanguage.googleapis.com/v1beta/decisions;foo=bar",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2;foo=bar/extra",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2%3Bfoo=bar",
        "https://generativelanguage.googleapis.com/v1beta/models/./gemini-embedding-2:embedContent",
        "https://generativelanguage.googleapis.com/v1beta/models/%2e%2e/x",
        "https://generativelanguage.googleapis.com/v1beta/models/%25252e%25252e/x",
        "https://generativelanguage.googleapis.com/v1beta/models/a\\b",
    ):
        with pytest.raises(ValueError):
            _validate_gemini_url(bad_url)

    # Decisions API POSTs to /v1beta/decisions and parses calibrated response (`noul`, `score`, `usage.total_input_tokens`)
    seen_urls: list[str] = []

    def fake_post_ok(url: str, headers: dict[str, str], payload: dict, timeout: float):
        seen_urls.append(url)
        if url.endswith("/v1beta/decisions"):
            qs = payload.get("questions", {})
            if "p_0" in qs:
                return 200, {
                    "answers": {"p_0": {"score": 1.9}, "p_1": {"score": 0.4}},
                    "usage": {"total_input_tokens": 95},
                }
            if "has_hud_overlap" in qs:
                return 200, {
                    "answers": {
                        "passed": {"noul": 0.92},
                        "has_hud_overlap": {"noul": 0.05},
                        "has_clipped_text": {"noul": 0.04},
                        "has_blank_canvas": {"noul": 0.02},
                    },
                    "usage": {"total_input_tokens": 310},
                }
            return 200, {
                "answers": {
                    "department": {"choice": "audit", "confidence": 0.94},
                    "parallel_recommended": {"noul": 0.85},
                    "needs_ui_specialist": {"noul": 0.15},
                    "ping": {"noul": 0.99},
                },
                "usage": {"total_input_tokens": 120},
            }
        return 200, {"embedding": {"values": [0.5] * 768}}

    dec_cfg = spec.DecisionIntelligenceConfig(enabled=True, visual_qa_enabled=True)
    res_dec = decide_action(kind="route", config=dec_cfg, prompt="Audit repo", available_bots=["logic-auditor"], http_post_fn=fake_post_ok)
    assert res_dec["claim_boundary"] == "gemini_decision_1"
    assert res_dec["usage"]["total_input_tokens"] == 120
    assert res_dec["decision"]["department"] == "audit"
    assert res_dec["decision"]["parallel_recommended"] is True
    assert "logic-auditor" in res_dec["decision"]["squad"]
    assert seen_urls[0] == "https://generativelanguage.googleapis.com/v1beta/decisions"

    res_rank = decide_action(
        kind="rank",
        config=dec_cfg,
        proposals=[
            {"proposal_id": "p1", "q_score": 0.91, "rebase_status": "CLEAN", "summary": "Fix security bug"},
            {"proposal_id": "p2", "q_score": "not-a-float", "rebase_status": "CLEAN", "summary": "Minor"},
        ],
        http_post_fn=fake_post_ok,
    )
    assert res_rank["claim_boundary"] == "gemini_decision_1"
    assert res_rank["decision"]["ranking"][0]["proposal_id"] == "p1"

    probe_png = tmp_path / "shot.png"
    probe_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    res_vis = decide_action(kind="visual", config=dec_cfg, prompt="Check", screenshot_path=probe_png, http_post_fn=fake_post_ok)
    assert res_vis["claim_boundary"] == "gemini_decision_1" and res_vis["decision"]["passed"] is True

    # Probe returns ok=True on valid ping noul, ok=False on empty {} schema and on 400
    mem_db = tmp_path / "cfg" / "memory.sqlite"
    intel_cfg = spec.IntelligenceConfig(
        decision=dec_cfg,
        memory=spec.MemoryIntelligenceConfig(enabled=True, dimensions=768, index_path=str(mem_db)),
    )
    ok_probe = probe_intelligence_connection(intel_cfg, http_post_fn=fake_post_ok)
    assert ok_probe["ok"] is True and "Decisions: connected" in ok_probe["detail"]

    empty_schema_probe = probe_intelligence_connection(intel_cfg, http_post_fn=lambda u, *_: (200, {"answers": {}} if u.endswith("/decisions") else {"embedding": {"values": [0.1] * 768}}))
    assert empty_schema_probe["ok"] is False and "invalid_response_schema" in empty_schema_probe["decision_status"]

    bad_probe = probe_intelligence_connection(intel_cfg, http_post_fn=lambda *a: (400, {"error": {"message": "bad key"}}))
    assert bad_probe["ok"] is False and "http_400" in bad_probe["detail"]

    # Index path containment blocks repo escape and ~/.config/better-call-bot/ui_state.json clobber
    bad_cfg_yaml = "version: 1\nintelligence:\n  memory:\n    enabled: true\n    index_path: ../escape.sqlite\n"
    (repo / ".bcb").mkdir(exist_ok=True)
    (repo / ".bcb" / "config.yaml").write_text(bad_cfg_yaml, encoding="utf-8")
    with pytest.raises(spec.BotSpecError):
        spec.load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)

    # Circuit breaker trips after 3 consecutive HTTP errors and stores remaining lexically
    calls = {"n": 0}

    def failing_embed(url: str, headers: dict, payload: dict, timeout: float):
        calls["n"] += 1
        return 429, {}

    safe_mem_db = repo / ".bcb" / "memory.sqlite"
    # Add extra bots so > 4 indexable chunks trigger circuit breaker at 3
    for i in range(5):
        _write_bot_manifest(repo, f"extra-{i}", department="audit")
    mem_cfg_safe = spec.MemoryIntelligenceConfig(enabled=True, dimensions=768, index_path=str(safe_mem_db))
    idx_res = index_workspace_memory([repo], config=mem_cfg_safe, http_post_fn=failing_embed)
    assert calls["n"] == 6 and idx_res["circuit_breaker_tripped"] is True
    assert idx_res["indexed_count"] >= 5

    # Read-only query finds sanitized text with AQ. redacted
    q_res = query_workspace_memory("leaked key sample", config=mem_cfg_safe, repo_filter=repo.name)
    assert q_res["ok"] is True and q_res["results"]
    assert all("AQ.AbCd" not in r["excerpt"] for r in q_res["results"])

    # UI actions: test_intelligence + index_memory preserve 7-tool contract
    (repo / ".bcb" / "config.yaml").write_text(
        "version: 1\n"
        "default_mode: semi\n"
        "intelligence:\n"
        "  decision:\n"
        "    enabled: false\n"
        "  memory:\n"
        "    enabled: false\n"
        "    index_path: .bcb/action-memory.sqlite\n",
        encoding="utf-8",
    )
    prev_probe = actions.preview_action(action="test_intelligence", repo_path=str(repo))
    assert "approval_id" in prev_probe and prev_probe["preview"]["dry_run_ok"] is True
    prev_idx = actions.preview_action(action="index_memory", repo_path=str(repo), payload={"all_repos": False})
    assert "approval_id" in prev_idx
    conf_idx = actions.confirm_action(prev_idx["approval_id"], repo_path=str(repo))
    assert conf_idx["outcome"] == "ok"
    assert "Indexed 0 memory chunk" not in conf_idx["detail"]


def test_p14_security_linter_stop_policy_sprint_and_docs_compliance(tmp_path: Path) -> None:
    """FR-P14-13..19: AQ./JWT redaction, STUCK lock, audit_loop double-count fix, is_digest, bin check, SKILL.md lint."""
    sample = (
        "x-goog-api-key: 'secret-val-123456'\n"
        "token=\"secret-json-998877\"\n"
        "AQ.AbCdEfGhIjKlMnOpQrStUvWxYz9876543210\n"
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    redacted = redact_secrets(sample)
    assert "AQ.AbCd" not in redacted
    assert "secret-val-123456" not in redacted
    assert "secret-json-998877" not in redacted
    assert "SflKxwRJSMeKKF2QT4fwp" not in redacted

    # STUCK lock persistence
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _write_bot_manifest(repo, "b", department="build", enabled=True)
    loaded_b = spec.load_bot_spec(repo / ".bots" / "b.md", repo / ".bots")
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(exist_ok=True)
    ledger_path = bcb_dir / "bot-ledger.json"
    stop_policy.record_bot_stage(ledger_path, "demo::b", stage="stuck", stage_note="Crashed")
    # Normal stage update does NOT clear STUCK
    stop_policy.record_bot_stage(ledger_path, "demo::b", stage="worktree", stage_note="Sneaky")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    guard = stop_policy.check_pre_run_guards("demo::b", loaded_b, ledger)
    assert guard.allowed is False and "stuck" in guard.reason.lower()

    # is_digest skips s_diff == 0.0 auto-drop
    digest_score = judge.score_proposal(
        proposal_id="p1",
        role="project_researcher",
        s_test=1,
        patch_text="",
        is_digest=True,
    )
    assert digest_score.dropped_cosmetic is False

    # bash syntax check on plugin bin wrappers
    bash_chk = subprocess.run(
        ["bash", "-n", str(PLUGIN_DIR / "bin" / "bcb"), str(PLUGIN_DIR / "bin" / "bcb-mcp")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bash_chk.returncode == 0, bash_chk.stderr

    # SKILL.md lint + version 1.9.0 parity
    assert __version__ == "1.12.1"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.12.1"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.12.1"
    for sk in (REPO_ROOT / "skills" / "bcb" / "SKILL.md", REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md"):
        txt = sk.read_text(encoding="utf-8")
        validate_markdown_note(txt, check_banned_prose=True, field_name=sk.name)
        assert ".gemini" not in txt.lower()


def test_p14_loop_audit_cycle1_hardening_regressions(tmp_path: Path) -> None:
    """Verify Cycle 1 audit fixes: is_digest gate, STUCK stage lock, .agents symlink, sprint loop count, llm_bridge effort, retire_bot."""
    # 1. is_digest=True on code role does NOT bypass cosmetic auto-drop
    bad_digest = judge.score_proposal(
        proposal_id="p-fake",
        role="bug_hunter",
        s_test=1,
        patch_text="",
        is_digest=True,
    )
    assert bad_digest.dropped_cosmetic is True

    # 2. record_bot_stage respects stage='stuck' even when status!='STUCK'
    repo = tmp_path / "audit-reg"
    _init_git_repo(repo)
    _write_bot_manifest(repo, "stuck-bot", department="build", model_name="gemini-4-hydrogen-xhigh", enabled=True)
    bcb_dir = repo / ".bcb"
    bcb_dir.mkdir(exist_ok=True)
    ledger_path = bcb_dir / "bot-ledger.json"
    ledger_path.write_text(
        json.dumps({"version": 1, "bots": {"audit-reg::stuck-bot": {"enabled": True, "status": "active", "stage": "stuck"}}}),
        encoding="utf-8",
    )
    stop_policy.record_bot_stage(ledger_path, "audit-reg::stuck-bot", stage="worktree", stage_note="Bypass attempt")
    after_stuck = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert after_stuck["bots"]["audit-reg::stuck-bot"]["stage"] == "stuck"

    # Retiring a STUCK bot clears STUCK + redacts secret reason
    ret = actions.retire_bot(repo, "stuck-bot", reason="Done AQ.AbCdEfGhIjKlMnOpQrStUvWxYz012345")
    assert "AQ.AbCd" not in ret["reason"]
    after_retire = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert after_retire["bots"]["audit-reg::stuck-bot"]["status"] != "STUCK"
    assert after_retire["bots"]["audit-reg::stuck-bot"]["stage"] == "idle"

    # 3. Symlinked .agents -> external dir cannot escape repo skill discovery
    ext_agents = tmp_path / "ext_agents"
    (ext_agents / "skills" / "evil-skill").mkdir(parents=True)
    (ext_agents / "skills" / "evil-skill" / "SKILL.md").write_text("---\nname: evil-skill\ndescription: outside\n---\n", encoding="utf-8")
    (repo / ".agents").symlink_to(ext_agents)
    discovered = discover_skills(repo, user_skill_roots=())
    assert all(s.name != "evil-skill" for s in discovered)

    # 4. Same-phase TEST->TEST preserves loop_counted without double-counting audit_loop
    sprint_cur = {"sprint_id": "sp1", "phase": "TEST", "audit_loop": 1, "max_audit_loops": 2, "audit_seen_in_cycle": True, "audit_loop_counted_since_build": True}
    nl, seen, counted = sprint._advance_audit_cycle(sprint_cur, "TEST")
    assert (nl, seen, counted) == (1, True, True)
    nl2, _, _ = sprint._advance_audit_cycle({**sprint_cur, "audit_loop": nl, "audit_loop_counted_since_build": counted}, "BUILD")
    assert nl2 == 1

    # 5. llm_bridge decomposes legacy suffixed Gemini models and passes effort + budget tokens
    _write_bot_manifest(repo, "leg-ide", department="build", model_name="gemini-4-hydrogen-xhigh", enabled=True)
    loaded_leg = spec.load_bot_spec(repo / ".bots" / "leg-ide.md", repo / ".bots")
    verdict = evaluate_action_verdict(loaded_leg)
    llm_resp = invoke_llm(verdict, loaded_leg, [{"role": "user", "content": "Review diff"}])
    assert llm_resp.delegation_payload is not None
    assert llm_resp.delegation_payload["model_name"] == "gemini-4-hydrogen"
    assert llm_resp.delegation_payload["thinking_effort"] == "xhigh"
    assert llm_resp.delegation_payload["thinking_budget_tokens"] == 32768

    # 6. bundler.verify_bundle_integrity rejects AQ. secrets planted in summary.md
    import hashlib
    b_sec = repo / ".bot-proposals" / "sec-leak-01"
    b_sec.mkdir(parents=True, exist_ok=True)
    patch_body = "diff --git a/app.py b/app.py\n"
    sha = hashlib.sha256(patch_body.encode()).hexdigest()
    (b_sec / "patch.diff").write_text(patch_body, encoding="utf-8")
    (b_sec / "state-packet.v1.json").write_text(json.dumps({"patch_sha256": sha}), encoding="utf-8")
    (b_sec / "oracle.json").write_text(json.dumps({"s_test": 1, "passed": True, "patch_sha256": sha}), encoding="utf-8")
    (b_sec / "judge.json").write_text(json.dumps({"promoted": True, "quarantined": False}), encoding="utf-8")
    (b_sec / "summary.md").write_text("Leaked AQ.AbCdEfGhIjKlMnOpQrStUvWxYz012345\n", encoding="utf-8")
    with pytest.raises(bundler.BundleIntegrityError):
        bundler.verify_bundle_integrity(b_sec)


def test_p14_loop_audit_cycle2_regressions(tmp_path: Path) -> None:
    """Cycle 2 hardening regressions: offline _local_rank_proposals, model_tier_map effort/clamping, custom-filename manifest, dismiss redaction, HTTP 403 probe."""
    # 1. Offline $0 _local_rank_proposals handles malformed string/NaN/bool q_score safely
    off_rank = decide_action(
        kind="rank",
        config=spec.DecisionIntelligenceConfig(enabled=False),
        proposals=[
            {"proposal_id": "p-bad", "q_score": "not-a-float", "rebase_status": "CLEAN"},
            {"proposal_id": "p-nan", "q_score": float("nan"), "rebase_status": "CLEAN"},
            {"proposal_id": "p-bool", "q_score": True, "rebase_status": "CLEAN"},
            {"proposal_id": "p-good", "q_score": 0.91, "rebase_status": "CLEAN"},
        ],
    )
    assert off_rank["claim_boundary"] == "local_fallback"
    assert off_rank["decision"]["ranking"][0]["proposal_id"] == "p-good"
    assert all(isinstance(r["q_score"], float) and r["q_score"] == r["q_score"] for r in off_rank["decision"]["ranking"])

    # 2. model_tier_map resolves base model, respects effort suffixes, and clamps against tier-mapped ceiling
    repo = tmp_path / "c2-repo"
    _init_git_repo(repo)
    sec_p = _write_bot_manifest(repo, "sec-mapped", role="security_hunter", department="audit", thinking_effort="xhigh")
    sec_spec = spec.load_bot_spec(sec_p, repo / ".bots")
    cfg_argon = spec.RepoConfig(model_tier_map={"tier_2_balanced": "gemini-4-argon"})
    r_clamped = invoke_llm(evaluate_action_verdict(sec_spec), sec_spec, [{"role": "user", "content": "hi"}], repo_config=cfg_argon)
    assert r_clamped.delegation_payload is not None
    assert r_clamped.delegation_payload["model_name"] == "gemini-4-argon"
    assert r_clamped.delegation_payload["thinking_effort"] == "high"
    assert r_clamped.delegation_payload["thinking_budget_tokens"] == 16384

    cfg_suffix = spec.RepoConfig(model_tier_map={"tier_3_deep": "gemini-4-hydrogen-low"})
    plain_p = _write_bot_manifest(repo, "tier-sfx", department="build")
    plain_spec = spec.load_bot_spec(plain_p, repo / ".bots")
    r_sfx = invoke_llm(
        evaluate_action_verdict(plain_spec),
        plain_spec,
        [{"role": "user", "content": "hi"}],
        repo_config=cfg_suffix,
        model_tier_override="tier_3_deep",
    )
    assert r_sfx.delegation_payload is not None
    assert r_sfx.delegation_payload["model_name"] == "gemini-4-hydrogen"
    assert r_sfx.delegation_payload["thinking_effort"] == "low"
    assert r_sfx.delegation_payload["thinking_budget_tokens"] == 2048

    # 3. Custom-filename bot manifest is updated in-place (0 duplicate files) by upsert_bot & create_specialist_bot
    custom_path = repo / ".bots" / "custom-file.md"
    custom_path.write_text((repo / ".bots" / "tier-sfx.md").read_text(encoding="utf-8").replace("name: tier-sfx", "name: existing-bot"), encoding="utf-8")
    prev_up = actions.preview_action(
        action="upsert_bot",
        repo_path=str(repo),
        payload={"name": "existing-bot", "goal": "Updated in place"},
    )
    assert "approval_id" in prev_up
    conf_up = actions.confirm_action(prev_up["approval_id"], repo_path=str(repo))
    assert conf_up["outcome"] == "ok"
    assert Path(conf_up["path"]) == custom_path
    assert not (repo / ".bots" / "existing-bot.md").exists()

    over = actions.create_specialist_bot(repo, name="existing-bot", goal="Forced custom update", force=True)
    assert Path(over["path"]) == custom_path
    assert not (repo / ".bots" / "existing-bot.md").exists()

    # 4. bundler.dismiss_proposal_bundle redacts AQ. secrets in state-packet.v1.json
    b_dis = repo / ".bot-proposals" / "dis-sec-01"
    b_dis.mkdir(parents=True, exist_ok=True)
    (b_dis / "state-packet.v1.json").write_text(json.dumps({"proposal_id": "dis-sec-01", "patch_sha256": "abcd"}), encoding="utf-8")
    archived_dis = bundler.dismiss_proposal_bundle(
        repo / ".bot-proposals",
        "dis-sec-01",
        reason="bad AQ.AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        revision_note="rev AQ.AbCdEfGhIjKlMnOpQrStUvWxYz012345",
    )
    saved_pkt = (archived_dis / "state-packet.v1.json").read_text(encoding="utf-8")
    assert "AQ.AbCd" not in saved_pkt

    # 5. probe_intelligence_connection ignores ping payload if HTTP status != 200
    bad_403_probe = probe_intelligence_connection(
        spec.IntelligenceConfig(decision=spec.DecisionIntelligenceConfig(enabled=True)),
        http_post_fn=lambda *_: (403, {"answers": {"ping": {"noul": 0.99}}}),
    )
    assert bad_403_probe["ok"] is False and "http_403" in bad_403_probe["decision_status"]
