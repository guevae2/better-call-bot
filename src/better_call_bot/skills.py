"""Progressive skill discovery, query matching, and size-bounded body loading (FR-P14-05)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import stat
from typing import Any
import yaml

from better_call_bot.linter import normalize_line_breaks, redact_secrets

SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_QUERY_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
DEFAULT_MIN_SKILL_SCORE: float = 0.75
_SKILL_STOP_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
        "that",
        "this",
        "your",
        "have",
        "will",
        "are",
        "was",
        "use",
        "using",
        "run",
        "make",
        "can",
        "not",
        "all",
        "any",
        "one",
        "two",
        "our",
        "its",
        "how",
        "what",
        "when",
        "where",
        "why",
        "who",
        "via",
        "per",
        "new",
        "add",
        "update",
        "change",
        "file",
        "files",
        "code",
        "app",
        "user",
        "help",
        "should",
        "work",
        "task",
        "repo",
        "project",
    }
)
MAX_SKILL_SCAN_COUNT = 200
MAX_SKILL_QUERY_CHARS = 1024
MAX_SKILL_FRONTMATTER_BYTES = 4096
MAX_SKILL_BODY_BYTES = 32768
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class SkillError(ValueError):
    """Raised when skill discovery or loading violates bounds or containment."""


@dataclass(frozen=True)
class SkillMetadata:
    name: str
    description: str
    scope: str  # "repo" | "user"
    path: Path
    matched_score: float = 0.0
    root_dir: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "scope": self.scope,
            "path": str(self.path),
            "matched_score": round(self.matched_score, 4),
        }


def _safe_contained_child(child: Path, root_real: Path) -> bool:
    if child.is_symlink():
        return False
    try:
        resolved = Path(os.path.realpath(child))
        resolved.relative_to(root_real)
    except (OSError, ValueError):
        return False
    return True


def _read_bounded_no_follow(path: Path, *, max_bytes: int, exact_cap: bool) -> bytes:
    """Open regular non-symlink `path` with `O_NOFOLLOW` and read at most `max_bytes` (+1 check if `exact_cap`)."""
    if path.is_symlink():
        raise SkillError(f"Skill path '{path}' must not be a symlink.")
    flags = os.O_RDONLY | _O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise SkillError(f"Unable to open skill file '{path}': {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SkillError(f"Skill path '{path}' must be a regular file.")
        if exact_cap and st.st_size > max_bytes:
            raise SkillError(f"Skill file '{path}' exceeds {max_bytes} bytes.")
        limit = (max_bytes + 1) if exact_cap else max_bytes
        chunks: list[bytes] = []
        total = 0
        while total < limit:
            chunk = os.read(fd, min(4096, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        data = b"".join(chunks)
        if exact_cap and len(data) > max_bytes:
            raise SkillError(f"Skill file '{path}' exceeds {max_bytes} bytes.")
        return data
    finally:
        os.close(fd)


def _clean_single_line(raw: Any, *, max_len: int) -> str:
    text = normalize_line_breaks(str(raw or ""))
    single = " ".join(text.replace("\x00", "").splitlines()).strip()
    redacted = redact_secrets(single)
    if len(redacted) > max_len:
        return redacted[: max_len - 3].rstrip() + "..."
    return redacted


def _parse_frontmatter_metadata(raw_head: bytes, skill_dir_name: str, skill_file: Path) -> tuple[str, str] | None:
    """Extract `(name, description)` from YAML frontmatter without parsing full skill body."""
    text = normalize_line_breaks(raw_head.decode("utf-8", errors="replace"))
    if not text.startswith("---\n"):
        if SKILL_NAME_RE.match(skill_dir_name):
            return skill_dir_name, ""
        return None
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        end_idx = text.find("\n---", 4)
    if end_idx == -1:
        return None
    yaml_block = text[4:end_idx]
    try:
        parsed = yaml.safe_load(yaml_block)
    except yaml.YAMLError:
        return None
    if not isinstance(parsed, dict):
        return None
    raw_name = parsed.get("name", skill_dir_name)
    if not isinstance(raw_name, str):
        return None
    clean_name = raw_name.strip()
    if not SKILL_NAME_RE.match(clean_name) or ".." in clean_name:
        return None
    desc = _clean_single_line(parsed.get("description", ""), max_len=280)
    return clean_name, desc


def _skill_search_roots(
    repo_root: str | Path,
    *,
    user_skill_roots: Sequence[str | Path] | None = None,
) -> list[tuple[str, Path]]:
    repo = Path(repo_root)
    roots: list[tuple[str, Path]] = [
        ("repo", repo / "skills"),
        ("repo", repo / ".agents" / "skills"),
    ]
    if user_skill_roots is not None:
        for item in user_skill_roots:
            roots.append(("user", Path(item)))
    else:
        home = Path.home()
        roots.append(("user", home / ".agents" / "skills"))
        roots.append(("user", home / ".gemini" / "config" / "skills"))
    return roots


def discover_skills(
    repo_root: str | Path,
    *,
    user_skill_roots: Sequence[str | Path] | None = None,
    max_skills: int = MAX_SKILL_SCAN_COUNT,
) -> list[SkillMetadata]:
    """Progressively scan repo and user skills directories, reading `<= 4 KiB` frontmatter per skill."""
    cap = max(1, min(MAX_SKILL_SCAN_COUNT, int(max_skills)))
    repo_real = Path(os.path.realpath(repo_root))
    discovered: dict[str, SkillMetadata] = {}
    for scope, raw_root in _skill_search_roots(repo_root, user_skill_roots=user_skill_roots):
        if raw_root.is_symlink() or not raw_root.is_dir():
            continue
        if scope == "repo":
            agents_parent = Path(repo_root) / ".agents"
            if raw_root == agents_parent / "skills" and agents_parent.is_symlink():
                continue
        root_real = Path(os.path.realpath(raw_root))
        if scope == "repo" and not _safe_contained_child(raw_root, repo_real):
            continue
        try:
            children = sorted(raw_root.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in children:
            if not _safe_contained_child(child, root_real):
                continue
            if not child.is_dir():
                continue
            if ".." in child.name or not SKILL_NAME_RE.match(child.name):
                continue
            skill_file = child / "SKILL.md"
            if not skill_file.exists() or skill_file.is_symlink():
                continue
            if not _safe_contained_child(skill_file, root_real):
                continue
            try:
                head = _read_bounded_no_follow(
                    skill_file,
                    max_bytes=MAX_SKILL_FRONTMATTER_BYTES,
                    exact_cap=False,
                )
            except SkillError:
                continue
            parsed = _parse_frontmatter_metadata(head, child.name, skill_file)
            if parsed is None:
                continue
            name, desc = parsed
            if name in discovered:
                continue
            discovered[name] = SkillMetadata(
                name=name,
                description=desc,
                scope=scope,
                path=Path(os.path.realpath(skill_file)),
                matched_score=0.0,
                root_dir=root_real,
            )
            if len(discovered) >= cap:
                return sorted(discovered.values(), key=lambda s: (0 if s.scope == "repo" else 1, s.name))
    return sorted(discovered.values(), key=lambda s: (0 if s.scope == "repo" else 1, s.name))


def _tokenize_text(text: str) -> set[str]:
    return set(_QUERY_TOKEN_RE.findall(str(text or "").lower()))


def _validate_min_score(min_score: object) -> float:
    if isinstance(min_score, bool):
        raise SkillError("min_score must be a finite non-negative number.")
    try:
        val = float(min_score)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise SkillError("min_score must be a finite non-negative number.") from exc
    if not math.isfinite(val) or val < 0.0:
        raise SkillError(f"min_score must be a finite non-negative number, got '{min_score}'.")
    return val


def _meaningful_query_tokens(query: str) -> set[str]:
    raw_tokens = _tokenize_text(query)
    return raw_tokens - _SKILL_STOP_WORDS


def _score_skills_against_query(
    all_skills: Sequence[SkillMetadata],
    query: str,
) -> list[SkillMetadata]:
    q_clean = str(query or "")[:MAX_SKILL_QUERY_CHARS].strip().lower()
    q_tokens = _meaningful_query_tokens(q_clean)
    scored: list[SkillMetadata] = []
    for meta in all_skills:
        score = 0.0
        lower_name = meta.name.lower()
        lower_desc = meta.description.lower()
        if lower_name == q_clean:
            score += 10.0
        elif q_tokens and q_clean in lower_name:
            score += 5.0
        elif q_tokens and q_clean in lower_desc:
            score += 2.5

        if q_tokens:
            name_tokens = _tokenize_text(lower_name.replace("-", " ").replace("_", " "))
            desc_tokens = _tokenize_text(lower_desc)
            name_hits = len(q_tokens & name_tokens)
            desc_hits = len(q_tokens & desc_tokens)
            if name_hits:
                score += (3.0 * name_hits) / len(q_tokens)
            if desc_hits:
                score += (1.5 * desc_hits) / len(q_tokens)

        if score > 0.0:
            scored.append(
                SkillMetadata(
                    name=meta.name,
                    description=meta.description,
                    scope=meta.scope,
                    path=meta.path,
                    matched_score=round(score, 4),
                    root_dir=meta.root_dir,
                )
            )
    scored.sort(key=lambda s: (-s.matched_score, 0 if s.scope == "repo" else 1, s.name))
    return scored


def match_skills(
    repo_root: str | Path,
    query: str,
    *,
    top_k: int = 5,
    min_score: float = DEFAULT_MIN_SKILL_SCORE,
    user_skill_roots: Sequence[str | Path] | None = None,
) -> list[SkillMetadata]:
    """Rank discovered skills against `query` using meaningful tokens and a strict `min_score` relevance floor."""
    k = max(1, min(50, int(top_k)))
    threshold = _validate_min_score(min_score)
    all_skills = discover_skills(repo_root, user_skill_roots=user_skill_roots)
    q_clean = str(query or "")[:MAX_SKILL_QUERY_CHARS].strip().lower()
    if not q_clean:
        return all_skills[:k]

    scored = _score_skills_against_query(all_skills, q_clean)
    accepted = [s for s in scored if s.matched_score >= threshold]
    return accepted[:k]


def assess_skill_coverage(
    repo_root: str | Path,
    query: str,
    *,
    top_k: int = 5,
    min_score: float = DEFAULT_MIN_SKILL_SCORE,
    user_skill_roots: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Match skills strictly above `min_score` and surface an explicit `skill_gap` signal when none qualify."""
    k = max(1, min(50, int(top_k)))
    threshold = _validate_min_score(min_score)
    q_bounded = str(query or "")[:MAX_SKILL_QUERY_CHARS]
    q_clean = q_bounded.strip()
    all_skills = discover_skills(repo_root, user_skill_roots=user_skill_roots)
    if not q_clean:
        items = [s.to_dict() for s in all_skills[:k]]
        return {
            "query": "",
            "min_score": round(threshold, 4),
            "matched_skills": items,
            "matched_count": len(items),
            "filtered_low_confidence": 0,
            "skill_gap": False,
            "skill_gap_reason": None,
        }

    scored = _score_skills_against_query(all_skills, q_clean)
    accepted = [s for s in scored if s.matched_score >= threshold]
    dropped = len(scored) - len(accepted)
    top_items = [s.to_dict() for s in accepted[:k]]
    has_gap = len(top_items) == 0
    gap_reason = None
    if has_gap:
        if threshold == 0.0:
            gap_reason = (
                "No installed skill matched any meaningful token (> 0.00) for this goal; "
                "consider spawning an ephemeral domain specialist or adding a repo skill."
            )
        else:
            gap_reason = (
                f"No installed skill cleared relevance threshold (>= {threshold:.2f}) for this goal; "
                "consider spawning an ephemeral domain specialist or adding a repo skill."
            )
    return {
        "query": redact_secrets(q_clean)[:240],
        "min_score": round(threshold, 4),
        "matched_skills": top_items,
        "matched_count": len(top_items),
        "filtered_low_confidence": dropped,
        "skill_gap": has_gap,
        "skill_gap_reason": gap_reason,
    }


def read_skill_body(
    meta: SkillMetadata,
    *,
    max_bytes: int = MAX_SKILL_BODY_BYTES,
) -> str:
    """Load the full `SKILL.md` body for a matched skill up to `max_bytes` (default 32 KiB)."""
    if meta.path.is_symlink():
        raise SkillError(f"Skill path '{meta.path}' must not be a symlink.")
    if meta.root_dir is not None:
        root_real = Path(os.path.realpath(meta.root_dir))
        if not _safe_contained_child(meta.path, root_real):
            raise SkillError(f"Skill path '{meta.path}' escapes skill root '{root_real}'.")
    raw = _read_bounded_no_follow(meta.path, max_bytes=max_bytes, exact_cap=True)
    return redact_secrets(normalize_line_breaks(raw.decode("utf-8", errors="replace")))
