"""Gate 2B: Deterministic `Q` composite judge (`<50ms`), quarantine, and Morning Review ranker."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
from pathlib import PurePosixPath
import re

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _safe_clamp_finite(value: object, lo: float, hi: float, *, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    f = float(value)
    if not math.isfinite(f):
        return default
    return max(lo, min(hi, f))

SEVERITY_PRESETS: dict[str, float] = {
    "security_vulnerability": 1.0,
    "secret_exposure": 1.0,
    "reproducible_crash": 0.85,
    "failing_test": 0.85,
    "edge_case_or_leak": 0.65,
    "refactor_or_digest": 0.50,
}

PROTECTED_PATH_PREFIXES: tuple[str, ...] = ("auth/", "security/", "migrations/", ".github/")
PROTECTED_BASENAMES: frozenset[str] = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "poetry.lock",
        "Cargo.lock",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)
GENERATED_BUNDLE_SUFFIXES: tuple[str, ...] = (
    ".bundle.js",
    ".bundle.mjs",
    ".bundle.cjs",
    ".min.js",
    ".min.css",
    ".js.map",
    ".css.map",
)


_PROTECTED_BASENAMES_LOWER: frozenset[str] = frozenset(name.lower() for name in PROTECTED_BASENAMES)


def is_generated_bundle_path(rel_path: str | None) -> bool:
    """Return True for compiled/minified bundle outputs excluded from `S_blast` size penalties."""
    if not isinstance(rel_path, str):
        return False
    norm = rel_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return False
    if any(norm.startswith(prefix) or f"/{prefix}" in norm for prefix in PROTECTED_PATH_PREFIXES):
        return False
    name_lower = PurePosixPath(norm).name.lower()
    if name_lower in _PROTECTED_BASENAMES_LOWER:
        return False
    return any(name_lower.endswith(sfx) and len(name_lower) > len(sfx) for sfx in GENERATED_BUNDLE_SUFFIXES)


def _unescape_git_c_quoted(raw: str) -> str:
    """Decode git C-quoted path escapes (octal UTF-8 bytes & backslash escapes)."""
    out = bytearray()
    i = 0
    n = len(raw)
    simple = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
                continue
            if "0" <= nxt <= "7":
                oct_digits = nxt
                j = i + 2
                while j < min(n, i + 4) and "0" <= raw[j] <= "7":
                    oct_digits += raw[j]
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace")


def _extract_diff_header_path(header_line: str, prefix: str) -> str | None:
    raw = header_line[4:].split("\t", 1)[0].strip()
    if not raw or raw == "/dev/null":
        return None
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = _unescape_git_c_quoted(raw[1:-1])
    if raw.startswith(prefix):
        raw = raw[len(prefix) :]
    return raw.strip() or None


def count_effective_patch_loc(patch_text: str) -> int:
    """Count added/removed diff LOC excluding compiled/minified bundle files (falls back to raw LOC if bundle-only)."""
    if not patch_text:
        return 0
    lines = patch_text.splitlines()
    has_hunk_markers = any(ln.startswith("@@ ") for ln in lines)
    in_hunk = not has_hunk_markers
    rem_old = 0
    rem_new = 0
    current_path: str | None = None
    pending_old_path: str | None = None
    raw_loc = 0
    effective_loc = 0

    for line in lines:
        if has_hunk_markers and in_hunk and rem_old <= 0 and rem_new <= 0:
            in_hunk = False
        if line.startswith("diff --git "):
            in_hunk = False
            rem_old = rem_new = 0
            current_path = None
            pending_old_path = None
            continue
        if line.startswith("--- ") and not in_hunk:
            pending_old_path = _extract_diff_header_path(line, "a/")
            continue
        if line.startswith("+++ ") and not in_hunk:
            new_p = _extract_diff_header_path(line, "b/")
            current_path = new_p or pending_old_path
            continue
        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match is not None:
            in_hunk = True
            rem_old = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            rem_new = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            continue
        if line == "-- " and (not in_hunk or (rem_old <= 0 and rem_new <= 0)):
            in_hunk = False
            continue
        if not in_hunk:
            continue
        if not has_hunk_markers and (line.startswith("@@ ") or _DIFF_HEADER_RE.match(line)):
            continue
        if line.startswith(" "):
            rem_old = max(0, rem_old - 1)
            rem_new = max(0, rem_new - 1)
            continue
        if line.startswith("+"):
            rem_new = max(0, rem_new - 1)
            raw_loc += 1
            if not is_generated_bundle_path(current_path):
                effective_loc += 1
        elif line.startswith("-"):
            rem_old = max(0, rem_old - 1)
            raw_loc += 1
            if not is_generated_bundle_path(current_path):
                effective_loc += 1

    return effective_loc if effective_loc > 0 else raw_loc

ROLE_CRITICALITY: dict[str, int] = {
    "security_hunter": 0,
    "bug_hunter": 1,
    "project_researcher": 2,
    "recursive_improver": 3,
    "custom": 4,
}


@dataclass(frozen=True)
class JudgeResult:
    proposal_id: str
    role: str
    q_score: float
    s_test: int
    s_strength: float
    s_blast: float
    s_sev: float
    s_diff: float
    critique_delta: float
    promoted: bool
    quarantined: bool
    dropped_cosmetic: bool
    blast_radius_loc: int
    files_touched: tuple[str, ...]
    upstream_dep_order: int
    verified_timestamp: float
    rationale: str

    def to_dict(self) -> dict[str, object]:
        return {
            "proposal_id": self.proposal_id,
            "role": self.role,
            "q_score": self.q_score,
            "s_test": self.s_test,
            "s_strength": self.s_strength,
            "s_blast": self.s_blast,
            "s_sev": self.s_sev,
            "s_diff": self.s_diff,
            "critique_delta": self.critique_delta,
            "promoted": self.promoted,
            "quarantined": self.quarantined,
            "dropped_cosmetic": self.dropped_cosmetic,
            "blast_radius_loc": self.blast_radius_loc,
            "files_touched": list(self.files_touched),
            "upstream_dep_order": self.upstream_dep_order,
            "verified_timestamp": self.verified_timestamp,
            "rationale": self.rationale,
        }


_DIFF_HEADER_RE = re.compile(r"^(?:\+\+\+ (?:b/|/dev/null)|--- (?:a/|/dev/null)|index [0-9a-f]+\.\.[0-9a-f]+)")


def _strip_inline_comment(line: str) -> str:
    """Strip trailing `#` or `//` comments outside string literals."""
    in_quote: str | None = None
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if in_quote is not None:
            if ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        if ch == "#":
            return line[:i].strip()
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            return line[:i].strip()
        i += 1
    return line.strip()


def _strip_comment_or_blank(
    line: str,
    *,
    in_block_comment: bool = False,
    doc_quote: str | None = None,
) -> tuple[str, bool, str | None]:
    stripped = line.strip()
    if not stripped:
        return "", in_block_comment, doc_quote

    if doc_quote is not None:
        idx = stripped.find(doc_quote)
        if idx == -1:
            return "", in_block_comment, doc_quote
        rest = stripped[idx + 3 :].strip()
        return _strip_comment_or_blank(rest, in_block_comment=in_block_comment, doc_quote=None)

    if in_block_comment:
        idx = stripped.find("*/")
        if idx == -1:
            return "", True, None
        rest = stripped[idx + 2 :].strip()
        return _strip_comment_or_blank(rest, in_block_comment=False, doc_quote=None)

    if stripped.startswith("/*"):
        idx = stripped.find("*/", 2)
        if idx == -1:
            return "", True, None
        rest = stripped[idx + 2 :].strip()
        return _strip_comment_or_blank(rest, in_block_comment=False, doc_quote=None)

    for q in ('"""', "'''"):
        if stripped.startswith(q):
            end_idx = stripped.find(q, 3)
            if end_idx == -1:
                return "", False, q
            rest = stripped[end_idx + 3 :].strip()
            return _strip_comment_or_blank(rest, in_block_comment=False, doc_quote=None)

    if stripped.startswith(("#", "//", "*/")) or stripped == "*" or stripped.startswith("* "):
        return "", False, None

    cleaned = _strip_inline_comment(stripped)
    return cleaned, False, None


