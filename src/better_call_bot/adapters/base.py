"""Base workspace adapter protocol, standalone default implementation, and auto-resolver."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable
import yaml

if TYPE_CHECKING:
    from better_call_bot.dispatcher import AddressedTask

from better_call_bot.linter import (
    MAX_NOTE_BYTES,
    LintError,
    archive_to_old,
    normalize_line_breaks,
    redact_secrets,
    validate_markdown_note,
)
from better_call_bot.spec import BotSpecError, load_repo_config
from better_call_bot.storage import bundler, locking

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TAG_RE = re.compile(r"^[A-Z]{2,5}$")
ROLE_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
EXECUTION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
NOTEBOOK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?", re.S)
_RESERVED_DRAFT_FM_KEYS = frozenset(
    {"title", "project", "tag", "role", "status", "bot_execution_id", "created_at"}
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _check_no_traversal(raw: str | Path, *, label: str) -> str:
    raw_str = str(raw)
    if not raw_str or not raw_str.strip():
        raise LintError(f"{label} must be non-empty.", rule="invalid_path", sha256=_sha256(raw_str))
    if "\x00" in raw_str:
        raise LintError(f"Invalid {label}: null byte is forbidden.", rule="invalid_path", sha256=_sha256(raw_str))
    parts = raw_str.replace("\\", "/").split("/")
    if ".." in parts:
        raise LintError(f"Invalid {label} '{raw_str}': '..' traversal is forbidden.", rule="path_escape", sha256=_sha256(raw_str))
    return raw_str


def _resolve_safe_dir_path(raw_path: str | Path, *, label: str) -> Path:
    raw_str = _check_no_traversal(raw_path, label=label)
    p = Path(raw_str)
    if p.is_symlink():
        raise LintError(f"Invalid {label}: symlink '{p}' is forbidden.", rule="path_escape", sha256=_sha256(raw_str))
    return Path(os.path.realpath(p))


def _assert_contained_no_symlinks(target: Path, root: Path, *, label: str) -> Path:
    root_real = Path(os.path.realpath(root))
    if target.is_symlink():
        raise LintError(
            f"Invalid {label}: symlink '{target}' is forbidden.",
            rule="path_escape",
            sha256=_sha256(str(target)),
        )

    rel_parts: tuple[str, ...] | None = None
    base_dir: Path | None = None
    for candidate_root in (root, root_real):
        try:
            rel_parts = target.relative_to(candidate_root).parts
            base_dir = candidate_root
            break
        except ValueError:
            continue

    if rel_parts is not None and base_dir is not None:
        cur = base_dir
        for part in rel_parts:
            cur = cur / part
            if cur.is_symlink():
                raise LintError(
                    f"Invalid {label}: symlink component '{cur}' is forbidden.",
                    rule="path_escape",
                    sha256=_sha256(str(target)),
                )
    else:
        # Handle targets expressed via a symlinked root prefix by inspecting ancestors below root_real.
        for ancestor in (target, *target.parents):
            if Path(os.path.realpath(ancestor)) == root_real:
                break
            if ancestor.is_symlink():
                raise LintError(
                    f"Invalid {label}: symlink component '{ancestor}' is forbidden.",
                    rule="path_escape",
                    sha256=_sha256(str(target)),
                )

    resolved = Path(os.path.realpath(target))
    try:
        resolved.relative_to(root_real)
    except ValueError as exc:
        raise LintError(
            f"Invalid {label}: '{target}' escapes containment root '{root_real}'.",
            rule="path_escape",
            sha256=_sha256(str(target)),
        ) from exc
    return resolved


def validate_slug(slug: str, *, field_name: str = "slug") -> str:
    if not isinstance(slug, str):
        raise LintError(f"Invalid {field_name}: expected string.", rule="invalid_slug", sha256=_sha256(""))
    _check_no_traversal(slug, label=field_name)
    cleaned = slug.strip()
    if cleaned == "old" or not SLUG_RE.match(cleaned):
        raise LintError(
            f"Invalid {field_name} '{slug}': must match ^[a-z0-9][a-z0-9-]{{0,63}}$ and not be 'old'.",
            rule="invalid_slug",
            sha256=_sha256(slug),
        )
    return cleaned


def validate_tag(tag: str) -> str:
    if not isinstance(tag, str) or not TAG_RE.match(tag.strip()):
        raise LintError(
            f"Invalid tag '{tag}': must match ^[A-Z]{{2,5}}$.",
            rule="invalid_tag",
            sha256=_sha256(str(tag)),
        )
    return tag.strip()


def validate_role(role: str) -> str:
    if not isinstance(role, str):
        raise LintError("Invalid role: expected string.", rule="invalid_role", sha256=_sha256(""))
    _check_no_traversal(role, label="role")
    cleaned = role.strip()
    if cleaned == "old" or not ROLE_RE.match(cleaned):
        raise LintError(
            f"Invalid role '{role}': must match ^[a-z0-9_-]{{1,40}}$ and not be 'old'.",
            rule="invalid_role",
            sha256=_sha256(role),
        )
    return cleaned


def validate_execution_id(execution_id: str) -> str:
    if not isinstance(execution_id, str):
        raise LintError("Invalid execution_id: expected string.", rule="invalid_execution_id", sha256=_sha256(""))
    _check_no_traversal(execution_id, label="execution_id")
    cleaned = execution_id.strip()
    if not EXECUTION_ID_RE.match(cleaned):
        raise LintError(
            f"Invalid execution_id '{execution_id}'.",
            rule="invalid_execution_id",
            sha256=_sha256(execution_id),
        )
    return cleaned


def validate_draft_title(title: str) -> str:
    if not isinstance(title, str) or not title.strip():
        raise LintError("Draft title must be a non-empty string.", rule="invalid_title", sha256=_sha256(str(title)))
    if any(ch in title for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")):
        raise LintError(
            "Draft title must be single-line text without null or Unicode line-break bytes.",
            rule="invalid_title",
            sha256=_sha256(title),
        )
    return title.strip()


def derive_repo_slug(repo_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", repo_name.strip().lower()).strip("-")[:64].strip("-")
    if not slug or slug == "old":
        return "workspace"
    return slug


def _record_audit_failure(repo_path: Path, *, event: str, detail: str, rule: str) -> None:
    if not repo_path.is_dir():
        return
    bcb_dir = repo_path / ".bcb"
    if bcb_dir.is_symlink():
        return
    audit_path = bcb_dir / "audit.jsonl"
    if audit_path.is_symlink():
        return
    try:
        _assert_contained_no_symlinks(audit_path, repo_path, label="audit.jsonl")
        locking.append_jsonl_locked(
            audit_path,
            {
                "timestamp": _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                "event": event,
                "outcome": "error",
                "rule": rule,
                "repo_path": str(repo_path),
                "detail": redact_secrets(detail),
            },
        )
    except (OSError, LintError, locking.LockError):
        pass


def render_enforced_draft(
    *,
    slug: str,
    tag: str,
    role: str,
    title: str,
    content: str,
    execution_id: str,
    now_dt: datetime,
) -> str:
    """Render a linted Markdown draft enforcing `status: draft` and `bot_execution_id`."""
    safe_slug = validate_slug(slug)
    safe_tag = validate_tag(tag)
    safe_role = validate_role(role)
    safe_title = validate_draft_title(title)
    safe_exec_id = validate_execution_id(execution_id)

    if not isinstance(content, str) or not content.strip():
        raise LintError("Draft content must be non-empty Markdown text.", rule="empty_content", sha256=_sha256(""))

    normalized = normalize_line_breaks(content)
    extra_fm: dict[str, Any] = {}
    body = normalized
    match = _FRONTMATTER_RE.match(normalized)
    if match:
        fm_raw = match.group(1)
        body = normalized[match.end() :]
        try:
            parsed_fm = yaml.safe_load(fm_raw)
        except yaml.YAMLError as exc:
            raise LintError(f"Malformed draft YAML frontmatter: {exc}", rule="invalid_frontmatter", sha256=_sha256(normalized)) from exc
        if isinstance(parsed_fm, dict):
            for k, v in parsed_fm.items():
                if isinstance(k, str) and k not in _RESERVED_DRAFT_FM_KEYS:
                    extra_fm[k] = v

    if not body.strip():
        raise LintError("Draft body must be non-empty Markdown text.", rule="empty_content", sha256=_sha256(normalized))

    fm_payload: dict[str, Any] = {
        "title": safe_title,
        "project": safe_slug,
        "tag": safe_tag,
        "role": safe_role,
        "status": "draft",
        "bot_execution_id": safe_exec_id,
        "created_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for k, v in extra_fm.items():
        fm_payload[k] = v

    fm_dumped = yaml.safe_dump(fm_payload, sort_keys=False, allow_unicode=True).strip()
    rendered = f"---\n{fm_dumped}\n---\n\n{body.strip()}\n"
    validate_markdown_note(
        rendered,
        max_bytes=MAX_NOTE_BYTES,
        check_banned_prose=True,
        field_name="draft",
    )
    return rendered


def preflight_draft_dir(
    dest_dir: Path,
    root_guard: Path,
    filename: str,
) -> None:
    """Verify destination directory, `old/` archive dir, and target file are symlink-free and contained."""
    _assert_contained_no_symlinks(dest_dir, root_guard, label="draft_dir")
    old_dir = dest_dir / "old"
    if old_dir.exists() or old_dir.is_symlink():
        _assert_contained_no_symlinks(old_dir, root_guard, label="old_dir")
    target_file = dest_dir / filename
    if target_file.exists() or target_file.is_symlink():
        _assert_contained_no_symlinks(target_file, root_guard, label="draft_file")


def write_draft_atomically(
    dest_dir: Path,
    root_guard: Path,
    filename: str,
    rendered: str,
    *,
    archive_glob: str | None = None,
    now: datetime | None = None,
) -> Path:
    """Write `rendered` atomically to `dest_dir / filename`, archiving collisions to `old/`."""
    preflight_draft_dir(dest_dir, root_guard, filename)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_dir_real = Path(os.path.realpath(dest_dir))
    _assert_contained_no_symlinks(dest_dir_real, root_guard, label="draft_dir")

    dest_path = dest_dir_real / filename
    _assert_contained_no_symlinks(dest_path, dest_dir_real, label="draft_file")

    with locking.AtomicFileLock(dest_dir_real / ".publish"):
        if archive_glob is not None:
            for existing in sorted(dest_dir_real.glob(archive_glob)):
                if existing == dest_path:
                    continue
                if existing.is_file() or existing.is_symlink():
                    archive_to_old(existing, old_dir=dest_dir_real / "old", root_dir=dest_dir_real, now=now)
        if dest_path.exists() or dest_path.is_symlink():
            archive_to_old(dest_path, old_dir=dest_dir_real / "old", root_dir=dest_dir_real, now=now)
        bundler._atomic_write_text(dest_path, rendered)
    return dest_path


@dataclass(frozen=True)
class WorkspaceTarget:
    """Normalized repository workspace descriptor returned by a `WorkspaceAdapter`."""

    slug: str
    display_name: str
    tag: str
    repo_path: Path
    handoff_dir: Path | None = None
    notebook_id: str | None = None
    min_oracle_score: float = 0.75
    enabled_roles: tuple[str, ...] = ()
    hub_repo: str | None = None
    hub_dir: Path | None = None


@runtime_checkable
class WorkspaceAdapter(Protocol):
    """Pluggable workspace discovery, draft publishing, and notebook staging backend."""

    name: str

    def discover_workspaces(self) -> list[WorkspaceTarget]: ...

    def publish_draft(
        self,
        target: WorkspaceTarget,
        role: str,
        title: str,
        content: str,
        execution_id: str,
    ) -> Path: ...

    def stage_notebook_source(
        self,
        target: WorkspaceTarget,
        title: str,
        markdown: str,
        *,
        confirmed: bool,
    ) -> dict[str, Any]: ...


class StandaloneAdapter:
    """Default zero-ecosystem adapter scoped strictly to a single local Git repository."""

    name: str = "standalone"

    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = _resolve_safe_dir_path(repo_root, label="repo_root")
        self.last_exceptions: list[dict[str, str]] = []

    def discover_workspaces(self) -> list[WorkspaceTarget]:
        """Return strictly the active repository target without external `$HOME` lookups."""
        self.last_exceptions = []
        min_score = 0.75
        cfg_path = self.repo_root / ".bcb" / "config.yaml"
        if cfg_path.is_file() and not cfg_path.is_symlink():
            try:
                min_score = load_repo_config(cfg_path, repo_root=self.repo_root).min_oracle_score
            except (BotSpecError, OSError):
                min_score = 0.75

        slug = derive_repo_slug(self.repo_root.name)
        return [
            WorkspaceTarget(
                slug=slug,
                display_name=self.repo_root.name or slug,
                tag="BCB",
                repo_path=self.repo_root,
                min_oracle_score=min_score,
            )
        ]

    def publish_draft(
        self,
        target: WorkspaceTarget,
        role: str,
        title: str,
        content: str,
        execution_id: str,
        *,
        now: datetime | None = None,
    ) -> Path:
        """Lint, enforce `status: draft`, and atomically write into `.bcb/approval-queue/`."""
        now_dt = _utc_now(now)
        audit_repo = Path(os.path.realpath(self.repo_root))
        try:
            repo_path = _resolve_safe_dir_path(target.repo_path, label="target.repo_path")
            audit_repo = repo_path
            safe_slug = validate_slug(target.slug)
            safe_role = validate_role(role)
            rendered = render_enforced_draft(
                slug=safe_slug,
                tag=target.tag or "BCB",
                role=safe_role,
                title=title,
                content=content,
                execution_id=execution_id,
                now_dt=now_dt,
            )
            queue_dir = repo_path / ".bcb" / "approval-queue"
            filename = f"{safe_slug}-{safe_role}-{now_dt.strftime('%Y%m%d-%H%M')}.md"
            return write_draft_atomically(queue_dir, repo_path, filename, rendered, now=now_dt)
        except LintError as exc:
            _record_audit_failure(audit_repo, event="publish_draft", detail=str(exc), rule=exc.rule)
            raise

    def stage_notebook_source(
        self,
        target: WorkspaceTarget,
        title: str,
        markdown: str,
        *,
        confirmed: bool,
    ) -> dict[str, Any]:
        """Reject unconfirmed calls and report clean unavailability in standalone mode."""
        if type(confirmed) is not bool or confirmed is not True:
            return {
                "staged": False,
                "status": "blocked",
                "reason": "confirmation_required",
                "adapter": self.name,
                "error": "Explicit user confirmation (confirmed=True) is required before staging notebook sources.",
            }
        return {
            "staged": False,
            "available": False,
            "status": "unavailable",
            "reason": "standalone_unavailable",
            "adapter": self.name,
            "error": "Notebook source staging is unavailable in standalone mode.",
        }

    def resolve_inbox_dir(
        self,
        target: WorkspaceTarget,
        *,
        hub_root: Path | None = None,
    ) -> Path:
        """Return standalone `.bcb/inbox` path contained within `target.repo_path`."""
        del hub_root  # Standalone mode strictly ignores external hub roots.
        repo_path = _resolve_safe_dir_path(target.repo_path, label="target.repo_path")
        bcb_dir = repo_path / ".bcb"
        if bcb_dir.exists() or bcb_dir.is_symlink():
            _assert_contained_no_symlinks(bcb_dir, repo_path, label=".bcb")
        inbox_dir = bcb_dir / "inbox"
        if inbox_dir.exists() or inbox_dir.is_symlink():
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
        """Discover eligible `status: approved` addressed tasks in standalone `.bcb/inbox/`."""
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
        """No-op in standalone mode (returns `None` because no ecosystem hub is active)."""
        del (
            target,
            git_sha,
            task_id,
            bot_name,
            worker_status,
            proposal_id,
            q_score,
            rebase_status,
            execution_id,
            hub_root,
            remote_name,
            branch_name,
            archived_receipt_path,
            commit_and_push,
            now,
        )
        return None


def resolve_inbox_dir(
    target: WorkspaceTarget,
    *,
    hub_root: Path | None = None,
) -> Path:
    """Resolve `projects/<slug>/inbox` when a hub root is active, else `<repo>/.bcb/inbox`."""
    hub_base: Path | None = None
    if hub_root is not None:
        hub_base = _resolve_safe_dir_path(hub_root, label="hub_root")
    elif target.hub_dir is not None:
        candidate = _resolve_safe_dir_path(target.hub_dir, label="hub_dir")
        if candidate.is_dir():
            hub_base = candidate

    if hub_base is not None:
        safe_slug = validate_slug(target.slug)
        inbox_dir = hub_base / "projects" / safe_slug / "inbox"
        if inbox_dir.exists() or inbox_dir.is_symlink():
            _assert_contained_no_symlinks(inbox_dir, hub_base, label="inbox_dir")
        return inbox_dir

    repo_path = _resolve_safe_dir_path(target.repo_path, label="target.repo_path")
    inbox_dir = repo_path / ".bcb" / "inbox"
    if inbox_dir.exists() or inbox_dir.is_symlink():
        _assert_contained_no_symlinks(inbox_dir, repo_path, label="inbox_dir")
    return inbox_dir


def discover_inbox_tasks(
    target: WorkspaceTarget,
    *,
    hub_root: Path | None = None,
    target_bot: str | None = None,
    is_cloud: bool | None = None,
    claim_mode: str = "auto",
    ledger: Mapping[str, Any] | None = None,
) -> list[AddressedTask]:
    """Discover eligible `status: approved` addressed tasks for `target`."""
    from better_call_bot import dispatcher

    inbox_dir = resolve_inbox_dir(target, hub_root=hub_root)
    return dispatcher.discover_inbox_tasks(
        inbox_dir,
        target_bot=target_bot,
        is_cloud=is_cloud,
        claim_mode=claim_mode,
        ledger=ledger,
    )


def refresh_snapshot(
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
    """Refresh `projects/<slug>/snapshot.md` when an active hub directory is available."""
    from better_call_bot import dispatcher

    hub_base: Path | None = None
    if hub_root is not None:
        hub_base = _resolve_safe_dir_path(hub_root, label="hub_root")
    elif target.hub_dir is not None:
        candidate = _resolve_safe_dir_path(target.hub_dir, label="hub_dir")
        if candidate.is_dir():
            hub_base = candidate

    if hub_base is None or not hub_base.is_dir():
        return None

    safe_slug = validate_slug(target.slug)
    safe_tag = validate_tag(target.tag or "BCB")
    snapshot_path = hub_base / "projects" / safe_slug / "snapshot.md"
    if snapshot_path.exists() or snapshot_path.is_symlink():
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


def resolve_adapter(
    repo_root: str | Path,
    *,
    mode: Literal["auto", "standalone", "ecosystem"] = "auto",
    registry_path: Path | None = None,
) -> WorkspaceAdapter:
    """Select `StandaloneAdapter` or `GoogleEcosystemAdapter` based on explicit mode or markers."""
    if mode not in ("auto", "standalone", "ecosystem"):
        raise ValueError(f"Invalid adapter mode '{mode}'; expected 'auto', 'standalone', or 'ecosystem'.")

    safe_root = _resolve_safe_dir_path(repo_root, label="repo_root")
    if mode == "standalone":
        return StandaloneAdapter(safe_root)

    from better_call_bot.adapters.ecosystem import GoogleEcosystemAdapter

    if mode == "ecosystem":
        return GoogleEcosystemAdapter(safe_root, registry_path=registry_path)

    # mode == "auto": check local .ecosystem.json or configured projects.json registry
    local_eco = safe_root / ".ecosystem.json"
    if local_eco.is_file() and not local_eco.is_symlink():
        try:
            _assert_contained_no_symlinks(local_eco, safe_root, label=".ecosystem.json")
            return GoogleEcosystemAdapter(safe_root, registry_path=registry_path)
        except LintError:
            pass

    if registry_path is not None:
        reg_candidate = Path(str(registry_path))
        has_registry = (
            "\x00" not in str(reg_candidate)
            and ".." not in str(reg_candidate).replace("\\", "/").split("/")
            and not reg_candidate.is_symlink()
            and reg_candidate.is_file()
        )
    else:
        env_reg = os.environ.get("ECOSYSTEM_REGISTRY_PATH", "").strip()
        if env_reg:
            reg_candidate = Path(env_reg)
            has_registry = (
                "\x00" not in env_reg
                and ".." not in env_reg.replace("\\", "/").split("/")
                and not reg_candidate.is_symlink()
                and reg_candidate.is_file()
            )
        else:
            reg_candidate = Path.home() / ".config" / "google-ecosystem" / "projects.json"
            has_registry = not reg_candidate.is_symlink() and reg_candidate.is_file()

    if has_registry:
        return GoogleEcosystemAdapter(safe_root, registry_path=registry_path)
    return StandaloneAdapter(safe_root)
