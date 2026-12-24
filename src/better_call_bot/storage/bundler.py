"""Proposal bundle serializer (`.bot-proposals/<id>/`), integrity guard, and `old/` archiver."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from better_call_bot.action_gate import ActionVerdict
from better_call_bot.gates.judge import ROLE_CRITICALITY, JudgeResult
from better_call_bot.gates.oracle import OracleResult
from better_call_bot.linter import LintError, archive_to_old, check_no_secrets, redact_secrets, validate_artifact
from better_call_bot.storage.locking import AtomicFileLock, atomic_write_json, run_noninteractive_subprocess

_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
RESERVED_PROPOSAL_DIRS = frozenset({"applied", "old", "quarantine", "pr-drafts"})
_RESERVED_BUNDLE_NAMES = RESERVED_PROPOSAL_DIRS
_SAFE_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


class BundleError(RuntimeError):
    """Base error for `.bot-proposals/` serialization and review operations."""


class BundleIntegrityError(BundleError):
    """Raised when prepared metadata and observed oracle/patch hashes do not match."""


class BundleApplyError(BundleError):
    """Raised when `git am --3way` fails to apply a verified proposal bundle."""


def _safe_finite_float(val: object, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def _safe_int(val: object, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def _validate_bundle_id(bundle_id: str, *, label: str = "proposal_id") -> str:
    if not isinstance(bundle_id, str):
        raise BundleError(f"Invalid {label}: expected string.")
    cleaned = bundle_id.strip()
    if (
        not cleaned
        or cleaned in (".", "..")
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or "\x00" in cleaned
        or cleaned in _RESERVED_BUNDLE_NAMES
        or not _BUNDLE_ID_RE.match(cleaned)
    ):
        raise BundleError(f"Invalid {label} '{bundle_id}': must be a safe single segment.")
    return cleaned


def _resolve_contained_bundle_dir(
    base_dir: str | Path,
    bundle_id: str,
    *,
    label: str = "proposal_id",
    must_exist: bool = False,
) -> tuple[Path, Path]:
    safe_id = _validate_bundle_id(bundle_id, label=label)
    root = Path(os.path.realpath(base_dir))
    raw_dir = root / safe_id
    if raw_dir.is_symlink():
        raise BundleError(f"Bundle path '{raw_dir}' must not be a symlink.")
    resolved = Path(os.path.realpath(raw_dir))
    try:
        rel = resolved.relative_to(root)
    except ValueError as exc:
        raise BundleError(f"Bundle path '{raw_dir}' escapes containment root '{root}'.") from exc
    if resolved == root or len(rel.parts) != 1:
        raise BundleError(f"Bundle path '{raw_dir}' must be a direct child of '{root}'.")
    if must_exist and not resolved.is_dir():
        raise FileNotFoundError(f"Proposal bundle not found: {resolved}")
    return root, resolved


def _read_contained_bundle_text(bundle_dir: Path, filename: str) -> str | None:
    """Read `bundle_dir / filename` safely, rejecting symlinks or path escapes."""
    bundle_real = Path(os.path.realpath(bundle_dir))
    path = bundle_dir / filename
    if path.is_symlink():
        raise BundleIntegrityError(
            f"Bundle file '{filename}' in '{bundle_dir.name}' must not be a symlink."
        )
    if not path.exists():
        return None
    resolved = Path(os.path.realpath(path))
    try:
        resolved.relative_to(bundle_real)
    except ValueError as exc:
        raise BundleIntegrityError(
            f"Bundle file '{filename}' escapes bundle directory '{bundle_real}'."
        ) from exc
    if not resolved.is_file():
        raise BundleIntegrityError(
            f"Bundle file '{filename}' in '{bundle_dir.name}' is not a regular file."
        )
    try:
        return resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise BundleIntegrityError(
            f"Bundle file '{filename}' in '{bundle_dir.name}' is not valid UTF-8: {exc}"
        ) from exc


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return path


def export_worktree_patch(worktree_path: str | Path, base_sha: str) -> str:
    """Export commit patch text via shell-free `git format-patch --stdout <base_sha>..HEAD`."""
    ref = base_sha.strip()
    if not ref or ref.startswith("-") or any(c.isspace() or c == "\x00" for c in ref) or ".." in ref:
        raise BundleError(f"Invalid base_sha '{base_sha}'.")
    wt = Path(os.path.realpath(worktree_path))
    verify = run_noninteractive_subprocess(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=wt,
        timeout=30.0,
    )
    if verify.returncode != 0:
        raise BundleError(f"Invalid base_sha '{base_sha}': {(verify.stderr or verify.stdout).strip()}")
    resolved_sha = verify.stdout.strip()
    if not _SAFE_SHA_RE.match(resolved_sha):
        raise BundleError(f"Unexpected resolved base_sha '{resolved_sha}'.")

    proc = run_noninteractive_subprocess(
        ["git", "format-patch", "--stdout", f"{resolved_sha}..HEAD", "--"],
        cwd=wt,
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise BundleError(
            f"git format-patch failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )
    return proc.stdout


def write_proposal_bundle(
    proposals_dir: str | Path,
    *,
    proposal_id: str,
    verdict: ActionVerdict,
    base_sha: str,
    branch_name: str,
    patch_text: str,
    oracle_result: OracleResult,
    judge_result: JudgeResult,
    summary_md: str,
    bot_execution_id: str,
    rebase_status: str = "CLEAN",
    alignment_check: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> Path:
    """Validate and serialize an observed-oracle-verified `.bot-proposals/<id>/` bundle."""
    if oracle_result.s_test != 1 or not oracle_result.passed:
        raise BundleIntegrityError("Cannot write Morning Review bundle when OracleResult s_test != 1.")

    validate_artifact("patch", patch_text)
    validate_artifact("summary", summary_md)

    safe_id = _validate_bundle_id(proposal_id, label="proposal_id")
    p_root, bundle_dir = _resolve_contained_bundle_dir(proposals_dir, safe_id, label="proposal_id")
    p_root.mkdir(parents=True, exist_ok=True)

    patch_sha256 = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()
    created_at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")

    state_packet: dict[str, Any] = {
        "schema_version": 1,
        "proposal_id": safe_id,
        "bot_name": verdict.bot_name,
        "role": verdict.role,
        "resolved_mode": verdict.resolved_mode,
        "verdict_sha256": verdict.verdict_sha256,
        "base_sha": base_sha,
        "branch_name": branch_name,
        "patch_sha256": patch_sha256,
        "bot_execution_id": bot_execution_id,
        "rebase_status": rebase_status,
        "claim_boundary": "observed_local_oracle",
        "created_at": created_at,
    }
    if alignment_check is not None:
        state_packet["alignment_check"] = dict(alignment_check)
    oracle_payload = oracle_result.to_dict()
    oracle_payload["patch_sha256"] = patch_sha256

    stage_dir = Path(tempfile.mkdtemp(prefix=f".staging-{safe_id}-", dir=str(p_root)))
    try:
        _atomic_write_text(stage_dir / "patch.diff", patch_text)
        _atomic_write_text(stage_dir / "summary.md", summary_md)
        atomic_write_json(stage_dir / "state-packet.v1.json", state_packet)
        atomic_write_json(stage_dir / "oracle.json", oracle_payload)
        atomic_write_json(stage_dir / "judge.json", judge_result.to_dict())
        with AtomicFileLock(p_root / ".proposals"):
            if bundle_dir.is_symlink():
                raise BundleError(f"Proposal bundle directory '{bundle_dir}' must not be a symlink.")
            _resolve_contained_bundle_dir(p_root, safe_id, label="proposal_id")
            if not bundle_dir.exists():
                os.replace(stage_dir, bundle_dir)
            else:
                bundle_dir.mkdir(parents=True, exist_ok=True)
                for fname in ("patch.diff", "summary.md", "state-packet.v1.json", "oracle.json", "judge.json"):
                    target_file = bundle_dir / fname
                    if target_file.is_symlink():
                        raise BundleError(f"Proposal bundle artifact '{target_file}' must not be a symlink.")
                    os.replace(stage_dir / fname, target_file)
    finally:
        if stage_dir.exists():
            import shutil
            shutil.rmtree(stage_dir, ignore_errors=True)
    return bundle_dir


def write_quarantine_bundle(
    quarantine_dir: str | Path,
    *,
    task_id: str,
    patch_text: str,
    oracle_result: OracleResult,
    judge_result: JudgeResult,
    reason: str,
) -> Path:
    """Persist quarantined (`Q < min_oracle_score` or `S_test == 0`) artifacts safely outside Morning Review."""
    safe_task_id = _validate_bundle_id(task_id, label="task_id")
    _root, q_root = _resolve_contained_bundle_dir(quarantine_dir, safe_task_id, label="task_id")
    q_root.mkdir(parents=True, exist_ok=True)
    if patch_text:
        validate_artifact("patch", patch_text)
        _atomic_write_text(q_root / "patch.diff", patch_text)
    atomic_write_json(q_root / "oracle.json", oracle_result.to_dict())
    atomic_write_json(q_root / "judge.json", judge_result.to_dict())
    atomic_write_json(q_root / "quarantine.json", {"task_id": safe_task_id, "reason": reason})
    return q_root


def verify_bundle_integrity(bundle_dir: str | Path) -> dict[str, Any]:
    """Assert observed oracle pass, Judge promotion, and exact `patch_sha256` match before apply/merge."""
    b_dir = Path(bundle_dir)
    if b_dir.is_symlink():
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' must not be a symlink.")
    for req in ("state-packet.v1.json", "patch.diff", "oracle.json", "judge.json", "summary.md"):
        req_path = b_dir / req
        if req_path.is_symlink() or not req_path.is_file():
            raise BundleIntegrityError(f"Bundle '{b_dir.name}' is missing required file '{req}'.")

    try:
        packet = json.loads((b_dir / "state-packet.v1.json").read_text(encoding="utf-8"))
        oracle_data = json.loads((b_dir / "oracle.json").read_text(encoding="utf-8"))
        judge_data = json.loads((b_dir / "judge.json").read_text(encoding="utf-8"))
        patch_text = (b_dir / "patch.diff").read_text(encoding="utf-8")
        summary_text = (b_dir / "summary.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' contains unreadable or invalid files: {exc}") from exc

    try:
        check_no_secrets(summary_text, field_name="proposal summary.md")
    except LintError as exc:
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' summary.md failed security check: {exc}") from exc

    if not isinstance(packet, dict) or not isinstance(oracle_data, dict) or not isinstance(judge_data, dict):
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' JSON metadata files must be objects.")

    actual_sha = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()

    raw_s_test = oracle_data.get("s_test")
    if type(raw_s_test) is not int or raw_s_test != 1 or oracle_data.get("passed") is not True:
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' lacks passing observed oracle proof (s_test != 1).")
    if judge_data.get("promoted") is not True or judge_data.get("quarantined") is True:
        raise BundleIntegrityError(f"Bundle '{b_dir.name}' was not promoted by Gate 2B Judge.")
    if packet.get("patch_sha256") != actual_sha or oracle_data.get("patch_sha256") != actual_sha:
        raise BundleIntegrityError(
            f"Bundle '{b_dir.name}' patch_sha256 mismatch (prepared vs observed integrity failed)."
        )

    return {
        "state_packet": packet,
        "oracle": oracle_data,
        "judge": judge_data,
        "summary": summary_text,
        "patch_path": b_dir / "patch.diff",
    }


def list_proposals(proposals_dir: str | Path) -> list[dict[str, Any]]:
    """Return pending Morning Review proposals sorted by Gate 2 `Q` and role tie-breakers."""
    raw_p_dir = Path(proposals_dir)
    if raw_p_dir.is_symlink():
        raise BundleIntegrityError(f"Proposals directory '{raw_p_dir}' must not be a symlink.")
    p_dir = Path(os.path.realpath(raw_p_dir))
    if not p_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for entry in sorted(p_dir.iterdir()):
        if entry.is_symlink() or not entry.is_dir() or entry.name.startswith(".") or entry.name in RESERVED_PROPOSAL_DIRS:
            continue
        entry_real = Path(os.path.realpath(entry))
        try:
            entry_real.relative_to(p_dir)
        except ValueError:
            continue
        packet_path = entry_real / "state-packet.v1.json"
        judge_path = entry_real / "judge.json"
        oracle_path = entry_real / "oracle.json"
        if packet_path.is_symlink() or judge_path.is_symlink() or oracle_path.is_symlink():
            continue
        if not packet_path.is_file():
            continue
        try:
            packet_raw = _read_contained_bundle_text(entry_real, "state-packet.v1.json")
            judge_raw = _read_contained_bundle_text(entry_real, "judge.json")
            oracle_raw = _read_contained_bundle_text(entry_real, "oracle.json")
            if packet_raw is None:
                continue
            packet = json.loads(packet_raw)
            judge_data = json.loads(judge_raw) if judge_raw is not None else {}
            oracle_data = json.loads(oracle_raw) if oracle_raw is not None else {}
            if not isinstance(packet, dict) or not isinstance(judge_data, dict) or not isinstance(oracle_data, dict):
                continue
            raw_s_test = oracle_data.get("s_test", 0)
            s_test_val = raw_s_test if type(raw_s_test) is int else 0
            records.append(
                {
                    "proposal_id": packet.get("proposal_id", entry.name),
                    "bot_name": packet.get("bot_name"),
                    "role": packet.get("role", "custom"),
                    "rebase_status": packet.get("rebase_status", "UNKNOWN"),
                    "q_score": _safe_finite_float(judge_data.get("q_score", 0.0)),
                    "s_test": s_test_val,
                    "upstream_dep_order": _safe_int(judge_data.get("upstream_dep_order", 0)),
                    "s_blast": _safe_finite_float(judge_data.get("s_blast", 0.0)),
                    "created_at": packet.get("created_at"),
                    "bundle_dir": str(entry),
                }
            )
        except (BundleIntegrityError, OSError, json.JSONDecodeError, TypeError, ValueError):
            continue

    return sorted(
        records,
        key=lambda r: (
            -float(r["q_score"]),
            ROLE_CRITICALITY.get(str(r["role"]), 99),
            int(r["upstream_dep_order"]),
            float(r["s_blast"]),
            str(r["proposal_id"]),
        ),
    )


def apply_proposal_bundle(
    repo_root: str | Path,
    proposals_dir: str | Path,
    proposal_id: str,
    *,
    expected_patch_sha256: str | None = None,
    expected_verdict_sha256: str | None = None,
) -> Path:
    """Verify integrity and apply `patch.diff` onto `repo_root` via `git am --3way`, then archive to `applied/`."""
    root = Path(os.path.realpath(repo_root))
    with AtomicFileLock(root / ".bcb" / "git-apply"):
        p_root_probe, _ = _resolve_contained_bundle_dir(proposals_dir, proposal_id, label="proposal_id", must_exist=False)
        with AtomicFileLock(p_root_probe / ".proposals"):
            p_dir, bundle_dir = _resolve_contained_bundle_dir(
                proposals_dir, proposal_id, label="proposal_id", must_exist=True
            )

            verified = verify_bundle_integrity(bundle_dir)
            packet = verified["state_packet"]
            if packet.get("claim_boundary") == "read_only_research_digest":
                raise BundleIntegrityError(
                    f"Proposal '{proposal_id}' is a read-only research digest and cannot be applied."
                )
            if expected_patch_sha256 is not None and packet.get("patch_sha256") != expected_patch_sha256:
                raise BundleIntegrityError(
                    f"Bundle '{proposal_id}' patch_sha256 changed since preview (TOCTOU rejected)."
                )
            if expected_verdict_sha256 is not None and packet.get("verdict_sha256") != expected_verdict_sha256:
                raise BundleIntegrityError(
                    f"Bundle '{proposal_id}' verdict_sha256 changed since preview (TOCTOU rejected)."
                )
            patch_path = Path(os.path.realpath(verified["patch_path"]))
            try:
                patch_path.relative_to(bundle_dir)
            except ValueError as exc:
                raise BundleIntegrityError(f"Patch path '{patch_path}' escapes bundle '{bundle_dir}'.") from exc

            rebase_probe = run_noninteractive_subprocess(
                ["git", "rev-parse", "--git-path", "rebase-apply"],
                cwd=root,
                timeout=15.0,
            )
            rebase_apply_dir = None
            if rebase_probe.returncode == 0 and rebase_probe.stdout.strip():
                candidate = Path(rebase_probe.stdout.strip())
                rebase_apply_dir = candidate if candidate.is_absolute() else (root / candidate)
                if rebase_apply_dir.exists():
                    raise BundleApplyError(
                        f"Cannot apply '{proposal_id}': an existing git am/rebase is already in progress ({rebase_apply_dir})."
                    )

            proc = run_noninteractive_subprocess(
                ["git", "am", "--3way", "--no-gpg-sign", "--", str(patch_path)],
                cwd=root,
                timeout=30.0,
            )
            if proc.returncode != 0:
                if rebase_apply_dir is None or rebase_apply_dir.exists():
                    run_noninteractive_subprocess(["git", "am", "--abort"], cwd=root, timeout=15.0)
                raise BundleApplyError(
                    f"git am --3way failed for '{proposal_id}': {(proc.stderr or proc.stdout).strip()}"
                )

            return archive_to_old(bundle_dir, old_dir=p_dir / "applied", root_dir=p_dir)


def dismiss_proposal_bundle(
    proposals_dir: str | Path,
    proposal_id: str,
    *,
    reason: str = "",
    revision_note: str | None = None,
) -> Path:
    """Archive a dismissed or revision-requested proposal bundle into `.bot-proposals/old/` (0 deletes)."""
    p_dir, bundle_dir = _resolve_contained_bundle_dir(
        proposals_dir, proposal_id, label="proposal_id", must_exist=True
    )

    with AtomicFileLock(p_dir / ".proposals"):
        packet_path = bundle_dir / "state-packet.v1.json"
        if packet_path.is_file() and not packet_path.is_symlink():
            try:
                packet = json.loads(packet_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                packet = None
            if isinstance(packet, dict):
                packet["dismiss_reason"] = redact_secrets(str(reason or ""))
                if revision_note is not None:
                    packet["revision_note"] = redact_secrets(str(revision_note))
                atomic_write_json(packet_path, packet)

        return archive_to_old(bundle_dir, old_dir=p_dir / "old", root_dir=p_dir)
