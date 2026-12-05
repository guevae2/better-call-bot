"""Single-verdict permission, mode, path, and confirmation evaluator (`ActionVerdict`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import fnmatch
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
from typing import Any

from better_call_bot.spec import (
    ALL_ALLOWED_TOOLS,
    VALID_BACKENDS,
    VALID_DELIVERIES,
    VALID_MODES,
    VALID_ROLES,
    WORKTREE_WRITE_TOOLS,
    BotSpec,
    RepoConfig,
    resolve_mode,
    validate_backend_config,
)

_VERDICT_HMAC_KEY: bytes = os.urandom(32)


class ActionVerdictError(ValueError):
    """Base error for `ActionVerdict` evaluation or alignment checks."""


class ActionVerdictMismatchError(ActionVerdictError):
    """Raised when downstream dispatch flags, tools, or paths diverge from `ActionVerdict`."""


@dataclass(frozen=True)
class ActionVerdict:
    bot_name: str
    role: str
    resolved_mode: str
    mode_source: str
    llm_backend: str
    allowed_tools: tuple[str, ...]
    forbidden_paths: tuple[str, ...]
    requires_pre_approval: bool
    delivery: str
    allow_test_edit: bool
    verdict_sha256: str
    verdict_hmac: str = field(default="", repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bot_name": self.bot_name,
            "role": self.role,
            "resolved_mode": self.resolved_mode,
            "mode_source": self.mode_source,
            "llm_backend": self.llm_backend,
            "allowed_tools": list(self.allowed_tools),
            "forbidden_paths": list(self.forbidden_paths),
            "requires_pre_approval": self.requires_pre_approval,
            "delivery": self.delivery,
            "allow_test_edit": self.allow_test_edit,
            "verdict_sha256": self.verdict_sha256,
        }


def _canonical_verdict_bytes(
    *,
    bot_name: str,
    role: str,
    resolved_mode: str,
    mode_source: str,
    llm_backend: str,
    allowed_tools: Sequence[str],
    forbidden_paths: Sequence[str],
    requires_pre_approval: bool,
    delivery: str,
    allow_test_edit: bool,
) -> bytes:
    payload = {
        "bot_name": bot_name,
        "role": role,
        "resolved_mode": resolved_mode,
        "mode_source": mode_source,
        "llm_backend": llm_backend,
        "allowed_tools": list(allowed_tools),
        "forbidden_paths": list(forbidden_paths),
        "requires_pre_approval": requires_pre_approval,
        "delivery": delivery,
        "allow_test_edit": allow_test_edit,
    }
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


def compute_verdict_sha256(
    *,
    bot_name: str,
    role: str,
    resolved_mode: str,
    mode_source: str,
    llm_backend: str,
    allowed_tools: Sequence[str],
    forbidden_paths: Sequence[str],
    requires_pre_approval: bool,
    delivery: str,
    allow_test_edit: bool,
) -> str:
    """Compute canonical SHA-256 over all immutable `ActionVerdict` fields."""
    encoded = _canonical_verdict_bytes(
        bot_name=bot_name,
        role=role,
        resolved_mode=resolved_mode,
        mode_source=mode_source,
        llm_backend=llm_backend,
        allowed_tools=allowed_tools,
        forbidden_paths=forbidden_paths,
        requires_pre_approval=requires_pre_approval,
        delivery=delivery,
        allow_test_edit=allow_test_edit,
    )
    return hashlib.sha256(encoded).hexdigest()


def _compute_verdict_hmac(
    *,
    bot_name: str,
    role: str,
    resolved_mode: str,
    mode_source: str,
    llm_backend: str,
    allowed_tools: Sequence[str],
    forbidden_paths: Sequence[str],
    requires_pre_approval: bool,
    delivery: str,
    allow_test_edit: bool,
    secret: bytes | None = None,
) -> str:
    encoded = _canonical_verdict_bytes(
        bot_name=bot_name,
        role=role,
        resolved_mode=resolved_mode,
        mode_source=mode_source,
        llm_backend=llm_backend,
        allowed_tools=allowed_tools,
        forbidden_paths=forbidden_paths,
        requires_pre_approval=requires_pre_approval,
        delivery=delivery,
        allow_test_edit=allow_test_edit,
    )
    key = _VERDICT_HMAC_KEY if secret is None else secret
    return hmac.new(key, encoded, hashlib.sha256).hexdigest()


def evaluate_action_verdict(
    spec: BotSpec,
    *,
    cli_mode: str | None = None,
    env: Mapping[str, str] | None = None,
    repo_config: RepoConfig | None = None,
    allow_test_edit: bool = False,
) -> ActionVerdict:
    """Resolve mode via 4-tier hierarchy and freeze one immutable `ActionVerdict`."""
    resolved_mode, mode_source = resolve_mode(
        spec.name,
        spec.mode,
        cli_mode=cli_mode,
        env=env,
        repo_config=repo_config,
    )

    validate_backend_config(
        spec.llm_backend,
        resolved_mode,
        llm_endpoint=spec.llm_endpoint,
        instructions=f"{spec.goal}\n{spec.instructions}",
        path=spec.source_path,
    )

    # Safe downgrade: strip worktree write tools when resolved mode is `semi` or role is `project_researcher`.
    if resolved_mode == "semi" or spec.role == "project_researcher":
        allowed_tools = tuple(t for t in spec.allowed_tools if t not in WORKTREE_WRITE_TOOLS)
    else:
        allowed_tools = tuple(spec.allowed_tools)

    requires_pre_approval = resolved_mode == "semi"
    delivery = spec.gate_thresholds.delivery
    verdict_sha256 = compute_verdict_sha256(
        bot_name=spec.name,
        role=spec.role,
        resolved_mode=resolved_mode,
        mode_source=mode_source,
        llm_backend=spec.llm_backend,
        allowed_tools=allowed_tools,
        forbidden_paths=spec.forbidden_paths,
        requires_pre_approval=requires_pre_approval,
        delivery=delivery,
        allow_test_edit=allow_test_edit,
    )
    verdict_hmac = _compute_verdict_hmac(
        bot_name=spec.name,
        role=spec.role,
        resolved_mode=resolved_mode,
        mode_source=mode_source,
        llm_backend=spec.llm_backend,
        allowed_tools=allowed_tools,
        forbidden_paths=spec.forbidden_paths,
        requires_pre_approval=requires_pre_approval,
        delivery=delivery,
        allow_test_edit=allow_test_edit,
    )

    return ActionVerdict(
        bot_name=spec.name,
        role=spec.role,
        resolved_mode=resolved_mode,
        mode_source=mode_source,
        llm_backend=spec.llm_backend,
        allowed_tools=allowed_tools,
        forbidden_paths=spec.forbidden_paths,
        requires_pre_approval=requires_pre_approval,
        delivery=delivery,
        allow_test_edit=allow_test_edit,
        verdict_sha256=verdict_sha256,
        verdict_hmac=verdict_hmac,
    )


def _strip_leading_dot_slash_only(path_str: str) -> str:
    cleaned = path_str.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _strip_dot_slash(path_str: str) -> str:
    return _strip_leading_dot_slash_only(path_str.strip())


def _matches_forbidden_path(rel_path: str, forbidden_globs: Sequence[str]) -> str | None:
    if "\x00" in rel_path:
        return "<invalid_or_absolute_path>"
    cleaned = _strip_dot_slash(rel_path)
    if not cleaned or cleaned.startswith("/"):
        return "<invalid_or_absolute_path>"
    norm = posixpath.normpath(cleaned)
    if norm == ".." or norm.startswith("../"):
        return "<path_escape>"
    if norm == ".":
        return "<invalid_or_empty_path>"
    basename = PurePosixPath(norm).name
    for pattern in forbidden_globs:
        pat_raw = _strip_dot_slash(pattern)
        if not pat_raw or pat_raw == ".":
            continue
        is_dir_prefix = pat_raw.endswith("/")
        pat = posixpath.normpath(pat_raw)
        if not pat or pat in (".", "..") or pat.startswith("../"):
            continue
        if is_dir_prefix and (
            norm == pat
            or norm.startswith(pat + "/")
            or f"/{pat}/" in f"/{norm}/"
        ):
            return pattern
        if fnmatch.fnmatch(norm, pat) or PurePosixPath(norm).match(pat):
            return pattern
        if "/" not in pat and fnmatch.fnmatch(basename, pat):
            return pattern
    return None


def _validate_verdict_policy_invariants(verdict: ActionVerdict) -> None:
    if verdict.resolved_mode not in VALID_MODES:
        raise ActionVerdictMismatchError(f"Invalid resolved_mode '{verdict.resolved_mode}'.")
    if verdict.role not in VALID_ROLES:
        raise ActionVerdictMismatchError(f"Invalid role '{verdict.role}'.")
    if verdict.llm_backend not in VALID_BACKENDS:
        raise ActionVerdictMismatchError(f"Invalid llm_backend '{verdict.llm_backend}'.")
    if verdict.delivery not in VALID_DELIVERIES:
        raise ActionVerdictMismatchError(f"Invalid delivery '{verdict.delivery}'.")
    unknown_tools = [t for t in verdict.allowed_tools if t not in ALL_ALLOWED_TOOLS]
    if unknown_tools:
        raise ActionVerdictMismatchError(f"Disallowed tools in ActionVerdict: {unknown_tools}.")
    if verdict.resolved_mode == "semi":
        if not verdict.requires_pre_approval:
            raise ActionVerdictMismatchError("Policy invariant violated: mode 'semi' requires requires_pre_approval=True.")
        if any(t in WORKTREE_WRITE_TOOLS for t in verdict.allowed_tools):
            raise ActionVerdictMismatchError("Policy invariant violated: mode 'semi' forbids worktree write tools.")
    if verdict.role == "project_researcher" and any(t in WORKTREE_WRITE_TOOLS for t in verdict.allowed_tools):
        raise ActionVerdictMismatchError("Policy invariant violated: project_researcher forbids worktree write tools.")
    if verdict.resolved_mode == "auto" and verdict.llm_backend == "ide":
        raise ActionVerdictMismatchError("Policy invariant violated: mode 'auto' forbids llm_backend 'ide'.")


def verify_verdict_alignment(
    verdict: ActionVerdict,
    *,
    mode: str | None = None,
    verdict_sha256: str | None = None,
    requested_tools: Sequence[str] = (),
    target_paths: Sequence[str] = (),
    repo_root: str | Path | None = None,
) -> None:
    """Fail closed if verdict integrity, policy invariants, flags, tools, or target paths diverge."""
    _validate_verdict_policy_invariants(verdict)

    expected_sha = compute_verdict_sha256(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=verdict.forbidden_paths,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    if not hmac.compare_digest(verdict.verdict_sha256, expected_sha):
        raise ActionVerdictMismatchError("ActionVerdict integrity check failed (verdict_sha256 mismatch).")

    expected_hmac = _compute_verdict_hmac(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=verdict.forbidden_paths,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    if not verdict.verdict_hmac or not hmac.compare_digest(verdict.verdict_hmac, expected_hmac):
        raise ActionVerdictMismatchError("ActionVerdict authenticity check failed (HMAC mismatch).")

    if verdict_sha256 is not None and not hmac.compare_digest(verdict_sha256, verdict.verdict_sha256):
        raise ActionVerdictMismatchError(
            f"Packet verdict_sha256 '{verdict_sha256}' disagrees with stored ActionVerdict '{verdict.verdict_sha256}'."
        )

    if mode is not None and mode != verdict.resolved_mode:
        raise ActionVerdictMismatchError(
            f"Dispatched mode '{mode}' disagrees with ActionVerdict.resolved_mode '{verdict.resolved_mode}'."
        )

    allowed_set = set(verdict.allowed_tools)
    for tool in requested_tools:
        if tool not in allowed_set:
            raise ActionVerdictMismatchError(
                f"Requested tool '{tool}' is not permitted by ActionVerdict for '{verdict.bot_name}'."
            )

    root_real = Path(os.path.realpath(repo_root)) if repo_root is not None else None
    for target in target_paths:
        if not isinstance(target, str) or "\x00" in target:
            raise ActionVerdictMismatchError(f"Target path '{target}' must be a valid relative path.")
        stripped_target = _strip_dot_slash(target)
        if (
            not stripped_target
            or stripped_target == "."
            or stripped_target.startswith("/")
            or (len(stripped_target) >= 2 and stripped_target[1] == ":" and stripped_target[0].isalpha())
        ):
            raise ActionVerdictMismatchError(f"Target path '{target}' must be a non-empty relative path.")
        norm_literal = posixpath.normpath(stripped_target)
        if norm_literal == ".." or norm_literal.startswith("../"):
            raise ActionVerdictMismatchError(f"Target path '{target}' escapes repository root.")
        raw_no_dot_slash = _strip_leading_dot_slash_only(target)
        norm_raw = posixpath.normpath(raw_no_dot_slash) if raw_no_dot_slash else ""
        if raw_no_dot_slash and raw_no_dot_slash != norm_literal:
            matched_raw = _matches_forbidden_path(raw_no_dot_slash, verdict.forbidden_paths)
            if matched_raw is not None:
                raise ActionVerdictMismatchError(
                    f"Target path '{target}' matches forbidden_paths pattern '{matched_raw}'."
                )
        matched_literal = _matches_forbidden_path(norm_literal, verdict.forbidden_paths)
        if matched_literal is not None:
            raise ActionVerdictMismatchError(
                f"Target path '{target}' matches forbidden_paths pattern '{matched_literal}'."
            )
        if root_real is not None:
            probe_rels = [norm_literal]
            if norm_raw and norm_raw not in (".", "..") and not norm_raw.startswith("../") and norm_raw != norm_literal:
                probe_rels.append(norm_raw)
            for rel_probe in probe_rels:
                candidate = Path(os.path.realpath(root_real / rel_probe))
                try:
                    resolved_rel = candidate.relative_to(root_real).as_posix()
                except ValueError as exc:
                    raise ActionVerdictMismatchError(
                        f"Target path '{target}' escapes repository root '{root_real}'."
                    ) from exc
                if resolved_rel != rel_probe:
                    matched_resolved = _matches_forbidden_path(resolved_rel, verdict.forbidden_paths)
                    if matched_resolved is not None:
                        raise ActionVerdictMismatchError(
                            f"Target path '{target}' resolves to '{resolved_rel}' matching forbidden_paths pattern '{matched_resolved}'."
                        )
