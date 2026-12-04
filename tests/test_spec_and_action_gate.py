"""Phase 1 tests (10/10) for `.bots/*.md`, 4-tier mode precedence, `ActionVerdict`, linter, and isolation."""

from __future__ import annotations

from pathlib import Path
import re
import pytest

from better_call_bot import action_gate, linter, spec

VALID_AUTO_SPEC = """---
name: bug-hunter-core
role: bug_hunter
mode: auto
enabled: true
version: 1.0.0
model_tier: tier_1_local
llm_backend: local_http
llm_endpoint: "http://127.0.0.1:8080/v1/chat/completions"
goal: "Reproduce failing tests in isolated worktrees and stage minimal red-to-green fixes."
trigger:
  type: schedule
  cron: "30 1 * * *"
  watch_globs:
    - "src/**/*.py"
  cooldown_seconds: 300
allowed_tools:
  - read_file
  - search_ast
  - git_diff_readonly
  - git_blame_context
  - write_worktree_file
  - run_oracle_suite
forbidden_paths:
  - ".env*"
  - ".github/workflows/*"
  - "src/migrations/production/*"
gate_thresholds:
  min_oracle_score: 0.75
  max_blast_radius: 0.20
  delivery: local_bundle
resource_limits:
  max_retries: 2
  max_turns: 12
  max_runs_per_day: 6
  max_tokens_per_execution: 16384
  hourly_token_cap: 65536
  max_daily_proposals: 10
  cost_cap_usd: 2.00
  watchdog_timeout_seconds: 1800
---
# Worker Instructions
Reproduce the failure with a new regression test before editing code.
"""


def _write_spec(bots_dir: Path, filename: str, content: str) -> Path:
    bots_dir.mkdir(parents=True, exist_ok=True)
    p = bots_dir / filename
    p.write_text(content, encoding="utf-8")
    return p


