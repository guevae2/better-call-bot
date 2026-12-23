"""Strictly opt-in cloud intelligence adapters (`gemini-decision-1` & `gemini-embedding-2`) with local offline fallbacks.

Zero mandatory third-party SDK dependencies: uses stdlib `urllib.request`, `sqlite3`, and `struct`.
Both modules default to `enabled=False` ($0.00/mo, 0 outbound HTTP calls).
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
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
import sys
import time
from typing import Any
import urllib.error
from urllib.parse import unquote, urlparse
import urllib.request

from better_call_bot.adapters.base import derive_repo_slug
from better_call_bot.linter import redact_and_clip, redact_and_clip_utf8, redact_secrets
from better_call_bot.spec import (
    BOT_NAME_RE,
    DecisionIntelligenceConfig,
    IntelligenceConfig,
    MemoryIntelligenceConfig,
    VALID_DEPARTMENTS,
    VALID_DEPARTMENT_SET,
)

_GEMINI_API_HOST = "generativelanguage.googleapis.com"
_GEMINI_API_BASE = f"https://{_GEMINI_API_HOST}/v1beta/models"
_GEMINI_DECISIONS_URL = f"https://{_GEMINI_API_HOST}/v1beta/decisions"
_GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_TEXT_BYTES = 256 * 1024
_MAX_READ_CHARS = 65536
_MAX_IMAGE_BYTES = 2 * 1024 * 1024
_ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
_CIRCUIT_BREAKER_THRESHOLD = 3
_EXCLUDED_PROPOSAL_DIRS = frozenset({"applied", "old", "quarantine"})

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


def _validate_api_key(key: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise ValueError("API key must not contain control characters or newlines.")
    cleaned = key.strip()
    if any(ch.isspace() or not ch.isascii() for ch in cleaned):
        raise ValueError("API key must not contain internal whitespace or non-ASCII characters.")
    return cleaned


def resolve_gemini_api_key(preferred_env: str = "BCB_GEMINI_API_KEY") -> tuple[str, str | None]:
    """Resolve API key checking `preferred_env` first, then falling back to `GEMINI_API_KEY`.

    Returns `(key_value, detected_env_var_name)` or `("", None)`.
    """
    candidates: list[str] = []
    pref = str(preferred_env or "").strip() or "BCB_GEMINI_API_KEY"
    for name in (pref, "GEMINI_API_KEY"):
        if name not in candidates:
            candidates.append(name)
    for name in candidates:
        raw = os.environ.get(name, "")
        if not raw.strip():
            continue
        return _validate_api_key(raw), name
    return "", None


def _validate_gemini_model_segment(model: str, *, field_name: str) -> str:
    cleaned = str(model or "").strip()
    if not _GEMINI_MODEL_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"Invalid Gemini model segment for {field_name}: '{model}'.")
    return cleaned


def _validate_gemini_url(url: str) -> str:
    if not isinstance(url, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in url) or any(ch.isspace() for ch in url):
        raise ValueError(f"Blocked invalid Gemini endpoint URL: {url!r}")
    parsed = urlparse(url)
    decoded = parsed.path or ""
    for _ in range(4):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    raw_segments = [s for s in (parsed.path or "").split("/") if s]
    decoded_segments = [s for s in decoded.split("/") if s]
    if (
        parsed.scheme != "https"
        or parsed.hostname != _GEMINI_API_HOST
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.params
        or parsed.query
        or parsed.fragment
        or (parsed.path != "/v1beta/decisions" and not parsed.path.startswith("/v1beta/models/"))
        or ";" in (parsed.path or "")
        or ";" in decoded
        or "\\" in (parsed.path or "")
        or "\\" in decoded
        or "//" in (parsed.path or "")
        or ".." in (parsed.path or "")
        or ".." in decoded
        or any(seg in {".", ".."} for seg in raw_segments)
        or any(seg in {".", ".."} for seg in decoded_segments)
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
    ):
        raise ValueError(f"Blocked non-official Gemini endpoint: {url}")
    return url


def _assert_no_ancestor_symlinks(path: Path, *, label: str) -> None:
    """Reject symlinks on the target path and non-OS-root ancestor components."""
    cur = Path(os.path.abspath(path))
    visited: set[Path] = set()
    while True:
        if cur in visited:
            break
        visited.add(cur)
        is_os_root_link = (
            (sys.platform == "darwin" and str(cur) in {"/tmp", "/var", "/etc"})
            or str(cur) == "/home"
        )
        if cur.is_symlink() and not is_os_root_link:
            raise ValueError(f"{label} '{path}' (or ancestor '{cur}') must not be a symlink.")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _default_http_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
    """Bounded no-proxy, no-redirect HTTPS JSON POST pinned strictly to generativelanguage.googleapis.com."""
    _validate_gemini_url(url)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    # ProxyHandler({}) ensures ambient HTTPS_PROXY/ALL_PROXY never intercepts the API key or prompts.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            if not raw.strip():
                return status, {}
            decoded = json.loads(raw)
            return status, decoded if isinstance(decoded, dict) else {"raw_non_object": True}
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read(65536).decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            parsed = json.loads(raw) if raw.strip() else {"error": str(exc)}
            if not isinstance(parsed, dict):
                parsed = {"error": raw[:240] or str(exc)}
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
    clean_key = _validate_api_key(api_key)
    fn = http_post_fn or _default_http_post
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": clean_key,
    }
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            status, data = fn(url, headers, payload, timeout)
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(0.25 if http_post_fn is None else 0.0)
                continue
            return status, data if isinstance(data, dict) else {}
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


def _safe_q_score(val: object) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        q = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return q if math.isfinite(q) else 0.0


def _local_rank_proposals(proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def _key(item: dict[str, Any]) -> tuple[float, int, str]:
        q = _safe_q_score(item.get("q_score")) if isinstance(item, Mapping) else 0.0
        clean = 1 if isinstance(item, Mapping) and str(item.get("rebase_status") or "").upper() == "CLEAN" else 0
        pid = str(item.get("proposal_id") or "") if isinstance(item, Mapping) else ""
        return (q, clean, pid)

    valid_items = [item for item in proposals if isinstance(item, Mapping) and str(item.get("proposal_id") or "").strip()]
    ranked = sorted(valid_items, key=_key, reverse=True)
    return [
        {
            "proposal_id": str(item.get("proposal_id") or ""),
            "rank": idx + 1,
            "q_score": _safe_q_score(item.get("q_score")),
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
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(p), flags)
    try:
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(_MAX_IMAGE_BYTES + 1)
    except Exception:
        raise
    if len(raw) > _MAX_IMAGE_BYTES:
        raise ValueError(f"Image '{image_path}' exceeds 2 MiB limit.")
    mime = _detect_image_mime(raw[:16])
    if mime is None:
        raise ValueError(f"File '{image_path}' failed PNG/JPEG/WebP magic-byte verification.")
    return mime, base64.b64encode(raw).decode("ascii")


def _extract_noul_prob(answers: dict[str, Any], key: str) -> float | None:
    ans = answers.get(key)
    if not isinstance(ans, dict):
        return None
    val = ans.get("noul")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) and 0.0 <= f <= 1.0 else None


def _default_squad_for_department(dept: str, available_bots: list[str] | None) -> list[str]:
    defaults: dict[str, list[str]] = {
        "command": ["project-manager", "planner"],
        "research": ["researcher"],
        "build": ["builder"],
        "audit": [t["name"] for t in LOOP_AUDIT_SQUAD_TEMPLATES],
    }
    base = defaults.get(dept, ["builder"])
    clean_avail = [b.strip() for b in (available_bots or []) if isinstance(b, str) and BOT_NAME_RE.match(b.strip())]
    if clean_avail:
        avail_set = set(clean_avail)
        matched = [b for b in base if b in avail_set]
        if matched:
            return matched
        # Fall back to safe available bot names if defaults aren't scaffolded in this repo
        return clean_avail[:3]
    return base


def _parse_decisions_answers(
    kind: str,
    parsed: dict[str, Any],
    *,
    available_bots: list[str] | None = None,
    compact_proposals: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Parse and strictly validate `POST /v1beta/decisions` `answers` payloads."""
    answers = parsed.get("answers")
    if not isinstance(answers, dict):
        return None

    if kind == "route":
        dept_ans = answers.get("department")
        if not isinstance(dept_ans, dict):
            return None
        dept = str(dept_ans.get("choice") or "").strip().lower()
        if dept not in VALID_DEPARTMENT_SET:
            return None
        parallel_p = _extract_noul_prob(answers, "parallel_recommended")
        ui_p = _extract_noul_prob(answers, "needs_ui_specialist")
        conf = dept_ans.get("confidence")
        conf_val = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) and math.isfinite(float(conf)) else 0.0
        squad = _default_squad_for_department(dept, available_bots)
        suggest_spec = "ui-designer" if (dept == "build" and ui_p is not None and ui_p >= 0.65) else None
        parallel = (parallel_p >= 0.5) if parallel_p is not None else (len(squad) > 1 or dept in ("research", "audit"))
        return {
            "department": dept,
            "squad": squad,
            "suggest_specialist": suggest_spec,
            "parallel_recommended": bool(parallel),
            "confidence": round(conf_val, 4),
        }

    if kind == "rank":
        rows = compact_proposals or []
        scored: list[tuple[float, float, int, dict[str, Any]]] = []
        for idx, item in enumerate(rows):
            qkey = f"p_{idx}"
            ans = answers.get(qkey)
            if not isinstance(ans, dict):
                return None
            raw_score = ans.get("score")
            if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
                return None
            fscore = float(raw_score)
            if not math.isfinite(fscore):
                return None
            q_val = _safe_q_score(item.get("q_score"))
            scored.append((fscore, q_val, -idx, item))
        scored.sort(reverse=True)
        ranking: list[dict[str, Any]] = []
        for rank_idx, (fscore, q_val, _neg, item) in enumerate(scored, start=1):
            ranking.append(
                {
                    "proposal_id": str(item.get("proposal_id") or "")[:120],
                    "rank": rank_idx,
                    "q_score": q_val,
                    "decision_score": round(fscore, 4),
                    "reason": f"Scored {fscore:.2f}/2.00 via gemini-decision-1 single-pass triage.",
                }
            )
        return {"ranking": ranking}

    if kind == "align":
        align_ans = answers.get("alignment")
        if not isinstance(align_ans, dict):
            return None
        verdict = str(align_ans.get("choice") or "").strip().upper()
        if verdict not in ("ON_TRACK", "SCOPE_DRIFT", "INCOMPLETE"):
            return None
        raw_conf = align_ans.get("confidence")
        if (
            isinstance(raw_conf, bool)
            or not isinstance(raw_conf, (int, float))
            or not math.isfinite(float(raw_conf))
        ):
            conf_val = 0.0
        else:
            conf_val = max(0.0, min(1.0, float(raw_conf)))
        matches_p = _extract_noul_prob(answers, "matches_goal")
        if matches_p is None:
            matches_p = 1.0 if verdict == "ON_TRACK" else 0.0
        return {
            "verdict": verdict,
            "confidence": round(conf_val, 4),
            "matches_goal_prob": round(matches_p, 4),
        }

    # visual
    passed_p = _extract_noul_prob(answers, "passed")
    if passed_p is None:
        return None
    overlap_p = _extract_noul_prob(answers, "has_hud_overlap")
    clipped_p = _extract_noul_prob(answers, "has_clipped_text")
    blank_p = _extract_noul_prob(answers, "has_blank_canvas")
    issues: list[str] = []
    if overlap_p is not None and overlap_p >= 0.65:
        issues.append(f"HUD overlap detected ({overlap_p:.0%} confidence)")
    if clipped_p is not None and clipped_p >= 0.65:
        issues.append(f"Clipped or overflowing text detected ({clipped_p:.0%} confidence)")
    if blank_p is not None and blank_p >= 0.65:
        issues.append(f"Blank or broken visual canvas detected ({blank_p:.0%} confidence)")
    passed = (passed_p >= 0.5) and not issues
    if not passed and not issues:
        issues.append(f"Visual QA failed pass threshold ({passed_p:.0%} confidence)")
    return {"passed": bool(passed), "visual_issues": issues}


