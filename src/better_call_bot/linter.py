"""Standalone write-time linter (secrets, PII, banned prose, byte caps) and zero-delete archiver."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
from typing import Literal

MAX_NOTE_BYTES = 200 * 1024  # 204,800 B
MAX_SNAPSHOT_BYTES = 16 * 1024  # 16,384 B

LINE_BREAK_RE = re.compile(r"\r\n|\r|\u2028|\u2029")
MARKDOWN_LINK_TARGET_RE = re.compile(r"\]\((?:file|https?)://(?:[^\s()]|\([^\s()]*\))+\)")

MODEL_RE = re.compile(
    r"\b(deep[- ]?seek|qwen\w*|haiku|sonnet|opus|claude|gemma|mistral|mixtral|"
    r"gpt-?\d\w*|glm-?\d\w*|kimi|minimax|gemini|grok|"
    r"llama(?![-.](cpp|server|bench|cli|quantize)))\b",
    re.I,
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI-style secret key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("HuggingFace token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("GitHub PAT (ghp_)", re.compile(r"\bghp_[A-Za-z0-9]{20,}")),
    ("GitHub OAuth token (gho_)", re.compile(r"\bgho_[A-Za-z0-9]{20,}")),
    ("GitHub token (ghs_/ghu_/ghr_)", re.compile(r"\bgh[sur]_[A-Za-z0-9]{20,}")),
    ("GitHub fine-grained PAT (github_pat_)", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("AWS access key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{12,}")),
    ("Google API key (AIza)", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Google AI key (AQ.)", re.compile(r"\bAQ\.[0-9A-Za-z._-]{24,}")),
    ("Google OAuth client secret (GOCSPX)", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")),
    (
        "Bearer / API token",
        re.compile(
            r"(?i:\bAuthorization\s*[:=]\s*['\"]?(?:Bearer|Token|ApiKey)\s+[A-Za-z0-9._+/=-]{12,})"
            r"|(?i:\bBearer\s+(?=[A-Za-z0-9._+/=-]{16,})(?=[A-Za-z0-9._+/=-]*(?:\d|[._+/=-]|[a-z][A-Z]))[A-Za-z0-9._+/=-]{16,})"
        ),
    ),
    ("JWT token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    (
        "Basic auth header",
        re.compile(
            r"(?i:\bAuthorization\s*[:=]\s*['\"]?Basic\s+[A-Za-z0-9+/=]{12,})"
            r"|\bBasic\s+(?=[A-Za-z0-9+/=]{12,}(?![A-Za-z0-9+/=_-]))(?=[A-Za-z0-9+/=]*(?:[0-9+/=]|[a-z][A-Z][A-Za-z0-9+/=]*[a-z][A-Z]))[A-Za-z0-9+/=]{12,}"
        ),
    ),
    ("URL userinfo credentials", re.compile(r"(?<=://)[^\s/@:]+:[^\s/@]+@")),
    (
        "Inline .env secret assignment",
        re.compile(
            r"(?im)(?:^|[^A-Za-z0-9_-])['\"]?(?:x[-_](?:goog[-_])?api[-_]?key|"
            r"(?:[A-Za-z0-9_-]+[-_])?(?:api[-_]?key|api[-_]?token|secret(?:[-_]key|[-_]access[-_]key)?|client[-_]secret|"
            r"(?:access|refresh|auth|bearer)[-_]token|token|signing[-_]key|"
            r"private[-_]key|password|passwd|pwd))['\"]?\s*[:=]\s*"
            r"(?:\"[^\"\r\n]{4,}\"|'[^'\r\n]{4,}'|[^\s'\"#,;}{]{8,})"
        ),
    ),
    ("US SSN PII", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
)


class LintError(ValueError):
    """Raised when generated content violates size, secret/PII, or banned-prose rules."""

    def __init__(self, message: str, *, rule: str, sha256: str) -> None:
        super().__init__(message)
        self.rule = rule
        self.sha256 = sha256


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def normalize_line_breaks(text: str) -> str:
    """Normalize CRLF, CR, and Unicode line/paragraph separators to `\n`."""
    return LINE_BREAK_RE.sub("\n", text)


def scan_secrets(text: str) -> list[str]:
    """Return matching secret/PII rule labels without returning any matched literals."""
    hits: list[str] = []
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    return hits


_ANSI_CSI_RE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b\r\n]*(?:\x07|\x1b\\|\r?\n)?"
    r"|\x9d[^\x9c\x07\r\n]*(?:\x9c|\x07|\r?\n)?"
    r"|(?:\x1bP|\x90)[^\x1b\x9c]*(?:\x1b\\|\x9c)?"
    r"|\x1b[()*+][ -~]"
)
_TRAILING_REDACTED_FRAG_RE = re.compile(
    r"\[R(?:E(?:D(?:A(?:C(?:T(?:E(?:D(?::[^\]]*)?)?)?)?)?)?)?)?$"
)


def _apply_secret_patterns(text: str) -> str:
    out = text
    for label, pattern in SECRET_PATTERNS:
        out = pattern.sub(f"[REDACTED:{label}]", out)
    return out


def _strip_trailing_partial_tag(clipped: str, full_redacted: str = "", cut_idx: int | None = None) -> str:
    m = _TRAILING_REDACTED_FRAG_RE.search(clipped)
    if m:
        return clipped[: m.start()].rstrip()
    if (
        clipped.endswith("[")
        and full_redacted
        and cut_idx is not None
        and full_redacted[cut_idx:].startswith("REDACTED")
    ):
        return clipped[:-1].rstrip()
    return clipped


def redact_secrets(text: str) -> str:
    """Normalize 7-bit/C1 CSI + OSC escapes and replace secret/PII literals with `[REDACTED:<rule>]`."""
    raw = str(text or "")
    if not _ANSI_CSI_RE.search(raw):
        return _apply_secret_patterns(raw)

    # Pass 1: match secrets across escape-stripped view so mid-token color/OSC codes cannot split tokens.
    stripped_chars: list[str] = []
    orig_map: list[int] = []
    pos = 0
    for em in _ANSI_CSI_RE.finditer(raw):
        for i in range(pos, em.start()):
            stripped_chars.append(raw[i])
            orig_map.append(i)
        pos = em.end()
    for i in range(pos, len(raw)):
        stripped_chars.append(raw[i])
        orig_map.append(i)
    stripped = "".join(stripped_chars)

    repls: list[tuple[int, int, str]] = []
    for label, pattern in SECRET_PATTERNS:
        for sm in pattern.finditer(stripped):
            if sm.end() <= sm.start():
                continue
            orig_start = orig_map[sm.start()]
            orig_end = orig_map[sm.end() - 1] + 1
            repls.append((orig_start, orig_end, f"[REDACTED:{label}]"))

    if repls:
        repls.sort(key=lambda item: (item[0], -(item[1] - item[0])))
        merged: list[str] = []
        cursor = 0
        for s_idx, e_idx, tag in repls:
            if s_idx < cursor:
                continue
            merged.append(raw[cursor:s_idx])
            merged.append(tag)
            cursor = e_idx
        merged.append(raw[cursor:])
        raw = "".join(merged)

    # Pass 2: replace remaining escapes with spaces so prefix-adjacent tokens satisfy \b boundaries.
    space_norm = _ANSI_CSI_RE.sub(" ", raw)
    return _apply_secret_patterns(space_norm)


def redact_and_clip(text: str, max_len: int, *, ellipsis: str = "") -> str:
    """Redact secrets and clip to `<= max_len` chars without splitting `[REDACTED...]` tags."""
    if max_len <= 0:
        return ""
    redacted = redact_secrets(text)
    if len(redacted) <= max_len:
        return redacted
    if ellipsis and max_len > len(ellipsis):
        cut = max_len - len(ellipsis)
        clipped = _strip_trailing_partial_tag(redacted[:cut], redacted, cut).rstrip()
        return f"{clipped}{ellipsis}"
    clipped = _strip_trailing_partial_tag(redacted[:max_len], redacted, max_len)
    return clipped


def redact_and_tail_clip(text: str, max_len: int) -> str:
    """Redact secrets FIRST, then keep the trailing `<= max_len` chars without splitting `[REDACTED...]` tags."""
    if max_len <= 0:
        return ""
    redacted = redact_secrets(text)
    if len(redacted) <= max_len:
        return redacted
    start = len(redacted) - max_len
    tail = redacted[start:]
    # Avoid leaving a broken leading fragment of a `[REDACTED:...]` marker.
    close_idx = tail.find("]")
    if close_idx != -1 and "[" not in tail[:close_idx]:
        win_start = max(0, start - 64)
        prefix_before_start = redacted[win_start:start]
        open_idx = prefix_before_start.rfind("[")
        if open_idx != -1 and "]" not in prefix_before_start[open_idx:]:
            span = redacted[win_start + open_idx : start + close_idx + 1]
            if re.fullmatch(r"\[REDACTED(?::[^\]]*)?\]", span):
                tail = tail[close_idx + 1 :].lstrip()
    return tail


def redact_and_clip_utf8(text: str, max_bytes: int) -> str:
    """Redact secrets and clip strictly to `<= max_bytes` UTF-8 bytes without splitting `[REDACTED...]` tags."""
    if max_bytes <= 0:
        return ""
    redacted = redact_secrets(text)
    raw_bytes = redacted.encode("utf-8")
    if len(raw_bytes) <= max_bytes:
        return redacted
    decoded = raw_bytes[:max_bytes].decode("utf-8", errors="ignore")
    return _strip_trailing_partial_tag(decoded, redacted, len(decoded)).rstrip()


def check_no_secrets(text: str, *, field_name: str = "content") -> None:
    """Raise `LintError` if `text` contains any credential or PII match."""
    hits = scan_secrets(text)
    if hits:
        rule = f"secret:{hits[0]}"
        raise LintError(
            f"Rejected {field_name}: detected possible secret/PII ({hits[0]}). "
            "Remove credentials before persisting.",
            rule=rule,
            sha256=_digest(text),
        )


def check_no_banned_prose(text: str, *, field_name: str = "content") -> None:
    """Reject banned AI vendor/model names in prose while ignoring markdown link targets."""
    prose = MARKDOWN_LINK_TARGET_RE.sub("](LINK)", text)
    match = MODEL_RE.search(prose)
    if match:
        raise LintError(
            f"Rejected {field_name}: AI vendor/model name '{match.group(0)}' is not allowed in prose. "
            "Use role or tier names instead.",
            rule="banned_model_prose",
            sha256=_digest(text),
        )


def validate_markdown_note(
    content: str,
    *,
    max_bytes: int = MAX_NOTE_BYTES,
    check_banned_prose: bool = True,
    field_name: str = "note",
) -> None:
    """Validate non-empty Markdown content against byte cap, secrets/PII, and banned prose."""
    if not isinstance(content, str) or not content.strip():
        raise LintError(
            f"{field_name.capitalize()} must be non-empty Markdown text.",
            rule="empty_content",
            sha256=_digest(content or ""),
        )
    if "\x00" in content:
        raise LintError(
            f"{field_name.capitalize()} must not contain null bytes.",
            rule="null_byte",
            sha256=_digest(content),
        )
    size = len(content.encode("utf-8"))
    if size > max_bytes:
        raise LintError(
            f"{field_name.capitalize()} exceeds maximum size of {max_bytes} bytes (got {size} bytes).",
            rule="max_bytes_exceeded",
            sha256=_digest(content),
        )
    check_no_secrets(content, field_name=field_name)
    if check_banned_prose:
        check_no_banned_prose(content, field_name=field_name)


def validate_patch_content(patch_text: str) -> None:
    """Validate unified diff/patch content against secret/PII leakage."""
    if not isinstance(patch_text, str):
        raise LintError("Patch content must be a string.", rule="invalid_patch", sha256=_digest(""))
    check_no_secrets(patch_text, field_name="patch")


def validate_artifact(
    kind: Literal["summary", "inbox", "snapshot", "patch"],
    content: str,
) -> None:
    """Validate a BCB artifact according to its kind."""
    if kind == "patch":
        validate_patch_content(content)
        return
    if kind == "snapshot":
        validate_markdown_note(
            content,
            max_bytes=MAX_SNAPSHOT_BYTES,
            check_banned_prose=True,
            field_name="snapshot",
        )
        return
    if kind in ("summary", "inbox"):
        validate_markdown_note(
            content,
            max_bytes=MAX_NOTE_BYTES,
            check_banned_prose=True,
            field_name=kind,
        )
        return
    raise ValueError(f"Unsupported artifact kind: {kind!r}")


def _assert_contained(target: Path, root: Path, *, resolve_final: bool = True) -> Path:
    resolved_root = Path(os.path.realpath(root))
    if resolve_final:
        resolved_target = Path(os.path.realpath(target))
    else:
        resolved_target = Path(os.path.realpath(target.parent)) / target.name
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise LintError(
            f"Path '{target}' escapes containment root '{root}'.",
            rule="path_escape",
            sha256=_digest(str(target)),
        ) from exc
    return resolved_target


def archive_to_old(
    source_path: str | Path,
    old_dir: str | Path | None = None,
    *,
    root_dir: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    """Move `source_path` collision-safely into `old/` without deleting data.

    Moves symlinks as symlinks (never dereferencing to move the link target) and
    serializes archive collision resolution under `AtomicFileLock`.
    Returns the destination `Path` inside `old_dir`.
    """
    from better_call_bot.storage.locking import AtomicFileLock

    src = Path(source_path)
    if not src.exists() and not src.is_symlink():
        raise FileNotFoundError(f"Cannot archive missing path: {src}")

    src_parent_real = Path(os.path.realpath(src.parent))
    src_entry = src_parent_real / src.name
    if root_dir is not None:
        root_p = Path(root_dir)
        _assert_contained(src_entry, root_p, resolve_final=False)
        _assert_contained(src_entry, root_p, resolve_final=True)

    dest_dir = Path(old_dir) if old_dir is not None else src_entry.parent / "old"
    if root_dir is not None:
        _assert_contained(dest_dir, Path(root_dir), resolve_final=True)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_dir_real = Path(os.path.realpath(dest_dir))
    if root_dir is not None:
        _assert_contained(dest_dir_real, Path(root_dir), resolve_final=True)

    is_regular_file = src_entry.is_file() and not src_entry.is_symlink()
    if is_regular_file and src_entry.suffix:
        stem = src_entry.stem
        suffix = src_entry.suffix
    else:
        stem = src_entry.name
        suffix = ""

    with AtomicFileLock(dest_dir_real / ".archive"):
        candidate = dest_dir_real / src_entry.name
        if candidate.exists() or candidate.is_symlink():
            stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
            candidate = dest_dir_real / f"{stem}-{stamp}{suffix}"
            counter = 1
            while candidate.exists() or candidate.is_symlink():
                candidate = dest_dir_real / f"{stem}-{stamp}-{counter}{suffix}"
                counter += 1

        if is_regular_file:
            try:
                os.link(src_entry, candidate)
                os.unlink(src_entry)
                return candidate
            except OSError:
                pass
        shutil.move(str(src_entry), str(candidate))
        return candidate
