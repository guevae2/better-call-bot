"""Strictly opt-in cloud intelligence adapters (`gemini-decision-1` & `gemini-embedding-2`) with local offline fallbacks.

Zero mandatory third-party SDK dependencies: uses stdlib `urllib.request`, `sqlite3`, and `struct`.
Both modules default to `enabled=False` ($0.00/mo, 0 outbound HTTP calls).
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import urlparse
import urllib.request

from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import (
    BOT_NAME_RE,
    DecisionIntelligenceConfig,
    MemoryIntelligenceConfig,
    VALID_DEPARTMENTS,
    VALID_DEPARTMENT_SET,
)

_GEMINI_API_HOST = "generativelanguage.googleapis.com"
_GEMINI_API_BASE = f"https://{_GEMINI_API_HOST}/v1beta/models"
_GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_TEXT_BYTES = 256 * 1024
_MAX_READ_CHARS = 65536
_MAX_IMAGE_BYTES = 2 * 1024 * 1024
_ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")

# Default 3-way /loop-audit lens squad templates
LOOP_AUDIT_SQUAD_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "name": "logic-auditor",
        "department": "audit",
        "lenses": ("Bugs & Logic", "State & Concurrency", "Performance & Resources"),
    },
    {
        "name": "security-auditor",
        "department": "audit",
        "lenses": ("Security & Web Safety", "Errors & Resilience", "Infra, Build & Ops"),
    },
    {
        "name": "ux-qa-auditor",
        "department": "audit",
        "lenses": ("Contracts & Boundaries", "UX & Accessibility", "Code & Architecture", "Tests & Observability"),
    },
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed redirect blocker so pinned Gemini HTTPS endpoints cannot redirect to untrusted hosts."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


def _iso_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_gemini_model_segment(model: str, *, field_name: str) -> str:
    cleaned = str(model or "").strip()
    if not _GEMINI_MODEL_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"Invalid Gemini model segment for {field_name}: '{model}'.")
    return cleaned


def _validate_gemini_url(url: str) -> str:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != _GEMINI_API_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/v1beta/models/")
        or ".." in parsed.path
    ):
        raise ValueError(f"Blocked non-official Gemini endpoint: {url}")
    return url


def _assert_no_ancestor_symlinks(path: Path, *, label: str) -> None:
    """Reject symlinks on the target path and every existing ancestor component."""
    cur = path
    visited: set[Path] = set()
    while True:
        if cur in visited:
            break
        visited.add(cur)
        if cur.is_symlink():
            raise ValueError(f"{label} '{path}' (or ancestor '{cur}') must not be a symlink.")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _default_http_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
    """Bounded no-redirect HTTPS JSON POST pinned strictly to generativelanguage.googleapis.com."""
    _validate_gemini_url(url)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            return status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read(65536).decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            parsed = json.loads(raw) if raw.strip() else {"error": str(exc)}
        except json.JSONDecodeError:
            parsed = {"error": raw[:240] or str(exc)}
        return int(exc.code), parsed


def _post_with_single_retry(
    url: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    timeout: float,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> tuple[int, dict[str, Any]]:
    _validate_gemini_url(url)
    fn = http_post_fn or _default_http_post
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            status, data = fn(url, headers, payload, timeout)
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.25 if http_post_fn is None else 0.0)
                continue
            return status, data
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.25 if http_post_fn is None else 0.0)
                continue
    raise RuntimeError(f"Upstream request failed: {type(last_exc).__name__}")


def _local_route_heuristic(prompt: str, available_bots: list[str] | None = None) -> dict[str, Any]:
    low = (prompt or "").lower()
    if any(k in low for k in ("audit", "security", "xss", "vulnerability", "review", "loop-audit", "qa")):
        dept = "audit"
        squad = [t["name"] for t in LOOP_AUDIT_SQUAD_TEMPLATES]
    elif any(k in low for k in ("research", "investigate", "compare", "explore", "find", "analyze")):
        dept = "research"
        squad = ["researcher"]
    elif any(k in low for k in ("plan", "spec", "roadmap", "design")):
        dept = "command"
        squad = ["project-manager", "planner"]
    else:
        dept = "build"
        squad = ["builder"]
    if available_bots:
        avail_set = set(available_bots)
        matched = [b for b in squad if b in avail_set]
        if matched:
            squad = matched
    needs_ui = any(k in low for k in ("ui", "canvas", "css", "theme", "visual", "game", "2d", "3d", "layout"))
    return {
        "department": dept,
        "squad": squad,
        "suggest_specialist": "ui-designer" if (dept == "build" and needs_ui) else None,
        "parallel_recommended": dept in ("research", "audit"),
    }


def _local_rank_proposals(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def _key(item: dict[str, Any]) -> tuple[float, int, str]:
        q = float(item.get("q_score") or 0.0)
        clean = 1 if str(item.get("rebase_status") or "").upper() == "CLEAN" else 0
        pid = str(item.get("proposal_id") or "")
        return (q, clean, pid)

    ranked = sorted(proposals, key=_key, reverse=True)
    return [
        {
            "proposal_id": str(item.get("proposal_id") or ""),
            "rank": idx + 1,
            "q_score": float(item.get("q_score") or 0.0),
            "reason": "Ranked locally by Q-score and CLEAN rebase status.",
        }
        for idx, item in enumerate(ranked)
    ]


def _detect_image_mime(header: bytes) -> str | None:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _read_safe_image_b64(image_path: str | Path) -> tuple[str, str]:
    raw_p = Path(image_path)
    if ".." in raw_p.parts:
        raise ValueError("Image path must not contain '..' traversal.")
    p = raw_p.expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    _assert_no_ancestor_symlinks(p, label="Image")
    env_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
    if env_root:
        allowed_root = Path(env_root).expanduser().resolve()
        try:
            p.resolve().relative_to(allowed_root)
        except ValueError as exc:
            raise ValueError(f"Image '{image_path}' escapes BCB_ALLOWED_ROOT.") from exc
    if p.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
        raise ValueError(f"Unsupported image extension '{p.suffix}'; allowed: {sorted(_ALLOWED_IMAGE_EXTS)}.")
    st = os.lstat(p)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Image '{image_path}' must be a regular non-symlink file.")
    if st.st_size > _MAX_IMAGE_BYTES:
        raise ValueError(f"Image '{image_path}' exceeds 2 MiB limit ({st.st_size} bytes).")
    with open(p, "rb") as fh:
        raw = fh.read(_MAX_IMAGE_BYTES + 1)
    if len(raw) > _MAX_IMAGE_BYTES:
        raise ValueError(f"Image '{image_path}' exceeds 2 MiB limit.")
    mime = _detect_image_mime(raw[:16])
    if mime is None:
        raise ValueError(f"File '{image_path}' failed PNG/JPEG/WebP magic-byte verification.")
    return mime, base64.b64encode(raw).decode("ascii")


def _validate_decision_schema(kind: str, parsed: dict[str, Any]) -> dict[str, Any] | None:
    if kind == "route":
        dept = str(parsed.get("department") or "").strip().lower()
        if dept not in VALID_DEPARTMENT_SET:
            return None
        raw_squad = parsed.get("squad")
        if not isinstance(raw_squad, list) or not raw_squad:
            return None
        clean_squad = [
            b.strip() for b in raw_squad[:6] if isinstance(b, str) and BOT_NAME_RE.match(b.strip())
        ]
        if not clean_squad:
            return None
        raw_spec = parsed.get("suggest_specialist")
        clean_spec = (
            raw_spec.strip()
            if isinstance(raw_spec, str) and BOT_NAME_RE.match(raw_spec.strip())
            else None
        )
        return {
            "department": dept,
            "squad": clean_squad,
            "suggest_specialist": clean_spec,
            "parallel_recommended": bool(parsed.get("parallel_recommended", len(clean_squad) > 1)),
        }
    if kind == "rank":
        raw_rank = parsed.get("ranking")
        if not isinstance(raw_rank, list):
            return None
        clean_rank: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_rank[:20]):
            if not isinstance(item, dict) or not isinstance(item.get("proposal_id"), str) or not item["proposal_id"].strip():
                return None
            clean_rank.append(
                {
                    "proposal_id": item["proposal_id"].strip()[:120],
                    "rank": int(item.get("rank") or (idx + 1)) if not isinstance(item.get("rank"), bool) else (idx + 1),
                    "reason": redact_secrets(str(item.get("reason") or ""))[:240],
                }
            )
        return {"ranking": clean_rank}
    # visual
    raw_passed = parsed.get("passed")
    raw_issues = parsed.get("visual_issues")
    if type(raw_passed) is not bool or not isinstance(raw_issues, list):
        return None
    clean_issues = [redact_secrets(str(i))[:240] for i in raw_issues[:20] if isinstance(i, str) and i.strip()]
    return {"passed": raw_passed, "visual_issues": clean_issues}


def decide_action(
    *,
    kind: str,
    config: DecisionIntelligenceConfig,
    prompt: str = "",
    available_bots: list[str] | None = None,
    proposals: list[dict[str, Any]] | None = None,
    screenshot_path: str | Path | None = None,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run opt-in `gemini-decision-1` routing/ranking/visual QA with fail-open deterministic fallback."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in ("route", "rank", "visual"):
        raise ValueError("decide kind must be one of: route, rank, visual.")

    def _fallback(reason: str) -> dict[str, Any]:
        if clean_kind == "route":
            dec: Any = _local_route_heuristic(prompt, available_bots)
        elif clean_kind == "rank":
            dec = {"ranking": _local_rank_proposals(proposals or [])}
        else:
            dec = {
                "passed": True,
                "visual_issues": [],
                "note": "Visual QA skipped (local fallback — enable intelligence.decision.visual_qa_enabled with API key).",
            }
        return {
            "ok": True,
            "kind": clean_kind,
            "claim_boundary": "local_fallback",
            "fallback_reason": reason,
            "decision": dec,
        }

    if not config.enabled:
        return _fallback("disabled")
    if clean_kind == "visual" and not config.visual_qa_enabled:
        return _fallback("visual_qa_disabled")

    api_key = os.environ.get(config.api_key_env, "").strip()
    if not api_key and http_post_fn is None:
        return _fallback(f"missing_env:{config.api_key_env}")

    try:
        safe_model = _validate_gemini_model_segment(config.model, field_name="intelligence.decision.model")
    except ValueError:
        return _fallback("invalid_model")
    safe_prompt = redact_secrets(prompt or "")[: _MAX_TEXT_BYTES]

    parts: list[dict[str, Any]] = []
    if clean_kind == "route":
        parts.append(
            {
                "text": (
                    "Classify the task for Better Call Bot departments "
                    f"({', '.join(VALID_DEPARTMENTS)}) and return JSON with keys "
                    "department, squad, suggest_specialist, parallel_recommended.\n"
                    f"Available bots: {json.dumps(available_bots or [])}\n"
                    f"Task: {safe_prompt}"
                )
            }
        )
    elif clean_kind == "rank":
        compact = [
            {
                "proposal_id": p.get("proposal_id"),
                "q_score": p.get("q_score"),
                "rebase_status": p.get("rebase_status"),
                "summary": redact_secrets(str(p.get("summary") or ""))[:200],
            }
            for p in (proposals or [])[:20]
        ]
        parts.append(
            {
                "text": (
                    "Rank these Morning Review proposals by engineering priority and return JSON "
                    '{"ranking": [{"proposal_id": "...", "rank": 1, "reason": "..."}]}.\n'
                    f"Proposals: {json.dumps(compact)}"
                )
            }
        )
    else:
        if screenshot_path is None:
            return _fallback("missing_screenshot")
        try:
            mime, b64 = _read_safe_image_b64(screenshot_path)
        except (OSError, ValueError) as exc:
            return _fallback(f"invalid_screenshot:{type(exc).__name__}")
        parts.append(
            {
                "text": (
                    "Evaluate this UI/game screenshot for overlapping HUD elements, text clipping, "
                    "blank/broken canvas, or unreadable contrast. Return JSON "
                    '{"passed": true|false, "visual_issues": ["..."]}.\n'
                    f"Context: {safe_prompt}"
                )
            }
        )
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    url = f"{_GEMINI_API_BASE}/{safe_model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }
    try:
        status, resp = _post_with_single_retry(
            url,
            api_key or "test-key",
            payload,
            timeout=float(config.timeout_seconds),
            http_post_fn=http_post_fn,
        )
        if status != 200:
            return _fallback(f"http_{status}")
        candidates = resp.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return _fallback("empty_candidates")
        text_out = ""
        for part in (candidates[0].get("content") or {}).get("parts") or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_out += part["text"]
        parsed = json.loads(text_out)
        if not isinstance(parsed, dict):
            return _fallback("non_object_json")
        validated = _validate_decision_schema(clean_kind, parsed)
        if validated is None:
            return _fallback("invalid_response_schema")
        return {
            "ok": True,
            "kind": clean_kind,
            "claim_boundary": "gemini_decision_1",
            "model": safe_model,
            "decision": validated,
        }
    except Exception as exc:
        return _fallback(f"request_error:{type(exc).__name__}")


def _default_memory_index_path(config: MemoryIntelligenceConfig) -> Path:
    if config.index_path:
        p = Path(config.index_path).expanduser()
        if ".." in p.parts:
            raise ValueError("Memory index_path must not contain '..'.")
        return p
    return Path.home() / ".config" / "better-call-bot" / "memory-index.sqlite"


def _validate_memory_db_paths(db_path: Path) -> None:
    _assert_no_ancestor_symlinks(db_path, label="Memory index")
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.is_symlink():
            raise ValueError(f"Memory SQLite sidecar '{sidecar}' must not be a symlink.")


def _open_memory_db(db_path: Path) -> sqlite3.Connection:
    _validate_memory_db_paths(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    # Pre-create/open with O_NOFOLLOW and 0o600 before sqlite3.connect to eliminate umask/symlink races.
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(db_path), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)

    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists() and not sidecar.is_symlink():
                try:
                    os.chmod(sidecar, 0o600)
                except OSError:
                    pass
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                repo_slug TEXT NOT NULL,
                repo_path TEXT NOT NULL,
                kind TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                content_sha TEXT NOT NULL,
                text_excerpt TEXT NOT NULL,
                dims INTEGER NOT NULL DEFAULT 0,
                vector BLOB,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _pack_vec(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *(float(x) for x in vec))


def _unpack_vec(blob: bytes, dims: int) -> tuple[float, ...]:
    if not blob or dims <= 0 or len(blob) != dims * 4:
        return ()
    return struct.unpack(f"<{dims}f", blob)


def _cosine_similarity(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    return (dot / denom) if denom > 1e-12 else 0.0


def _embed_via_gemini(
    *,
    config: MemoryIntelligenceConfig,
    text: str = "",
    image_path: str | Path | None = None,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> list[float] | None:
    if not config.enabled:
        return None
    api_key = os.environ.get(config.api_key_env, "").strip()
    if not api_key and http_post_fn is None:
        return None
    try:
        safe_model = _validate_gemini_model_segment(config.model, field_name="intelligence.memory.model")
    except ValueError:
        return None
    parts: list[dict[str, Any]] = []
    if text.strip():
        parts.append({"text": redact_secrets(text)[:16000]})
    if image_path is not None:
        try:
            mime, b64 = _read_safe_image_b64(image_path)
        except (OSError, ValueError):
            return None
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    if not parts:
        return None
    url = f"{_GEMINI_API_BASE}/{safe_model}:embedContent"
    payload = {
        "model": f"models/{safe_model}",
        "content": {"parts": parts},
        "outputDimensionality": int(config.dimensions),
    }
    try:
        status, resp = _post_with_single_retry(
            url,
            api_key or "test-key",
            payload,
            timeout=10.0,
            http_post_fn=http_post_fn,
        )
        if status != 200:
            return None
        vals = (resp.get("embedding") or {}).get("values")
        if (
            isinstance(vals, list)
            and vals
            and all(not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v)) for v in vals)
        ):
            return [float(v) for v in vals]
    except Exception:
        return None
    return None


def _read_redacted_excerpt(file_path: Path, *, max_out_chars: int) -> str:
    """Read a bounded buffer, redact secrets BEFORE truncating, then trim to `max_out_chars`."""
    with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read(_MAX_READ_CHARS)
    return redact_secrets(raw)[:max_out_chars].strip()


def _collect_repo_chunks(repo_root: Path) -> list[tuple[str, str, str]]:
    """Collect redacted `(kind, rel_path, excerpt)` items from a single repository."""
    items: list[tuple[str, str, str]] = []
    readme = repo_root / "README.md"
    if readme.is_file() and not readme.is_symlink():
        try:
            txt = _read_redacted_excerpt(readme, max_out_chars=4000)
            if txt:
                items.append(("readme", "README.md", txt))
        except OSError:
            pass

    bots_dir = repo_root / ".bots"
    if bots_dir.is_dir() and not bots_dir.is_symlink():
        for md in sorted(bots_dir.glob("*.md"))[:24]:
            if md.is_symlink() or not md.is_file():
                continue
            try:
                txt = _read_redacted_excerpt(md, max_out_chars=1500)
                if txt:
                    items.append(("bot_spec", f".bots/{md.name}", txt))
            except OSError:
                pass

    p_dir = repo_root / ".bot-proposals"
    if p_dir.is_dir() and not p_dir.is_symlink():
        roots = [p_dir]
        applied = p_dir / "applied"
        if applied.is_dir() and not applied.is_symlink():
            roots.append(applied)
        for base in roots:
            for child in sorted(base.iterdir())[:40]:
                if child.is_symlink() or not child.is_dir() or child.name in ("applied", "old", "quarantine"):
                    continue
                summary = child / "summary.md"
                if summary.is_file() and not summary.is_symlink():
                    try:
                        txt = _read_redacted_excerpt(summary, max_out_chars=2000)
                        if txt:
                            rel = str(summary.relative_to(repo_root))
                            items.append(("proposal_summary", rel, txt))
                    except OSError:
                        pass
    return items


def index_workspace_memory(
    repo_roots: list[Path],
    *,
    config: MemoryIntelligenceConfig,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Index sanitized repo summaries, bot specs, and verified proposal lessons into local SQLite memory."""
    db_path = _default_memory_index_path(config)
    conn = _open_memory_db(db_path)
    indexed = 0
    skipped = 0
    embedded_count = 0
    now_iso = _iso_utc()
    target_dims = int(config.dimensions)
    try:
        for raw_root in repo_roots:
            cand = Path(raw_root)
            if cand.is_symlink() or not cand.is_dir():
                skipped += 1
                continue
            root = cand.resolve()
            slug = derive_repo_slug(root.name)
            for kind, rel_path, excerpt in _collect_repo_chunks(root):
                chunk_id = hashlib.sha256(f"{root}::{rel_path}".encode("utf-8")).hexdigest()[:32]
                content_sha = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
                row = conn.execute("SELECT content_sha, dims FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
                if row and row[0] == content_sha and (not config.enabled or int(row[1]) == target_dims):
                    skipped += 1
                    continue
                vec = _embed_via_gemini(config=config, text=excerpt, http_post_fn=http_post_fn)
                blob = _pack_vec(vec) if vec else None
                dims = len(vec) if vec else 0
                if vec:
                    embedded_count += 1
                conn.execute(
                    """
                    INSERT OR REPLACE INTO chunks
                    (id, repo_slug, repo_path, kind, rel_path, content_sha, text_excerpt, dims, vector, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (chunk_id, slug, str(root), kind, rel_path, content_sha, excerpt, dims, blob, now_iso),
                )
                indexed += 1
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "mode": "embedding" if embedded_count > 0 else "lexical_only",
        "indexed_count": indexed,
        "embedded_count": embedded_count,
        "skipped_count": skipped,
        "index_path": str(db_path),
    }


def query_workspace_memory(
    query: str,
    *,
    config: MemoryIntelligenceConfig,
    top_k: int = 5,
    repo_filter: str | None = None,
    image_path: str | Path | None = None,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Query cross-project memory via cosine vector search (when enabled) or local lexical fallback."""
    db_path = _default_memory_index_path(config)
    _validate_memory_db_paths(db_path)
    if not db_path.exists():
        return {"ok": True, "mode": "lexical_fallback", "results": [], "index_path": str(db_path)}
    k = max(1, min(20, int(top_k)))

    try:
        conn = _open_memory_db(db_path)
        try:
            if repo_filter:
                rows = conn.execute(
                    "SELECT repo_slug, repo_path, kind, rel_path, text_excerpt, dims, vector FROM chunks WHERE repo_slug = ?",
                    (repo_filter.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT repo_slug, repo_path, kind, rel_path, text_excerpt, dims, vector FROM chunks"
                ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "ok": True,
            "mode": "lexical_fallback",
            "fallback_reason": f"sqlite_error:{type(exc).__name__}",
            "results": [],
            "index_path": str(db_path),
        }

    q_vec = _embed_via_gemini(config=config, text=query, image_path=image_path, http_post_fn=http_post_fn)
    q_tokens = set(_TOKEN_RE.findall((query or "").lower()))

    vec_scored: list[tuple[float, dict[str, Any]]] = []
    lex_scored: list[tuple[float, dict[str, Any]]] = []

    for slug, rpath, kind, rel, excerpt, dims, blob in rows:
        item_base = {
            "repo": slug,
            "repo_path": rpath,
            "kind": kind,
            "path": rel,
            "excerpt": redact_secrets(excerpt)[:280],
        }
        if q_vec and blob and int(dims) == len(q_vec):
            vec = _unpack_vec(blob, int(dims))
            score = _cosine_similarity(q_vec, vec)
            if math.isfinite(score) and score > 0.0:
                vec_scored.append((score, {**item_base, "score": round(float(score), 4)}))
        if q_tokens:
            doc_tokens = set(_TOKEN_RE.findall(f"{slug} {rel} {excerpt}".lower()))
            overlap = len(q_tokens & doc_tokens)
            lscore = overlap / max(1, len(q_tokens))
            if lscore > 0.0:
                lex_scored.append((lscore, {**item_base, "score": round(float(lscore), 4)}))

    if vec_scored:
        vec_scored.sort(key=lambda pair: pair[0], reverse=True)
        return {
            "ok": True,
            "mode": "vector",
            "results": [item for _, item in vec_scored[:k]],
            "index_path": str(db_path),
        }

    lex_scored.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "ok": True,
        "mode": "lexical_fallback",
        "results": [item for _, item in lex_scored[:k]],
        "index_path": str(db_path),
    }
