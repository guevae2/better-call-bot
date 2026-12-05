"""`project_researcher` worker: read-only tree invariant, SSRF IP/redirect filter, and daily digest."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import http.client
import ipaddress
import os
from pathlib import Path
import re
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
import uuid

from better_call_bot.action_gate import ActionVerdict, verify_verdict_alignment
from better_call_bot.linter import MODEL_RE, redact_secrets, validate_artifact
from better_call_bot.spec import BotSpec, is_non_public_ip
from better_call_bot.storage.bundler import _atomic_write_text
from better_call_bot.storage.locking import AtomicFileLock, atomic_write_json
from better_call_bot.workers.base import (
    WorkerRunResult,
    assert_tree_unchanged,
    capture_tree_fingerprint,
    write_semi_draft,
)
from better_call_bot.workers.llm_bridge import SecurityError, pinned_http_request

_URL_USERINFO_RE = re.compile(r"(?<=://)[^\s/@]+@")


def _redact_url_userinfo(text: str) -> str:
    return _URL_USERINFO_RE.sub("[REDACTED:URL userinfo]@", text)


class SSRFBlockedError(SecurityError):
    """Raised when an external research URL resolves to a private/loopback/metadata IP or bad scheme."""


def _is_blocked_ip(ip_str: str) -> bool:
    return is_non_public_ip(ip_str)


def _validate_and_pin_public_https_url(
    url: str,
    *,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> tuple[str, str, int, str, str]:
    if not isinstance(url, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise SSRFBlockedError("Research URL must be a string without control characters or newlines.")
    cleaned = url.strip()
    safe_url_for_msg = _redact_url_userinfo(cleaned)
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise SSRFBlockedError(f"Research URL must be non-empty without whitespace (blocked '{safe_url_for_msg}').")
    parsed = urlparse(cleaned)
    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError(f"URL userinfo credentials are forbidden (blocked '{safe_url_for_msg}').")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError(f"Invalid URL port in '{safe_url_for_msg}': {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise SSRFBlockedError(f"Invalid URL port in '{safe_url_for_msg}': must be between 1 and 65535.")
    if parsed.scheme != "https" or not parsed.hostname:
        raise SSRFBlockedError(f"Only public https:// URLs are permitted (blocked '{safe_url_for_msg}').")

    host = parsed.hostname.strip("[]")
    target_port = 443 if port is None else port
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = resolver(host, target_port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SSRFBlockedError(f"Failed DNS resolution for '{host}': {exc}") from exc
        if not infos:
            raise SSRFBlockedError(f"No DNS records returned for '{host}'.")
        pinned_ips: list[str] = []
        for info in infos:
            ip_str = info[4][0]
            if _is_blocked_ip(ip_str):
                raise SSRFBlockedError(f"SSRF blocked: '{host}' resolved to non-public IP '{ip_str}'.")
            pinned_ips.append(ip_str.split("%")[0].strip("[]"))
        return cleaned, pinned_ips[0], target_port, parsed.netloc, host

    if _is_blocked_ip(str(ip_obj)):
        raise SSRFBlockedError(f"SSRF blocked: literal IP '{host}' is non-public.")
    return cleaned, host, target_port, parsed.netloc, host


def validate_public_https_url(
    url: str,
    *,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> str:
    """Validate that `url` is `https://` and resolves solely to non-private public IPs."""
    cleaned, _pinned, _port, _hdr, _host = _validate_and_pin_public_https_url(url, resolver=resolver)
    return cleaned


def _fetch_pinned_once(
    url: str,
    pinned_ip: str,
    port: int,
    host_header: str,
    server_hostname: str,
    timeout_seconds: float,
    max_bytes: int,
) -> tuple[int, str | None, bytes]:
    parsed = urlparse(url)
    path_q = parsed.path or "/"
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"
    status, location, body = pinned_http_request(
        scheme="https",
        pinned_ip=pinned_ip,
        port=port,
        host_header=host_header,
        server_hostname=server_hostname,
        method="GET",
        path_and_query=path_q,
        body=None,
        headers={"User-Agent": "better-call-bot/0.2"},
        timeout_seconds=timeout_seconds,
        max_response_bytes=max_bytes,
    )
    if status >= 400 and status not in (301, 302, 303, 307, 308):
        raise HTTPError(url, status, f"HTTP {status}", hdrs=None, fp=None)
    return status, location, body


def fetch_https_doc_safe(
    url: str,
    *,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    fetch_once_fn: Callable[[str, float, int], tuple[int, str | None, bytes]] | None = None,
    max_bytes: int = 204_800,
    timeout_seconds: float = 15.0,
    max_redirects: int = 3,
) -> str:
    """Fetch `https://` documentation safely with pinned-IP TLS and SSRF checks on every redirect hop."""
    current_url, pinned_ip, port, host_hdr, server_host = _validate_and_pin_public_https_url(
        url, resolver=resolver
    )

    for _hop in range(max_redirects + 1):
        if fetch_once_fn is not None:
            status, location, body = fetch_once_fn(current_url, timeout_seconds, max_bytes)
        else:
            status, location, body = _fetch_pinned_once(
                current_url, pinned_ip, port, host_hdr, server_host, timeout_seconds, max_bytes
            )
        if status in (301, 302, 303, 307, 308) and location:
            next_url = urljoin(current_url, location)
            current_url, pinned_ip, port, host_hdr, server_host = _validate_and_pin_public_https_url(
                next_url, resolver=resolver
            )
            continue
        if len(body) > max_bytes:
            body = body[:max_bytes]
        return body.decode("utf-8", errors="replace")

    raise URLError("Too many redirects while fetching external research source.")


def _sanitize_external_text(text: str) -> str:
    """Redact credentials and neutralize banned vendor/model words in untrusted external snippets."""
    cleaned = redact_secrets(_redact_url_userinfo(text))
    return MODEL_RE.sub("[external-model-ref]", cleaned)


def run_project_researcher(
    repo_root: str | Path,
    state_dir: str | Path,
    proposals_dir: str | Path,
    spec: BotSpec,
    verdict: ActionVerdict,
    *,
    urls: Sequence[str] = (),
    notes: str = "",
    task_id: str | None = None,
    slug: str = "research-digest",
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    fetch_once_fn: Callable[[str, float, int], tuple[int, str | None, bytes]] | None = None,
    mutate_hook_for_test: Callable[[], None] | None = None,
    execution_id: str | None = None,
    now: datetime | None = None,
) -> WorkerRunResult:
    """Execute read-only `project_researcher` with SSRF checks and daily digest deduplication."""
    verify_verdict_alignment(verdict, mode=verdict.resolved_mode)
    root = Path(repo_root)
    state = Path(state_dir)
    p_dir = Path(proposals_dir)
    exec_id = execution_id or str(uuid.uuid4())
    current_dt = now or datetime.now(timezone.utc)
    day_stamp = current_dt.strftime("%Y%m%d")
    t_id = task_id or f"research-{day_stamp}"

    before_fp = capture_tree_fingerprint(root)
    if mutate_hook_for_test is not None:
        mutate_hook_for_test()
    assert_tree_unchanged(root, before_fp)

    fetched_sections: list[str] = []
    exceptions: list[dict[str, Any]] = []

    for url in urls:
        try:
            doc = fetch_https_doc_safe(url, resolver=resolver, fetch_once_fn=fetch_once_fn)
            snippet = _sanitize_external_text(doc.strip()[:1200])
            safe_url_text = _sanitize_external_text(url)
            fetched_sections.append(f"### Source: {safe_url_text}\n\n{snippet}")
        except SSRFBlockedError as exc:
            exceptions.append(
                {
                    "code": "ssrf_blocked",
                    "url": _sanitize_external_text(url),
                    "detail": _sanitize_external_text(str(exc)),
                }
            )
        except (HTTPError, URLError, http.client.HTTPException, ValueError, OSError, TimeoutError) as exc:
            # "Log and continue" for auth-walled/404/timeout/malformed external docs
            exceptions.append(
                {
                    "code": "source_unavailable",
                    "url": _sanitize_external_text(url),
                    "detail": _sanitize_external_text(str(exc)),
                }
            )

    assert_tree_unchanged(root, before_fp)

    digest_parts = [f"Goal: {spec.goal}"]
    if notes.strip():
        digest_parts.append(_sanitize_external_text(notes.strip()))
    if fetched_sections:
        digest_parts.extend(fetched_sections)
    if exceptions:
        exc_lines = [f"- `{e['code']}`: {e['url']} ({e['detail']})" for e in exceptions]
        digest_parts.append("### Source Exceptions\n" + "\n".join(exc_lines))
    digest_body = "\n\n".join(digest_parts)

    if verdict.resolved_mode == "semi":
        draft_path = write_semi_draft(
            state,
            task_id=t_id,
            verdict=verdict,
            title=f"Research Brief: {slug}",
            body_markdown=digest_body,
            execution_id=exec_id,
            now=current_dt,
        )
        assert_tree_unchanged(root, before_fp)
        return WorkerRunResult(
            status="draft_staged",
            role="project_researcher",
            mode="semi",
            proposal_id=t_id,
            draft_path=draft_path,
            exceptions=tuple(exceptions),
            detail="Staged project_researcher semi draft cleanly.",
        )

    # mode: auto -> emit at most one daily digest summary.md per UTC day
    p_root = Path(os.path.realpath(p_dir))
    if p_dir.is_symlink():
        raise SecurityError("Proposals directory must not be a symlink.")
    digest_dir = p_root / f"research-digest-{day_stamp}"
    summary_path = digest_dir / "summary.md"
    packet_path = digest_dir / "state-packet.v1.json"

    with AtomicFileLock(p_root / ".proposals"):
        if digest_dir.is_symlink() or summary_path.is_symlink() or packet_path.is_symlink():
            raise SecurityError(f"Digest artifact path '{digest_dir}' must not be a symlink.")
        if summary_path.exists():
            return WorkerRunResult(
                status="bundled",
                role="project_researcher",
                mode="auto",
                proposal_id=digest_dir.name,
                proposal_dir=digest_dir,
                exceptions=tuple(exceptions),
                detail=f"Daily research digest already exists for {day_stamp}; skipped duplicate.",
            )

        full_summary = f"# Daily Research Digest ({day_stamp})\n\n{digest_body}\n"
        validate_artifact("summary", full_summary)
        digest_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(summary_path, full_summary)
        atomic_write_json(
            packet_path,
            {
                "schema_version": 1,
                "proposal_id": digest_dir.name,
                "bot_name": verdict.bot_name,
                "role": "project_researcher",
                "resolved_mode": "auto",
                "verdict_sha256": verdict.verdict_sha256,
                "bot_execution_id": exec_id,
                "exceptions": exceptions,
                "claim_boundary": "read_only_research_digest",
                "created_at": current_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
    assert_tree_unchanged(root, before_fp)
    return WorkerRunResult(
        status="bundled",
        role="project_researcher",
        mode="auto",
        proposal_id=digest_dir.name,
        proposal_dir=digest_dir,
        exceptions=tuple(exceptions),
        detail="Wrote consolidated daily research digest.",
    )
