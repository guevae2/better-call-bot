"""Open-source release hygiene & self-contained packaging gate (`v1.12.1`)."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

from better_call_bot import __version__
from better_call_bot.linter import validate_markdown_note

REPO_ROOT = Path(__file__).resolve().parents[1]

# Constructed via concatenation so this test file never self-matches repo scans.
FORBIDDEN_PERSONAL_STRINGS = (
    "/home/" + "ed",
    "/Users/" + "ed",
    "Obsidian " + "Vault",
    "Obsidian%20" + "Vault",
    "95-google-" + "ecosystem",
    "c4564794-" + "a9e4-43fd-8b83-1e58bb6842ba",
)

SECRET_TOKEN_PATTERNS = (
    ("google_api_key", re.compile(r"AI" + r"za[0-9A-Za-z_-]{20,}")),
    ("google_aq_key", re.compile(r"AQ" + r"\.[0-9A-Za-z_-]{20,}")),
    ("github_classic_pat", re.compile(r"gh" + r"p_[0-9A-Za-z]{20,}")),
    ("github_oauth_token", re.compile(r"gh" + r"o_[0-9A-Za-z]{20,}")),
    ("github_fine_pat", re.compile(r"github_" + r"pat_[0-9A-Za-z_]{20,}")),
    ("sk_api_key", re.compile(r"(?<![A-Za-z0-9_-])sk" + r"-[0-9A-Za-z]{20,}")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE " + r"KEY-----")),
)

REQUIRED_OSS_FILES = (
    "LICENSE",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "AGENTS.md",
)

PUBLIC_DOCS_TO_LINT = (
    "README.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "AGENTS.md",
    "docs/ARCHITECTURE.md",
    "docs/specs/README.md",
    "SPEC.md",
    "skills/better-call-bot/SKILL.md",
    "skills/bcb/SKILL.md",
)

BUNDLED_SKILLS = (
    "better-call-bot",
    "bcb",
)


def _tracked_and_oss_files() -> list[Path]:
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    rel_paths = set(proc.stdout.splitlines())
    rel_paths.update(REQUIRED_OSS_FILES)
    rel_paths.add("tests/test_oss_hygiene.py")
    for name in BUNDLED_SKILLS:
        rel_paths.add(f"plugin/better-call-bot/skills/{name}/SKILL.md")
    return sorted(REPO_ROOT / rel for rel in rel_paths if (REPO_ROOT / rel).is_file())


def test_standard_open_source_files_and_metadata() -> None:
    for rel in REQUIRED_OSS_FILES:
        path = REPO_ROOT / rel
        assert path.is_file(), f"Missing required open-source file: {rel}"
        assert path.read_text(encoding="utf-8").strip(), f"Empty open-source file: {rel}"

    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["version"] == __version__
    assert project.get("license") == "Apache-2.0"
    assert project.get("authors"), "pyproject.toml must declare [project].authors"
    assert project.get("keywords"), "pyproject.toml must declare [project].keywords"
    urls = project.get("urls", {})
    for key in ("Homepage", "Repository", "Issues", "Changelog"):
        assert urls.get(key, "").startswith("https://github.com/guevae2/better-call-bot"), (
            f"pyproject.toml [project.urls].{key} missing or invalid"
        )

    gitignore_lines = {
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for entry in (".bots/retired/", ".env", ".ecosystem.json", ".bcb/", ".bot-proposals/"):
        assert entry in gitignore_lines, f".gitignore missing required entry: {entry}"


def test_zero_personal_paths_in_tracked_files() -> None:
    hits: list[str] = []
    for path in _tracked_and_oss_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle in FORBIDDEN_PERSONAL_STRINGS:
            if needle in text:
                hits.append(f"{rel}: contains forbidden personal string {needle!r}")
    assert not hits, f"Personal path hygiene violations: {hits}"


def test_zero_real_secret_tokens_in_non_test_tracked_files() -> None:
    hits: list[str] = []
    for path in _tracked_and_oss_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel.startswith("tests/") or rel == "ui/test.mjs":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for label, pattern in SECRET_TOKEN_PATTERNS:
            if pattern.search(text):
                hits.append(f"{rel}: matched secret pattern {label}")
    assert not hits, f"Secret token hygiene violations: {hits}"


def test_bundled_plugin_skills_are_real_files_and_match_source() -> None:
    dot_gem = "." + "gemini"
    for name in BUNDLED_SKILLS:
        src = REPO_ROOT / "skills" / name / "SKILL.md"
        bundled = REPO_ROOT / "plugin" / "better-call-bot" / "skills" / name / "SKILL.md"
        assert src.is_file(), f"Missing canonical skill: {src}"
        assert bundled.exists(), f"Missing bundled plugin skill: {bundled}"
        assert not bundled.is_symlink(), f"Bundled skill must be a real file, not a symlink: {bundled}"
        assert bundled.is_file()

        src_text = src.read_text(encoding="utf-8")
        bundled_text = bundled.read_text(encoding="utf-8")
        assert bundled_text == src_text, f"Bundled plugin skill out of sync with {src}"
        assert dot_gem not in bundled_text
        validate_markdown_note(bundled_text, field_name=str(bundled), check_banned_prose=True)


def test_public_docs_pass_vendor_neutral_lint() -> None:
    dot_gem = "." + "gemini"
    for rel in PUBLIC_DOCS_TO_LINT:
        path = REPO_ROOT / rel
        assert path.is_file(), f"Missing public doc: {rel}"
        text = path.read_text(encoding="utf-8")
        assert dot_gem not in text, f"{rel} must not contain internal host path markers"
        validate_markdown_note(text, field_name=rel, check_banned_prose=True)


def test_release_version_parity_and_dashboard_bundle_clean() -> None:
    plugin_json = json.loads((REPO_ROOT / "plugin" / "better-call-bot" / "plugin.json").read_text(encoding="utf-8"))
    ui_pkg = json.loads((REPO_ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
    ui_lock = json.loads((REPO_ROOT / "ui" / "package-lock.json").read_text(encoding="utf-8"))
    dashboard = (REPO_ROOT / "src" / "better_call_bot" / "static" / "dashboard.html").read_text(encoding="utf-8")

    assert plugin_json["version"] == __version__
    assert ui_pkg["version"] == __version__
    assert ui_lock["version"] == __version__
    assert ui_lock["packages"][""]["version"] == __version__
    assert f"v{__version__}" in dashboard
    assert ("/home/" + "ed") not in dashboard