def test_spec_valid_auto_and_unicode_line_breaks(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    unicode_content = VALID_AUTO_SPEC.replace("\n", "\u2028", 3).replace("\n", "\r\n", 3)
    p = _write_spec(bots_dir, "bug.md", unicode_content)

    parsed = spec.load_bot_spec(p, bots_dir)
    assert parsed.name == "bug-hunter-core"
    assert parsed.role == "bug_hunter"
    assert parsed.mode == "auto"
    assert parsed.model_tier == "tier_1_local"
    assert parsed.gate_thresholds.min_oracle_score == 0.75
    assert parsed.resource_limits.max_retries == 2
    assert len(parsed.manifest_sha256) == 64


def test_spec_valid_semi_ide_readonly(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    semi_spec = VALID_AUTO_SPEC.replace("mode: auto", "mode: semi")
    semi_spec = semi_spec.replace("llm_backend: local_http", "llm_backend: ide")
    semi_spec = semi_spec.replace('llm_endpoint: "http://127.0.0.1:8080/v1/chat/completions"\n', "")
    semi_spec = semi_spec.replace("  - write_worktree_file\n", "")
    p = _write_spec(bots_dir, "semi.md", semi_spec)

    parsed = spec.load_bot_spec(p, bots_dir)
    assert parsed.mode == "semi"
    assert parsed.llm_backend == "ide"
    assert "write_worktree_file" not in parsed.allowed_tools


def test_spec_four_tier_mode_precedence(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "version: 1\ndefault_mode: semi\nworker_overrides:\n  bug-hunter-core: auto\n",
        encoding="utf-8",
    )
    repo_cfg = spec.load_repo_config(cfg_path)

    # 1. CLI overrides everything
    assert spec.resolve_mode("bug-hunter-core", "auto", cli_mode="semi", env={"BCB_MODE": "auto"}, repo_config=repo_cfg) == ("semi", "cli")
    # 2. BCB_MODE env overrides repo_config & manifest
    assert spec.resolve_mode("bug-hunter-core", "semi", env={"BCB_MODE": "auto"}, repo_config=repo_cfg) == ("auto", "env")
    # 3. Repo worker_overrides overrides default_mode & manifest
    assert spec.resolve_mode("bug-hunter-core", "semi", env={}, repo_config=repo_cfg) == ("auto", "repo_config_override")
    # 4. Repo default_mode overrides manifest
    assert spec.resolve_mode("other-bot", "auto", env={}, repo_config=repo_cfg) == ("semi", "repo_config_default")
    # 5. Manifest fallback
    assert spec.resolve_mode("other-bot", "auto", env={}, repo_config=None) == ("auto", "bot_manifest")


def test_spec_rejects_symlink_escape_and_malformed(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    bots_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text(VALID_AUTO_SPEC, encoding="utf-8")
    link = bots_dir / "escape.md"
    link.symlink_to(outside)

    with pytest.raises(spec.BotSpecError, match="escapes"):
        spec.load_bot_spec(link, bots_dir)

    with pytest.raises(spec.BotSpecError, match="not found"):
        spec.load_bot_spec(bots_dir / "missing.md", bots_dir)

    unterminated = _write_spec(bots_dir, "unterminated.md", "---\nname: bad\n")
    with pytest.raises(spec.BotSpecError, match="Unterminated"):
        spec.load_bot_spec(unterminated, bots_dir)


def test_spec_rejects_disallowed_tools_and_caps(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    p_semi_write = _write_spec(bots_dir, "sw.md", VALID_AUTO_SPEC.replace("mode: auto", "mode: semi"))
    with pytest.raises(spec.BotSpecError, match="forbidden in 'mode: semi'"):
        spec.load_bot_spec(p_semi_write, bots_dir)

    p_res_write = _write_spec(bots_dir, "rw.md", VALID_AUTO_SPEC.replace("role: bug_hunter", "role: project_researcher"))
    with pytest.raises(spec.BotSpecError, match="project_researcher"):
        spec.load_bot_spec(p_res_write, bots_dir)

    p_shell = _write_spec(bots_dir, "sh.md", VALID_AUTO_SPEC.replace("  - read_file", "  - bash_exec"))
    with pytest.raises(spec.BotSpecError) as exc_sh:
        spec.load_bot_spec(p_shell, bots_dir)
    assert exc_sh.value.line is not None

    p_cd = _write_spec(bots_dir, "cd.md", VALID_AUTO_SPEC.replace("cooldown_seconds: 300", "cooldown_seconds: 30"))
    with pytest.raises(spec.BotSpecError, match="cooldown_seconds must be >= 60"):
        spec.load_bot_spec(p_cd, bots_dir)

    p_ret = _write_spec(bots_dir, "ret.md", VALID_AUTO_SPEC.replace("max_retries: 2", "max_retries: 4"))
    with pytest.raises(spec.BotSpecError, match="max_retries must be in 0..2"):
        spec.load_bot_spec(p_ret, bots_dir)

    p_turns = _write_spec(bots_dir, "turns.md", VALID_AUTO_SPEC.replace("max_turns: 12", "max_turns: 20"))
    with pytest.raises(spec.BotSpecError, match="max_turns must be in 1..15"):
        spec.load_bot_spec(p_turns, bots_dir)


def test_spec_tos_colab_ngrok_oauth_and_loopback_guards(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    ipv6_spec = VALID_AUTO_SPEC.replace(
        "http://127.0.0.1:8080/v1/chat/completions",
        "http://[::1]:8080/v1/chat/completions",
    )
    p_ok = _write_spec(bots_dir, "ipv6.md", ipv6_spec)
    assert spec.load_bot_spec(p_ok, bots_dir).llm_endpoint == "http://[::1]:8080/v1/chat/completions"

    for bad_name, bad_ep in (
        ("remote.md", "http://10.0.0.42:8080/v1/chat/completions"),
        ("colab.md", "https://colab.research.google.com/drive/12345"),
        ("ngrok.md", "https://demo-tunnel.ngrok-free.app/v1/chat/completions"),
        ("cf.md", "https://worker-box.trycloudflare.com/v1/chat/completions"),
    ):
        p_bad = _write_spec(
            bots_dir,
            bad_name,
            VALID_AUTO_SPEC.replace("http://127.0.0.1:8080/v1/chat/completions", bad_ep),
        )
        with pytest.raises(spec.BotSpecError):
            spec.load_bot_spec(p_bad, bots_dir)

    p_oauth = _write_spec(bots_dir, "oauth.md", VALID_AUTO_SPEC + "\nRead ~/.gemini/oauth_creds.json.\n")
    with pytest.raises(spec.BotSpecError, match="OAuth"):
        spec.load_bot_spec(p_oauth, bots_dir)


def test_action_verdict_single_authority_and_safe_downgrade(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    p_auto = _write_spec(bots_dir, "auto.md", VALID_AUTO_SPEC)
    auto_spec = spec.load_bot_spec(p_auto, bots_dir)

    # CLI downgrades auto bot -> semi: strips write_worktree_file and enables pre-approval
    verdict = action_gate.evaluate_action_verdict(auto_spec, cli_mode="semi")
    assert verdict.resolved_mode == "semi"
    assert verdict.mode_source == "cli"
    assert verdict.requires_pre_approval is True
    assert "write_worktree_file" not in verdict.allowed_tools

    # Attempting to upgrade a semi+ide spec to auto via CLI fails closed
    semi_ide = (
        VALID_AUTO_SPEC.replace("mode: auto", "mode: semi")
        .replace("llm_backend: local_http", "llm_backend: ide")
        .replace('llm_endpoint: "http://127.0.0.1:8080/v1/chat/completions"\n', "")
        .replace("  - write_worktree_file\n", "")
    )
    p_semi = _write_spec(bots_dir, "semi.md", semi_ide)
    semi_spec = spec.load_bot_spec(p_semi, bots_dir)
    with pytest.raises(spec.BotSpecError, match="valid only when mode is 'semi'"):
        action_gate.evaluate_action_verdict(semi_spec, cli_mode="auto")


def test_action_verdict_mismatch_and_forbidden_path_rejected(tmp_path: Path) -> None:
    bots_dir = tmp_path / ".bots"
    p_auto = _write_spec(bots_dir, "auto.md", VALID_AUTO_SPEC)
    parsed = spec.load_bot_spec(p_auto, bots_dir)
    verdict = action_gate.evaluate_action_verdict(parsed)

    # Matching alignment passes
    action_gate.verify_verdict_alignment(
        verdict,
        mode="auto",
        verdict_sha256=verdict.verdict_sha256,
        requested_tools=["read_file", "write_worktree_file"],
        target_paths=["src/app.py"],
    )

    with pytest.raises(action_gate.ActionVerdictMismatchError, match="resolved_mode"):
        action_gate.verify_verdict_alignment(verdict, mode="semi")

    with pytest.raises(action_gate.ActionVerdictMismatchError, match="forbidden_paths"):
        action_gate.verify_verdict_alignment(verdict, target_paths=[".github/workflows/ci.yml"])

    with pytest.raises(action_gate.ActionVerdictMismatchError, match="not permitted"):
        action_gate.verify_verdict_alignment(verdict, requested_tools=["bash_exec"])


def test_linter_secrets_banned_prose_caps_and_archive_to_old(tmp_path: Path) -> None:
    fake_secret = "ghp_" + "AbCdEf1234567890GhIjKlMn"
    with pytest.raises(linter.LintError) as exc_info:
        linter.validate_markdown_note(f"# Report\ntoken: {fake_secret}\n")
    assert fake_secret not in str(exc_info.value)
    assert "[REDACTED:" in linter.redact_secrets(f"leak={fake_secret}")

    with pytest.raises(linter.LintError, match="AI vendor/model name"):
        linter.validate_markdown_note("Ask Claude to review this.")

    linter.validate_markdown_note(
        "Use `llama.cpp` locally; see [reference](https://example.com/gemini-docs)."
    )

    with pytest.raises(linter.LintError, match="exceeds maximum size"):
        linter.validate_markdown_note("a" * (linter.MAX_NOTE_BYTES + 1))

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    note1 = inbox / "plan.md"
    note1.write_text("v1", encoding="utf-8")
    a1 = linter.archive_to_old(note1, root_dir=tmp_path)
    note2 = inbox / "plan.md"
    note2.write_text("v2", encoding="utf-8")
    a2 = linter.archive_to_old(note2, root_dir=tmp_path)
    assert a1 != a2
    assert a1.read_text(encoding="utf-8") == "v1"
    assert a2.read_text(encoding="utf-8") == "v2"


def test_isolation_zero_gcp_or_google_auth_dependencies() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    pyproject_text = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert "google-cloud" not in pyproject_text
    assert "google-auth" not in pyproject_text

    forbidden_import = re.compile(
        r"^\s*(?:from|import)\s+(?:google\.cloud|google\.auth|googleapiclient)\b", re.M
    )
    for py_file in (repo_root / "src" / "better_call_bot").rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert not forbidden_import.search(content), f"Forbidden GCP/Auth import in {py_file}"


def test_spec_rejects_nat64_ipv4compat_multicast_and_empty_test_command(tmp_path: Path) -> None:
    for bad_ep in (
        "https://[64:ff9b::169.254.169.254]/v1",
        "https://[::127.0.0.1]/v1",
        "https://224.0.0.1/v1",
        "https://[ff02::1]/v1",
    ):
        with pytest.raises(spec.BotSpecError):
            spec.validate_backend_config("official_api", "auto", llm_endpoint=bad_ep)

    cfg = tmp_path / "config.yaml"
    cfg.write_text("version: 1\noracle:\n  test_command: []\n", encoding="utf-8")
    with pytest.raises(spec.BotSpecError, match="non-empty"):
        spec.load_repo_config(cfg)