def is_cosmetic_only_diff(patch_text: str) -> bool:
    """Return True if a unified diff alters only whitespace, blank lines, or comments."""
    return compute_s_diff(patch_text) == 0.0


def compute_s_diff(patch_text: str) -> float:
    """Compute semantic AST/statement diff purity `S_diff` in `0.0..1.0`."""
    if not patch_text.strip():
        return 0.0
    lines = patch_text.splitlines()
    has_hunk_markers = any(ln.startswith("@@ ") for ln in lines)
    in_hunk = not has_hunk_markers
    rem_old = 0
    rem_new = 0
    total_changed = 0
    semantic_added: list[str] = []
    semantic_removed: list[str] = []
    add_block = False
    rem_block = False
    add_doc: str | None = None
    rem_doc: str | None = None

    for raw_line in lines:
        if raw_line.startswith("diff --git "):
            in_hunk = False
            rem_old = rem_new = 0
            add_block = rem_block = False
            add_doc = rem_doc = None
            continue
        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match is not None:
            in_hunk = True
            rem_old = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            rem_new = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            add_block = rem_block = False
            add_doc = rem_doc = None
            continue
        if raw_line == "-- " and (not in_hunk or (rem_old <= 0 and rem_new <= 0)):
            # git format-patch email signature footer outside active hunk lines
            in_hunk = False
            continue
        if not in_hunk:
            continue
        if _DIFF_HEADER_RE.match(raw_line):
            continue
        if raw_line.startswith(" "):
            rem_old = max(0, rem_old - 1)
            rem_new = max(0, rem_new - 1)
            continue
        if raw_line.startswith("+"):
            rem_new = max(0, rem_new - 1)
            total_changed += 1
            cleaned, add_block, add_doc = _strip_comment_or_blank(
                raw_line[1:], in_block_comment=add_block, doc_quote=add_doc
            )
            if cleaned:
                semantic_added.append(cleaned)
        elif raw_line.startswith("-"):
            rem_old = max(0, rem_old - 1)
            total_changed += 1
            cleaned, rem_block, rem_doc = _strip_comment_or_blank(
                raw_line[1:], in_block_comment=rem_block, doc_quote=rem_doc
            )
            if cleaned:
                semantic_removed.append(cleaned)

    if total_changed == 0 or (not semantic_added and not semantic_removed):
        return 0.0

    norm_add = [re.sub(r"\s+", "", item) for item in semantic_added]
    norm_rem = [re.sub(r"\s+", "", item) for item in semantic_removed]
    if norm_add == norm_rem:
        return 0.0

    semantic_count = len(semantic_added) + len(semantic_removed)
    return round(min(1.0, semantic_count / total_changed), 4)


