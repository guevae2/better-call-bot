"""Optional `GoogleEcosystemAdapter` for multi-repo discovery, `inbox/` drafts, and notebook staging."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from better_call_bot.dispatcher import AddressedTask

from better_call_bot.adapters.base import (
    NOTEBOOK_ID_RE,
    WorkspaceTarget,
    _assert_contained_no_symlinks,
    _check_no_traversal,
    _record_audit_failure,
    _resolve_safe_dir_path,
    _utc_now,
    derive_repo_slug,
    preflight_draft_dir,
    render_enforced_draft,
    validate_draft_title,
    validate_role,
    validate_slug,
    validate_tag,
    write_draft_atomically,
)
from better_call_bot.gates.judge import ROLE_CRITICALITY
from better_call_bot.linter import MAX_NOTE_BYTES, LintError, redact_secrets, validate_markdown_note

MAX_JSONRPC_LINE_BYTES = 2 * 1024 * 1024  # 2 MiB bounded stdout frame guard
MAX_STDERR_SNIPPET_BYTES = 4096


def _validate_optional_dir(raw: Any, *, label: str) -> Path | None:
    if raw is None or not isinstance(raw, str) or not raw.strip():
        return None
    return _resolve_safe_dir_path(raw.strip(), label=label)


def _validate_min_score(raw: Any) -> tuple[float, bool]:
    if raw is None:
        return 0.75, True
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.75, False
    val = float(raw)
    if not (0.0 <= val <= 1.0) or math.isnan(val) or math.isinf(val):
        return 0.75, False
    return val, True


def _validate_enabled_roles(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    roles: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            try:
                roles.append(validate_role(item))
            except LintError:
                continue
    return tuple(roles)


def _extract_sources_list(rpc_result: Any) -> list[dict[str, Any]]:
    """Extract source objects from standard MCP `tools/call` responses."""
    if not isinstance(rpc_result, dict):
        return []
    structured = rpc_result.get("structuredContent")
    if isinstance(structured, dict) and isinstance(structured.get("sources"), list):
        return [item for item in structured["sources"] if isinstance(item, dict)]
    if isinstance(rpc_result.get("sources"), list):
        return [item for item in rpc_result["sources"] if isinstance(item, dict)]
    content = rpc_result.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and isinstance(parsed.get("sources"), list):
                    return [item for item in parsed["sources"] if isinstance(item, dict)]
                if isinstance(parsed, list):
                    return [item for item in parsed if isinstance(item, dict)]
    return []


class GoogleEcosystemAdapter:
    """Opt-in adapter bridging `projects.json`, `inbox/` draft routing, and `notebook-mcp-proxy`."""

    name: str = "ecosystem"

    def __init__(
        self,
        repo_root: str | Path,
        *,
        registry_path: Path | None = None,
        hub_dir: Path | None = None,
    ) -> None:
        self.repo_root = _resolve_safe_dir_path(repo_root, label="repo_root")
        self.registry_path = registry_path
        self.hub_dir = hub_dir
        self.last_exceptions: list[dict[str, str]] = []

    def _resolve_registry_path(self) -> Path | None:
        if self.registry_path is not None:
            _check_no_traversal(self.registry_path, label="registry_path")
            return Path(str(self.registry_path))
        env_reg = os.environ.get("ECOSYSTEM_REGISTRY_PATH", "").strip()
        if env_reg:
            _check_no_traversal(env_reg, label="ECOSYSTEM_REGISTRY_PATH")
            return Path(env_reg)
        return Path.home() / ".config" / "google-ecosystem" / "projects.json"

    def _discover_from_local_ecosystem_json(self) -> list[WorkspaceTarget]:
        eco_path = self.repo_root / ".ecosystem.json"
        if not eco_path.exists() and not eco_path.is_symlink():
            return []
        try:
            _assert_contained_no_symlinks(eco_path, self.repo_root, label=".ecosystem.json")
            raw = json.loads(eco_path.read_text(encoding="utf-8"))
        except (LintError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": str(eco_path),
                    "detail": f"Malformed .ecosystem.json: {exc}",
                }
            )
            return []

        if not isinstance(raw, dict):
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": str(eco_path),
                    "detail": ".ecosystem.json must be a JSON object.",
                }
            )
            return []

        slug_raw = raw.get("slug") or derive_repo_slug(self.repo_root.name)
        tag_raw = raw.get("tag") or "BCB"
        try:
            slug = validate_slug(str(slug_raw))
            tag = validate_tag(str(tag_raw))
        except LintError as exc:
            self.last_exceptions.append(
                {"kind": "source_unavailable", "source": str(eco_path), "detail": str(exc)}
            )
            return []

        notebook_id = raw.get("notebook_id")
        if not isinstance(notebook_id, str) or not NOTEBOOK_ID_RE.match(notebook_id.strip()):
            notebook_id = None
        else:
            notebook_id = notebook_id.strip()

        allowed_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
        allowed_real = Path(os.path.realpath(allowed_root)) if allowed_root else None
        if allowed_real is not None:
            try:
                Path(os.path.realpath(self.repo_root)).relative_to(allowed_real)
            except ValueError:
                self.last_exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": slug,
                        "detail": f"Repo '{self.repo_root}' escapes BCB_ALLOWED_ROOT '{allowed_real}'.",
                    }
                )
                return []

        handoff_dir: Path | None = None
        try:
            if isinstance(raw.get("handoff_dir"), str) and raw["handoff_dir"].strip():
                handoff_dir = _validate_optional_dir(raw["handoff_dir"], label="handoff_dir")
            elif isinstance(raw.get("vault_root"), str) and raw["vault_root"].strip():
                vault_root = _resolve_safe_dir_path(raw["vault_root"].strip(), label="vault_root")
                handoff_dir = _resolve_safe_dir_path(vault_root / "_Handoff", label="handoff_dir")
            if handoff_dir is not None:
                contain_base = allowed_real if allowed_real is not None else self.repo_root
                handoff_dir.relative_to(contain_base)
        except (LintError, ValueError) as exc:
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": slug,
                    "detail": f"Unsafe handoff_dir in .ecosystem.json: {exc}",
                }
            )
            handoff_dir = None

        local_hub_dir = self.hub_dir
        if isinstance(raw.get("hub_dir"), str) and raw["hub_dir"].strip():
            try:
                cand_hub = _resolve_safe_dir_path(raw["hub_dir"].strip(), label="hub_dir")
                if allowed_real is not None:
                    cand_hub.relative_to(allowed_real)
                else:
                    in_repo = False
                    try:
                        cand_hub.relative_to(self.repo_root)
                        in_repo = True
                    except ValueError:
                        in_repo = False
                    if not in_repo:
                        home_real = Path(os.path.realpath(Path.home()))
                        if cand_hub == Path("/") or cand_hub == home_real or not (
                            cand_hub.is_dir() and ((cand_hub / "projects").is_dir() or (cand_hub / ".git").exists())
                        ):
                            raise ValueError(
                                f"hub_dir '{cand_hub}' outside repo_root requires an existing hub (.git or projects/) or BCB_ALLOWED_ROOT."
                            )
                local_hub_dir = cand_hub
            except (LintError, ValueError) as exc:
                self.last_exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": slug,
                        "detail": f"Unsafe hub_dir in .ecosystem.json: {exc}",
                    }
                )

        min_score, score_ok = _validate_min_score(raw.get("min_oracle_score"))
        if not score_ok:
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": slug,
                    "detail": "Invalid min_oracle_score in .ecosystem.json; defaulting to 0.75.",
                }
            )

        enabled_roles = _validate_enabled_roles(raw.get("enabled_roles"))
        display_name = str(raw.get("project_name") or raw.get("project") or slug)
        hub_repo = raw.get("hub_repo") if isinstance(raw.get("hub_repo"), str) else None

        if not self.repo_root.is_dir():
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": slug,
                    "detail": f"Local repo path is missing: {self.repo_root}",
                }
            )
            return []

        return [
            WorkspaceTarget(
                slug=slug,
                display_name=display_name,
                tag=tag,
                repo_path=self.repo_root,
                handoff_dir=handoff_dir,
                notebook_id=notebook_id,
                min_oracle_score=min_score,
                enabled_roles=enabled_roles,
                hub_repo=hub_repo,
                hub_dir=local_hub_dir,
            )
        ]

    def _resolve_canonical_slug(
        self,
        slug: str,
        projects: Mapping[str, Any],
    ) -> tuple[str | None, str | None]:
        """Follow `alias_of` links safely, returning `(canonical_slug, error_detail)`."""
        curr = slug
        seen = {curr}
        while True:
            entry = projects.get(curr)
            if not isinstance(entry, Mapping):
                return None, f"Project entry '{curr}' must be a JSON object."
            alias_of = entry.get("alias_of")
            if alias_of is None or (isinstance(alias_of, str) and not alias_of.strip()):
                return curr, None
            if not isinstance(alias_of, str):
                return None, f"Project '{curr}' has non-string alias_of."
            next_slug = alias_of.strip()
            if next_slug in seen:
                return None, f"Detected alias_of cycle involving '{curr}' -> '{next_slug}'."
            if next_slug not in projects:
                return None, f"Project '{curr}' alias_of target '{next_slug}' not found."
            seen.add(next_slug)
            curr = next_slug

    def discover_workspaces(self) -> list[WorkspaceTarget]:
        """Discover deduplicated workspace targets from `projects.json` or `.ecosystem.json`."""
        self.last_exceptions = []
        try:
            reg_path = self._resolve_registry_path()
        except LintError as exc:
            self.last_exceptions.append(
                {"kind": "source_unavailable", "source": "registry_path", "detail": str(exc)}
            )
            return []

        if reg_path is None or (not reg_path.exists() and not reg_path.is_symlink()):
            return self._discover_from_local_ecosystem_json()

        if reg_path.is_symlink():
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": str(reg_path),
                    "detail": f"Refusing symlinked projects registry: {reg_path}",
                }
            )
            return []

        try:
            data = json.loads(reg_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": str(reg_path),
                    "detail": f"Malformed projects.json: {exc}",
                }
            )
            return []

        if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
            self.last_exceptions.append(
                {
                    "kind": "source_unavailable",
                    "source": str(reg_path),
                    "detail": "projects.json must contain a 'projects' mapping.",
                }
            )
            return []

        projects: dict[str, Any] = data["projects"]
        targets: list[WorkspaceTarget] = []
        seen_canonical: set[str] = set()
        seen_repos: set[Path] = set()
        allowed_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
        allowed_real = Path(os.path.realpath(allowed_root)) if allowed_root else None

        for raw_slug, raw_entry in projects.items():
            canonical_slug, alias_err = self._resolve_canonical_slug(str(raw_slug), projects)
            if alias_err is not None:
                self.last_exceptions.append(
                    {"kind": "source_unavailable", "source": str(raw_slug), "detail": alias_err}
                )
                continue
            assert canonical_slug is not None
            if str(raw_slug) != canonical_slug:
                # Alias entry: deduplicated by canonical slug
                continue
            if canonical_slug in seen_canonical:
                continue
            seen_canonical.add(canonical_slug)

            try:
                safe_slug = validate_slug(canonical_slug, field_name="project slug")
                if not isinstance(raw_entry, Mapping):
                    raise LintError(
                        f"Project '{safe_slug}' entry must be an object.",
                        rule="invalid_project",
                        sha256="",
                    )
                safe_tag = validate_tag(str(raw_entry.get("tag", "")))
                raw_repo = raw_entry.get("repo")
                if not isinstance(raw_repo, str) or not raw_repo.strip():
                    raise LintError(
                        f"Project '{safe_slug}' is missing a valid 'repo' path.",
                        rule="invalid_path",
                        sha256="",
                    )
                repo_path = _resolve_safe_dir_path(raw_repo.strip(), label=f"{safe_slug}.repo")
            except LintError as exc:
                self.last_exceptions.append(
                    {"kind": "source_unavailable", "source": str(raw_slug), "detail": str(exc)}
                )
                continue

            if allowed_real is not None:
                try:
                    repo_path.relative_to(allowed_real)
                except ValueError:
                    self.last_exceptions.append(
                        {
                            "kind": "source_unavailable",
                            "source": safe_slug,
                            "detail": f"Repo '{repo_path}' escapes BCB_ALLOWED_ROOT '{allowed_real}'.",
                        }
                    )
                    continue

            if not repo_path.exists() or not repo_path.is_dir():
                self.last_exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": safe_slug,
                        "detail": f"Registered repo directory does not exist: {repo_path}",
                    }
                )
                continue

            if repo_path in seen_repos:
                continue
            seen_repos.add(repo_path)

            handoff_dir: Path | None = None
            try:
                if isinstance(raw_entry.get("handoff_dir"), str) and raw_entry["handoff_dir"].strip():
                    handoff_dir = _validate_optional_dir(
                        raw_entry["handoff_dir"], label=f"{safe_slug}.handoff_dir"
                    )
                elif isinstance(raw_entry.get("vault"), str) and raw_entry["vault"].strip():
                    vault_dir = _resolve_safe_dir_path(
                        raw_entry["vault"].strip(), label=f"{safe_slug}.vault"
                    )
                    handoff_dir = _resolve_safe_dir_path(
                        vault_dir / "_Handoff", label=f"{safe_slug}.handoff_dir"
                    )
                if handoff_dir is not None and allowed_real is not None:
                    handoff_dir.relative_to(allowed_real)
            except (LintError, ValueError) as exc:
                self.last_exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": safe_slug,
                        "detail": f"Unsafe handoff_dir: {exc}",
                    }
                )
                handoff_dir = None

            entry_hub_dir = self.hub_dir
            if isinstance(raw_entry.get("hub_dir"), str) and raw_entry["hub_dir"].strip():
                try:
                    cand_hub = _resolve_safe_dir_path(
                        raw_entry["hub_dir"].strip(), label=f"{safe_slug}.hub_dir"
                    )
                    if allowed_real is not None:
                        cand_hub.relative_to(allowed_real)
                    entry_hub_dir = cand_hub
                except (LintError, ValueError) as exc:
                    self.last_exceptions.append(
                        {
                            "kind": "source_unavailable",
                            "source": safe_slug,
                            "detail": f"Unsafe hub_dir: {exc}",
                        }
                    )

            nb_raw = raw_entry.get("notebook_id")
            if isinstance(nb_raw, str) and NOTEBOOK_ID_RE.match(nb_raw.strip()):
                notebook_id: str | None = nb_raw.strip()
            else:
                notebook_id = None

            min_score, score_ok = _validate_min_score(raw_entry.get("min_oracle_score"))
            if not score_ok:
                self.last_exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": safe_slug,
                        "detail": f"Invalid min_oracle_score for '{safe_slug}'; using 0.75.",
                    }
                )

            enabled_roles = _validate_enabled_roles(raw_entry.get("enabled_roles"))
            display_name = str(raw_entry.get("project") or raw_entry.get("project_name") or safe_slug)
            hub_repo = raw_entry.get("hub_repo") if isinstance(raw_entry.get("hub_repo"), str) else None

            targets.append(
                WorkspaceTarget(
                    slug=safe_slug,
                    display_name=display_name,
                    tag=safe_tag,
                    repo_path=repo_path,
                    handoff_dir=handoff_dir,
                    notebook_id=notebook_id,
                    min_oracle_score=min_score,
                    enabled_roles=enabled_roles,
                    hub_repo=hub_repo,
                    hub_dir=entry_hub_dir,
                )
            )

        return targets

    def aggregate_state(self, run_conflict_tagger: bool = False) -> dict[str, Any]:
        """Aggregate proposals, bots, and exceptions across all valid discovered workspaces."""
        from better_call_bot import actions

        targets = self.discover_workspaces()
        proposals: list[dict[str, Any]] = []
        bots: list[dict[str, Any]] = []
        exceptions: list[dict[str, Any]] = [dict(exc) for exc in self.last_exceptions]
        workspaces: list[dict[str, Any]] = []

        for target in targets:
            if (target.repo_path / ".bcb").is_symlink() or (target.repo_path / ".bot-proposals").is_symlink():
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": str(target.repo_path),
                        "workspace_slug": target.slug,
                        "repo_path": str(target.repo_path),
                        "detail": "Invalid .bcb or .bot-proposals directory: symlink is forbidden.",
                    }
                )
                continue
            try:
                state = actions.get_dashboard_state(
                    repo_path=target.repo_path,
                    run_conflict_tagger=run_conflict_tagger,
                )
            except (actions.ActionError, OSError, ValueError) as exc:
                exceptions.append(
                    {
                        "kind": "source_unavailable",
                        "source": str(target.repo_path),
                        "workspace_slug": target.slug,
                        "repo_path": str(target.repo_path),
                        "detail": str(exc),
                    }
                )
                continue
            for prop in state["proposals"]:
                annotated = dict(prop)
                annotated["workspace_slug"] = target.slug
                annotated["workspace_tag"] = target.tag
                annotated["repo_path"] = str(target.repo_path)
                proposals.append(annotated)
            for bot in state["bots"]:
                annotated_bot = dict(bot)
                annotated_bot["workspace_slug"] = target.slug
                annotated_bot["repo_path"] = str(target.repo_path)
                bots.append(annotated_bot)
            for exc in state["exceptions"]:
                annotated_exc = dict(exc)
                annotated_exc["workspace_slug"] = target.slug
                annotated_exc["repo_path"] = str(target.repo_path)
                exceptions.append(annotated_exc)

            workspaces.append(
                {
                    "slug": target.slug,
                    "display_name": target.display_name,
                    "tag": target.tag,
                    "repo_path": str(target.repo_path),
                    "notebook_id": target.notebook_id,
                    "min_oracle_score": target.min_oracle_score,
                    "enabled_roles": list(target.enabled_roles),
                    "pending_proposals": len(state["proposals"]),
                    "bots": len(state["bots"]),
                }
            )

        proposals.sort(
            key=lambda p: (
                -float(p.get("q_score", 0.0)),
                ROLE_CRITICALITY.get(str(p.get("role", "custom")), 99),
                str(p.get("proposal_id", "")),
                str(p.get("workspace_slug", "")),
            )
        )

        return {
            "adapter": self.name,
            "repo_path": str(self.repo_root),
            "workspaces": workspaces,
            "proposals": proposals,
            "bots": bots,
            "exceptions": exceptions,
            "ui_state": actions.load_ui_state(),
        }

    def publish_draft(
        self,
        target: WorkspaceTarget,
        role: str,
        title: str,
        content: str,
        execution_id: str,
        *,
        hub_root: Path | None = None,
        now: datetime | None = None,
    ) -> Path:
        """Validate, enforce `status: draft`, and write into `projects/<slug>/inbox/` or fallback queue."""
        now_dt = _utc_now(now)
        audit_repo = Path(os.path.realpath(self.repo_root))

        try:
            repo_path = _resolve_safe_dir_path(target.repo_path, label="target.repo_path")
            audit_repo = repo_path
            safe_slug = validate_slug(target.slug)
            safe_tag = validate_tag(target.tag)
            safe_role = validate_role(role)
            rendered = render_enforced_draft(
                slug=safe_slug,
                tag=safe_tag,
                role=safe_role,
                title=title,
                content=content,
                execution_id=execution_id,
                now_dt=now_dt,
            )

            stamp = now_dt.strftime("%Y%m%d-%H%M")
            filename = f"{safe_slug}-{safe_role}-{stamp}.md"
            supersede_glob = f"{safe_slug}-{safe_role}-*.md"

            hub_base: Path | None = None
            if hub_root is not None:
                hub_base = _resolve_safe_dir_path(hub_root, label="hub_root")
            else:
                candidate_hub = target.hub_dir or self.hub_dir
                if candidate_hub is not None:
                    resolved_cand = _resolve_safe_dir_path(candidate_hub, label="hub_dir")
                    if resolved_cand.is_dir():
                        hub_base = resolved_cand

            if hub_base is not None:
                inbox_dir = hub_base / "projects" / safe_slug / "inbox"
                preflight_draft_dir(inbox_dir, hub_base, filename)
                handoff_dir: Path | None = None
                tagged_name = f"{safe_tag} {filename}"
                if target.handoff_dir is not None:
                    handoff_dir = _resolve_safe_dir_path(target.handoff_dir, label="target.handoff_dir")
                    preflight_draft_dir(handoff_dir, handoff_dir, tagged_name)

                inbox_path = write_draft_atomically(
                    inbox_dir,
                    hub_base,
                    filename,
                    rendered,
                    archive_glob=supersede_glob,
                    now=now_dt,
                )
                if handoff_dir is not None:
                    tagged_glob = f"{safe_tag} {safe_slug}-{safe_role}-*.md"
                    write_draft_atomically(
                        handoff_dir,
                        handoff_dir,
                        tagged_name,
                        rendered,
                        archive_glob=tagged_glob,
                        now=now_dt,
                    )
                return inbox_path

            # Hub missing: clean non-destructive fallback to local .bcb/approval-queue/
            queue_dir = repo_path / ".bcb" / "approval-queue"
            return write_draft_atomically(
                queue_dir,
                repo_path,
                filename,
                rendered,
                archive_glob=supersede_glob,
                now=now_dt,
            )
        except LintError as exc:
            _record_audit_failure(audit_repo, event="publish_draft", detail=str(exc), rule=exc.rule)
            raise

    def _communicate_jsonrpc(
        self,
        cmd: list[str],
        notebook_id: str,
        title: str,
        markdown: str,
        timeout: float,
    ) -> dict[str, Any]:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
        deadline = time.monotonic() + timeout
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stderr_eof = False
        stdout_eof = False

        def _append_stderr(chunk: bytes) -> None:
            if not chunk:
                return
            stderr_buf.extend(chunk)
            if len(stderr_buf) > MAX_STDERR_SNIPPET_BYTES:
                del stderr_buf[: len(stderr_buf) - MAX_STDERR_SNIPPET_BYTES]

        def _drain_stderr_nonblocking() -> bool:
            nonlocal stderr_eof
            if proc.stderr is None or stderr_eof:
                return True
            try:
                fd = proc.stderr.fileno()
                if hasattr(os, "set_blocking"):
                    os.set_blocking(fd, False)
                while True:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        stderr_eof = True
                        return True
                    _append_stderr(chunk)
            except BlockingIOError:
                return False
            except (AttributeError, OSError, ValueError):
                stderr_eof = True
                return True

        def _safe_unregister(sel: selectors.BaseSelector, fileobj: Any) -> None:
            try:
                sel.unregister(fileobj)
            except (KeyError, ValueError):
                pass

        def _read_line_bounded() -> dict[str, Any]:
            nonlocal stdout_eof
            assert proc.stdout is not None
            sel = selectors.DefaultSelector()
            sel.register(proc.stdout, selectors.EVENT_READ)
            if proc.stderr is not None and not stderr_eof:
                try:
                    sel.register(proc.stderr, selectors.EVENT_READ)
                except (AttributeError, OSError, ValueError):
                    pass
            try:
                while True:
                    nl_idx = stdout_buf.find(b"\n")
                    if nl_idx != -1:
                        line_bytes = bytes(stdout_buf[:nl_idx])
                        del stdout_buf[: nl_idx + 1]
                        raw_line = line_bytes.decode("utf-8", errors="replace").strip()
                        if not raw_line:
                            continue
                        parsed = json.loads(raw_line)
                        if not isinstance(parsed, dict):
                            raise ValueError(f"'{cmd[0]}' returned non-object JSON-RPC message.")
                        return parsed
                    if stdout_eof:
                        raise EOFError(f"'{cmd[0]}' closed stdout unexpectedly.")
                    if len(stdout_buf) > MAX_JSONRPC_LINE_BYTES:
                        raise ValueError(
                            f"'{cmd[0]}' exceeded {MAX_JSONRPC_LINE_BYTES} byte JSON-RPC line limit."
                        )
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out waiting for '{cmd[0]}' JSON-RPC response ({timeout:.1f}s)."
                        )
                    events = sel.select(timeout=remaining)
                    if not events:
                        raise TimeoutError(
                            f"Timed out waiting for '{cmd[0]}' JSON-RPC response ({timeout:.1f}s)."
                        )
                    for key, _mask in events:
                        if key.fileobj is proc.stderr:
                            if _drain_stderr_nonblocking():
                                _safe_unregister(sel, proc.stderr)
                            continue
                        chunk = os.read(proc.stdout.fileno(), 4096)
                        if not chunk:
                            stdout_eof = True
                            _safe_unregister(sel, proc.stdout)
                            if b"\n" not in stdout_buf:
                                raise EOFError(f"'{cmd[0]}' closed stdout unexpectedly.")
                        else:
                            stdout_buf.extend(chunk)
            finally:
                sel.close()

        def _read_response(expected_id: int) -> dict[str, Any]:
            while True:
                msg = _read_line_bounded()
                if "id" not in msg:
                    continue
                if msg.get("id") == expected_id:
                    return msg

        def _send(msg: dict[str, Any]) -> None:
            nonlocal stdout_eof
            assert proc.stdin is not None
            payload = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                in_fd = proc.stdin.fileno()
                if hasattr(os, "set_blocking"):
                    os.set_blocking(in_fd, False)
            except (AttributeError, OSError, ValueError):
                proc.stdin.write(payload)
                proc.stdin.flush()
                return
            sel = selectors.DefaultSelector()
            sel.register(proc.stdin, selectors.EVENT_WRITE)
            if proc.stdout is not None and not stdout_eof:
                try:
                    sel.register(proc.stdout, selectors.EVENT_READ)
                except (AttributeError, OSError, ValueError):
                    pass
            if proc.stderr is not None and not stderr_eof:
                try:
                    sel.register(proc.stderr, selectors.EVENT_READ)
                except (AttributeError, OSError, ValueError):
                    pass
            view = memoryview(payload)
            offset = 0
            try:
                while offset < len(view):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out writing to '{cmd[0]}' JSON-RPC stdin ({timeout:.1f}s)."
                        )
                    events = sel.select(timeout=remaining)
                    if not events:
                        raise TimeoutError(
                            f"Timed out writing to '{cmd[0]}' JSON-RPC stdin ({timeout:.1f}s)."
                        )
                    for key, _mask in events:
                        if key.fileobj is proc.stderr:
                            if _drain_stderr_nonblocking():
                                _safe_unregister(sel, proc.stderr)
                        elif key.fileobj is proc.stdout:
                            try:
                                chunk = os.read(proc.stdout.fileno(), 4096)
                                if not chunk:
                                    stdout_eof = True
                                    _safe_unregister(sel, proc.stdout)
                                else:
                                    stdout_buf.extend(chunk)
                                    if len(stdout_buf) > MAX_JSONRPC_LINE_BYTES:
                                        _safe_unregister(sel, proc.stdout)
                                        raise ValueError(
                                            f"'{cmd[0]}' exceeded {MAX_JSONRPC_LINE_BYTES} byte JSON-RPC line limit."
                                        )
                            except (BlockingIOError, AttributeError, OSError):
                                pass
                        elif key.fileobj is proc.stdin:
                            try:
                                written = os.write(in_fd, view[offset:])
                                offset += written
                            except BlockingIOError:
                                continue
            finally:
                sel.close()

        try:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "better-call-bot", "version": "1.0.0"},
                    },
                }
            )
            init_resp = _read_response(1)
            if "error" in init_resp:
                return {
                    "staged": False,
                    "status": "error",
                    "reason": "proxy_rpc_error",
                    "error": redact_secrets(str(init_resp["error"])),
                }

            _send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "list_sources",
                        "arguments": {"parent": f"notebooks/{notebook_id}"},
                    },
                }
            )
            list_resp = _read_response(2)
            if "error" in list_resp:
                return {
                    "staged": False,
                    "status": "error",
                    "reason": "proxy_rpc_error",
                    "error": redact_secrets(str(list_resp["error"])),
                }
            list_result = list_resp.get("result")
            if isinstance(list_result, dict) and list_result.get("isError") is True:
                return {
                    "staged": False,
                    "status": "error",
                    "reason": "proxy_tool_error",
                    "error": redact_secrets(str(list_result)),
                }

            sources = _extract_sources_list(list_result)
            target_key = title.casefold()
            for src in sources:
                existing_name = src.get("displayName") or src.get("title") or ""
                if isinstance(existing_name, str) and existing_name.strip().casefold() == target_key:
                    return {
                        "staged": True,
                        "deduplicated": True,
                        "notebook_id": notebook_id,
                        "title": title,
                        "source": src,
                    }

            _send(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "create_source",
                        "arguments": {
                            "parent": f"notebooks/{notebook_id}",
                            "displayName": title,
                            "mimeType": "text/markdown",
                            "content": markdown,
                        },
                    },
                }
            )
            create_resp = _read_response(3)
            if "error" in create_resp:
                return {
                    "staged": False,
                    "status": "error",
                    "reason": "proxy_rpc_error",
                    "error": redact_secrets(str(create_resp["error"])),
                }
            create_result = create_resp.get("result")
            if isinstance(create_result, dict) and create_result.get("isError") is True:
                return {
                    "staged": False,
                    "status": "error",
                    "reason": "proxy_tool_error",
                    "error": redact_secrets(str(create_result)),
                }
            return {
                "staged": True,
                "deduplicated": False,
                "notebook_id": notebook_id,
                "title": title,
                "result": create_result,
            }
        except (TimeoutError, EOFError, ValueError, OSError, json.JSONDecodeError) as exc:
            _drain_stderr_nonblocking()
            stderr_snippet = bytes(stderr_buf).decode("utf-8", errors="replace").strip()
            detail = f"{exc}" + (f" ({stderr_snippet})" if stderr_snippet else "")
            return {
                "staged": False,
                "status": "error",
                "reason": "proxy_failure",
                "error": redact_secrets(detail),
            }
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)

    def stage_notebook_source(
        self,
        target: WorkspaceTarget,
        title: str,
        markdown: str,
        *,
        confirmed: bool,
        proxy_command: Sequence[str] | None = None,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """Stage a confirmed Markdown source via shell-free `notebook-mcp-proxy` JSON-RPC."""
        if type(confirmed) is not bool or confirmed is not True:
            return {
                "staged": False,
                "status": "blocked",
                "reason": "confirmation_required",
                "error": "Explicit user confirmation (confirmed=True) is required before staging notebook sources.",
            }

        if not isinstance(target.notebook_id, str) or not NOTEBOOK_ID_RE.match(target.notebook_id.strip()):
            return {
                "staged": False,
                "status": "unavailable",
                "reason": "missing_notebook_id",
                "error": "Target workspace does not have a valid notebook_id configured.",
            }
        notebook_id = target.notebook_id.strip()

        safe_title = validate_draft_title(title)
        validate_markdown_note(
            safe_title,
            max_bytes=1024,
            check_banned_prose=True,
            field_name="title",
        )
        validate_markdown_note(
            markdown,
            max_bytes=MAX_NOTE_BYTES,
            check_banned_prose=True,
            field_name="notebook_source",
        )

        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise ValueError("timeout_seconds must be a number.")
        t_val = float(timeout_seconds)
        if math.isnan(t_val) or (math.isinf(t_val) and t_val > 0):
            clamped_timeout = 30.0
        elif math.isinf(t_val) and t_val < 0:
            clamped_timeout = 1.0
        else:
            clamped_timeout = max(1.0, min(30.0, t_val))

        if proxy_command is None:
            cmd = ["notebook-mcp-proxy"]
        else:
            cmd = [str(arg) for arg in proxy_command]
        if not cmd or any(not arg or "\x00" in arg for arg in cmd):
            raise ValueError("proxy_command must be a non-empty list of valid arguments.")

        exe = cmd[0]
        if os.path.sep not in exe and "/" not in exe and shutil.which(exe) is None:
            return {
                "staged": False,
                "status": "unavailable",
                "reason": "proxy_unavailable",
                "error": f"Notebook proxy binary '{exe}' was not found on PATH.",
            }

        try:
            return self._communicate_jsonrpc(cmd, notebook_id, safe_title, markdown, clamped_timeout)
        except FileNotFoundError:
            return {
                "staged": False,
                "status": "unavailable",
                "reason": "proxy_unavailable",
                "error": f"Notebook proxy binary '{exe}' could not be executed.",
            }

    def _resolve_hub_base(
        self,
        target: WorkspaceTarget,
        *,
        hub_root: Path | None = None,
    ) -> Path | None:
        if hub_root is not None:
            resolved = _resolve_safe_dir_path(hub_root, label="hub_root")
            return resolved if resolved.is_dir() else None
        candidate = target.hub_dir or self.hub_dir
        if candidate is not None:
            resolved = _resolve_safe_dir_path(candidate, label="hub_dir")
            if resolved.is_dir():
                return resolved
        return None

    def resolve_inbox_dir(
        self,
        target: WorkspaceTarget,
        *,
        hub_root: Path | None = None,
    ) -> Path:
        """Resolve `projects/<slug>/inbox` in the hub, or fall back to `.bcb/inbox`."""
        hub_base = self._resolve_hub_base(target, hub_root=hub_root)
        if hub_base is not None:
            safe_slug = validate_slug(target.slug)
            inbox_dir = hub_base / "projects" / safe_slug / "inbox"
            _assert_contained_no_symlinks(inbox_dir, hub_base, label="inbox_dir")
            return inbox_dir

        repo_path = _resolve_safe_dir_path(target.repo_path, label="target.repo_path")
        inbox_dir = repo_path / ".bcb" / "inbox"
        _assert_contained_no_symlinks(inbox_dir, repo_path, label="inbox_dir")
        return inbox_dir

    def discover_inbox_tasks(
        self,
        target: WorkspaceTarget,
        *,
        target_bot: str | None = None,
        is_cloud: bool | None = None,
        claim_mode: str = "auto",
        ledger: Mapping[str, Any] | None = None,
        hub_root: Path | None = None,
    ) -> list[AddressedTask]:
        """Discover eligible `status: approved` addressed tasks for `target`."""
        from better_call_bot import dispatcher

        inbox_dir = self.resolve_inbox_dir(target, hub_root=hub_root)
        return dispatcher.discover_inbox_tasks(
            inbox_dir,
            target_bot=target_bot,
            is_cloud=is_cloud,
            claim_mode=claim_mode,
            ledger=ledger,
        )

    def refresh_snapshot(
        self,
        target: WorkspaceTarget,
        *,
        git_sha: str,
        task_id: str,
        bot_name: str,
        worker_status: str,
        proposal_id: str | None = None,
        q_score: float | None = None,
        rebase_status: str | None = None,
        execution_id: str,
        hub_root: Path | None = None,
        remote_name: str = "origin",
        branch_name: str = "main",
        archived_receipt_path: Path | None = None,
        commit_and_push: bool = True,
        now: datetime | None = None,
    ) -> Path | None:
        """Update `projects/<slug>/snapshot.md` in the active ecosystem hub (if present)."""
        from better_call_bot import dispatcher

        hub_base = self._resolve_hub_base(target, hub_root=hub_root)
        if hub_base is None:
            return None

        safe_slug = validate_slug(target.slug)
        safe_tag = validate_tag(target.tag or "BCB")
        snapshot_path = hub_base / "projects" / safe_slug / "snapshot.md"
        _assert_contained_no_symlinks(snapshot_path, hub_base, label="snapshot_path")

        git_root = hub_base if (commit_and_push and (hub_base / ".git").exists()) else None
        return dispatcher.refresh_project_snapshot(
            snapshot_path,
            project=target.display_name or safe_slug,
            project_slug=safe_slug,
            tag=safe_tag,
            git_sha=git_sha,
            task_id=task_id,
            bot_name=bot_name,
            worker_status=worker_status,
            proposal_id=proposal_id,
            q_score=q_score,
            rebase_status=rebase_status,
            execution_id=execution_id,
            hub_git_root=git_root,
            remote_name=remote_name,
            branch_name=branch_name,
            archived_receipt_path=archived_receipt_path,
            now=now,
        )
