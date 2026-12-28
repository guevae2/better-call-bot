"""Phase 12 (`v1.7.0`) tests for --auto-stage sprint handoffs, fair generated-bundle S_blast, complete --proposal-id, worktree alias, --allow-test-edit audit, /bcb skill, and version parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tomllib

from fastmcp import Client
import pytest

from better_call_bot import __version__, actions, cli, mcp_server, sprint
from better_call_bot.gates import judge, stop_policy
from better_call_bot.linter import MAX_NOTE_BYTES, validate_markdown_note

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin" / "better-call-bot"
UI_DIR = REPO_ROOT / "ui"


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "BCB Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "bcb-test@example.com"], cwd=repo, check=True, capture_output=True)
    payload = files or {
        "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        "src/__init__.py": "",
        "src/app.py": "def add(a, b):\n    return a + b\n",
        "tests/test_app.py": "from src.app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    }
    for rel, content in payload.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=repo, check=True, capture_output=True)


def _write_bot_manifest(repo: Path, name: str, *, role: str = "custom", enabled: bool = True) -> Path:
    bots_dir = repo / ".bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    p = bots_dir / f"{name}.md"
    p.write_text(
        "---\n"
        f"name: {name}\n"
        f"role: {role}\n"
        "mode: semi\n"
        f"enabled: {'true' if enabled else 'false'}\n"
        'version: "1.0.0"\n'
        "model_tier: tier_2_balanced\n"
        "llm_backend: ide\n"
        f"goal: Run {name} safely.\n"
        "trigger:\n"
        "  type: manual\n"
        "  cooldown_seconds: 60\n"
        "allowed_tools:\n"
        "  - read_file\n"
        "  - run_oracle_suite\n"
        "forbidden_paths:\n"
        "  - .git/\n"
        "  - .bcb/\n"
        "---\n"
        f"Instructions for {name}.\n",
        encoding="utf-8",
    )
    return p


def test_p12_auto_stage_handoffs_coalescing_and_stuck_protection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P12-01 & FR-P12-04: --auto-stage updates outgoing/incoming bots safely and coalesces redundant (BUILD, builder)."""
    repo = tmp_path / "p12-sprint"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    for name in ("project-manager", "researcher", "builder", "auditor", "tester"):
        _write_bot_manifest(repo, name, role="custom")
    capsys.readouterr()

    # 1. init --auto-stage puts owner in pulling_inbox
    assert cli.main(
        ["sprint", "init", "sp-v17", "--repo", str(repo), "--goal", "Ship v1.7 ergonomics", "--auto-stage", "--json"]
    ) == 0
    out_init = json.loads(capsys.readouterr().out)
    assert out_init["auto_staged"]["incoming"]["stage"] == "pulling_inbox"

    ledger_path = repo / ".bcb" / "bot-ledger.json"
    led = json.loads(ledger_path.read_text(encoding="utf-8"))
    pm_key = next(k for k in led["bots"] if k.endswith("::project-manager"))
    assert led["bots"][pm_key]["stage"] == "pulling_inbox"

    # 2. Mark auditor STUCK beforehand and verify --auto-stage handoff AWAY from STUCK never clears STUCK
    aud_key = f"{pm_key.split('::')[0]}::auditor"
    stop_policy.record_ledger_run(
        ledger_path, aud_key, trigger_hash="h1", tokens_used=10, status="STUCK", now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    )
    stop_policy.record_bot_stage(ledger_path, aud_key, stage="stuck", stage_note="Blocked on gate")

    # 3. handoff to researcher --auto-stage moves project-manager -> ready and researcher -> pulling_inbox
    assert cli.main(
        ["sprint", "handoff", "sp-v17", "--repo", str(repo), "--phase", "RESEARCH", "--to", "researcher", "--auto-stage", "--json"]
    ) == 0
    out_res = json.loads(capsys.readouterr().out)
    assert out_res["auto_staged"]["outgoing"]["bot"] == "project-manager"
    assert out_res["auto_staged"]["outgoing"]["stage"] == "ready"
    assert out_res["auto_staged"]["incoming"]["bot"] == "researcher"
    assert out_res["auto_staged"]["incoming"]["stage"] == "pulling_inbox"

    # 4. bcb worktree --json exposes BOTH worktree and worktree_path aliases (FR-P12-04)
    assert cli.main(["worktree", "builder", "--repo", str(repo), "--json"]) == 0
    wt_out = json.loads(capsys.readouterr().out)
    assert wt_out["worktree"] == wt_out["worktree_path"]
    wt_path = wt_out["worktree"]

    # 5. attach-worktree --auto-stage moves researcher -> ready, builder -> worktree
    assert cli.main(
        ["sprint", "attach-worktree", "sp-v17", "--repo", str(repo), "--worktree", wt_path, "--owner", "builder", "--auto-stage", "--json"]
    ) == 0
    att_out = json.loads(capsys.readouterr().out)
    hist_len_after_attach = len(att_out["sprint_state"]["history"])

    # 6. Redundant handoff(BUILD, builder) right after attach-worktree coalesces history without duplicate entry
    assert cli.main(
        ["sprint", "handoff", "sp-v17", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--note", "Coding feature", "--auto-stage", "--json"]
    ) == 0
    coal_out = json.loads(capsys.readouterr().out)
    assert len(coal_out["sprint_state"]["history"]) == hist_len_after_attach
    assert coal_out["sprint_state"]["history"][-1]["note"] == "Coding feature"
    assert coal_out["sprint_state"]["audit_loop"] == 0

    # 7. Verify STUCK auditor is NOT clobbered by transition_bot_stage_if_active
    _, changed_stuck = stop_policy.transition_bot_stage_if_active(ledger_path, aud_key, target_stage="ready")
    assert changed_stuck is False
    led_after = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert led_after["bots"][aud_key]["stage"] == "stuck"
    assert led_after["bots"][aud_key]["status"] == "STUCK"

    # 8. abort --auto-stage transitions active builder -> idle
    assert cli.main(["sprint", "abort", "sp-v17", "--repo", str(repo), "--auto-stage", "--json"]) == 0
    abort_out = json.loads(capsys.readouterr().out)
    assert abort_out["sprint_state"]["status"] == "aborted"
    assert abort_out["auto_staged"]["outgoing"]["stage"] == "idle"


def test_p12_fair_generated_bundle_s_blast_and_loc() -> None:
    """FR-P12-02: Compiled bundles do not inflate blast_radius_loc or >4 file penalty; lockfiles stay protected."""
    assert judge.is_generated_bundle_path("dist/voxel_arena.bundle.js") is True
    assert judge.is_generated_bundle_path("static/app.min.js") is True
    assert judge.is_generated_bundle_path("static/app.js.map") is True
    assert judge.is_generated_bundle_path("src/app.js") is False
    assert judge.is_generated_bundle_path("package-lock.json") is False
    assert judge.is_generated_bundle_path("uv.lock") is False

    # 4 hand-authored files + 1 compiled bundle -> S_blast stays 0.0 (not +0.25!)
    s_blast_fair = judge.compute_s_blast(
        files_touched=[
            "src/bot_arena_2d.js",
            "src/voxel_fighter_scene.js",
            "voxel-arena.html",
            "tests/bot_arena_2d.test.mjs",
            "dist/voxel_arena.bundle.js",
        ]
    )
    assert s_blast_fair == 0.0

    # 5 hand-authored files STILL incurs +0.25
    s_blast_five = judge.compute_s_blast(files_touched=["a.py", "b.py", "c.py", "d.py", "e.py"])
    assert s_blast_five == 0.25

    # Lockfiles STILL incur +0.30 security blast penalty
    s_blast_lock = judge.compute_s_blast(files_touched=["src/a.py", "uv.lock"])
    assert s_blast_lock == 0.30

    # count_effective_patch_loc excludes giant compiled bundle lines while preserving real source LOC
    big_bundle_del = "\n".join(f"-old_bundle_line_{i}();" for i in range(500))
    patch = (
        "diff --git a/src/app.py b/src/app.py\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def add(a, b):\n"
        "+    # fixed\n"
        "     return int(a) + int(b)\n"
        "diff --git a/dist/app.bundle.js b/dist/app.bundle.js\n"
        "--- a/dist/app.bundle.js\n"
        "+++ b/dist/app.bundle.js\n"
        "@@ -1,500 +1,1 @@\n"
        f"{big_bundle_del}\n"
        "+new_bundle();\n"
    )
    assert judge.count_effective_patch_loc(patch) == 1

    # Bundle-only patch falls back to raw LOC so blast_radius_loc never collapses to 0
    bundle_only = (
        "diff --git a/dist/app.bundle.js b/dist/app.bundle.js\n"
        "--- a/dist/app.bundle.js\n"
        "+++ b/dist/app.bundle.js\n"
        "@@ -1,1 +1,1 @@\n"
        "-old();\n"
        "+new();\n"
    )
    assert judge.count_effective_patch_loc(bundle_only) == 2


def test_p12_complete_proposal_id_and_allow_test_edit_audit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FR-P12-03 & FR-P12-06: complete --proposal-id validates bundles; submit --allow-test-edit audits override."""
    repo = tmp_path / "p12-submit"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    _write_bot_manifest(repo, "builder", role="custom")
    capsys.readouterr()

    assert cli.main(["sprint", "init", "sp-prop", "--repo", str(repo), "--goal", "Migrate test", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["worktree", "builder", "--repo", str(repo), "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree"])

    # Mutate both src/app.py and existing tests/test_app.py (deliberate refactor)
    (wt / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
    (wt / "tests" / "test_app.py").write_text(
        "from src.app import add\n\ndef test_add():\n    assert add('1', '2') == 3\n",
        encoding="utf-8",
    )

    # 1. Default bcb submit blocks G4 test mutation with actionable recovery_hint
    rc_blocked = cli.main(
        ["submit", "builder", "--repo", str(repo), "--worktree", str(wt), "--summary", "Refactor add()", "--json"]
    )
    assert rc_blocked == 2
    err_json = json.loads(capsys.readouterr().err)
    assert err_json["error"] == "test_immutability_violation"
    assert "--allow-test-edit" in err_json["recovery_hint"]

    # 2. Explicit owner-approved --allow-test-edit succeeds AND writes audit event to .bcb/audit.jsonl
    rc_ok = cli.main(
        [
            "submit",
            "builder",
            "--repo",
            str(repo),
            "--worktree",
            str(wt),
            "--allow-test-edit",
            "--regression-test",
            "tests/test_app.py",
            "--summary",
            "Owner-approved migration of add() test",
            "--json",
        ]
    )
    assert rc_ok == 0
    sub_out = json.loads(capsys.readouterr().out)
    prop_id = sub_out["proposal_id"]

    audit_lines = [
        json.loads(ln)
        for ln in (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert any(
        ev.get("action") == "submit_allow_test_edit"
        and ev.get("bot_name") == "builder"
        and any("tests/test_app.py" in m for m in ev.get("mutated_tests", []))
        for ev in audit_lines
    )

    # 3. sprint complete --proposal-id rejects nonexistent/traversal IDs (exit 2)
    assert cli.main(["sprint", "complete", "sp-prop", "--repo", str(repo), "--proposal-id", "../evil", "--json"]) == 2
    capsys.readouterr()
    assert cli.main(["sprint", "complete", "sp-prop", "--repo", str(repo), "--proposal-id", "missing-id", "--json"]) == 2
    capsys.readouterr()

    # 4. sprint complete --proposal-id <valid> succeeds and persists proposal_id in sprint.json
    assert cli.main(
        ["sprint", "complete", "sp-prop", "--repo", str(repo), "--proposal-id", prop_id, "--auto-stage", "--json"]
    ) == 0
    comp_out = json.loads(capsys.readouterr().out)
    assert comp_out["sprint_state"]["status"] == "completed"
    assert comp_out["sprint_state"]["proposal_id"] == prop_id
    assert sprint.load_sprint_state(repo)["proposal_id"] == prop_id


def test_p12_skills_and_v1_7_0_parity(capsys: pytest.CaptureFixture[str]) -> None:
    """FR-P12-05 & FR-P12-07: /bcb + better-call-bot skills validated clean; 1.7.0 parity & 7-tool MCP lock."""
    for skill_path in (
        REPO_ROOT / "skills" / "better-call-bot" / "SKILL.md",
        REPO_ROOT / "skills" / "bcb" / "SKILL.md",
    ):
        assert skill_path.is_file()
        text = skill_path.read_text(encoding="utf-8")
        assert ".gemini" not in text
        assert len(text.encode("utf-8")) <= MAX_NOTE_BYTES
        validate_markdown_note(text, field_name=skill_path.name, check_banned_prose=True)

    assert __version__ == "1.12.1"
    assert tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"] == "1.12.1"
    assert json.loads((PLUGIN_DIR / "plugin.json").read_text())["version"] == "1.12.1"
    assert json.loads((UI_DIR / "package.json").read_text())["version"] == "1.12.1"
    assert json.loads((UI_DIR / "package-lock.json").read_text())["version"] == "1.12.1"
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "bcb 1.12.1"

    async def _list_tools() -> list[str]:
        async with Client(mcp_server.mcp) as client:
            return sorted(t.name for t in await client.list_tools())

    tools = asyncio.run(_list_tools())
    assert len(tools) == 7
    assert "open_bcb_dashboard" in tools


def test_p12_cycle1_audit_regressions(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Regressions for v1.7.0 Loop-Audit Cycle 1 findings (H1/H2/M3/M4/M5/M6/M7/L1-L3)."""
    # 1. H2: Mixed-case/underscore repo name uses exact repo_root.name::bot_name (matching actions.py & cli.py)
    repo = tmp_path / "My_App.v2"
    _init_git_repo(repo)
    assert cli.main(["init", "--repo", str(repo)]) == 0
    for name in ("project-manager", "builder", "auditor"):
        _write_bot_manifest(repo, name, role="custom")
    capsys.readouterr()

    assert cli.main(
        ["sprint", "init", "sp-c1", "--repo", str(repo), "--goal", "Verify exact key & stuck guard", "--auto-stage", "--json"]
    ) == 0
    capsys.readouterr()
    led = json.loads((repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8"))
    assert "My_App.v2::project-manager" in led["bots"]
    assert "my-app-v2::project-manager" not in led["bots"]

    # 2. M3: Incoming STUCK bot is NEVER clobbered by --auto-stage handoff
    aud_key = "My_App.v2::auditor"
    stop_policy.record_ledger_run(
        repo / ".bcb" / "bot-ledger.json",
        aud_key,
        trigger_hash="h1",
        tokens_used=10,
        status="STUCK",
        now=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
    )
    stop_policy.record_bot_stage(repo / ".bcb" / "bot-ledger.json", aud_key, stage="stuck", stage_note="Still stuck")
    assert cli.main(
        ["sprint", "handoff", "sp-c1", "--repo", str(repo), "--phase", "AUDIT", "--to", "auditor", "--auto-stage", "--json"]
    ) == 0
    out_stuck = json.loads(capsys.readouterr().out)
    assert out_stuck["auto_staged"]["incoming"] is None
    led_after = json.loads((repo / ".bcb" / "bot-ledger.json").read_text(encoding="utf-8"))
    assert led_after["bots"][aud_key]["stage"] == "stuck"
    assert led_after["bots"][aud_key]["status"] == "STUCK"

    # 3. L1: init --force-abort --auto-stage resets previous active sprint bot to idle
    assert cli.main(
        ["sprint", "handoff", "sp-c1", "--repo", str(repo), "--phase", "BUILD", "--to", "builder", "--auto-stage", "--json"]
    ) == 0
    capsys.readouterr()
    assert cli.main(
        ["sprint", "init", "sp-c2", "--repo", str(repo), "--goal", "Replacement sprint", "--force-abort", "--auto-stage", "--json"]
    ) == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["auto_staged"]["outgoing"]["bot"] == "builder"
    assert out_force["auto_staged"]["outgoing"]["stage"] == "idle"

    # 4. M7: SUBMIT -> attach-worktree (BUILD) increments audit_loop & blocks past max_loops
    assert cli.main(["worktree", "builder", "--repo", str(repo), "--json"]) == 0
    wt = Path(json.loads(capsys.readouterr().out)["worktree"])
    assert cli.main(["sprint", "init", "sp-loop", "--repo", str(repo), "--goal", "Loop cap", "--max-loops", "1", "--force-abort", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "handoff", "sp-loop", "--repo", str(repo), "--phase", "SUBMIT", "--to", "builder", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "attach-worktree", "sp-loop", "--repo", str(repo), "--worktree", str(wt), "--owner", "builder", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sprint_state"]["audit_loop"] == 1
    assert cli.main(["sprint", "handoff", "sp-loop", "--repo", str(repo), "--phase", "SUBMIT", "--to", "builder", "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["sprint", "attach-worktree", "sp-loop", "--repo", str(repo), "--worktree", str(wt), "--owner", "builder", "--json"]) == 2
    capsys.readouterr()

    # 5. L2: Whitespace-only --proposal-id fails closed with exit 2
    assert cli.main(["sprint", "complete", "sp-loop", "--repo", str(repo), "--proposal-id", "   ", "--json"]) == 2
    capsys.readouterr()

    # 6. H1 & M6: --allow-test-edit binds allow_test_edit=True in ActionVerdict/state-packet AND logs outcome+proposal_id
    (wt / "src" / "app.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
    (wt / "tests" / "test_app.py").write_text(
        "from src.app import add\n\ndef test_add():\n    assert add('2', '3') == 5\n",
        encoding="utf-8",
    )
    assert cli.main(
        [
            "submit",
            "builder",
            "--repo",
            str(repo),
            "--worktree",
            str(wt),
            "--allow-test-edit",
            "--regression-test",
            "tests/test_app.py",
            "--summary",
            "Owner-approved test update",
            "--json",
        ]
    ) == 0
    sub_ok = json.loads(capsys.readouterr().out)
    prop_id = sub_ok["proposal_id"]
    # Verify bundle packet cryptographically binds allow_test_edit=True via verdict_sha256
    from better_call_bot.action_gate import evaluate_action_verdict
    from better_call_bot.spec import load_bot_spec, load_repo_config

    packet = json.loads((repo / ".bot-proposals" / prop_id / "state-packet.v1.json").read_text(encoding="utf-8"))
    b_spec = load_bot_spec(repo / ".bots" / "builder.md", repo / ".bots")
    r_cfg = load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)
    v_true = cli._enforce_baseline_forbidden_paths(evaluate_action_verdict(b_spec, repo_config=r_cfg, allow_test_edit=True))
    v_false = cli._enforce_baseline_forbidden_paths(evaluate_action_verdict(b_spec, repo_config=r_cfg, allow_test_edit=False))
    assert packet["verdict_sha256"] == v_true.verdict_sha256
    assert packet["verdict_sha256"] != v_false.verdict_sha256
    audit_events = [
        json.loads(ln)
        for ln in (repo / ".bcb" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert any(
        ev.get("action") == "submit_allow_test_edit"
        and ev.get("outcome") == "bundled"
        and ev.get("proposal_id") == prop_id
        for ev in audit_events
    )

    # 7. M4: diff -u without diff --git, ---/+++ body lines in hunks, dotfile .bundle.js, auth/ bundles
    assert judge.is_generated_bundle_path(".bundle.js") is False
    assert judge.is_generated_bundle_path("auth/auth.bundle.js") is False
    assert judge.is_generated_bundle_path("Cargo.lock") is False
    diff_u = (
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,1 +1,2 @@\n"
        "-x = 1\n"
        "+x = 2\n"
        "+y = 3\n"
        "--- a/dist/app.bundle.js\n"
        "+++ b/dist/app.bundle.js\n"
        "@@ -1,2 +1,1 @@\n"
        "-old1()\n"
        "-old2()\n"
        "+new1()\n"
    )
    assert judge.count_effective_patch_loc(diff_u) == 3

    fmt_patch = (
        "diff --git a/doc.md b/doc.md\n"
        "--- a/doc.md\n"
        "+++ b/doc.md\n"
        "@@ -1,2 +1,2 @@\n"
        "----\n"
        "++++\n"
        " keep\n"
        "-- \n"
        "2.45.0\n"
        "- commit bullet outside hunk\n"
    )
    assert judge.count_effective_patch_loc(fmt_patch) == 2