_PHASE_TO_DEPARTMENT: dict[str, str] = {
    "INIT": "command",
    "PLAN": "command",
    "RESEARCH": "research",
    "VALIDATE": "audit",
    "BUILD": "build",
    "AUDIT": "audit",
    "TEST": "audit",
    "SUBMIT": "build",
}


def _normalize_valid_phase(raw_phase: str | None) -> str | None:
    if not isinstance(raw_phase, str):
        return None
    cand = raw_phase.strip().upper()
    return cand if cand in _PHASE_TO_DEPARTMENT else None


def _apply_phase_coherence(
    decision: dict[str, Any],
    *,
    current_phase: str | None = None,
    target_department: str | None = None,
    available_bots: list[str] | None = None,
) -> dict[str, Any]:
    """Ensure route advice never contradicts an explicitly active sprint phase or target department."""
    clean_phase = _normalize_valid_phase(current_phase)
    clean_target = str(target_department or "").strip().lower() or None
    if clean_target not in VALID_DEPARTMENT_SET:
        clean_target = None
    phase_dept = _PHASE_TO_DEPARTMENT.get(clean_phase or "")
    scoped_dept = clean_target or phase_dept
    if not scoped_dept:
        return decision

    out = dict(decision)
    raw_dept = str(out.get("department") or "").strip().lower()
    if raw_dept and raw_dept != scoped_dept:
        out["goal_department_hint"] = raw_dept
    out["department"] = scoped_dept
    out["phase_coherent"] = (phase_dept is None) or (scoped_dept == phase_dept)
    if clean_phase:
        out["active_phase"] = clean_phase
    out["squad"] = _default_squad_for_department(scoped_dept, available_bots)
    if raw_dept != scoped_dept:
        out["parallel_recommended"] = bool(scoped_dept in ("research", "audit") or len(out["squad"]) > 1)
    if scoped_dept != "build":
        out["suggest_specialist"] = None
    return out


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def decide_action(
    *,
    kind: str,
    config: DecisionIntelligenceConfig,
    prompt: str = "",
    available_bots: list[str] | None = None,
    proposals: list[dict[str, Any]] | None = None,
    screenshot_path: str | Path | None = None,
    current_phase: str | None = None,
    target_department: str | None = None,
    summary: str = "",
    files_touched: Sequence[str] | None = None,
    diff_stat: str = "",
    contract: str = "",
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run opt-in `gemini-decision-1` (`POST /v1beta/decisions`) with fail-open deterministic fallback."""
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in ("route", "rank", "visual", "align"):
        raise ValueError("decide kind must be one of: route, rank, visual, align.")

    def _fallback(reason: str) -> dict[str, Any]:
        if clean_kind == "route":
            dec: Any = _apply_phase_coherence(
                _local_route_heuristic(prompt, available_bots),
                current_phase=current_phase,
                target_department=target_department,
                available_bots=available_bots,
            )
        elif clean_kind == "rank":
            dec = {"ranking": _local_rank_proposals(proposals or [])}
        elif clean_kind == "align":
            dec = {
                "verdict": "ON_TRACK",
                "confidence": 0.0,
                "matches_goal_prob": 1.0,
                "note": "Alignment check skipped (local fallback — enable intelligence.decision.enabled with API key).",
            }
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
    if clean_kind == "rank" and not (proposals or []):
        return _fallback("empty_proposals")

    try:
        api_key, _key_env_used = resolve_gemini_api_key(config.api_key_env)
    except ValueError:
        return _fallback("invalid_api_key")
    if not api_key and http_post_fn is None:
        return _fallback(f"missing_env:{config.api_key_env}")

    try:
        safe_model = _validate_gemini_model_segment(config.model, field_name="intelligence.decision.model")
    except ValueError:
        return _fallback("invalid_model")
    safe_prompt = redact_and_clip(prompt or "", _MAX_TEXT_BYTES)

    compact_props: list[dict[str, Any]] = []
    if clean_kind == "route":
        phase_lines: list[str] = []
        safe_phase = _normalize_valid_phase(current_phase)
        if safe_phase is not None:
            phase_lines.append(f"Active sprint phase: {safe_phase}")
        if target_department and str(target_department).strip().lower() in VALID_DEPARTMENT_SET:
            phase_lines.append(f"Target department: {str(target_department).strip().lower()}")
        phase_prefix = ("\n".join(phase_lines) + "\n") if phase_lines else ""
        payload: dict[str, Any] = {
            "model": safe_model,
            "input": (
                f"{phase_prefix}"
                f"Available enabled bots: {json.dumps(available_bots or [])}\n"
                f"Task / Prompt: {safe_prompt}"
            ),
            "questions": {
                "department": {
                    "type": "choice",
                    "instructions": "Which Better Call Bot department should own this task?",
                    "criteria": {
                        "command": "Planning, specs, skill matching, roadmap, or sprint orchestration",
                        "research": "Read-only codebase exploration, docs lookup, comparison, or analysis",
                        "build": "Writing code, building UI/features, or fixing bugs in isolated worktrees",
                        "audit": "Code review, security checks, QA, or testing for bugs/regressions",
                    },
                },
                "parallel_recommended": {
                    "type": "noul",
                    "instructions": "Should multiple specialist bots run in parallel on this task?",
                },
                "needs_ui_specialist": {
                    "type": "noul",
                    "instructions": "Does this task focus on UI, canvas, CSS, layout, or visual polish?",
                },
            },
        }
    elif clean_kind == "rank":
        compact_props = []
        for p in (proposals or [])[:12]:
            if not isinstance(p, dict) or not str(p.get("proposal_id") or "").strip():
                continue
            compact_props.append(
                {
                    "proposal_id": str(p.get("proposal_id") or "").strip(),
                    "q_score": _safe_q_score(p.get("q_score")),
                    "rebase_status": str(p.get("rebase_status") or ""),
                    "summary": redact_and_clip(str(p.get("summary") or ""), 200),
                }
            )
        if not compact_props:
            return _fallback("empty_proposals")
        questions: dict[str, Any] = {}
        input_lines = ["Rank pending For Review code proposals by engineering merge priority:"]
        for idx, item in enumerate(compact_props):
            qkey = f"p_{idx}"
            input_lines.append(
                f"[{qkey}] id={item['proposal_id']} q={item['q_score']:.2f} "
                f"rebase={item['rebase_status']} summary={item['summary']}"
            )
            questions[qkey] = {
                "type": "score",
                "instructions": f"Rate merge urgency and engineering value for proposal {item['proposal_id']}.",
                "criteria": [
                    "0 - Defer / low priority or blocked rebase",
                    "1 - Normal maintenance improvement",
                    "2 - High priority fix or verified high-value change",
                ],
            }
        payload = {
            "model": safe_model,
            "input": "\n".join(input_lines),
            "questions": questions,
        }
    elif clean_kind == "align":
        safe_summary = redact_and_clip_utf8(summary or "", 4096)
        safe_contract = redact_and_clip_utf8(contract or "", 4096)
        safe_diff_stat = redact_and_clip_utf8(diff_stat or "", 4096)
        safe_files = [
            redact_and_clip(str(f).strip(), 256)
            for f in (files_touched or ())
            if isinstance(f, str) and f.strip()
        ][:100]
        align_parts = [
            "Evaluate whether the completed code diff stays aligned with the sprint/task goal and locked contract.",
            f"Goal: {safe_prompt}",
        ]
        if safe_contract:
            align_parts.append(f"Locked Contract:\n{safe_contract}")
        if safe_summary:
            align_parts.append(f"Summary:\n{safe_summary}")
        if safe_files:
            align_parts.append(f"Files Touched ({len(safe_files)}): {json.dumps(safe_files)}")
        if safe_diff_stat:
            align_parts.append(f"Diff Stat:\n{safe_diff_stat}")
        payload = {
            "model": safe_model,
            "input": "\n\n".join(align_parts),
            "questions": {
                "alignment": {
                    "type": "choice",
                    "instructions": "Classify how well the summary and diff align with the stated goal and contract.",
                    "criteria": {
                        "ON_TRACK": "Changes match the goal/contract cleanly without unrelated scope drift or missing core deliverables.",
                        "SCOPE_DRIFT": "Changes touch unrelated subsystems, refactor out-of-scope files, or deviate from the requested goal.",
                        "INCOMPLETE": "Core deliverables from the goal/contract are clearly missing or only stubbed.",
                    },
                },
                "matches_goal": {
                    "type": "noul",
                    "instructions": "Does the resulting diff substantially deliver the requested goal without drifting out of scope?",
                },
            },
        }
    else:
        if screenshot_path is None:
            return _fallback("missing_screenshot")
        try:
            mime, b64 = _read_safe_image_b64(screenshot_path)
        except (OSError, ValueError) as exc:
            return _fallback(f"invalid_screenshot:{type(exc).__name__}")
        payload = {
            "model": safe_model,
            "input": [
                {
                    "type": "text",
                    "text": (
                        "Evaluate this UI/game screenshot for overlapping HUD elements, text clipping, "
                        "or broken/blank canvas rendering.\n"
                        f"Context: {safe_prompt}"
                    ),
                },
                {"type": "image", "data": b64, "mime_type": mime},
            ],
            "questions": {
                "passed": {
                    "type": "noul",
                    "instructions": "Does this UI screenshot pass visual quality without blocking layout bugs?",
                },
                "has_hud_overlap": {
                    "type": "noul",
                    "instructions": "Are HUD labels, controls, buttons, or panels overlapping unreadably?",
                },
                "has_clipped_text": {
                    "type": "noul",
                    "instructions": "Is text truncated, cut off, or overflowing outside containers?",
                },
                "has_blank_canvas": {
                    "type": "noul",
                    "instructions": "Is the main visual viewport blank, black, or missing rendering?",
                },
            },
        }

    try:
        status, resp = _post_with_single_retry(
            _GEMINI_DECISIONS_URL,
            api_key or "test-key",
            payload,
            timeout=min(15.0, float(config.timeout_seconds)),
            http_post_fn=http_post_fn,
        )
        if status != 200:
            return _fallback(f"http_{status}")
        if not isinstance(resp, dict):
            return _fallback("non_object_json")
        validated = _parse_decisions_answers(
            clean_kind,
            resp,
            available_bots=available_bots,
            compact_proposals=compact_props,
        )
        if validated is None:
            return _fallback("invalid_response_schema")
        if clean_kind == "route":
            validated = _apply_phase_coherence(
                validated,
                current_phase=current_phase,
                target_department=target_department,
                available_bots=available_bots,
            )
        usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
        return {
            "ok": True,
            "kind": clean_kind,
            "claim_boundary": "gemini_decision_1",
            "model": safe_model,
            "usage": {
                "total_input_tokens": int(usage.get("total_input_tokens") or 0)
                if not isinstance(usage.get("total_input_tokens"), bool)
                and isinstance(usage.get("total_input_tokens"), (int, float))
                else 0,
                "total_output_tokens": 0,
            },
            "decision": validated,
        }
    except Exception as exc:
        return _fallback(f"request_error:{type(exc).__name__}")


def _default_memory_index_path(config: MemoryIntelligenceConfig) -> Path:
    if config.index_path:
        raw = str(config.index_path).strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError("Memory index_path contains invalid control characters.")
        p = Path(raw).expanduser()
        if ".." in p.parts:
            raise ValueError("Memory index_path must not contain '..'.")
        if p.suffix.lower() not in (".sqlite", ".db"):
            raise ValueError("Memory index_path must use a .sqlite or .db file extension.")
        return p
    return Path.home() / ".config" / "better-call-bot" / "memory-index.sqlite"


def _validate_memory_db_paths(db_path: Path) -> None:
    _assert_no_ancestor_symlinks(db_path, label="Memory index")
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.is_symlink():
            raise ValueError(f"Memory SQLite sidecar '{sidecar}' must not be a symlink.")


def _open_memory_db(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    _validate_memory_db_paths(db_path)
    if read_only:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=5.0)

    default_dir = (Path.home() / ".config" / "better-call-bot").resolve()
    parent_existed = db_path.parent.exists()
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Only harden permissions when creating a directory or using BCB's own ~/.config/better-call-bot dir
    if (not parent_existed) or db_path.parent.resolve() == default_dir:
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
    error_out: dict[str, str] | None = None,
) -> list[float] | None:
    if not config.enabled:
        if error_out is not None:
            error_out["reason"] = "disabled"
        return None
    try:
        api_key, _env_used = resolve_gemini_api_key(config.api_key_env)
    except ValueError:
        if error_out is not None:
            error_out["reason"] = "invalid_api_key"
        return None
    if not api_key and http_post_fn is None:
        if error_out is not None:
            error_out["reason"] = f"missing_env:{config.api_key_env}"
        return None
    try:
        safe_model = _validate_gemini_model_segment(config.model, field_name="intelligence.memory.model")
    except ValueError:
        if error_out is not None:
            error_out["reason"] = "invalid_model"
        return None
    parts: list[dict[str, Any]] = []
    if text.strip():
        parts.append({"text": redact_and_clip(text, 16000)})
    if image_path is not None:
        try:
            mime, b64 = _read_safe_image_b64(image_path)
        except (OSError, ValueError):
            if error_out is not None:
                error_out["reason"] = "invalid_image"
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
            if error_out is not None:
                error_out["reason"] = f"http_{status}"
            return None
        if not isinstance(resp, dict):
            if error_out is not None:
                error_out["reason"] = "non_object_json"
            return None
        emb = resp.get("embedding")
        vals = emb.get("values") if isinstance(emb, dict) else None
        if (
            isinstance(vals, list)
            and vals
            and all(not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v)) for v in vals)
        ):
            return [float(v) for v in vals]
        if error_out is not None:
            error_out["reason"] = "invalid_embedding_response"
    except Exception as exc:
        if error_out is not None:
            error_out["reason"] = f"request_error:{type(exc).__name__}"
        return None
    return None


def _read_redacted_excerpt(file_path: Path, *, max_out_chars: int) -> str:
    """Read a bounded regular file via `O_NOFOLLOW`, redact secrets BEFORE truncating, then trim."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(file_path), flags)
    with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read(_MAX_READ_CHARS)
    return redact_and_clip(raw, max_out_chars).strip()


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
            valid_children = [
                child
                for child in sorted(base.iterdir())
                if not child.is_symlink()
                and child.is_dir()
                and child.name not in _EXCLUDED_PROPOSAL_DIRS
                and not child.name.startswith(".")
            ][:40]
            for child in valid_children:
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
    """Index sanitized repo summaries, bot specs, and proposal lessons outside SQLite write locks."""
    db_path = _default_memory_index_path(config)
    now_iso = _iso_utc()
    target_dims = int(config.dimensions)

    # 1. Read existing chunk hashes via brief connection BEFORE remote HTTP requests
    conn = _open_memory_db(db_path)
    existing_map: dict[str, tuple[str, int, bytes | None]] = {}
    try:
        for cid, csha, cdims, cvec in conn.execute("SELECT id, content_sha, dims, vector FROM chunks").fetchall():
            existing_map[str(cid)] = (str(csha), int(cdims or 0), cvec)
    finally:
        conn.close()

    indexed = 0
    skipped = 0
    embedded_count = 0
    pruned_count = 0
    circuit_open = False
    consecutive_errors = 0

    pending_upserts: list[tuple[str, str, str, str, str, str, str, int, bytes | None, str]] = []
    live_ids_by_repo: dict[str, set[str]] = {}

    # 2. Collect chunks & perform any HTTP embedding calls STRICTLY OUTSIDE SQLite write locks
    for raw_root in repo_roots:
        cand = Path(raw_root)
        if cand.is_symlink() or not cand.is_dir():
            skipped += 1
            continue
        root = cand.resolve()
        root_str = str(root)
        slug = derive_repo_slug(root.name)
        live_ids = live_ids_by_repo.setdefault(root_str, set())

        for kind, rel_path, excerpt in _collect_repo_chunks(root):
            chunk_id = hashlib.sha256(f"{root_str}::{rel_path}".encode("utf-8")).hexdigest()[:32]
            live_ids.add(chunk_id)
            content_sha = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
            prev = existing_map.get(chunk_id)
            if prev and prev[0] == content_sha and (not config.enabled or prev[1] == target_dims):
                skipped += 1
                continue

            vec: list[float] | None = None
            err_box: dict[str, str] = {}
            if config.enabled and not circuit_open:
                vec = _embed_via_gemini(
                    config=config,
                    text=excerpt,
                    http_post_fn=http_post_fn,
                    error_out=err_box,
                )
                if vec is None:
                    reason = err_box.get("reason", "")
                    if reason.startswith(("http_", "request_error:", "missing_env:", "invalid_")):
                        consecutive_errors += 1
                        if consecutive_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                            circuit_open = True
                else:
                    consecutive_errors = 0

            # Preserve existing cached vector only if hash matches and re-embed failed offline
            blob: bytes | None = _pack_vec(vec) if vec else (prev[2] if (prev and prev[0] == content_sha) else None)
            dims = len(vec) if vec else (prev[1] if (prev and prev[0] == content_sha and blob) else 0)
            if vec:
                embedded_count += 1
            pending_upserts.append((chunk_id, slug, root_str, kind, rel_path, content_sha, excerpt, dims, blob, now_iso))
            indexed += 1

    # 3. Acquire brief write transaction to apply upserts + prune deleted/archived chunks per indexed repo
    conn = _open_memory_db(db_path)
    try:
        for row_tuple in pending_upserts:
            conn.execute(
                """
                INSERT OR REPLACE INTO chunks
                (id, repo_slug, repo_path, kind, rel_path, content_sha, text_excerpt, dims, vector, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row_tuple,
            )
        for root_str, keep_ids in live_ids_by_repo.items():
            existing_repo_ids = [
                str(r[0]) for r in conn.execute("SELECT id FROM chunks WHERE repo_path = ?", (root_str,)).fetchall()
            ]
            stale_ids = [cid for cid in existing_repo_ids if cid not in keep_ids]
            for stale_id in stale_ids:
                conn.execute("DELETE FROM chunks WHERE id = ?", (stale_id,))
                pruned_count += 1
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "mode": "embedding" if embedded_count > 0 else "lexical_only",
        "indexed_count": indexed,
        "embedded_count": embedded_count,
        "skipped_count": skipped,
        "pruned_count": pruned_count,
        "circuit_breaker_tripped": circuit_open,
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
    """Query cross-project memory strictly read-only (`?mode=ro`) via cosine vector or lexical fallback."""
    db_path = _default_memory_index_path(config)
    _validate_memory_db_paths(db_path)
    if not db_path.exists():
        return {"ok": True, "mode": "lexical_fallback", "results": [], "index_path": str(db_path)}
    k = max(1, min(20, int(top_k)))
    clean_filter = derive_repo_slug(repo_filter.strip()) if isinstance(repo_filter, str) and repo_filter.strip() else None

    try:
        conn = _open_memory_db(db_path, read_only=True)
        try:
            if clean_filter:
                rows = conn.execute(
                    "SELECT repo_slug, repo_path, kind, rel_path, text_excerpt, dims, vector FROM chunks WHERE repo_slug = ?",
                    (clean_filter,),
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
    q_tokens = set(_TOKEN_RE.findall(redact_secrets(query or "").lower()))

    vec_scored: list[tuple[float, dict[str, Any]]] = []
    lex_scored: list[tuple[float, dict[str, Any]]] = []

    for slug, rpath, kind, rel, excerpt, dims, blob in rows:
        safe_excerpt_full = redact_secrets(str(excerpt or ""))
        item_base = {
            "repo": slug,
            "repo_path": rpath,
            "kind": kind,
            "path": rel,
            "excerpt": redact_and_clip(str(excerpt or ""), 280),
        }
        if q_vec and blob and int(dims) == len(q_vec):
            vec = _unpack_vec(blob, int(dims))
            score = _cosine_similarity(q_vec, vec)
            if math.isfinite(score) and score > 0.0:
                vec_scored.append((score, {**item_base, "score": round(float(score), 4)}))
        if q_tokens:
            doc_tokens = set(_TOKEN_RE.findall(f"{slug} {rel} {safe_excerpt_full}".lower()))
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


def probe_intelligence_connection(
    intel_cfg: IntelligenceConfig,
    *,
    http_post_fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Read-only live probe for Decisions API (`gemini-decision-1`) and Embeddings (`gemini-embedding-2`)."""
    dec_cfg = intel_cfg.decision
    mem_cfg = intel_cfg.memory

    dec_key = ""
    dec_env: str | None = None
    mem_key = ""
    mem_env: str | None = None
    try:
        dec_key, dec_env = resolve_gemini_api_key(dec_cfg.api_key_env)
    except ValueError:
        dec_env = None
    try:
        mem_key, mem_env = resolve_gemini_api_key(mem_cfg.api_key_env)
    except ValueError:
        mem_env = None

    dec_status = "disabled"
    if dec_cfg.enabled:
        if not dec_key and http_post_fn is None:
            dec_status = f"local_fallback (missing {dec_cfg.api_key_env}/GEMINI_API_KEY)"
        else:
            try:
                safe_m = _validate_gemini_model_segment(dec_cfg.model, field_name="intelligence.decision.model")
                st, resp = _post_with_single_retry(
                    _GEMINI_DECISIONS_URL,
                    dec_key or "test-key",
                    {
                        "model": safe_m,
                        "input": "Better Call Bot connectivity probe.",
                        "questions": {"ping": {"type": "noul", "instructions": "Confirm valid request."}},
                    },
                    timeout=min(5.0, float(dec_cfg.timeout_seconds)),
                    http_post_fn=http_post_fn,
                )
                ans = resp.get("answers") if isinstance(resp, dict) else None
                ping_ok = isinstance(ans, dict) and _extract_noul_prob(ans, "ping") is not None
                if st == 200 and ping_ok:
                    dec_status = "connected (HTTP 200 · 0 output tokens)"
                elif st == 200:
                    dec_status = "fallback (invalid_response_schema)"
                else:
                    dec_status = f"fallback (http_{st})"
            except Exception as exc:
                dec_status = f"fallback ({type(exc).__name__})"

    mem_status = "disabled"
    if mem_cfg.enabled:
        if not mem_key and http_post_fn is None:
            mem_status = f"lexical_only (missing {mem_cfg.api_key_env}/GEMINI_API_KEY)"
        else:
            err_box: dict[str, str] = {}
            vec = _embed_via_gemini(config=mem_cfg, text="BCB connectivity ping", http_post_fn=http_post_fn, error_out=err_box)
            mem_status = f"connected ({len(vec)}d vector OK)" if vec else f"lexical_only ({err_box.get('reason', 'error')})"

    dec_ok = (not dec_cfg.enabled) or dec_status.startswith("connected")
    mem_ok = (not mem_cfg.enabled) or mem_status.startswith("connected")
    all_ok = dec_ok and mem_ok
    key_env_detected = dec_env or mem_env
    if not dec_cfg.enabled and not mem_cfg.enabled:
        detail = "Smart Features are OFF ($0 offline mode)."
    else:
        parts = [f"Decisions: {dec_status}", f"Embeddings: {mem_status}"]
        if key_env_detected:
            parts.append(f"Key env: {key_env_detected}")
        detail = " \u00b7 ".join(parts)

    return {
        "ok": all_ok,
        "decision_enabled": bool(dec_cfg.enabled),
        "visual_qa_enabled": bool(dec_cfg.visual_qa_enabled),
        "memory_enabled": bool(mem_cfg.enabled),
        "key_env_detected": key_env_detected,
        "decision_status": dec_status,
        "memory_status": mem_status,
        "detail": detail,
    }
