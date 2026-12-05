"""Zero-token ETag hub watcher and opt-in Mode 2 `agentapi` rolling/fresh wake bridge."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Literal
from urllib.error import HTTPError
from urllib.parse import unquote, urlparse
import urllib.request

from better_call_bot import dispatcher
from better_call_bot.adapters import (
    WorkspaceTarget,
    resolve_adapter,
    resolve_inbox_dir,
)
from better_call_bot.adapters.base import (
    _assert_contained_no_symlinks,
    _resolve_safe_dir_path,
    derive_repo_slug,
    validate_slug,
)
from better_call_bot.linter import LintError
from better_call_bot.storage import bundler, locking

HUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
MAX_POINTER_PROMPT_CHARS = 1000
MAX_WATCH_RESPONSE_BYTES = 512 * 1024

DEFAULT_THREAD_MODE: Literal["rolling", "fresh"] = "rolling"
VALID_THREAD_MODES = frozenset({"rolling", "fresh"})
DEFAULT_MAX_THREAD_TURNS = 20
MIN_MAX_THREAD_TURNS = 1
MAX_MAX_THREAD_TURNS = 100
DEFAULT_MAX_THREAD_AGE_DAYS = 14
MIN_MAX_THREAD_AGE_DAYS = 1
MAX_MAX_THREAD_AGE_DAYS = 90
DEFAULT_METADATA_TIMEOUT_SECONDS = 15.0

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_CONVERSATION_ID_KEYS = ("conversationId", "conversation_id", "rootConversationId", "id")

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_POINTER_SHELL_META_RE = re.compile(r"[;|&$`<>()'\"\\!\n\r\t\x00]")
_IGNORED_PROPOSAL_DIRS = frozenset({"applied", "old", "quarantine", "pr-drafts"})

RequestFn = Callable[[str, str, dict[str, str], float], tuple[int, Mapping[str, str], bytes | str]]


@dataclass(frozen=True)
class ETagCheckResult:
    """Result of a zero-token GitHub hub ETag conditional request."""

    hub_repo: str
    changed: bool
    status_code: int
    etag: str | None
    private_verified: bool
    detail: str


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects so hub tokens and requests never leave `api.github.com`."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise HTTPError(req.full_url, code, f"Redirects disabled ({code})", headers, fp)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_hub_repo(hub_repo: str) -> str:
    if not isinstance(hub_repo, str):
        raise ValueError("hub_repo must be a string.")
    cleaned = hub_repo.strip()
    if not cleaned or ".." in cleaned or not HUB_REPO_RE.match(cleaned):
        raise ValueError(f"Invalid hub_repo '{hub_repo}'; expected 'owner/repo'.")
    owner, name = cleaned.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError(f"Invalid hub_repo '{hub_repo}'; expected 'owner/repo'.")
    return cleaned


def _validate_safe_state_file(path: Path, *, label: str) -> Path:
    raw = str(path)
    if not raw or not raw.strip() or "\x00" in raw:
        raise ValueError(f"Invalid {label} '{path}': empty or contains null byte.")
    if ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Invalid {label} '{path}': '..' traversal is forbidden.")
    p = Path(raw)
    if p.is_symlink():
        raise ValueError(f"Invalid {label} '{path}': symlinks are forbidden.")
    for anc in p.parents:
        if not anc.parts or anc == Path("."):
            continue
        if p.is_absolute() and len(anc.parts) <= 2:
            break
        if anc.is_symlink():
            raise ValueError(f"Invalid {label} '{path}': symlink ancestor '{anc}' is forbidden.")
    return p


def _clamp_timeout(timeout_seconds: float, *, max_seconds: float = 15.0) -> float:
    val = float(timeout_seconds)
    if not math.isfinite(val):
        return float(max_seconds)
    return max(1.0, min(float(max_seconds), val))


def _sanitize_ascii_title(raw_title: str) -> str:
    ascii_only = "".join(ch if (0x20 <= ord(ch) <= 0x7E) else " " for ch in raw_title)
    collapsed = re.sub(r"\s+", " ", ascii_only).strip().lstrip("-").strip()
    if not collapsed:
        return "BCB Wake"
    return collapsed[:80].rstrip() or "BCB Wake"


def _validate_github_api_url(url: str) -> None:
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in GitHub API URL '{url}': {exc}") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.github.com"
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"Blocked non-api.github.com HTTPS URL '{url}'.")


def _default_github_request(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    _validate_github_api_url(url)
    req = urllib.request.Request(url, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_WATCH_RESPONSE_BYTES + 1)
            if len(raw) > MAX_WATCH_RESPONSE_BYTES:
                raise ValueError(f"GitHub API response exceeded {MAX_WATCH_RESPONSE_BYTES} bytes.")
            return int(resp.status), dict(resp.headers.items()), raw
    except HTTPError as exc:
        try:
            raw = exc.read(MAX_WATCH_RESPONSE_BYTES + 1)
        except OSError:
            raw = b""
        finally:
            exc.close()
        if len(raw) > MAX_WATCH_RESPONSE_BYTES:
            raise ValueError(f"GitHub API error response exceeded {MAX_WATCH_RESPONSE_BYTES} bytes.") from exc
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, raw


def _call_github_api(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout: float,
    request_fn: RequestFn | None,
) -> tuple[int, dict[str, str], bytes]:
    _validate_github_api_url(url)
    fn = request_fn or _default_github_request
    status, resp_headers, raw_body = fn(method, url, dict(headers), timeout)
    body_bytes = raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body)
    if len(body_bytes) > MAX_WATCH_RESPONSE_BYTES:
        raise ValueError(f"GitHub API response exceeded {MAX_WATCH_RESPONSE_BYTES} bytes.")
    norm_headers = {str(k).lower(): str(v) for k, v in dict(resp_headers or {}).items()}
    return int(status), norm_headers, body_bytes


def _load_etag_cache_unlocked(cache_path: Path) -> dict[str, Any]:
    if not cache_path.exists():
        return {"version": 1, "repos": {}}
    try:
        raw = cache_path.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"version": 1, "repos": {}}
    if not isinstance(data, dict):
        return {"version": 1, "repos": {}}
    repos = data.get("repos")
    if not isinstance(repos, dict):
        repos = {}
    return {"version": 1, "repos": dict(repos)}


def _sanitize_etag(raw_etag: Any) -> str | None:
    if not isinstance(raw_etag, str):
        return None
    cleaned = raw_etag.strip()
    if not cleaned or any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in cleaned):
        return None
    return cleaned


def check_github_hub_etag(
    hub_repo: str,
    cache_path: Path,
    *,
    token: str | None = None,
    allow_public_hub: bool = False,
    request_fn: RequestFn | None = None,
    timeout_seconds: float = 15.0,
    dry_run: bool = False,
) -> ETagCheckResult:
    """Check GitHub hub tree ETag (`If-None-Match`) after enforcing private-hub verification."""
    cleaned_repo = _validate_hub_repo(hub_repo)
    cache_p = _validate_safe_state_file(Path(cache_path), label="cache_path")
    bounded_timeout = _clamp_timeout(timeout_seconds)

    if dry_run:
        cache_state = _load_etag_cache_unlocked(cache_p)
    else:
        with locking.AtomicFileLock(cache_p):
            cache_state = _load_etag_cache_unlocked(cache_p)
    repos_map = cache_state["repos"]
    raw_entry = repos_map.get(cleaned_repo)
    entry = dict(raw_entry) if isinstance(raw_entry, dict) else {}
    cached_etag = _sanitize_etag(entry.get("etag"))
    cached_private = entry.get("private_verified") is True

    resolved_token = token if token is not None else ((os.environ.get("GITHUB_TOKEN") or "").strip() or None)
    base_headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "better-call-bot",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if resolved_token:
        base_headers["Authorization"] = f"Bearer {resolved_token}"

    private_verified = cached_private
    if not allow_public_hub and not private_verified:
        repo_url = f"https://api.github.com/repos/{cleaned_repo}"
        repo_status, _repo_headers, repo_body = _call_github_api(
            "GET", repo_url, base_headers, bounded_timeout, request_fn
        )
        if repo_status != 200:
            raise PermissionError(
                f"Unable to verify private status for hub '{cleaned_repo}' (HTTP {repo_status}); failing closed."
            )
        try:
            repo_meta = json.loads(repo_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PermissionError(
                f"Malformed metadata verifying private status for hub '{cleaned_repo}'; failing closed."
            ) from exc
        if not isinstance(repo_meta, dict) or repo_meta.get("private") is not True:
            is_priv = repo_meta.get("private") if isinstance(repo_meta, dict) else None
            raise PermissionError(
                f"Hub repository '{cleaned_repo}' is not private (private={is_priv!r}); "
                "pass allow_public_hub=True only if intentionally watching a public hub."
            )
        private_verified = True

    tree_url = f"https://api.github.com/repos/{cleaned_repo}/git/trees/main"
    tree_headers = dict(base_headers)
    if cached_etag is not None:
        tree_headers["If-None-Match"] = cached_etag

    tree_status, tree_headers_resp, _tree_body = _call_github_api(
        "GET", tree_url, tree_headers, bounded_timeout, request_fn
    )
    resp_etag = _sanitize_etag(tree_headers_resp.get("etag"))

    if tree_status == 304:
        final_etag = resp_etag or cached_etag
        if not dry_run and (private_verified != cached_private or final_etag != cached_etag):
            with locking.AtomicFileLock(cache_p):
                state = _load_etag_cache_unlocked(cache_p)
                state["repos"][cleaned_repo] = {
                    "etag": final_etag,
                    "private_verified": private_verified,
                    "checked_at": _utc_iso(),
                }
                locking.atomic_write_json(cache_p, state)
        return ETagCheckResult(
            hub_repo=cleaned_repo,
            changed=False,
            status_code=304,
            etag=final_etag,
            private_verified=private_verified,
            detail="304 Not Modified",
        )

    if tree_status == 200:
        if not dry_run:
            with locking.AtomicFileLock(cache_p):
                state = _load_etag_cache_unlocked(cache_p)
                state["repos"][cleaned_repo] = {
                    "etag": resp_etag,
                    "private_verified": private_verified,
                    "checked_at": _utc_iso(),
                }
                locking.atomic_write_json(cache_p, state)
        return ETagCheckResult(
            hub_repo=cleaned_repo,
            changed=True,
            status_code=200,
            etag=resp_etag,
            private_verified=private_verified,
            detail="200 OK",
        )

    raise RuntimeError(f"GitHub hub ETag check for '{cleaned_repo}' failed with HTTP {tree_status}.")


def _validate_pointer_path(raw_path: str) -> str:
    if not isinstance(raw_path, str):
        raise ValueError("Pointer path must be a string.")
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in raw_path):
        raise ValueError(f"Invalid pointer path '{raw_path}': only printable ASCII (0x20..0x7E) is allowed.")
    if _POINTER_SHELL_META_RE.search(raw_path):
        raise ValueError(f"Invalid pointer path '{raw_path}': shell metacharacters are forbidden.")
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError("Pointer path must be non-empty.")
    if (
        cleaned.startswith(("-", "/", "\\"))
        or re.match(r"^[A-Za-z]:", cleaned)
        or ".." in cleaned.replace("\\", "/").split("/")
        or ".." in cleaned
    ):
        raise ValueError(f"Invalid pointer path '{raw_path}': absolute, flag-like, or '..' paths are forbidden.")
    return cleaned


def _validate_repo_prompt_path(repo_path: Path | str) -> str:
    raw = str(repo_path).strip()
    if not raw:
        raise ValueError("repo_path must be a non-empty path.")
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in raw):
        raise ValueError(f"Invalid repo_path '{repo_path}': only printable ASCII (0x20..0x7E) is allowed.")
    if _POINTER_SHELL_META_RE.search(raw):
        raise ValueError(f"Invalid repo_path '{repo_path}': shell metacharacters are forbidden.")
    resolved = Path(raw).resolve().as_posix()
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in resolved) or _POINTER_SHELL_META_RE.search(resolved):
        raise ValueError(f"Invalid resolved repo_path '{resolved}': unsafe characters.")
    return resolved


def build_agentapi_pointer_prompt(
    project_slug: str,
    pointer_paths: Sequence[str],
    *,
    kind: Literal["review", "inbox", "mixed"] = "review",
    repo_path: Path | str | None = None,
) -> str:
    """Build a strictly 1-line printable ASCII pointer prompt (never embedding untrusted text)."""
    if kind not in ("review", "inbox", "mixed"):
        raise ValueError(f"Invalid pointer prompt kind '{kind}'; expected 'review', 'inbox', or 'mixed'.")
    safe_slug = validate_slug(project_slug, field_name="project_slug")
    if isinstance(pointer_paths, (str, bytes)) or not pointer_paths:
        raise ValueError("pointer_paths must be a non-empty sequence of relative paths.")

    clean_paths = [_validate_pointer_path(p) for p in pointer_paths]
    if repo_path is not None:
        safe_repo_posix = _validate_repo_prompt_path(repo_path)
        if kind == "review":
            prefix = f"BCB Morning Review (repo={safe_repo_posix} slug={safe_slug} kind=review, read-only first): inspect staged paths "
        elif kind == "inbox":
            prefix = f"BCB Inbox Wake (repo={safe_repo_posix} slug={safe_slug} kind=inbox, read-only first): inspect queued paths "
        else:
            prefix = f"BCB Morning Review (repo={safe_repo_posix} slug={safe_slug} kind=mixed, read-only first): inspect staged and queued paths "
    else:
        if kind == "review":
            prefix = f"BCB Morning Review for project {safe_slug} (kind=review, read-only first): inspect staged paths "
        elif kind == "inbox":
            prefix = f"BCB inbox wake for project {safe_slug} (kind=inbox, read-only first): inspect queued paths "
        else:
            prefix = f"BCB Morning Review for project {safe_slug} (kind=mixed, read-only first): inspect staged and queued paths "
    suffix = "."

    chosen: list[str] = []
    overflow = False
    for p in clean_paths:
        candidate_list = ", ".join([*chosen, p])
        if len(prefix) + len(candidate_list) + len(suffix) <= MAX_POINTER_PROMPT_CHARS:
            chosen.append(p)
        else:
            overflow = True
            break

    if overflow:
        while chosen and (
            len(prefix)
            + len(", ".join(chosen))
            + len(f" (+{len(clean_paths) - len(chosen)} more)")
            + len(suffix)
            > MAX_POINTER_PROMPT_CHARS
        ):
            chosen.pop()
        if chosen:
            rem = len(clean_paths) - len(chosen)
            prompt = f"{prefix}{', '.join(chosen)} (+{rem} more){suffix}"
        else:
            prompt = f"{prefix}{len(clean_paths)} paths{suffix}"
    else:
        prompt = f"{prefix}{', '.join(chosen)}{suffix}"

    if len(prompt) > MAX_POINTER_PROMPT_CHARS or any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in prompt):
        raise ValueError("Constructed pointer prompt violated ASCII or length invariant.")
    return prompt


def _is_wake_deduplicated_unlocked(
    ledger_path: Path,
    *,
    project_slug: str,
    content_sha256: str,
) -> bool:
    if not ledger_path.exists():
        return False
    try:
        lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(item, dict)
            and item.get("project_slug") == project_slug
            and item.get("content_sha256") == content_sha256
            and item.get("status") == "woken"
        ):
            return True
    return False


def _resolve_agentapi_bin(
    agentapi_bin: str | None = None,
    *,
    fallback_dirs: Sequence[Path | str] | None = None,
) -> str | None:
    if agentapi_bin is not None:
        if not isinstance(agentapi_bin, str) or not agentapi_bin.strip() or "\x00" in agentapi_bin:
            return None
        cleaned = agentapi_bin.strip()
        if "/" in cleaned or "\\" in cleaned:
            cand = Path(cleaned)
            if cand.is_symlink() or not cand.is_file() or not os.access(cand, os.X_OK):
                return None
            return str(cand)
        return shutil.which(cleaned)

    which_hit = shutil.which("agentapi")
    if which_hit:
        return which_hit

    search_dirs = (
        [Path(d) for d in fallback_dirs]
        if fallback_dirs is not None
        else [Path.home() / ".gemini" / "antigravity" / "bin"]
    )
    bin_names = ("agentapi.exe", "agentapi") if os.name == "nt" else ("agentapi",)
    for directory in search_dirs:
        if directory.is_symlink() or not directory.is_dir():
            continue
        for name in bin_names:
            cand = directory / name
            if cand.exists() and not cand.is_symlink() and cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return None


def validate_conversation_id(value: str) -> str:
    """Validate a conversation ID against safe non-flag, non-path, printable ASCII constraints."""
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError("conversation_id must be a string.")
    if not value:
        raise ValueError("conversation_id must be non-empty.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value):
        raise ValueError("Invalid conversation_id: control characters and whitespace are forbidden.")
    if value.startswith("-") or "/" in value or "\\" in value or ".." in value:
        raise ValueError("Invalid conversation_id: leading '-', path separators, and '..' are forbidden.")
    if not _CONVERSATION_ID_RE.fullmatch(value):
        raise ValueError(
            "Invalid conversation_id: must match ^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$."
        )
    return value


def extract_conversation_id(stdout: str) -> str | None:
    """Defensively parse and validate a `conversation_id` from `agentapi new-conversation` stdout."""
    if not isinstance(stdout, str) or not stdout.strip():
        return None

    candidate_docs: list[dict[str, Any]] = []
    stripped = stdout.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            candidate_docs.append(parsed)
    except json.JSONDecodeError:
        for line in stdout.splitlines():
            line_s = line.strip()
            if not line_s.startswith("{"):
                continue
            try:
                parsed_line = json.loads(line_s)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed_line, dict):
                candidate_docs.append(parsed_line)

    for doc in candidate_docs:
        search_dicts: list[dict[str, Any]] = [doc]
        resp = doc.get("response")
        if isinstance(resp, dict):
            search_dicts.append(resp)
            conv_meta = resp.get("conversationMetadata")
            if isinstance(conv_meta, dict):
                search_dicts.append(conv_meta)
                meta = conv_meta.get("metadata")
                if isinstance(meta, dict):
                    search_dicts.append(meta)
        top_conv_meta = doc.get("conversationMetadata")
        if isinstance(top_conv_meta, dict):
            search_dicts.append(top_conv_meta)
            top_meta = top_conv_meta.get("metadata")
            if isinstance(top_meta, dict):
                search_dicts.append(top_meta)
        top_doc_meta = doc.get("metadata")
        if isinstance(top_doc_meta, dict):
            search_dicts.append(top_doc_meta)

        for cand in search_dicts:
            for key in _CONVERSATION_ID_KEYS:
                raw_val = cand.get(key)
                if isinstance(raw_val, str) and not isinstance(raw_val, bool):
                    try:
                        return validate_conversation_id(raw_val.strip())
                    except ValueError:
                        continue

    for match in _UUID_RE.finditer(stdout):
        try:
            return validate_conversation_id(match.group(0))
        except ValueError:
            continue
    return None


def _validate_thread_options(
    *,
    thread_mode: str = DEFAULT_THREAD_MODE,
    max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
    max_thread_age_days: int = DEFAULT_MAX_THREAD_AGE_DAYS,
    metadata_timeout_seconds: float = DEFAULT_METADATA_TIMEOUT_SECONDS,
) -> tuple[Literal["rolling", "fresh"], int, int, float]:
    if not isinstance(thread_mode, str) or thread_mode not in VALID_THREAD_MODES:
        raise ValueError(f"Invalid thread_mode '{thread_mode}'; expected 'rolling' or 'fresh'.")
    if (
        isinstance(max_thread_turns, bool)
        or not isinstance(max_thread_turns, int)
        or not (MIN_MAX_THREAD_TURNS <= max_thread_turns <= MAX_MAX_THREAD_TURNS)
    ):
        raise ValueError(
            f"Invalid max_thread_turns '{max_thread_turns}'; expected integer in {MIN_MAX_THREAD_TURNS}..{MAX_MAX_THREAD_TURNS}."
        )
    if (
        isinstance(max_thread_age_days, bool)
        or not isinstance(max_thread_age_days, int)
        or not (MIN_MAX_THREAD_AGE_DAYS <= max_thread_age_days <= MAX_MAX_THREAD_AGE_DAYS)
    ):
        raise ValueError(
            f"Invalid max_thread_age_days '{max_thread_age_days}'; expected integer in {MIN_MAX_THREAD_AGE_DAYS}..{MAX_MAX_THREAD_AGE_DAYS}."
        )
    if isinstance(metadata_timeout_seconds, bool) or not isinstance(metadata_timeout_seconds, (int, float)):
        raise ValueError("Invalid metadata_timeout_seconds; expected a number.")
    bounded_meta_timeout = _clamp_timeout(float(metadata_timeout_seconds), max_seconds=DEFAULT_METADATA_TIMEOUT_SECONDS)
    return thread_mode, max_thread_turns, max_thread_age_days, bounded_meta_timeout  # type: ignore[return-value]


def _resolve_thread_state_paths(
    safe_repo: Path,
    *,
    thread_path: Path | None = None,
    history_path: Path | None = None,
) -> tuple[Path, Path]:
    bcb_dir = safe_repo / ".bcb"
    if thread_path is None or history_path is None:
        if bcb_dir.exists() or bcb_dir.is_symlink():
            _assert_contained_no_symlinks(bcb_dir, safe_repo, label=".bcb")

    if thread_path is None:
        resolved_thread = bcb_dir / "wake-thread.json"
        _assert_contained_no_symlinks(resolved_thread, safe_repo, label="wake-thread.json")
    else:
        resolved_thread = _validate_safe_state_file(Path(thread_path), label="thread_path")

    if history_path is None:
        if thread_path is None:
            resolved_history = bcb_dir / "wake-thread-history.jsonl"
            _assert_contained_no_symlinks(resolved_history, safe_repo, label="wake-thread-history.jsonl")
        else:
            resolved_history = _validate_safe_state_file(
                resolved_thread.parent / "wake-thread-history.jsonl",
                label="history_path",
            )
    else:
        resolved_history = _validate_safe_state_file(Path(history_path), label="history_path")

    return resolved_thread, resolved_history


def _parse_utc_iso(raw_ts: Any) -> datetime | None:
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    cleaned = raw_ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def inspect_watch_thread(
    repo_root: Path,
    *,
    thread_path: Path | None = None,
    max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
    max_thread_age_days: int = DEFAULT_MAX_THREAD_AGE_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only inspection of `<repo>/.bcb/wake-thread.json` with symlink, repo_path, ID, and cap checks."""
    _, bounded_turns, bounded_age_days, _ = _validate_thread_options(
        max_thread_turns=max_thread_turns,
        max_thread_age_days=max_thread_age_days,
    )
    safe_repo = _resolve_safe_dir_path(repo_root, label="repo_root")
    resolved_thread, _ = _resolve_thread_state_paths(safe_repo, thread_path=thread_path)

    base: dict[str, Any] = {
        "thread_path": str(resolved_thread),
        "repo_path": str(safe_repo),
        "exists": False,
        "status": "missing",
        "active": False,
        "needs_rotation": True,
        "rotation_reason": "missing",
        "conversation_id": None,
        "project_slug": None,
        "created_at": None,
        "last_woken_at": None,
        "turn_count": None,
        "age_days": None,
        "max_thread_turns": bounded_turns,
        "max_thread_age_days": bounded_age_days,
        "warning": None,
        "record": None,
    }

    if not resolved_thread.exists():
        return base

    base["exists"] = True
    if not resolved_thread.is_file():
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = "wake-thread.json is not a regular file."
        return base

    try:
        raw_text = resolved_thread.read_text(encoding="utf-8")
        data = json.loads(raw_text) if raw_text.strip() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = f"Corrupt wake-thread.json: {exc}"
        return base

    if not isinstance(data, dict):
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = "wake-thread.json must contain a JSON object."
        return base

    version = data.get("version")
    if version is not None and (isinstance(version, bool) or version != 1):
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = f"Unsupported wake-thread.json version '{version}'."
        return base

    raw_slug = data.get("project_slug")
    base["project_slug"] = raw_slug if isinstance(raw_slug, str) else None
    raw_last_woken = data.get("last_woken_at")
    base["last_woken_at"] = raw_last_woken if isinstance(raw_last_woken, str) else None

    raw_repo_path = data.get("repo_path")
    if not isinstance(raw_repo_path, str) or not raw_repo_path.strip() or "\x00" in raw_repo_path:
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = "Missing or invalid repo_path in wake-thread.json."
        return base

    stored_repo_has_traversal = ".." in raw_repo_path.replace("\\", "/").split("/")
    stored_repo_canon = (
        None
        if (stored_repo_has_traversal or not Path(raw_repo_path).is_absolute())
        else Path(os.path.realpath(raw_repo_path))
    )
    if stored_repo_canon != safe_repo:
        raw_cid = data.get("conversation_id")
        if isinstance(raw_cid, str):
            try:
                base["conversation_id"] = validate_conversation_id(raw_cid)
            except ValueError:
                pass
        base["status"] = "needs_rotation"
        base["rotation_reason"] = "repo_mismatch"
        base["warning"] = f"wake-thread.json repo_path '{raw_repo_path}' does not match '{safe_repo}'."
        base["record"] = dict(data)
        return base

    try:
        cid = validate_conversation_id(data.get("conversation_id"))
    except ValueError as exc:
        base["status"] = "needs_rotation"
        base["rotation_reason"] = "invalid_id"
        base["warning"] = str(exc)
        base["record"] = dict(data)
        return base
    base["conversation_id"] = cid

    turn_count = data.get("turn_count")
    if isinstance(turn_count, bool) or not isinstance(turn_count, int) or turn_count < 0:
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = "Invalid turn_count in wake-thread.json."
        return base
    base["turn_count"] = turn_count

    created_dt = _parse_utc_iso(data.get("created_at"))
    if created_dt is None:
        base["status"] = "corrupt"
        base["rotation_reason"] = "corrupt"
        base["warning"] = "Invalid or missing created_at timestamp in wake-thread.json."
        return base
    base["created_at"] = data.get("created_at")

    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now_utc = now.replace(tzinfo=timezone.utc)
    else:
        now_utc = now.astimezone(timezone.utc)
    age_seconds = max(0.0, (now_utc - created_dt).total_seconds())
    age_days = round(age_seconds / 86400.0, 4)
    base["age_days"] = age_days
    base["record"] = dict(data)

    if turn_count >= bounded_turns:
        base["status"] = "needs_rotation"
        base["rotation_reason"] = "max_turns"
        base["warning"] = f"Thread reached turn cap ({turn_count} >= {bounded_turns})."
        return base

    if age_seconds >= float(bounded_age_days) * 86400.0:
        base["status"] = "needs_rotation"
        base["rotation_reason"] = "max_age"
        base["warning"] = f"Thread reached age cap ({age_days:.2f}d >= {bounded_age_days}d)."
        return base

    base["status"] = "active"
    base["active"] = True
    base["needs_rotation"] = False
    base["rotation_reason"] = None
    return base