def compute_s_strength(
    *,
    red_to_green_verified: bool = False,
    perf_speedup_pct: float = 0.0,
    full_suite_passed: bool = True,
    has_new_assertions: bool = False,
) -> float:
    """Compute verification strength `S_strength` in `{0.0, 0.45, 0.70, 1.0}`."""
    if not full_suite_passed:
        return 0.0
    if red_to_green_verified or perf_speedup_pct >= 15.0:
        return 1.0
    if has_new_assertions:
        return 0.70
    return 0.45


def _touches_protected_path(files_touched: Sequence[str]) -> bool:
    for path_str in files_touched:
        norm = path_str.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if PurePosixPath(norm).name in PROTECTED_BASENAMES:
            return True
        if any(norm.startswith(prefix) or f"/{prefix}" in norm for prefix in PROTECTED_PATH_PREFIXES):
            return True
    return False


def compute_s_blast(
    *,
    outside_module_ast_ratio: float = 0.0,
    files_touched: Sequence[str] = (),
    recent_blame_deleted: bool = False,
) -> float:
    """Compute normalized blast radius penalty `S_blast` in `0.0..1.0`."""
    blast = max(0.0, min(1.0, float(outside_module_ast_ratio)))
    effective_files = [p for p in files_touched if not is_generated_bundle_path(p)]
    if len(effective_files) > 4:
        blast += 0.25
    if _touches_protected_path(files_touched):
        blast += 0.30
    if recent_blame_deleted:
        blast += 0.25
    return round(max(0.0, min(1.0, blast)), 4)


