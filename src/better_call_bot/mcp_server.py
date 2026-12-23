"""FastMCP App stdio server (`bcb-mcp`) for Better Call Bot For Review."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import os
from pathlib import Path
import sys
from typing import Any, Literal

from fastmcp import FastMCP
from fastmcp.tools import ToolResult

from better_call_bot import actions
from better_call_bot.linter import redact_secrets

APP_URI = "ui://bcb/dashboard.html"
APP_MIME_TYPE = "text/html;profile=mcp-app"
APP_ONLY_META: dict[str, Any] = {"ui": {"visibility": ["app"]}}
DASHBOARD_TOOL_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "BCB For Review"},
            {"type": "global", "title": "BCB Command Center"},
        ]
    },
}

mcp = FastMCP("better-call-bot")


def _static_dashboard_path() -> Path:
    override = os.environ.get("BCB_DASHBOARD_HTML", "").strip()
    if override:
        if "\x00" in override or ".." in override.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid BCB_DASHBOARD_HTML path '{override}'.")
        return Path(os.path.realpath(override))
    return Path(__file__).resolve().parent / "static" / "dashboard.html"


@mcp.resource(
    APP_URI,
    name="BCB For Review UI",
    mime_type=APP_MIME_TYPE,
    meta={"ui": {"prefersBorder": False}},
)
def dashboard_html() -> str:
    """Serve the self-contained MCP App HTML bundle."""
    path = _static_dashboard_path()
    if not path.is_file():
        raise FileNotFoundError(f"Dashboard HTML bundle not found: {path}")
    return path.read_text(encoding="utf-8")


def _compact_summary_text(repo_name: str, pending_count: int, stuck_count: int) -> str:
    safe_name = (repo_name or "workspace")[:80]
    text = f"BCB For Review ({safe_name}): {pending_count} pending, {stuck_count} STUCK."
    encoded = text.encode("utf-8")
    if len(encoded) > 512:
        text = encoded[:509].decode("utf-8", errors="ignore") + "..."
    return text


@mcp.tool(
    name="open_bcb_dashboard",
    title="BCB For Review",
    description="Open the Better Call Bot For Review dashboard.",
    meta=DASHBOARD_TOOL_META,
)
def open_bcb_dashboard(
    repo_path: str | None = None,
    tab: Literal["workshop", "morning_review", "fleet", "history"] | None = None,
) -> ToolResult:
    """Launch-safe single model-visible entrypoint for the For Review MCP App."""
    explicit_repo = bool(isinstance(repo_path, str) and repo_path.strip())
    explicit_tab = isinstance(tab, str) and tab in actions.VALID_TABS
    valid_tab = tab if explicit_tab else actions.DEFAULT_ACTIVE_TAB
    state = actions.get_dashboard_state(repo_path=repo_path, run_conflict_tagger=False)
    pending_count = len(state["proposals"])
    stuck_count = sum(1 for item in state["exceptions"] if item.get("kind") == "STUCK")
    resolved_repo = str(state["repo_path"])
    text = _compact_summary_text(Path(resolved_repo).name, pending_count, stuck_count)
    return ToolResult(
        content=text,
        structured_content={
            "repo_path": resolved_repo,
            "tab": valid_tab,
            "pending_count": pending_count,
            "stuck_count": stuck_count,
            "explicit_repo": explicit_repo,
            "explicit_tab": explicit_tab,
        },
    )


@mcp.tool(meta=APP_ONLY_META)
def app_get_dashboard_state(
    repo_path: str | None = None,
    run_conflict_tagger: bool = True,
) -> dict[str, Any]:
    """APP_ONLY: Fetch ranked proposals, exceptions, bot fleet status, repo config, and UI preferences."""
    try:
        return actions.get_dashboard_state(
            repo_path=repo_path,
            run_conflict_tagger=run_conflict_tagger,
        )
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


@mcp.tool(meta=APP_ONLY_META)
def app_preview_action(
    proposal_id: str = "",
    action: Literal[
        "apply",
        "draft_pr",
        "revise",
        "dismiss",
        "upsert_bot",
        "update_repo_config",
        "queue_task",
        "clear_stuck",
        "init_repo",
        "test_intelligence",
        "index_memory",
        "clean_orphans",
    ] = "apply",
    repo_path: str | None = None,
    note: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """APP_ONLY: Dry-run a proposal or workspace configuration action and mint a single-use 300s `approval_id`."""
    try:
        return actions.preview_action(
            proposal_id=proposal_id,
            action=action,
            repo_path=repo_path,
            note=note,
            payload=payload,
        )
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


@mcp.tool(meta=APP_ONLY_META)
def app_confirm_action(
    approval_id: str,
    repo_path: str | None = None,
) -> dict[str, Any]:
    """APP_ONLY: Consume a single-use 300s `approval_id`, execute the bound action, and audit."""
    try:
        return actions.confirm_action(approval_id=approval_id, repo_path=repo_path)
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


@mcp.tool(meta=APP_ONLY_META)
def app_toggle_bot(
    bot_key: str,
    enabled: bool,
    repo_path: str | None = None,
) -> dict[str, Any]:
    """APP_ONLY: Enable or disable a bot in `.bcb/bot-ledger.json` and append to audit log."""
    try:
        return actions.toggle_bot(bot_key=bot_key, enabled=enabled, repo_path=repo_path)
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


@mcp.tool(meta=APP_ONLY_META)
def app_save_ui_state(
    active_tab: Literal["workshop", "morning_review", "fleet", "history"],
    selected_repo: str | None = None,
    expanded_id: str | None = None,
    filter_role: str = "all",
    workshop_theme: Literal["studio", "skyship", "island", "cyber"] = "studio",
) -> dict[str, Any]:
    """APP_ONLY: Persist UI preferences atomically across reloads."""
    try:
        return actions.save_ui_state(
            active_tab=active_tab,
            selected_repo=selected_repo,
            expanded_id=expanded_id,
            filter_role=filter_role,
            workshop_theme=workshop_theme,
        )
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


@mcp.tool(meta=APP_ONLY_META)
def app_get_audit_log(
    limit: int = 50,
    repo_path: str | None = None,
) -> dict[str, Any]:
    """APP_ONLY: Return up to 200 newest-first entries from `.bcb/audit.jsonl`."""
    try:
        return actions.get_audit_log(limit=limit, repo_path=repo_path)
    except actions.ActionError as exc:
        return {"error": redact_secrets(str(exc))}


VALID_ADAPTER_MODES = frozenset({"auto", "standalone", "ecosystem"})


def get_active_adapter_mode() -> Literal["auto", "standalone", "ecosystem"]:
    """Return active workspace adapter mode from `BCB_ADAPTER` (default `auto`)."""
    raw = os.environ.get("BCB_ADAPTER", "").strip().lower() or "auto"
    if raw not in VALID_ADAPTER_MODES:
        print(
            f"Warning: invalid BCB_ADAPTER '{raw}'; falling back to 'auto'.",
            file=sys.stderr,
        )
        return "auto"
    return raw  # type: ignore[return-value]


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for the `bcb-mcp` stdio server."""
    parser = argparse.ArgumentParser(prog="bcb-mcp", description="Better Call Bot MCP App stdio server.")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Optional persistent data directory for UI state fallback.",
    )
    parser.add_argument(
        "--adapter",
        choices=["auto", "standalone", "ecosystem"],
        default=None,
        help="Workspace adapter selection mode (auto, standalone, or ecosystem).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `bcb-mcp` FastMCP App server over stdio."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.adapter:
        os.environ["BCB_ADAPTER"] = args.adapter
    if args.data_dir:
        raw_dir = str(args.data_dir)
        if "\x00" in raw_dir or ".." in raw_dir.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid --data-dir '{raw_dir}': path traversal is forbidden.")
        data_dir = Path(os.path.realpath(raw_dir))
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["BCB_DATA_DIR"] = str(data_dir)
    mcp.run(transport="stdio", show_banner=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