def _is_not_found_or_archived_detail(detail: str) -> bool:
    lower = detail.lower()
    return any(
        tok in lower
        for tok in (
            "notfound",
            "not found",
            "not_found",
            "does not exist",
            "no such conversation",
            "unknown conversation",
            "deleted",
            "archived",
            "invalid conversation",
        )
    )


def _extract_proc_error_detail(proc: subprocess.CompletedProcess[str]) -> str:
    parts = [
        (proc.stderr or "").strip(),
        (proc.stdout or "").strip(),
    ]
    non_empty = [p for p in parts if p]
    if non_empty:
        return "\n".join(non_empty)
    return f"exit {proc.returncode}"


def _iter_metadata_dicts(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return metadata dicts ordered from innermost (`metadata`) to outermost (`doc`)."""
    ordered: list[dict[str, Any]] = []
    resp = doc.get("response")
    if isinstance(resp, dict):
        conv_meta = resp.get("conversationMetadata")
        if isinstance(conv_meta, dict):
            meta = conv_meta.get("metadata")
            if isinstance(meta, dict):
                ordered.append(dict(meta))
            ordered.append(dict(conv_meta))
        ordered.append(dict(resp))
    top_cm = doc.get("conversationMetadata")
    if isinstance(top_cm, dict):
        top_meta = top_cm.get("metadata")
        if isinstance(top_meta, dict):
            ordered.append(dict(top_meta))
        ordered.append(dict(top_cm))
    meta = doc.get("metadata")
    if isinstance(meta, dict):
        ordered.append(dict(meta))
    ordered.append(dict(doc))
    return ordered


def _extract_metadata_payload(doc: Mapping[str, Any]) -> dict[str, Any] | None:
    dicts = _iter_metadata_dicts(doc)
    return dicts[0] if dicts else None


def _is_archived_or_closed_metadata(dicts: Sequence[Mapping[str, Any]]) -> bool:
    for d in dicts:
        if (
            d.get("archived") is True
            or d.get("isArchived") is True
            or d.get("deleted") is True
            or d.get("isDeleted") is True
        ):
            return True
        for key in ("status", "state"):
            raw_state = d.get(key)
            if isinstance(raw_state, str):
                norm = raw_state.strip().lower()
                if norm in ("archived", "deleted", "closed") or norm.endswith(
                    ("_archived", "_deleted", "_closed")
                ):
                    return True
    return False


def _workspace_uri_matches_repo(raw_uri: str, safe_repo: Path) -> bool:
    if not isinstance(raw_uri, str) or not raw_uri.strip() or "\x00" in raw_uri:
        return False
    cleaned = raw_uri.strip()
    if cleaned.lower().startswith("file://"):
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() != "file" or parsed.netloc.lower() not in ("", "localhost"):
            return False
        decoded = unquote(parsed.path)
        if not decoded or not os.path.isabs(decoded) or ".." in decoded.replace("\\", "/").split("/"):
            return False
        return Path(os.path.realpath(decoded)) == safe_repo
    if not os.path.isabs(cleaned) or ".." in cleaned.replace("\\", "/").split("/"):
        return False
    return Path(os.path.realpath(cleaned)) == safe_repo


def check_agentapi_conversation_alive(
    agentapi_bin: str,
    conversation_id: str,
    *,
    expected_repo: Path,
    timeout_seconds: float = DEFAULT_METADATA_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Probe whether `conversation_id` is live and belongs to `expected_repo` via `get-conversation-metadata`."""
    clean_cid = validate_conversation_id(conversation_id)
    safe_repo = _resolve_safe_dir_path(expected_repo, label="expected_repo")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError("Invalid timeout_seconds; expected a number.")
    bounded_timeout = _clamp_timeout(
        float(timeout_seconds), max_seconds=DEFAULT_METADATA_TIMEOUT_SECONDS
    )

    resolved_bin = _resolve_agentapi_bin(agentapi_bin)
    if resolved_bin is None:
        return {
            "alive": False,
            "reason": "agentapi_unavailable",
            "metadata": None,
            "transient_error": True,
        }

    cmd = [resolved_bin, "get-conversation-metadata", clean_cid]
    env = dict(os.environ)
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if project_id:
        env["ANTIGRAVITY_PROJECT_ID"] = project_id

    try:
        proc = subprocess.run(
            cmd,
            cwd=safe_repo,
            env=env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=bounded_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "alive": False,
            "reason": "metadata_timeout",
            "metadata": None,
            "transient_error": True,
        }
    except OSError as exc:
        return {
            "alive": False,
            "reason": f"metadata_os_error: {exc}",
            "metadata": None,
            "transient_error": True,
        }

    parsed_json: dict[str, Any] | None = None
    raw_stdout = (proc.stdout or "").strip()
    if raw_stdout:
        try:
            loaded = json.loads(raw_stdout)
            if isinstance(loaded, dict):
                parsed_json = loaded
        except json.JSONDecodeError:
            parsed_json = None

    json_error = ""
    if parsed_json is not None and parsed_json.get("error"):
        json_error = str(parsed_json["error"]).strip()

    if proc.returncode != 0 or json_error:
        detail = json_error or _extract_proc_error_detail(proc)
        if _is_not_found_or_archived_detail(detail):
            return {
                "alive": False,
                "reason": "not_found_or_archived",
                "metadata": None,
                "transient_error": False,
            }
        return {
            "alive": False,
            "reason": f"metadata_error: {detail}",
            "metadata": None,
            "transient_error": True,
        }

    if not raw_stdout:
        return {
            "alive": False,
            "reason": "metadata_empty_response",
            "metadata": None,
            "transient_error": True,
        }

    if parsed_json is None:
        return {
            "alive": False,
            "reason": "metadata_invalid_json",
            "metadata": None,
            "transient_error": True,
        }

    meta_dicts = _iter_metadata_dicts(parsed_json)
    meta = meta_dicts[0] if meta_dicts else None
    if meta_dicts:
        if _is_archived_or_closed_metadata(meta_dicts):
            return {
                "alive": False,
                "reason": "not_found_or_archived",
                "metadata": meta,
                "transient_error": False,
            }

        ws_uris: Any = None
        for d in meta_dicts:
            cand_ws = d.get("workspaceUris")
            if cand_ws is None:
                cand_ws = d.get("workspace_uris")
            if isinstance(cand_ws, list):
                ws_uris = cand_ws
                break
        if isinstance(ws_uris, list) and ws_uris:
            str_uris = [u for u in ws_uris if isinstance(u, str) and u.strip()]
            if str_uris and not any(_workspace_uri_matches_repo(u, safe_repo) for u in str_uris):
                return {
                    "alive": False,
                    "reason": "workspace_mismatch",
                    "metadata": meta,
                    "transient_error": False,
                }

    return {
        "alive": True,
        "reason": "ok",
        "metadata": meta,
        "transient_error": False,
    }


def _classify_send_message_error(
    detail: str, *, used_as_user: bool
) -> Literal["non_sidecar_as_user", "terminal_thread", "transient"]:
    lower = (detail or "").lower()
    if used_as_user:
        is_sidecar_rejection = any(
            tok in lower
            for tok in (
                "non-sidecar",
                "non_sidecar",
                "only available to sidecar",
                "only sidecar",
                "not a sidecar",
                "must be a sidecar",
                "requires sidecar",
            )
        )
        if not is_sidecar_rejection and ("as-user" in lower or "as_user" in lower):
            is_sidecar_rejection = any(
                tok in lower
                for tok in (
                    "sidecar",
                    "only",
                    "allow",
                    "permit",
                    "permission",
                    "forbid",
                    "reject",
                    "unavail",
                    "restrict",
                    "flag",
                    "denied",
                    "unauth",
                )
            )
        if is_sidecar_rejection:
            return "non_sidecar_as_user"

    if any(
        tok in lower
        for tok in (
            "notfound",
            "not found",
            "not_found",
            "no such conversation",
            "unknown conversation",
            "conversation does not exist",
            "does not exist",
            "archived",
            "deleted",
            "invalid recipient",
            "recipient not found",
            "conversation closed",
            "closed conversation",
        )
    ):
        return "terminal_thread"

    return "transient"


def reset_watch_thread(
    repo_root: Path,
    *,
    thread_path: Path | None = None,
    history_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Archive any active `wake-thread.json` (`rotation_reason='manual_reset'`) and remove the pointer."""
    safe_repo = _resolve_safe_dir_path(repo_root, label="repo_root")
    if not safe_repo.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {safe_repo}")
    resolved_thread, resolved_history = _resolve_thread_state_paths(
        safe_repo, thread_path=thread_path, history_path=history_path
    )

    if dry_run:
        insp = inspect_watch_thread(safe_repo, thread_path=resolved_thread)
        return {
            "status": "dry_run",
            "repo_path": str(safe_repo),
            "reset": False,
            "had_active_thread": bool(insp["exists"]),
            "active_conversation_id": insp["conversation_id"],
            "thread_path": str(resolved_thread),
        }

    if not resolved_thread.exists():
        return {
            "status": "noop",
            "repo_path": str(safe_repo),
            "reset": False,
            "had_active_thread": False,
            "active_conversation_id": None,
            "thread_path": str(resolved_thread),
        }

    with locking.AtomicFileLock(resolved_thread):
        if not resolved_thread.exists():
            return {
                "status": "noop",
                "repo_path": str(safe_repo),
                "reset": False,
                "had_active_thread": False,
                "active_conversation_id": None,
                "thread_path": str(resolved_thread),
            }
        active_cid: str | None = None
        archive_entry: dict[str, Any]
        try:
            raw_text = resolved_thread.read_text(encoding="utf-8")
            parsed = json.loads(raw_text) if raw_text.strip() else None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raw_text = ""
            parsed = None

        if isinstance(parsed, dict):
            archive_entry = dict(parsed)
            raw_cid = parsed.get("conversation_id")
            if isinstance(raw_cid, str):
                try:
                    active_cid = validate_conversation_id(raw_cid)
                except ValueError:
                    active_cid = None
        else:
            archive_entry = {
                "version": 1,
                "repo_path": str(safe_repo),
                "corrupt_raw": raw_text[:512],
            }
        archive_entry["rotated_at"] = _utc_iso()
        archive_entry["rotation_reason"] = "manual_reset"
        locking.append_jsonl_locked(resolved_history, archive_entry)
        resolved_thread.unlink()

    return {
        "status": "reset",
        "repo_path": str(safe_repo),
        "reset": True,
        "had_active_thread": True,
        "active_conversation_id": active_cid,
        "archived_to": str(resolved_history),
        "thread_path": str(resolved_thread),
    }


def _archive_prior_thread_unlocked(
    thread_p: Path,
    history_p: Path,
    *,
    safe_repo: Path,
    safe_slug: str,
    rotated_at: str,
    rotation_reason: str,
) -> None:
    if not thread_p.exists():
        return
    raw_text = ""
    parsed: Any = None
    try:
        raw_text = thread_p.read_text(encoding="utf-8")
        parsed = json.loads(raw_text) if raw_text.strip() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        parsed = None

    if isinstance(parsed, dict):
        archive_entry = dict(parsed)
    else:
        archive_entry = {
            "version": 1,
            "project_slug": safe_slug,
            "repo_path": str(safe_repo),
            "conversation_id": None,
            "corrupt_raw": raw_text[:512],
        }
    archive_entry["rotated_at"] = rotated_at
    archive_entry["rotation_reason"] = rotation_reason
    locking.append_jsonl_locked(history_p, archive_entry)


def invoke_agentapi_wake(
    repo_root: Path,
    pointer_paths: Sequence[str],
    *,
    project_slug: str,
    content_sha256: str,
    ledger_path: Path,
    kind: Literal["review", "inbox", "mixed"] = "review",
    agentapi_bin: str | None = None,
    dry_run: bool = False,
    timeout_seconds: float = 30.0,
    thread_mode: Literal["rolling", "fresh"] = DEFAULT_THREAD_MODE,
    thread_path: Path | None = None,
    history_path: Path | None = None,
    max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
    max_thread_age_days: int = DEFAULT_MAX_THREAD_AGE_DAYS,
    metadata_timeout_seconds: float = DEFAULT_METADATA_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Invoke `agentapi` wake once per `(project_slug, content_sha256)` using rolling append or fresh creation."""
    clean_thread_mode, bounded_turns, bounded_age_days, bounded_meta_timeout = _validate_thread_options(
        thread_mode=thread_mode,
        max_thread_turns=max_thread_turns,
        max_thread_age_days=max_thread_age_days,
        metadata_timeout_seconds=metadata_timeout_seconds,
    )
    safe_repo = _resolve_safe_dir_path(repo_root, label="repo_root")
    if not safe_repo.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {safe_repo}")
    if not isinstance(content_sha256, str) or not _SHA256_HEX_RE.match(content_sha256.strip()):
        raise ValueError(f"Invalid content_sha256 '{content_sha256}'; expected 64 hex chars.")
    clean_sha = content_sha256.strip().lower()
    ledger_p = _validate_safe_state_file(Path(ledger_path), label="ledger_path")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise ValueError("Invalid timeout_seconds; expected a number.")
    bounded_timeout = _clamp_timeout(float(timeout_seconds), max_seconds=30.0)
    thread_p, history_p = _resolve_thread_state_paths(
        safe_repo, thread_path=thread_path, history_path=history_path
    )

    safe_slug = validate_slug(project_slug, field_name="project_slug")
    prompt = build_agentapi_pointer_prompt(
        safe_slug,
        pointer_paths,
        kind=kind,
        repo_path=safe_repo,
    )
    clean_paths = [_validate_pointer_path(p) for p in pointer_paths]
    if kind == "review":
        raw_title = f"BCB Morning Review: {safe_slug}"
    elif kind == "inbox":
        raw_title = f"BCB Inbox Wake: {safe_slug}"
    else:
        raw_title = f"BCB Morning Review & Inbox: {safe_slug}"
    safe_ascii_title = _sanitize_ascii_title(raw_title)

    if dry_run:
        already_woken = _is_wake_deduplicated_unlocked(
            ledger_p, project_slug=safe_slug, content_sha256=clean_sha
        )
        if already_woken:
            return {
                "status": "deduplicated",
                "woken": False,
                "thread_mode": clean_thread_mode,
                "project_slug": safe_slug,
                "content_sha256": clean_sha,
                "kind": kind,
                "title": safe_ascii_title,
                "prompt": prompt,
                "cwd": str(safe_repo),
            }
        resolved_dry_bin = _resolve_agentapi_bin(agentapi_bin)
        preview_bin = resolved_dry_bin or "agentapi"
        planned_action: Literal["new", "append", "rotate"] = "new"
        rotation_reason: str | None = None
        planned_cid: str | None = None
        metadata_probe_warning: str | None = None

        if clean_thread_mode == "rolling":
            insp = inspect_watch_thread(
                safe_repo,
                thread_path=thread_p,
                max_thread_turns=bounded_turns,
                max_thread_age_days=bounded_age_days,
            )
            planned_cid = insp["conversation_id"]
            if not insp["exists"]:
                planned_action = "new"
                rotation_reason = "missing"
            elif insp["needs_rotation"]:
                planned_action = "rotate"
                rotation_reason = insp["rotation_reason"]
            else:
                assert planned_cid is not None
                if resolved_dry_bin is not None:
                    probe = check_agentapi_conversation_alive(
                        resolved_dry_bin,
                        planned_cid,
                        expected_repo=safe_repo,
                        timeout_seconds=bounded_meta_timeout,
                    )
                    if probe["alive"]:
                        planned_action = "append"
                    elif not probe["transient_error"]:
                        planned_action = "rotate"
                        rotation_reason = probe["reason"]
                    else:
                        planned_action = "append"
                        metadata_probe_warning = probe["reason"]
                else:
                    planned_action = "append"

        if planned_action == "append" and planned_cid is not None:
            preview_cmd = [
                preview_bin,
                "send-message",
                "--as-user",
                planned_cid,
                prompt,
            ]
        else:
            preview_cmd = [preview_bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]

        dry_res: dict[str, Any] = {
            "status": "dry_run",
            "woken": False,
            "planned_action": planned_action,
            "rotation_reason": rotation_reason,
            "thread_mode": clean_thread_mode,
            "conversation_id": planned_cid,
            "project_slug": safe_slug,
            "content_sha256": clean_sha,
            "kind": kind,
            "cmd": preview_cmd,
            "title": safe_ascii_title,
            "prompt": prompt,
            "cwd": str(safe_repo),
        }
        if metadata_probe_warning is not None:
            dry_res["metadata_probe_warning"] = metadata_probe_warning
        return dry_res

    with locking.AtomicFileLock(ledger_p):
        already_woken = _is_wake_deduplicated_unlocked(
            ledger_p, project_slug=safe_slug, content_sha256=clean_sha
        )
    if already_woken:
        return {
            "status": "deduplicated",
            "woken": False,
            "thread_mode": clean_thread_mode,
            "project_slug": safe_slug,
            "content_sha256": clean_sha,
            "kind": kind,
            "title": safe_ascii_title,
            "prompt": prompt,
        }

    resolved_bin = _resolve_agentapi_bin(agentapi_bin)
    if resolved_bin is None:
        return {
            "status": "unavailable",
            "woken": False,
            "thread_mode": clean_thread_mode,
            "project_slug": safe_slug,
            "content_sha256": clean_sha,
            "detail": "agentapi binary not found.",
        }

    env = dict(os.environ)
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if project_id:
        env["ANTIGRAVITY_PROJECT_ID"] = project_id

    had_prior_file = False
    rotation_reason: str | None = None
    active_cid: str | None = None
    prior_record: dict[str, Any] | None = None

    if clean_thread_mode == "rolling":
        with locking.AtomicFileLock(thread_p):
            insp = inspect_watch_thread(
                safe_repo,
                thread_path=thread_p,
                max_thread_turns=bounded_turns,
                max_thread_age_days=bounded_age_days,
            )
        had_prior_file = bool(insp["exists"])
        rotation_reason = insp["rotation_reason"]
        if not insp["needs_rotation"] and insp["conversation_id"] is not None:
            active_cid = insp["conversation_id"]
            prior_record = insp["record"]
            probe = check_agentapi_conversation_alive(
                resolved_bin,
                active_cid,
                expected_repo=safe_repo,
                timeout_seconds=bounded_meta_timeout,
            )
            if not probe["alive"]:
                if probe["transient_error"]:
                    return {
                        "status": "error",
                        "woken": False,
                        "thread_mode": clean_thread_mode,
                        "conversation_id": active_cid,
                        "project_slug": safe_slug,
                        "content_sha256": clean_sha,
                        "detail": probe["reason"],
                    }
                rotation_reason = probe["reason"]
                active_cid = None

        if active_cid is not None:
            used_as_user = True
            send_cmd = [
                resolved_bin,
                "send-message",
                "--as-user",
                active_cid,
                prompt,
            ]
            try:
                send_proc = subprocess.run(
                    send_cmd,
                    cwd=safe_repo,
                    env=env,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=bounded_timeout,
                    check=False,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                return {
                    "status": "error",
                    "woken": False,
                    "thread_mode": clean_thread_mode,
                    "conversation_id": active_cid,
                    "project_slug": safe_slug,
                    "content_sha256": clean_sha,
                    "detail": str(exc),
                }

            if send_proc.returncode != 0:
                send_detail = _extract_proc_error_detail(send_proc)
                err_class = _classify_send_message_error(send_detail, used_as_user=True)
                if err_class == "non_sidecar_as_user":
                    used_as_user = False
                    retry_cmd = [
                        resolved_bin,
                        "send-message",
                        f"--title={safe_ascii_title}",
                        active_cid,
                        prompt,
                    ]
                    try:
                        send_proc = subprocess.run(
                            retry_cmd,
                            cwd=safe_repo,
                            env=env,
                            capture_output=True,
                            text=True,
                            shell=False,
                            timeout=bounded_timeout,
                            check=False,
                        )
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        return {
                            "status": "error",
                            "woken": False,
                            "thread_mode": clean_thread_mode,
                            "conversation_id": active_cid,
                            "project_slug": safe_slug,
                            "content_sha256": clean_sha,
                            "detail": str(exc),
                        }
                    if send_proc.returncode != 0:
                        send_detail = _extract_proc_error_detail(send_proc)
                        err_class = _classify_send_message_error(send_detail, used_as_user=False)
                    else:
                        err_class = "transient"  # unused; returncode == 0 handled below

            if send_proc.returncode == 0:
                now_iso = _utc_iso()
                new_turn_count: int | None = None
                with locking.AtomicFileLock(thread_p):
                    cur_insp = inspect_watch_thread(
                        safe_repo,
                        thread_path=thread_p,
                        max_thread_turns=bounded_turns,
                        max_thread_age_days=bounded_age_days,
                    )
                    # Only update wake-thread.json if it still exists and points to `active_cid`
                    # (a concurrent `--reset-thread` or rotation must not be resurrected).
                    if cur_insp["exists"] and cur_insp["conversation_id"] == active_cid:
                        base_rec = dict(cur_insp["record"] or prior_record or {})
                        prev_turns = cur_insp["turn_count"] if isinstance(cur_insp["turn_count"], int) else 1
                        new_turn_count = prev_turns + 1
                        updated_record = {
                            "version": 1,
                            "project_slug": safe_slug,
                            "repo_path": str(safe_repo),
                            "conversation_id": active_cid,
                            "created_at": base_rec.get("created_at") or now_iso,
                            "last_woken_at": now_iso,
                            "turn_count": new_turn_count,
                            "last_content_sha256": clean_sha,
                            "last_kind": kind,
                        }
                        locking.atomic_write_json(thread_p, updated_record)

                locking.append_jsonl_locked(
                    ledger_p,
                    {
                        "timestamp": now_iso,
                        "project_slug": safe_slug,
                        "content_sha256": clean_sha,
                        "kind": kind,
                        "pointer_paths": clean_paths,
                        "status": "woken",
                        "delivery": "append",
                        "conversation_id": active_cid,
                        "thread_mode": clean_thread_mode,
                    },
                )
                return {
                    "status": "woken",
                    "woken": True,
                    "delivery": "append",
                    "thread_mode": clean_thread_mode,
                    "conversation_id": active_cid,
                    "turn_count": new_turn_count,
                    "used_as_user": used_as_user,
                    "project_slug": safe_slug,
                    "content_sha256": clean_sha,
                    "kind": kind,
                    "title": safe_ascii_title,
                    "prompt": prompt,
                }

            if err_class == "terminal_thread":
                rotation_reason = "send_failed_terminal"
            else:
                return {
                    "status": "error",
                    "woken": False,
                    "returncode": send_proc.returncode,
                    "thread_mode": clean_thread_mode,
                    "conversation_id": active_cid,
                    "project_slug": safe_slug,
                    "content_sha256": clean_sha,
                    "detail": send_detail,
                }

    cmd = [resolved_bin, "new-conversation", f"--title={safe_ascii_title}", "--", prompt]
    try:
        proc = subprocess.run(
            cmd,
            cwd=safe_repo,
            env=env,
            capture_output=True,
            text=True,
            shell=False,
            timeout=bounded_timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {
            "status": "error",
            "woken": False,
            "thread_mode": clean_thread_mode,
            "project_slug": safe_slug,
            "content_sha256": clean_sha,
            "detail": str(exc),
        }

    if proc.returncode != 0:
        return {
            "status": "error",
            "woken": False,
            "returncode": proc.returncode,
            "thread_mode": clean_thread_mode,
            "project_slug": safe_slug,
            "content_sha256": clean_sha,
            "detail": _extract_proc_error_detail(proc),
        }

    now_iso = _utc_iso()
    new_cid = extract_conversation_id(proc.stdout)
    delivery: Literal["new", "rotated"] = (
        "rotated" if (clean_thread_mode == "rolling" and had_prior_file) else "new"
    )

    if clean_thread_mode == "rolling":
        with locking.AtomicFileLock(thread_p):
            live_prior = thread_p.exists() and not thread_p.is_symlink()
            if live_prior:
                delivery = "rotated"
                _archive_prior_thread_unlocked(
                    thread_p,
                    history_p,
                    safe_repo=safe_repo,
                    safe_slug=safe_slug,
                    rotated_at=now_iso,
                    rotation_reason=rotation_reason or "rotated",
                )
            if new_cid is not None:
                new_record = {
                    "version": 1,
                    "project_slug": safe_slug,
                    "repo_path": str(safe_repo),
                    "conversation_id": new_cid,
                    "created_at": now_iso,
                    "last_woken_at": now_iso,
                    "turn_count": 1,
                    "last_content_sha256": clean_sha,
                    "last_kind": kind,
                }
                locking.atomic_write_json(thread_p, new_record)
            elif live_prior and thread_p.exists():
                thread_p.unlink()

    ledger_record: dict[str, Any] = {
        "timestamp": now_iso,
        "project_slug": safe_slug,
        "content_sha256": clean_sha,
        "kind": kind,
        "pointer_paths": clean_paths,
        "status": "woken",
        "delivery": delivery,
        "conversation_id": new_cid,
        "thread_mode": clean_thread_mode,
    }
    if delivery == "rotated" and rotation_reason is not None:
        ledger_record["rotation_reason"] = rotation_reason
    if new_cid is None:
        ledger_record["warning"] = "conversation_id_unparsed"

    locking.append_jsonl_locked(ledger_p, ledger_record)

    res: dict[str, Any] = {
        "status": "woken",
        "woken": True,
        "delivery": delivery,
        "thread_mode": clean_thread_mode,
        "conversation_id": new_cid,
        "project_slug": safe_slug,
        "content_sha256": clean_sha,
        "kind": kind,
        "title": safe_ascii_title,
        "prompt": prompt,
    }
    if clean_thread_mode == "rolling" and new_cid is not None:
        res["turn_count"] = 1
    if delivery == "rotated" and rotation_reason is not None:
        res["rotation_reason"] = rotation_reason
    if new_cid is None:
        res["warning"] = "conversation_id_unparsed"
    return res


def _discover_pending_proposals(p_dir: Path, repo_root: Path) -> list[dict[str, str]]:
    if not p_dir.exists() and not p_dir.is_symlink():
        return []
    _assert_contained_no_symlinks(p_dir, repo_root, label=".bot-proposals")
    if not p_dir.is_dir():
        return []
    found: list[dict[str, str]] = []
    for entry in sorted(p_dir.iterdir(), key=lambda p: p.name):
        if entry.name in _IGNORED_PROPOSAL_DIRS or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            pid = bundler._validate_bundle_id(entry.name, label="proposal_id")
        except bundler.BundleError:
            continue
        packet_path = entry / "state-packet.v1.json"
        if packet_path.is_symlink() or not packet_path.is_file():
            continue
        try:
            packet = json.loads(packet_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(packet, dict):
            continue
        judge_path = entry / "judge.json"
        if judge_path.is_symlink():
            continue
        if judge_path.is_file():
            try:
                judge_data = json.loads(judge_path.read_text(encoding="utf-8"))
                if isinstance(judge_data, dict) and judge_data.get("quarantined") is True:
                    continue
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
        found.append(
            {
                "proposal_id": pid,
                "patch_sha256": str(packet.get("patch_sha256") or ""),
                "pointer_path": f".bot-proposals/{pid}",
            }
        )
    return found


def _select_watch_target(adapter: Any, repo_root: Path, *, hub_dir: Path | None) -> WorkspaceTarget:
    for target in adapter.discover_workspaces():
        if Path(os.path.realpath(target.repo_path)) == repo_root:
            return target
    local_eco_fn = getattr(adapter, "_discover_from_local_ecosystem_json", None)
    if callable(local_eco_fn):
        for target in local_eco_fn():
            if Path(os.path.realpath(target.repo_path)) == repo_root:
                return target
    return WorkspaceTarget(
        slug=derive_repo_slug(repo_root.name),
        display_name=repo_root.name or "workspace",
        tag="BCB",
        repo_path=repo_root,
        hub_dir=hub_dir,
    )


def _compute_watch_digest(
    proposals: Sequence[Mapping[str, str]],
    tasks: Sequence[dispatcher.AddressedTask],
) -> str:
    payload = {
        "proposals": [
            {"proposal_id": p["proposal_id"], "patch_sha256": p["patch_sha256"]}
            for p in sorted(proposals, key=lambda item: item["proposal_id"])
        ],
        "inbox_tasks": [
            {"task_id": t.task_id, "task_sha256": t.task_sha256}
            for t in sorted(tasks, key=lambda item: item.task_id)
        ],
    }
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _format_etag_info(etag_res: ETagCheckResult) -> dict[str, Any]:
    return {
        "hub_repo": etag_res.hub_repo,
        "changed": etag_res.changed,
        "status_code": etag_res.status_code,
        "etag": etag_res.etag,
        "private_verified": etag_res.private_verified,
    }


def run_watch_tick(
    repo_root: Path,
    *,
    wake: Literal["none", "review", "ide"] = "none",
    hub_repo: str | None = None,
    hub_dir: Path | None = None,
    allow_public_hub: bool = False,
    dry_run: bool = False,
    adapter_mode: str = "auto",
    ledger_path: Path | None = None,
    etag_request_fn: RequestFn | None = None,
    agentapi_bin: str | None = None,
    precomputed_etag: ETagCheckResult | None = None,
    thread_mode: Literal["rolling", "fresh"] = DEFAULT_THREAD_MODE,
    max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
    max_thread_age_days: int = DEFAULT_MAX_THREAD_AGE_DAYS,
    metadata_timeout_seconds: float = DEFAULT_METADATA_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute one bounded watch tick with decoupled ETag 304, zero-write dry-run, and Mode 1/2 wake."""
    if wake not in ("none", "review", "ide"):
        raise ValueError(f"Invalid wake mode '{wake}'; expected 'none', 'review', or 'ide'.")
    if adapter_mode not in ("auto", "standalone", "ecosystem"):
        raise ValueError(f"Invalid adapter_mode '{adapter_mode}'; expected 'auto', 'standalone', or 'ecosystem'.")
    clean_thread_mode, bounded_turns, bounded_age_days, bounded_meta_timeout = _validate_thread_options(
        thread_mode=thread_mode,
        max_thread_turns=max_thread_turns,
        max_thread_age_days=max_thread_age_days,
        metadata_timeout_seconds=metadata_timeout_seconds,
    )

    safe_repo = _resolve_safe_dir_path(repo_root, label="repo_root")
    if not safe_repo.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {safe_repo}")

    bcb_dir = safe_repo / ".bcb"
    if bcb_dir.exists() or bcb_dir.is_symlink():
        _assert_contained_no_symlinks(bcb_dir, safe_repo, label=".bcb")

    safe_hub_dir: Path | None = None
    if hub_dir is not None:
        safe_hub_dir = _resolve_safe_dir_path(hub_dir, label="hub_dir")
        if not safe_hub_dir.is_dir():
            raise FileNotFoundError(f"Hub directory not found: {safe_hub_dir}")

    watch_lock: locking.AtomicFileLock | None = None
    if not dry_run:
        watch_lock = locking.AtomicFileLock(bcb_dir / ".watch.lock", timeout_seconds=0.1)
        try:
            watch_lock.acquire()
        except locking.LockTimeoutError:
            return {
                "status": "skipped_locked",
                "repo_path": str(safe_repo),
                "wake": wake,
                "woken": False,
                "detail": "Overlapping watch tick skipped because .watch.lock is held.",
            }

    try:
        etag_info: dict[str, Any] | None = None
        if precomputed_etag is not None:
            etag_info = _format_etag_info(precomputed_etag)
        elif hub_repo is not None and hub_repo.strip():
            try:
                etag_res = check_github_hub_etag(
                    hub_repo,
                    bcb_dir / "etag-cache.json",
                    allow_public_hub=allow_public_hub,
                    request_fn=etag_request_fn,
                    dry_run=dry_run,
                )
            except (PermissionError, RuntimeError, OSError) as exc:
                return {
                    "status": "error",
                    "repo_path": str(safe_repo),
                    "wake": wake,
                    "woken": False,
                    "detail": str(exc),
                }
            etag_info = _format_etag_info(etag_res)

        proposals = _discover_pending_proposals(safe_repo / ".bot-proposals", safe_repo)
        adapter = resolve_adapter(safe_repo, mode=adapter_mode)  # type: ignore[arg-type]
        target = _select_watch_target(adapter, safe_repo, hub_dir=safe_hub_dir)
        if adapter.name == "standalone":
            inbox_dir = adapter.resolve_inbox_dir(target)  # type: ignore[attr-defined]
        else:
            inbox_dir = resolve_inbox_dir(target, hub_root=safe_hub_dir)
        invalid_inbox_tasks: list[dict[str, str]] = []
        tasks = dispatcher.discover_inbox_tasks(inbox_dir, invalid_tasks=invalid_inbox_tasks)

        pointer_paths: list[str] = [p["pointer_path"] for p in proposals]
        for task in tasks:
            if task.path is not None:
                try:
                    rel = task.path.relative_to(safe_repo).as_posix()
                except ValueError:
                    rel = f"projects/{target.slug}/inbox/{task.filename}"
                pointer_paths.append(rel)

        if not pointer_paths:
            idle_status = (
                "idle_not_modified"
                if (etag_info is not None and not etag_info.get("changed", True))
                else "idle"
            )
            res: dict[str, Any] = {
                "status": idle_status,
                "repo_path": str(safe_repo),
                "wake": wake,
                "woken": False,
                "proposals_pending": 0,
                "inbox_tasks_pending": 0,
                "invalid_inbox_tasks": invalid_inbox_tasks,
            }
            if etag_info is not None:
                res["etag_check"] = etag_info
            return res

        content_sha256 = _compute_watch_digest(proposals, tasks)
        if wake == "none":
            res = {
                "status": "quiet",
                "repo_path": str(safe_repo),
                "wake": "none",
                "woken": False,
                "proposals_pending": len(proposals),
                "inbox_tasks_pending": len(tasks),
                "invalid_inbox_tasks": invalid_inbox_tasks,
                "pointer_paths": pointer_paths,
                "content_sha256": content_sha256,
            }
            if etag_info is not None:
                res["etag_check"] = etag_info
            return res

        if proposals and tasks:
            wake_kind: Literal["review", "inbox", "mixed"] = "mixed"
        elif proposals:
            wake_kind = "review"
        else:
            wake_kind = "inbox"

        effective_ledger = ledger_path if ledger_path is not None else (bcb_dir / "wake-ledger.jsonl")
        wake_result = invoke_agentapi_wake(
            safe_repo,
            pointer_paths,
            project_slug=target.slug,
            content_sha256=content_sha256,
            ledger_path=effective_ledger,
            kind=wake_kind,
            agentapi_bin=agentapi_bin,
            dry_run=dry_run,
            thread_mode=clean_thread_mode,
            max_thread_turns=bounded_turns,
            max_thread_age_days=bounded_age_days,
            metadata_timeout_seconds=bounded_meta_timeout,
        )
        res = {
            "status": wake_result["status"],
            "repo_path": str(safe_repo),
            "wake": wake,
            "thread_mode": clean_thread_mode,
            "woken": bool(wake_result.get("woken", False)),
            "proposals_pending": len(proposals),
            "inbox_tasks_pending": len(tasks),
            "invalid_inbox_tasks": invalid_inbox_tasks,
            "pointer_paths": pointer_paths,
            "content_sha256": content_sha256,
            "wake_result": wake_result,
        }
        if etag_info is not None:
            res["etag_check"] = etag_info
        return res
    finally:
        if watch_lock is not None:
            watch_lock.release()


def run_watch_all_repos(
    root_hint: Path,
    *,
    wake: Literal["none", "review", "ide"] = "none",
    hub_repo: str | None = None,
    hub_dir: Path | None = None,
    allow_public_hub: bool = False,
    dry_run: bool = False,
    adapter_mode: str = "auto",
    etag_request_fn: RequestFn | None = None,
    agentapi_bin: str | None = None,
    thread_mode: Literal["rolling", "fresh"] = DEFAULT_THREAD_MODE,
    max_thread_turns: int = DEFAULT_MAX_THREAD_TURNS,
    max_thread_age_days: int = DEFAULT_MAX_THREAD_AGE_DAYS,
    metadata_timeout_seconds: float = DEFAULT_METADATA_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Watch all discovered repositories in one bounded tick, sharing a single ETag check."""
    if wake not in ("none", "review", "ide"):
        raise ValueError(f"Invalid wake mode '{wake}'; expected 'none', 'review', or 'ide'.")
    if adapter_mode not in ("auto", "standalone", "ecosystem"):
        raise ValueError(f"Invalid adapter_mode '{adapter_mode}'; expected 'auto', 'standalone', or 'ecosystem'.")
    clean_thread_mode, bounded_turns, bounded_age_days, bounded_meta_timeout = _validate_thread_options(
        thread_mode=thread_mode,
        max_thread_turns=max_thread_turns,
        max_thread_age_days=max_thread_age_days,
        metadata_timeout_seconds=metadata_timeout_seconds,
    )

    safe_root = _resolve_safe_dir_path(root_hint, label="root_hint")
    if not safe_root.is_dir():
        raise FileNotFoundError(f"Root repository directory does not exist: {safe_root}")

    if hub_dir is not None:
        safe_hub_dir = _resolve_safe_dir_path(hub_dir, label="hub_dir")
        if not safe_hub_dir.is_dir():
            raise FileNotFoundError(f"Hub directory not found: {safe_hub_dir}")
    else:
        safe_hub_dir = None

    adapter = resolve_adapter(safe_root, mode=adapter_mode)  # type: ignore[arg-type]
    targets = adapter.discover_workspaces()

    shared_etag: ETagCheckResult | None = None
    etag_info: dict[str, Any] | None = None
    if hub_repo is not None and hub_repo.strip():
        root_bcb = safe_root / ".bcb"
        try:
            if root_bcb.exists() or root_bcb.is_symlink():
                _assert_contained_no_symlinks(root_bcb, safe_root, label=".bcb")
            shared_etag = check_github_hub_etag(
                hub_repo,
                root_bcb / "etag-cache.json",
                allow_public_hub=allow_public_hub,
                request_fn=etag_request_fn,
                dry_run=dry_run,
            )
            etag_info = _format_etag_info(shared_etag)
        except (LintError, PermissionError, RuntimeError, OSError, ValueError) as exc:
            return {
                "status": "error",
                "workspaces_scanned": len(targets),
                "woken_count": 0,
                "etag_check": None,
                "detail": str(exc),
                "results": [],
            }

    results: list[dict[str, Any]] = []
    failure_count = 0
    for target in targets:
        target_hub = safe_hub_dir
        if target_hub is None and target.hub_dir is not None and target.hub_dir.is_dir():
            target_hub = target.hub_dir
        try:
            tick_res = run_watch_tick(
                target.repo_path,
                wake=wake,
                hub_repo=None,
                hub_dir=target_hub,
                allow_public_hub=allow_public_hub,
                dry_run=dry_run,
                adapter_mode=adapter_mode,
                etag_request_fn=etag_request_fn,
                agentapi_bin=agentapi_bin,
                precomputed_etag=shared_etag,
                thread_mode=clean_thread_mode,
                max_thread_turns=bounded_turns,
                max_thread_age_days=bounded_age_days,
                metadata_timeout_seconds=bounded_meta_timeout,
            )
        except Exception as exc:
            tick_res = {
                "status": "error",
                "repo_path": str(target.repo_path),
                "wake": wake,
                "woken": False,
                "detail": str(exc),
            }
        if tick_res.get("status") in ("error", "unavailable"):
            failure_count += 1
        results.append(tick_res)

    woken_count = sum(1 for r in results if r.get("woken") is True)
    if failure_count > 0:
        overall_status = "error" if results and failure_count == len(results) else "partial_error"
    elif woken_count > 0 or any(r.get("status") in ("woken", "dry_run", "deduplicated") for r in results):
        overall_status = "ok"
    elif any(r.get("status") == "quiet" for r in results):
        overall_status = "quiet"
    elif etag_info is not None and not etag_info.get("changed", True):
        overall_status = "idle_not_modified"
    else:
        overall_status = "idle"

    return {
        "status": overall_status,
        "workspaces_scanned": len(targets),
        "woken_count": woken_count,
        "etag_check": etag_info,
        "results": results,
    }