def score_proposal(
    *,
    proposal_id: str,
    role: str,
    s_test: int,
    patch_text: str,
    is_digest: bool = False,
    blast_radius_loc: int = 0,
    files_touched: Sequence[str] = (),
    outside_module_ast_ratio: float = 0.0,
    recent_blame_deleted: bool = False,
    s_sev: float | None = None,
    severity_kind: str = "failing_test",
    red_to_green_verified: bool = False,
    perf_speedup_pct: float = 0.0,
    full_suite_passed: bool = True,
    has_new_assertions: bool = False,
    min_oracle_score: float = 0.75,
    borderline_critique_enabled: bool = False,
    borderline_critique_fn: Callable[[float], float] | None = None,
    upstream_dep_order: int = 0,
    verified_timestamp: float = 0.0,
) -> JudgeResult:
    """Compute deterministic Gate 2 `Q` score, enforce quarantine `<0.75`, and auto-drop cosmetic diffs."""
    files_tuple = tuple(files_touched)
    binary_test = 1 if (not isinstance(s_test, bool) and s_test == 1) else 0
    raw_sev = s_sev if s_sev is not None else SEVERITY_PRESETS.get(severity_kind, 0.50)
    sev = round(_safe_clamp_finite(raw_sev, 0.0, 1.0, default=0.0), 4)
    strength = compute_s_strength(
        red_to_green_verified=red_to_green_verified,
        perf_speedup_pct=perf_speedup_pct,
        full_suite_passed=full_suite_passed and (binary_test == 1),
        has_new_assertions=has_new_assertions,
    )
    blast = compute_s_blast(
        outside_module_ast_ratio=outside_module_ast_ratio,
        files_touched=files_tuple,
        recent_blame_deleted=recent_blame_deleted,
    )
    valid_digest = bool(is_digest and role == "project_researcher" and not str(patch_text or "").strip())
    if valid_digest:
        s_diff = 1.0 if binary_test == 1 else 0.0
        if binary_test == 1:
            strength = max(strength, 1.0)
    else:
        s_diff = compute_s_diff(patch_text)

    if s_diff == 0.0 and not valid_digest:
        return JudgeResult(
            proposal_id=proposal_id,
            role=role,
            q_score=0.0,
            s_test=binary_test,
            s_strength=strength,
            s_blast=blast,
            s_sev=sev,
            s_diff=0.0,
            critique_delta=0.0,
            promoted=False,
            quarantined=True,
            dropped_cosmetic=True,
            blast_radius_loc=blast_radius_loc,
            files_touched=files_tuple,
            upstream_dep_order=upstream_dep_order,
            verified_timestamp=verified_timestamp,
            rationale="Auto-dropped cosmetic/comment-only diff (S_diff = 0.0, 0 Judge tokens).",
        )

    if binary_test == 0:
        return JudgeResult(
            proposal_id=proposal_id,
            role=role,
            q_score=0.0,
            s_test=0,
            s_strength=strength,
            s_blast=blast,
            s_sev=sev,
            s_diff=s_diff,
            critique_delta=0.0,
            promoted=False,
            quarantined=True,
            dropped_cosmetic=False,
            blast_radius_loc=blast_radius_loc,
            files_touched=files_tuple,
            upstream_dep_order=upstream_dep_order,
            verified_timestamp=verified_timestamp,
            rationale="Quarantined: hard verification multiplier S_test = 0 forces Q = 0.0.",
        )

    q_base = binary_test * (0.40 * strength + 0.20 * (1.0 - blast) + 0.25 * sev + 0.15 * s_diff)
    q_base = max(0.0, min(1.0, q_base))

    critique_delta = 0.0
    if borderline_critique_enabled and borderline_critique_fn is not None and 0.70 <= q_base < 0.80:
        critique_delta = _safe_clamp_finite(borderline_critique_fn(q_base), -0.08, 0.08, default=0.0)

    q_final = round(_safe_clamp_finite(q_base + critique_delta, 0.0, 1.0, default=0.0), 4)
    promoted = q_final >= float(min_oracle_score)
    status_word = "Promoted" if promoted else "Quarantined"
    rationale = (
        f"{status_word}: Q={q_final:.4f} (min={min_oracle_score:.2f}; "
        f"S_strength={strength:.2f}, S_blast={blast:.2f}, S_sev={sev:.2f}, S_diff={s_diff:.2f}, "
        f"delta={critique_delta:+.3f})."
    )
    return JudgeResult(
        proposal_id=proposal_id,
        role=role,
        q_score=q_final,
        s_test=1,
        s_strength=strength,
        s_blast=blast,
        s_sev=sev,
        s_diff=s_diff,
        critique_delta=round(critique_delta, 4),
        promoted=promoted,
        quarantined=not promoted,
        dropped_cosmetic=False,
        blast_radius_loc=blast_radius_loc,
        files_touched=files_tuple,
        upstream_dep_order=upstream_dep_order,
        verified_timestamp=verified_timestamp,
        rationale=rationale,
    )


def rank_proposals(items: Sequence[JudgeResult]) -> list[JudgeResult]:
    """Return promoted proposals sorted by `(-Q, role_criticality, upstream_dep_order, S_blast)`."""
    promoted = [item for item in items if item.promoted and not item.quarantined]
    return sorted(
        promoted,
        key=lambda item: (
            -item.q_score,
            ROLE_CRITICALITY.get(item.role, 99),
            item.upstream_dep_order,
            item.s_blast,
            -item.verified_timestamp,
            item.proposal_id,
        ),
    )
