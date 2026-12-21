"""Phase 9 (`v1.7.0`) tests for IDE Swarm Bridge, Workspace Switcher, `init_repo`, & Node Oracle."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tomllib
import pytest

from fastmcp import Client

from better_call_bot import __version__, actions, cli, mcp_server, spec
from better_call_bot.gates import oracle, stop_policy
from better_call_bot.linter import validate_markdown_note
from better_call_bot.storage import locking

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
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
    role: str = "bug_hunter",
    mode: str = "semi",
    backend: str = "ide",
    enabled: bool = True,
) -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    tools = ["read_file", "search_ast", "run_oracle_suite"]
    lines = [
        "---",
        f"name: {name}",
        f"role: {role}",
        f"mode: {mode}",
        f"llm_backend: {backend}",
        "model_tier: tier_2_balanced",
        f"goal: Execute {role} cleanly.",
        f"enabled: {str(enabled).lower()}",
        f"allowed_tools: {json.dumps(tools)}",
        "forbidden_paths:",
        '  - ".env*"',
        '  - ".bcb/"',
        "trigger:",
        "  type: manual",
        "  cooldown_seconds: 300",
        "---",
        "",
        f"Run {role} within bounded scope.",
        "",
    ]
    md = bots_dir / f"{name}.md"
    md.write_text("\n".join(lines), encoding="utf-8")
    return md


# --- FR-P9-01 & FR-P9-14: Plugin bcb wrapper & v1.7.0 parity ---


def test_p9_plugin_bcb_wrapper_symlink_and_v1_5_0_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wrapper = PLUGIN_DIR / "bin" / "bcb"
    assert wrapper.is_file()
    assert bool(wrapper.stat().st_mode & stat.S_IXUSR), "plugin/better-call-bot/bin/bcb must be executable"

    proc = subprocess.run(
        [str(wrapper), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "bcb 1.11.0"

    linked_plugin = tmp_path / "linked-plugin"
    linked_plugin.symlink_to(PLUGIN_DIR)
    linked_proc = subprocess.run(
        [str(linked_plugin / "bin" / "bcb"), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert linked_proc.returncode == 0
    assert linked_proc.stdout.strip() == "bcb 1.11.0"

    spec_text = (REPO_ROOT / "docs" / "specs" / "PHASE_9_V1_5_IDE_SWARM_UX_SPEC.md").read_text(encoding="utf-8")
    validate_markdown_note(spec_text, field_name="phase9_spec")
    assert ".gemini" not in spec_text.lower()

    skill_text = (REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md").read_text(encoding="utf-8")
    validate_markdown_note(skill_text, field_name="skill")
    assert "bcb stage" in skill_text
    assert "bcb worktree" in skill_text
    assert "bcb submit" in skill_text

    assert __version__ == "1.11.0"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.11.0"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.11.0"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.11.0"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.11.0"
    assert STATIC_DASHBOARD.stat().st_size <= 491_520

    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.strip() == "bcb 1.11.0"


# --- FR-P9-02 & FR-P9-13: Stage Notes, 300s Freshness, Init Auto-Detect ---


def test_p9_stage_note_persistence_symlink_rejection_and_detect_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    node_repo = tmp_path / "js-app"
    _init_git_repo(
        node_repo,
        {
            "package.json": '{"name":"js-app","type":"module"}\n',
            "src/calc.js": "export const add = (a, b) => a - b;\n",
            "tests/calc.test.mjs": (
                'import test from "node:test";\n'
                'import assert from "node:assert/strict";\n'
                'import { add } from "../src/calc.js";\n'
                'test("adds", () => assert.equal(add(2, 3), 5));\n'
            ),
        },
    )
    assert spec.detect_default_test_command(node_repo) == ["node", "--test"]
    assert cli.main(["init", "--repo", str(node_repo)]) == 0
    capsys.readouterr()

    cfg = spec.load_repo_config(node_repo / ".bcb" / "config.yaml", repo_root=node_repo)
    assert cfg.test_command == ("node", "--test")

    rc = cli.main(
        ["stage", "bug-hunter", "running_tests", "--repo", str(node_repo), "--note", "Running calc test", "--json"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stage"] == "running_tests"
    assert payload["stage_note"] == "Running calc test"

    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    _write_bot_manifest(node_repo, "bug-hunter")
    state = actions.get_dashboard_state(repo_path=node_repo, run_conflict_tagger=False)
    assert state["bots"][0]["stage"] == "running_tests"
    assert state["bots"][0]["stage_note"] == "Running calc test"
    assert state["bots"][0]["manifest_enabled"] is True

    # Multiline note & symlinked ledger fail cleanly
    with pytest.raises(ValueError, match="single-line"):
        stop_policy.record_bot_stage(node_repo / ".bcb" / "bot-ledger.json", "js-app::bug-hunter", stage="worktree", stage_note="line1\nline2")

    sym_ledger = tmp_path / "sym-ledger.json"
    sym_ledger.symlink_to(node_repo / ".bcb" / "bot-ledger.json")
    with pytest.raises(ValueError, match="symlink"):
        stop_policy.record_bot_stage(sym_ledger, "js-app::bug-hunter", stage="idle")


# --- FR-P9-05: Node --test & TAP Gate 2A Oracle + R2G ---


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary required for node_oracle test")
def test_p9_node_oracle_parse_and_red_to_green_real(tmp_path: Path) -> None:
    p_cnt, f_cnt, f_id, err_cls = oracle.parse_pytest_output(
        "✔ pass1 (0.4ms)\n✖ adds correctly (0.6ms)\nℹ tests 2\nℹ pass 1\nℹ fail 1\n"
        "  AssertionError [ERR_ASSERTION]: 1 !== 5\n"
    )
    assert p_cnt == 1
    assert f_cnt == 1
    assert f_id == "adds correctly"
    assert err_cls == "AssertionError"

    # Real Node --test execution on base (failing) vs patched worktree (passing)
    base_repo = tmp_path / "base-js"
    _init_git_repo(
        base_repo,
        {
            "package.json": '{"name":"demo","type":"module"}\n',
            "src/calc.js": "export function add(a, b) { return a - b; }\n",
            "tests/calc.test.mjs": (
                'import test from "node:test";\n'
                'import assert from "node:assert/strict";\n'
                'import { add } from "../src/calc.js";\n'
                'test("adds", () => assert.equal(add(2, 3), 5));\n'
            ),
        },
    )
    base_fail = oracle.run_oracle(base_repo, ["node", "--test"])
    assert base_fail.passed is False
    assert base_fail.s_test == 0
    assert base_fail.passed_count == 0
    assert base_fail.failed_count == 1
    assert base_fail.primary_test_id == "adds"

    patched_repo = tmp_path / "patched-js"
    shutil.copytree(base_repo, patched_repo)
    (patched_repo / "src" / "calc.js").write_text("export function add(a, b) { return a + b; }\n", encoding="utf-8")

    ok_res = oracle.run_oracle(
        patched_repo,
        ["node", "--test"],
        base_worktree_for_r2g=base_repo,
        regression_tests=["tests/calc.test.mjs"],
        base_root_for_immutability=base_repo,
    )
    assert ok_res.passed is True
    assert ok_res.s_test == 1
    assert ok_res.passed_count == 1
    assert ok_res.failed_count == 0
    assert ok_res.red_to_green_verified is True
    assert ok_res.tests_immutable is True


# --- FR-P9-03 & FR-P9-04: IDE Swarm CLI (worktree -> edit -> submit -> Morning Review) ---


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary required for submit e2e test")
def test_p9_ide_worktree_and_submit_patch_and_research_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "ui_state.json"))
    repo = tmp_path / "flappy-mini"
    _init_git_repo(
        repo,
        {
            "package.json": '{"name":"flappy-mini","type":"module"}\n',
            "src/score.js": "export function stepScore(pipe, birdX) {\n  return birdX > pipe.x ? 1 : 0;\n}\n",
            "tests/score.test.mjs": (
                'import test from "node:test";\n'
                'import assert from "node:assert/strict";\n'
                'import { stepScore } from "../src/score.js";\n'
                'test("scores once per pipe", () => {\n'
                '  const p = { x: 10, scored: false };\n'
                '  assert.equal(stepScore(p, 12), 1);\n'
                '  assert.equal(stepScore(p, 14), 0);\n'
                '});\n'
            ),
        },
    )
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "bug-hunter", role="bug_hunter")
    _write_bot_manifest(repo, "researcher", role="project_researcher")
    _write_bot_manifest(repo, "disabled-bot", role="bug_hunter", enabled=False)
    capsys.readouterr()

    # Disabled bot blocked by bcb worktree
    assert cli.main(["worktree", "disabled-bot", "--repo", str(repo)]) == 1
    capsys.readouterr()

    # Read-only researcher blocked by bcb worktree
    assert cli.main(["worktree", "researcher", "--repo", str(repo)]) == 1
    capsys.readouterr()

    # Bug-hunter provisions isolated worktree cleanly
    assert cli.main(["worktree", "bug-hunter", "--repo", str(repo), "--slug", "score-latch", "--json"]) == 0
    wt_info = json.loads(capsys.readouterr().out)
    wt_path = Path(wt_info["worktree_path"])
    assert wt_path.is_dir()

    # Forbidden .env edit inside worktree fails closed with exit 2
    (wt_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_path), "--summary", "bad"]) == 2
    (wt_path / ".env").unlink()
    capsys.readouterr()

    # Mutating existing tests/ fails G4 immutability with exit 2
    (wt_path / "tests" / "score.test.mjs").write_text("// tampered\n", encoding="utf-8")
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_path), "--summary", "tamper"]) == 2
    subprocess.run(["git", "checkout", "--", "tests/score.test.mjs"], cwd=wt_path, check=True)
    capsys.readouterr()

    # Apply real fix in isolated worktree (uncommitted — bcb submit auto-commits safely inside worktree!)
    (wt_path / "src" / "score.js").write_text(
        "export function stepScore(pipe, birdX) {\n"
        "  if (!pipe.scored && birdX > pipe.x) {\n"
        "    pipe.scored = true;\n"
        "    return 1;\n"
        "  }\n"
        "  return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    rc = cli.main(
        [
            "submit",
            "bug-hunter",
            "--repo",
            str(repo),
            "--worktree",
            str(wt_path),
            "--summary",
            "Latch pipe.scored once per pipe pass.",
            "--regression-test",
            "tests/score.test.mjs",
            "--json",
        ]
    )
    assert rc == 0
    sub_out = json.loads(capsys.readouterr().out)
    assert sub_out["s_test"] == 1
    assert sub_out["red_to_green_verified"] is True
    assert sub_out["rebase_status"] == "CLEAN"
    assert not wt_path.exists()

    # Main repo still unmodified until human applies in Morning Review
    assert "pipe.scored = true" not in (repo / "src" / "score.js").read_text(encoding="utf-8")

    state = actions.get_dashboard_state(repo_path=repo)
    assert len(state["proposals"]) == 1
    prop = state["proposals"][0]
    assert prop["proposal_id"] == sub_out["proposal_id"]
    assert prop["merge_ready"] is True
    assert prop["integrity_error"] is None
    bug_item = next(b for b in state["bots"] if b["name"] == "bug-hunter")
    assert bug_item["runs_today"] == 1
    assert bug_item["stage"] == "ready"
    disabled_item = next(b for b in state["bots"] if b["name"] == "disabled-bot")
    assert disabled_item["manifest_enabled"] is False

    # FR-P9-11: Apply returns short SHA and undo hint
    prev = actions.preview_action(proposal_id=prop["proposal_id"], action="apply", repo_path=repo)
    conf = actions.confirm_action(approval_id=prev["approval_id"], repo_path=repo)
    assert conf["outcome"] == "ok"
    assert "Applied" in conf["detail"]
    assert "undo: git reset --hard HEAD~1" in conf["detail"]

    # Mode B: Research digest submission
    digest_md = tmp_path / "digest.md"
    digest_md.write_text("# Architecture Digest\n\nVerified read-only summary.", encoding="utf-8")
    assert (
        cli.main(
            [
                "submit",
                "researcher",
                "--repo",
                str(repo),
                "--digest-file",
                str(digest_md),
                "--summary",
                "Flappy mini digest",
                "--json",
            ]
        )
        == 0
    )
    res_out = json.loads(capsys.readouterr().out)
    assert res_out["rebase_status"] == "DIGEST"
    st_after = actions.get_dashboard_state(repo_path=repo)
    assert any(p["proposal_id"] == res_out["proposal_id"] and p["rebase_status"] == "DIGEST" for p in st_after["proposals"])


# --- FR-P9-07 & FR-P9-09: Workspaces Switcher, recent_repos.json, init_repo, 7-Tool MCP Lock ---


def test_p9_workspaces_recent_repos_init_repo_and_mcp_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_state_path = tmp_path / "cfg" / "ui_state.json"
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(ui_state_path))
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(tmp_path / "absent-projects.json"))

    repo_a = tmp_path / "repo-a"
    _init_git_repo(repo_a)
    repo_b = tmp_path / "repo-b-node"
    _init_git_repo(
        repo_b,
        {
            "package.json": '{"name":"repo-b","type":"module"}\n',
            "tests/app.test.mjs": 'import test from "node:test"; test("ok", () => {});\n',
        },
    )

    # Save selection to repo_b records recent_repos cleanly while preserving 5-key ui_state
    actions.save_ui_state(active_tab="workshop", selected_repo=str(repo_b))
    state_a = mcp_server.app_get_dashboard_state(repo_path=str(repo_a))
    assert set(state_a["ui_state"].keys()) == {"selected_repo", "active_tab", "expanded_id", "filter_role", "workshop_theme"}
    ws_paths = [w["repo_path"] for w in state_a["workspaces"]]
    assert str(repo_a.resolve()) in ws_paths
    assert str(repo_b.resolve()) in ws_paths

    # init_repo 2-step flow auto-detects node --test and scaffolds 4 starter semi/ide bots without overwrite
    (repo_b / ".bots").mkdir(parents=True, exist_ok=True)
    custom_md = repo_b / ".bots" / "bug-hunter.md"
    custom_content = "---\nname: bug-hunter\nrole: bug_hunter\nmode: semi\nllm_backend: ide\nmodel_tier: tier_2_balanced\ngoal: Keep custom bug hunter.\nallowed_tools: [read_file]\n---\n\nCustom.\n"
    custom_md.write_text(custom_content, encoding="utf-8")

    prev_init = mcp_server.app_preview_action(
        proposal_id="",
        action="init_repo",
        repo_path=str(repo_b),
        payload={"include_starter_bots": True},
    )
    assert "approval_id" in prev_init
    assert '["node", "--test"]' in prev_init["preview"]["detail"]
    conf_init = mcp_server.app_confirm_action(approval_id=prev_init["approval_id"], repo_path=str(repo_b))
    assert conf_init["outcome"] == "ok"
    assert custom_md.read_text(encoding="utf-8") == custom_content  # Never overwrote existing manifest!
    assert (repo_b / ".bots" / "security-hunter.md").is_file()
    assert (repo_b / ".bots" / "improver.md").is_file()
    assert (repo_b / ".bots" / "researcher.md").is_file()
    assert spec.load_repo_config(repo_b / ".bcb" / "config.yaml", repo_root=repo_b).test_command == ("node", "--test")

    # Non-git dir blocked by init_repo
    non_git = tmp_path / "not-git"
    non_git.mkdir()
    bad_init = actions.preview_action(proposal_id="", action="init_repo", repo_path=str(non_git))
    assert "error" in bad_init

    # MCP 7-tool lock remains unchanged
    async def _list():
        async with Client(mcp_server.mcp) as client:
            return await client.list_tools()

    tools = asyncio.run(_list())
    assert len(tools) == 7
    visible = [t.name for t in tools if (t.meta or {}).get("ui", {}).get("visibility") != ["app"]]
    assert visible == ["open_bcb_dashboard"]


def test_p9_audit_regressions_security_node_oracle_and_registered_workspaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BCB_UI_STATE_PATH", str(tmp_path / "cfg" / "ui_state.json"))
    reg_file = tmp_path / "projects.json"
    repo_reg = tmp_path / "registered-proj"
    _init_git_repo(repo_reg)
    reg_file.write_text(
        json.dumps({"projects": {"registered-proj": {"repo": str(repo_reg), "name": "Registered Proj", "tag": "REG"}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOSYSTEM_REGISTRY_PATH", str(reg_file))

    repo = tmp_path / "audit-repo"
    _init_git_repo(repo, {"src/app.py": "x = 1\n", "tests/test_app.py": "def test_ok():\n    assert True\n"})
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "bug-hunter", role="bug_hunter")
    capsys.readouterr()

    # 1. Registered WorkspaceAdapter targets appear in state["workspaces"]
    st = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
    assert any(w["repo_path"] == str(repo_reg.resolve()) and w["source"] == "registered" for w in st["workspaces"])

    # 2. init_repo accepts explicit test_command without NameError and handles non-dir .bots cleanly
    bad_file_repo = tmp_path / "bad-file-repo"
    _init_git_repo(bad_file_repo)
    (bad_file_repo / ".bots").write_text("not a dir", encoding="utf-8")
    err_file = actions.preview_action(proposal_id="", action="init_repo", repo_path=str(bad_file_repo))
    assert "error" in err_file

    custom_init_repo = tmp_path / "custom-init"
    _init_git_repo(custom_init_repo)
    ok_custom = actions.preview_action(
        proposal_id="",
        action="init_repo",
        repo_path=str(custom_init_repo),
        payload={"test_command": ["pytest", "-q"]},
    )
    assert "approval_id" in ok_custom

    # 3. Node test output containing "1 passed" inside a test name does not mask ℹ fail 1
    p_c, f_c, f_name, _ = oracle.parse_pytest_output(
        "✖ handles 1 passed case\nℹ tests 2\nℹ pass 1\nℹ fail 1\n"
    )
    assert p_c == 1 and f_c == 1 and f_name == "handles 1 passed case"

    # 4. bcb submit enforces dirty-main guard, subdir depth == 1, paused ledger guard, space forbidden path, and symlink
    assert cli.main(["worktree", "bug-hunter", "--repo", str(repo), "--slug", "audit", "--json"]) == 0
    wt_dir = Path(json.loads(capsys.readouterr().out)["worktree_path"])

    # Dirty main fails exit 2
    (repo / "src" / "app.py").write_text("x = 99\n", encoding="utf-8")
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_dir), "--summary", "dirty"]) == 2
    subprocess.run(["git", "checkout", "--", "src/app.py"], cwd=repo, check=True)

    # Subdirectory worktree path rejected cleanly by CLI (exit 1 + stderr)
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_dir / "src"), "--summary", "sub"]) == 1
    assert "immediate directory" in capsys.readouterr().err

    # Space-containing forbidden path fails exit 2
    space_dir = wt_dir / "dir with space"
    space_dir.mkdir(parents=True, exist_ok=True)
    (space_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_dir), "--summary", "space"]) == 2
    capsys.readouterr()
    shutil.rmtree(space_dir)

    # Symlink in worktree fails exit 2
    (wt_dir / "src" / "link.py").symlink_to(repo / "src" / "app.py")
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_dir), "--summary", "sym"]) == 2
    capsys.readouterr()
    (wt_dir / "src" / "link.py").unlink()

    # Ledger paused bot blocked by check_pre_run_guards (exit 1 + stderr)
    actions.toggle_bot("audit-repo::bug-hunter", False, repo_path=repo)
    assert cli.main(["submit", "bug-hunter", "--repo", str(repo), "--worktree", str(wt_dir), "--summary", "paused"]) == 1
    err_paused = capsys.readouterr().err.lower()
    assert "pause" in err_paused or "disable" in err_paused or "blocked" in err_paused

