"""Terminal CLI (`bcb`) with full parity for init, run, status, review, schedule, and doctor."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from typing import Any, Literal
import uuid

from better_call_bot import __version__, actions, action_gate, dispatcher, intelligence, orchestrator, skills, sprint, watcher
from better_call_bot.action_gate import (
    ActionVerdict,
    ActionVerdictError,
    _compute_verdict_hmac,
    compute_verdict_sha256,
    evaluate_action_verdict,
    verify_verdict_alignment,
)
from better_call_bot.adapters import GoogleEcosystemAdapter, WorkspaceTarget, resolve_adapter, resolve_inbox_dir
from better_call_bot.adapters.base import _resolve_safe_dir_path, derive_repo_slug
from better_call_bot.gates import dispatch, github_trigger, judge, oracle, stop_policy, watchdog
from better_call_bot.linter import MAX_NOTE_BYTES, LintError, redact_secrets, validate_artifact
from better_call_bot.scheduler import (
    _assert_no_symlinks,
    inspect_antigravity_sidecars,
    install_antigravity_sidecar,
    render_schedule,
)
from better_call_bot.spec import (
    BOT_NAME_RE,
    THINKING_EFFORT_LEVELS,
    BotSpec,
    BotSpecError,
    RepoConfig,
    detect_default_test_command,
    load_bot_spec,
    load_repo_config,
    match_watch_globs,
)
from better_call_bot.storage import bundler, locking, worktree
from better_call_bot.workers import (
    LLMBridgeError,
    bug_hunter,
    invoke_llm,
    run_bug_hunter,
    run_project_researcher,
    run_recursive_improver,
    run_security_hunter,
)
from better_call_bot.workers.base import extract_worktree_changed_files, git_status_porcelain

_SAFE_BOT_BRANCH_RE = re.compile(r"^bot/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def _strip_dot_slash_rel(path_str: str) -> str:
    cleaned = path_str.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _resolve_bot_manifest_path(bots_dir: Path, bot_name: str) -> Path | None:
    """Resolve `.bots/<bot_name>.md` or fall back to matching frontmatter `name` in `.bots/*.md`."""
    direct = bots_dir / f"{bot_name}.md"
    if direct.exists() or direct.is_symlink():
        return direct
    if not bots_dir.is_dir() or bots_dir.is_symlink():
        return None
    for md in sorted(bots_dir.glob("*.md")):
        if md.is_symlink():
            continue
        try:
            cand = load_bot_spec(md, bots_dir)
        except (BotSpecError, OSError):
            continue
        if cand.name == bot_name:
            return md
    return None


def _enforce_baseline_forbidden_paths(verdict: ActionVerdict) -> ActionVerdict:
    """Ensure baseline protected paths are locked onto `verdict` and re-signed."""
    verify_verdict_alignment(verdict)
    merged: list[str] = []
    for pat in (*verdict.forbidden_paths, *dispatcher.ALWAYS_FORBIDDEN_TASK_PATHS):
        if pat not in merged:
            merged.append(pat)
    merged_paths = tuple(merged)
    if merged_paths == verdict.forbidden_paths:
        return verdict
    new_sha = compute_verdict_sha256(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=merged_paths,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    new_hmac = _compute_verdict_hmac(
        bot_name=verdict.bot_name,
        role=verdict.role,
        resolved_mode=verdict.resolved_mode,
        mode_source=verdict.mode_source,
        llm_backend=verdict.llm_backend,
        allowed_tools=verdict.allowed_tools,
        forbidden_paths=merged_paths,
        requires_pre_approval=verdict.requires_pre_approval,
        delivery=verdict.delivery,
        allow_test_edit=verdict.allow_test_edit,
    )
    return replace(
        verdict,
        forbidden_paths=merged_paths,
        verdict_sha256=new_sha,
        verdict_hmac=new_hmac,
    )


def _state_dir(repo: Path) -> Path:
    return repo / ".bcb"


def _proposals_dir(repo: Path) -> Path:
    return repo / ".bot-proposals"


def _resolve_cli_adapter_mode(args: argparse.Namespace) -> Literal["auto", "standalone", "ecosystem"]:
    raw = getattr(args, "adapter", None)
    if raw is None:
        raw = os.environ.get("BCB_ADAPTER", "").strip().lower() or "auto"
    if raw not in ("auto", "standalone", "ecosystem"):
        raise ValueError(f"Invalid adapter mode '{raw}'; expected 'auto', 'standalone', or 'ecosystem'.")
    return raw  # type: ignore[return-value]


def _cmd_init(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    if not repo.is_dir() or not actions._is_git_repo(repo):
        raise ValueError(f"Repository '{repo}' must be an existing git repository worktree.")
    bcb_dir = _state_dir(repo)
    bots_dir = repo / ".bots"
    p_dir = _proposals_dir(repo)

    for label, d_path in ((".bcb", bcb_dir), (".bots", bots_dir), (".bot-proposals", p_dir)):
        if d_path.is_symlink():
            raise ValueError(f"Invalid {label} directory: symlink is forbidden.")
        if d_path.exists() and not d_path.is_dir():
            raise ValueError(f"Invalid {label} path: expected directory at {d_path}.")

    bcb_dir.mkdir(parents=True, exist_ok=True)
    bots_dir.mkdir(parents=True, exist_ok=True)
    p_dir.mkdir(parents=True, exist_ok=True)

    detected_test_cmd = detect_default_test_command(repo)
    cfg_path = bcb_dir / "config.yaml"
    with locking.AtomicFileLock(cfg_path):
        if cfg_path.is_symlink():
            raise ValueError("Invalid .bcb/config.yaml: symlink is forbidden.")
        if not cfg_path.exists():
            bundler._atomic_write_text(
                cfg_path,
                "version: 1\n"
                "default_mode: semi\n"
                "worker_overrides: {}\n"
                "oracle:\n"
                f"  test_command: {json.dumps(detected_test_cmd)}\n"
                "  lint_command: []\n"
                "judge:\n"
                "  min_oracle_score: 0.75\n"
                "  borderline_critique_enabled: false\n",
            )
    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.is_symlink():
        raise ValueError("Invalid .bcb/bot-ledger.json: symlink is forbidden.")
    if not ledger_path.exists():
        locking.update_json_locked(
            ledger_path,
            lambda st: st if isinstance(st, dict) and isinstance(st.get("bots"), dict) else {"version": 1, "bots": {}},
            default_factory=lambda: {"version": 1, "bots": {}},
        )

    print(f"Initialized BCB workspace in {repo} (test_command={json.dumps(detected_test_cmd)})")
    return 0


def _resolve_ide_bot_key(repo: Path, bcb_dir: Path, bot_name: str) -> str:
    scoped_key = f"{repo.name}::{bot_name}"
    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.is_symlink():
        raise ValueError(f"Invalid ledger path '{ledger_path}': symlink is forbidden.")
    if ledger_path.is_file():
        try:
            ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            bots = ledger.get("bots") if isinstance(ledger, dict) else None
            if isinstance(bots, dict) and scoped_key not in bots and bot_name in bots:
                return bot_name
        except (OSError, json.JSONDecodeError, locking.LockError):
            pass
    return scoped_key


def _cmd_stage(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo}")
    bot_name = args.bot.strip()
    if not BOT_NAME_RE.match(bot_name):
        raise ValueError(f"Invalid bot name '{args.bot}'.")

    bcb_dir = _state_dir(repo)
    if bcb_dir.is_symlink():
        raise ValueError("Invalid .bcb directory: symlink is forbidden.")
    bcb_dir.mkdir(parents=True, exist_ok=True)
    bots_dir = repo / ".bots"
    if bots_dir.is_dir() and not bots_dir.is_symlink():
        spec_path = _resolve_bot_manifest_path(bots_dir, bot_name)
        if spec_path is not None and not spec_path.is_symlink():
            bot_name = load_bot_spec(spec_path, bots_dir).name

    ledger_path = bcb_dir / "bot-ledger.json"
    bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_name)
    stage_outcome: dict[str, Any] = {}
    updated = stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage=args.stage,
        active_task_id=args.task_id,
        stage_note=args.note,
        preserve_task_id=(args.task_id is None),
        rescue_attempted=True if getattr(args, "rescue_attempted", False) else None,
        failure_sig=getattr(args, "failure_sig", None),
        outcome_out=stage_outcome,
    )
    entry = updated.get("bots", {}).get(bot_key, {})
    stuck_ignored = stage_outcome.get("skipped_reason") == "stuck_locked"
    audit_warning: str | None = None
    if getattr(args, "rescue_attempted", False) and not stuck_ignored:
        try:
            actions._append_audit_event(
                repo,
                {
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "action": "auto_rescue_attempted",
                    "outcome": "stuck" if args.stage == "stuck" else "attempted",
                    "bot_name": bot_name,
                    "task_id": entry.get("active_task_id") or args.task_id,
                    "stage": entry.get("stage", args.stage),
                    "detail": entry.get("stage_note") or "Bounded 1-shot auto-rescue recorded.",
                },
            )
        except Exception as audit_exc:
            audit_warning = redact_secrets(str(audit_exc))
    out = {
        "ok": True,
        "repo_path": str(repo),
        "bot_key": bot_key,
        "stage": entry.get("stage", args.stage),
        "stage_updated_at": entry.get("stage_updated_at"),
        "active_task_id": entry.get("active_task_id"),
        "stage_note": entry.get("stage_note"),
        "rescue_attempted": bool(entry.get("rescue_attempted", False)),
        **({"skipped_reason": "stuck_locked"} if stuck_ignored else {}),
        **({"audit_warning": audit_warning} if audit_warning else {}),
    }
    if getattr(args, "json", False):
        print(json.dumps(out, indent=2))
    else:
        note_part = f" ({out['stage_note']})" if out.get("stage_note") else ""
        print(f"{bot_key} -> {out['stage']}{note_part}")
    return 0


def _cmd_worktree(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    if not actions._is_git_repo(repo) or not actions._has_git_head(repo):
        raise ValueError(f"Repository '{repo}' must be an initialized git repo with at least one commit.")

    bot_name = args.bot.strip()
    if not BOT_NAME_RE.match(bot_name):
        raise ValueError(f"Invalid bot name '{args.bot}'.")

    bcb_dir = _state_dir(repo)
    bots_dir = repo / ".bots"
    wt_root_dir = bcb_dir / "worktrees"
    cfg_path = bcb_dir / "config.yaml"
    if bcb_dir.is_symlink() or bots_dir.is_symlink() or wt_root_dir.is_symlink() or cfg_path.is_symlink():
        raise ValueError("Invalid .bcb, .bots, worktrees, or config.yaml: symlink is forbidden.")
    bcb_dir.mkdir(parents=True, exist_ok=True)

    spec_path = _resolve_bot_manifest_path(bots_dir, bot_name)
    if spec_path is None:
        raise FileNotFoundError(f"Bot manifest not found at {bots_dir / f'{bot_name}.md'}")
    repo_cfg = load_repo_config(cfg_path, repo_root=repo)
    bot_spec = load_bot_spec(spec_path, bots_dir)
    if not bot_spec.enabled:
        raise ValueError(f"Bot '{bot_spec.name}' has enabled: false; enable it before provisioning a worktree.")

    verdict = _enforce_baseline_forbidden_paths(
        evaluate_action_verdict(
            bot_spec,
            repo_config=repo_cfg,
            allow_test_edit=bool(getattr(args, "allow_test_edit", False)),
        )
    )
    if verdict.role == "project_researcher":
        raise ValueError(
            "Role 'project_researcher' is strictly read-only and does not use a worktree; "
            "use 'bcb submit <bot> --digest-file <path>' instead."
        )

    bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_spec.name)
    ledger_path = bcb_dir / "bot-ledger.json"
    ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )
    pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger)
    if not pre_dec.allowed:
        raise ValueError(f"Bot '{bot_spec.name}' blocked ({pre_dec.status}: {pre_dec.reason}).")

    slug = (getattr(args, "slug", None) or bot_spec.name).strip() or bot_spec.name
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    task_id = f"ide-{bot_spec.name[:24]}-{stamp}-{uuid.uuid4().hex[:6]}"
    wt_reg = locking.ProcessLeaseRegistry(bcb_dir / "leases.json")
    wt_lease = wt_reg.acquire(task_id, metadata={"bot": bot_spec.name, "role": verdict.role})
    handle: worktree.WorktreeHandle | None = None
    committed = False
    try:
        handle = worktree.provision_worktree(
            repo,
            bcb_dir,
            task_id,
            verdict.role,
            slug,
            base_ref=args.base_ref,
            probe_bind=False,
        )
        stage_outcome: dict[str, Any] = {}
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="worktree",
            active_task_id=task_id,
            stage_note=f"Worktree ready on {handle.branch_name}",
            outcome_out=stage_outcome,
        )
        if not stage_outcome.get("applied", True):
            raise ValueError(
                f"Bot '{bot_spec.name}' became STUCK while provisioning worktree ({stage_outcome.get('skipped_reason')})."
            )
        committed = True
    except BaseException:
        if handle is not None and not committed:
            try:
                worktree.teardown_worktree(
                    repo,
                    handle.path,
                    state_dir=bcb_dir,
                    branch_name=handle.branch_name,
                    keep_branch=False,
                )
            except Exception:
                pass
        raise
    finally:
        try:
            wt_reg.release(
                task_id,
                owner_pid=wt_lease.pid,
                owner_start_time=wt_lease.process_start_time,
            )
        except Exception:
            pass
    payload = {
        "ok": True,
        "bot": bot_spec.name,
        "bot_key": bot_key,
        "task_id": handle.task_id,
        "worktree": str(handle.path),
        "worktree_path": str(handle.path),
        "branch_name": handle.branch_name,
        "base_sha": handle.base_sha,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2))
    else:
        print(f"TASK_ID={handle.task_id}")
        print(f"WORKTREE={handle.path}")
        print(f"BRANCH={handle.branch_name}")
        print(f"BASE_SHA={handle.base_sha}")
    return 0


def _assert_no_symlink_file_path(raw: str, label: str) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError(f"Invalid {label}: path must be non-empty and free of null bytes.")
    if ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Invalid {label} '{raw}': '..' traversal is forbidden.")
    p = Path(raw)
    p_abs = Path(os.path.abspath(p))
    cur = p_abs
    while True:
        is_os_root_link = (
            (sys.platform == "darwin" and str(cur) in {"/tmp", "/var", "/etc"})
            or str(cur) == "/home"
        )
        if cur.is_symlink() and not is_os_root_link:
            raise ValueError(f"Invalid {label} '{raw}': symlink component '{cur}' is forbidden.")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    try:
        st = os.lstat(p_abs)
    except OSError as exc:
        raise ValueError(f"Invalid {label} '{raw}': file missing or inaccessible.") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Invalid {label} '{raw}': must be a regular file (not symlink/dir/device).")
    if st.st_size > MAX_NOTE_BYTES:
        raise ValueError(f"Invalid {label} '{raw}': exceeds {MAX_NOTE_BYTES} bytes.")
    resolved = Path(os.path.realpath(p_abs))
    allowed_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
    if allowed_root:
        allowed_real = Path(os.path.realpath(allowed_root))
        try:
            resolved.relative_to(allowed_real)
        except ValueError as exc:
            raise ValueError(
                f"Invalid {label} '{raw}': escapes BCB_ALLOWED_ROOT '{allowed_real}'."
            ) from exc
    return resolved


def _read_submit_summary(args: argparse.Namespace) -> str:
    if args.summary_file:
        p = _assert_no_symlink_file_path(args.summary_file, "--summary-file")
        text = p.read_text(encoding="utf-8")
    elif args.summary:
        text = str(args.summary)
    else:
        raise ValueError("Provide --summary or --summary-file.")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Summary cannot be empty.")
    validate_artifact("summary", cleaned)
    return cleaned + "\n"


def _parse_porcelain_relpaths(wt_real: Path) -> list[str]:
    proc = locking.run_noninteractive_subprocess(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=wt_real,
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise ValueError(f"git status failed in worktree: {proc.stderr.strip()}")
    paths: list[str] = []
    parts = (proc.stdout or "").split("\x00")
    idx = 0
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        status_code = entry[:2]
        rel = entry[3:]
        if rel and rel not in paths:
            paths.append(rel)
        if status_code[:1] in ("R", "C") and idx < len(parts):
            extra = parts[idx]
            idx += 1
            if extra and extra not in paths:
                paths.append(extra)
    return paths


def _find_worktree_symlink_paths(wt_real: Path, base_sha: str | None, candidate_paths: Sequence[str]) -> list[str]:
    symlinks: list[str] = []
    for rel in candidate_paths:
        target = wt_real / rel
        if target.is_symlink() and rel not in symlinks:
            symlinks.append(rel)
    if base_sha:
        raw_proc = locking.run_noninteractive_subprocess(
            ["git", "diff", "--raw", "-z", "--no-renames", f"{base_sha}..HEAD"],
            cwd=wt_real,
            timeout=30.0,
        )
        if raw_proc.returncode == 0 and raw_proc.stdout:
            tokens = raw_proc.stdout.split("\x00")
            i = 0
            while i + 1 < len(tokens):
                meta = tokens[i]
                path_tok = tokens[i + 1]
                i += 2
                if meta.startswith(":"):
                    fields = meta[1:].split()
                    if len(fields) >= 2 and ("120000" in fields[0] or "120000" in fields[1]):
                        if path_tok and path_tok not in symlinks:
                            symlinks.append(path_tok)
    return symlinks


def _check_paths_allowed(rel_paths: Sequence[str], forbidden_globs: Sequence[str]) -> list[str]:
    violations: list[str] = []
    for rel in rel_paths:
        if dispatcher._check_always_forbidden_path(rel) is not None:
            violations.append(rel)
            continue
        if action_gate._matches_forbidden_path(rel, forbidden_globs) is not None:
            violations.append(rel)
    return violations


def _cmd_submit(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    bot_name = args.bot.strip()
    if not BOT_NAME_RE.match(bot_name):
        raise ValueError(f"Invalid bot name '{args.bot}'.")

    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    wt_root_dir = bcb_dir / "worktrees"
    cfg_path = bcb_dir / "config.yaml"
    for label, d_path in (
        (".bcb", bcb_dir),
        (".bots", bots_dir),
        (".bot-proposals", p_dir),
        (".bcb/worktrees", wt_root_dir),
        (".bcb/config.yaml", cfg_path),
    ):
        if d_path.is_symlink():
            raise ValueError(f"Invalid {label}: symlink is forbidden.")

    spec_path = _resolve_bot_manifest_path(bots_dir, bot_name)
    if spec_path is None:
        raise FileNotFoundError(f"Bot manifest not found at {bots_dir / f'{bot_name}.md'}")
    repo_cfg = load_repo_config(cfg_path, repo_root=repo)
    bot_spec = load_bot_spec(spec_path, bots_dir)
    if not bot_spec.enabled:
        raise ValueError(f"Bot '{bot_spec.name}' has enabled: false.")

    verdict = _enforce_baseline_forbidden_paths(
        evaluate_action_verdict(
            bot_spec,
            repo_config=repo_cfg,
            allow_test_edit=bool(getattr(args, "allow_test_edit", False)),
        )
    )
    with locking.AtomicFileLock(bcb_dir / f".bot-{bot_spec.name}"):
        return _cmd_submit_locked(args, repo, bcb_dir, p_dir, wt_root_dir, repo_cfg, bot_spec, verdict)


def _cmd_submit_locked(
    args: argparse.Namespace,
    repo: Path,
    bcb_dir: Path,
    p_dir: Path,
    wt_root_dir: Path,
    repo_cfg: RepoConfig,
    bot_spec: BotSpec,
    verdict: ActionVerdict,
) -> int:
    bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_spec.name)
    ledger_path = bcb_dir / "bot-ledger.json"
    ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )
    pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger)
    if not pre_dec.allowed:
        raise ValueError(f"Bot '{bot_spec.name}' blocked ({pre_dec.status}: {pre_dec.reason}).")

    summary_md = _read_submit_summary(args)
    task_id = (args.task_id or f"ide-{bot_spec.name[:24]}-{uuid.uuid4().hex[:8]}").strip()
    exec_id = str(uuid.uuid4())
    severity_default = {
        "security_hunter": "security_vulnerability",
        "bug_hunter": "reproducible_crash" if args.regression_test else "failing_test",
        "recursive_improver": "edge_case_or_leak",
        "project_researcher": "refactor_or_digest",
    }.get(verdict.role, "failing_test")
    severity_kind = args.severity or severity_default

    active_sp = None
    try:
        sp_probe = sprint.load_sprint_state(repo)
        if isinstance(sp_probe, dict) and sp_probe.get("status") == "active":
            active_sp = sp_probe
    except (sprint.SprintError, OSError, json.JSONDecodeError, locking.LockError):
        active_sp = None
    active_sid = str(active_sp["sprint_id"]) if active_sp else None

    if args.digest_file is not None:
        if verdict.role != "project_researcher":
            raise ValueError("--digest-file is restricted to role 'project_researcher'; pass --worktree for code fixes.")
        digest_src = _assert_no_symlink_file_path(args.digest_file, "--digest-file")
        if digest_src.lstat().st_size > 204_800:
            raise ValueError("Digest file exceeds 200 KiB limit.")
        digest_body = digest_src.read_text(encoding="utf-8").strip()
        if not digest_body:
            raise ValueError("Digest file cannot be empty.")
        full_summary = f"{summary_md.rstrip()}\n\n{digest_body}\n"
        validate_artifact("summary", full_summary)

        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="scoring",
            active_task_id=task_id,
            active_sprint_id=active_sid if active_sid is not None else stop_policy._UNSET,
            stage_note="Validating research digest...",
        )
        p_dir.mkdir(parents=True, exist_ok=True)
        proposal_id = bundler._validate_bundle_id(
            f"{bot_spec.name}-digest-{uuid.uuid4().hex[:8]}",
            label="proposal_id",
        )
        _root_p, digest_dir = bundler._resolve_contained_bundle_dir(p_dir, proposal_id, label="proposal_id")
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        eff_min_q = max(bot_spec.gate_thresholds.min_oracle_score, repo_cfg.min_oracle_score)
        judge_res = judge.score_proposal(
            proposal_id=proposal_id,
            role="project_researcher",
            s_test=1,
            patch_text="",
            is_digest=True,
            blast_radius_loc=0,
            files_touched=(),
            severity_kind="refactor_or_digest",
            full_suite_passed=True,
            min_oracle_score=eff_min_q,
            verified_timestamp=time.time(),
        )
        pkt_payload: dict[str, Any] = {
            "schema_version": 1,
            "proposal_id": proposal_id,
            "bot_name": bot_spec.name,
            "role": "project_researcher",
            "resolved_mode": verdict.resolved_mode,
            "verdict_sha256": verdict.verdict_sha256,
            "bot_execution_id": exec_id,
            "claim_boundary": "read_only_research_digest",
            "created_at": now_iso,
        }
        if active_sid is not None:
            pkt_payload["sprint_id"] = active_sid
        with locking.AtomicFileLock(Path(os.path.realpath(p_dir)) / ".proposals"):
            digest_dir.mkdir(parents=True, exist_ok=True)
            bundler._atomic_write_text(digest_dir / "summary.md", full_summary)
            locking.atomic_write_json(digest_dir / "judge.json", judge_res.to_dict())
            locking.atomic_write_json(digest_dir / "state-packet.v1.json", pkt_payload)
        stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=None,
            tokens_used=0,
            status="ok",
            proposal_created=True,
            last_proposal_id=proposal_id,
        )
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="ready",
            active_task_id=task_id,
            active_sprint_id=active_sid if active_sid is not None else stop_policy._UNSET,
            stage_note=f"Digest ready: {proposal_id}",
        )
        out = {
            "ok": True,
            "proposal_id": proposal_id,
            "role": "project_researcher",
            "q_score": judge_res.q_score,
            "promoted": judge_res.promoted,
            "dropped_cosmetic": judge_res.dropped_cosmetic,
            "rebase_status": "DIGEST",
            "bundle_path": str(digest_dir),
        }
        print(json.dumps(out, indent=2) if args.json else f"Submitted digest bundle '{proposal_id}' at {digest_dir}")
        return 0

    if not args.worktree:
        raise ValueError("Provide --worktree <path> (or --digest-file <path> for project_researcher).")
    if verdict.role == "project_researcher":
        raise ValueError("Role 'project_researcher' is read-only and must submit via --digest-file.")
    if not actions._is_git_repo(repo) or not actions._has_git_head(repo):
        raise ValueError(f"Repository '{repo}' must be a git repo with an existing commit.")

    wt_real = _resolve_safe_worktree_dir(str(args.worktree), repo, label="--worktree")
    wt_root = Path(os.path.realpath(wt_root_dir))
    try:
        rel_wt = wt_real.relative_to(wt_root)
    except ValueError as exc:
        raise ValueError(f"Worktree '{args.worktree}' must live strictly inside '{wt_root}'.") from exc
    if wt_real == wt_root or len(rel_wt.parts) != 1:
        raise ValueError(f"Worktree '{args.worktree}' must be an immediate directory inside '{wt_root}'.")
    git_ptr = wt_real / ".git"
    if git_ptr.is_symlink() or not git_ptr.is_file():
        raise ValueError(f"Worktree '{args.worktree}' is not a valid git worktree (missing non-symlink .git file).")
    task_id = args.task_id or wt_real.name

    raw_dirty_lines = git_status_porcelain(repo, ignore_bcb_dirs=True).splitlines()
    dirty_lines: list[str] = []
    for ln in raw_dirty_lines:
        if not ln.strip():
            continue
        entry = ln[3:].strip() if len(ln) > 3 else ln.strip()
        parts = [p.strip().strip('"') for p in entry.split(" -> ")]
        if parts and all(p == ".bots" or p.startswith(".bots/") for p in parts):
            continue
        dirty_lines.append(ln)
    if dirty_lines:
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note="Primary repository tree has uncommitted changes.",
        )
        err_out = {"ok": False, "error": "dirty_main_tree", "detail": dirty_lines[:10]}
        print(json.dumps(err_out, indent=2) if args.json else "Error: primary repository tree has uncommitted changes outside .bcb/ and .bots/.", file=sys.stderr)
        return 2

    branch_proc = locking.run_noninteractive_subprocess(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=wt_real,
        timeout=15.0,
    )
    wt_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    if not _SAFE_BOT_BRANCH_RE.match(wt_branch):
        raise ValueError(f"Worktree branch '{wt_branch}' must match bot/<role>/<slug>.")

    main_head, _ = _read_git_head_and_branch(repo)
    mb_proc = locking.run_noninteractive_subprocess(
        ["git", "merge-base", main_head, wt_branch],
        cwd=repo,
        timeout=15.0,
    )
    base_sha = mb_proc.stdout.strip() if mb_proc.returncode == 0 and mb_proc.stdout.strip() else main_head

    uncommitted_paths = _parse_porcelain_relpaths(wt_real)
    all_worktree_changed = list(extract_worktree_changed_files(wt_real, base_sha))
    for p in uncommitted_paths:
        if p not in all_worktree_changed:
            all_worktree_changed.append(p)

    forbidden_changed = _check_paths_allowed(all_worktree_changed, verdict.forbidden_paths)
    symlink_changed = _find_worktree_symlink_paths(wt_real, base_sha, all_worktree_changed)
    if forbidden_changed or symlink_changed:
        bad_paths = forbidden_changed or symlink_changed
        err_code = "forbidden_paths_violation" if forbidden_changed else "symlink_in_worktree_violation"
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note=f"Blocked path in worktree: {bad_paths[0]}",
        )
        err_out = {"ok": False, "error": err_code, "paths": bad_paths}
        print(json.dumps(err_out, indent=2) if args.json else f"Error: blocked path(s): {', '.join(bad_paths)}", file=sys.stderr)
        return 2

    allow_test_edit = bool(verdict.allow_test_edit)
    tests_ok, mutated_tests = oracle.verify_test_immutability(repo, wt_real, allow_test_edit=False)
    if not tests_ok and not allow_test_edit:
        g4_hint = (
            "Existing test files are locked by G4. Add a net-new test file instead, "
            "or if the repository owner explicitly approved migrating existing tests, "
            "re-run with --allow-test-edit (audited in .bcb/audit.jsonl)."
        )
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note=f"G4 test immutability violation: {', '.join(mutated_tests)[:80]}",
        )
        if getattr(args, "cleanup_on_fail", False):
            worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=False)
        err_out = {
            "ok": False,
            "gate": "2A",
            "error": "test_immutability_violation",
            "mutated_tests": list(mutated_tests),
            "recovery_hint": g4_hint,
        }
        print(
            json.dumps(err_out, indent=2)
            if args.json
            else f"Error: G4 test immutability violation: {', '.join(mutated_tests)}\nHint: {g4_hint}",
            file=sys.stderr,
        )
        return 2

    def _audit_allow_test_edit(outcome: str, *, proposal_id: str | None = None) -> None:
        if not allow_test_edit:
            return
        actions._append_audit_event(
            repo,
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "action": "submit_allow_test_edit",
                "outcome": outcome,
                "bot_name": bot_spec.name,
                "task_id": task_id,
                "proposal_id": proposal_id,
                "mutated_tests": list(mutated_tests),
                "detail": "Owner-approved --allow-test-edit override used during bcb submit.",
            },
        )

    # Layer 1 Watchdog: File-Scope Fence (sprint_owned_globs) + Diff Churn Cap
    sp_wt_real: Path | None = None
    if active_sp is not None and active_sp.get("shared_worktree"):
        try:
            sp_wt_real = Path(os.path.realpath(repo / str(active_sp["shared_worktree"])))
        except OSError:
            sp_wt_real = None
    is_sprint_worktree = sp_wt_real is not None and sp_wt_real == wt_real

    scope_allowed_patterns: list[str] = []
    if is_sprint_worktree and active_sp is not None:
        raw_owned = active_sp.get("sprint_owned_globs")
        if isinstance(raw_owned, Mapping):
            for pats in raw_owned.values():
                if isinstance(pats, (list, tuple)):
                    for pat in pats:
                        if isinstance(pat, str) and pat.strip() and pat not in scope_allowed_patterns:
                            scope_allowed_patterns.append(pat)
        for slot in active_sp.get("active_bots") or ():
            if isinstance(slot, Mapping) and isinstance(slot.get("owns"), (list, tuple)):
                for pat in slot["owns"]:
                    if isinstance(pat, str) and pat.strip() and pat not in scope_allowed_patterns:
                        scope_allowed_patterns.append(pat)

    if scope_allowed_patterns:
        exempt_test_files = list(watchdog.discover_net_new_test_files(wt_real, base_sha, all_worktree_changed))
        if allow_test_edit:
            for rel_changed in all_worktree_changed:
                if watchdog.is_test_file_path(rel_changed) and rel_changed not in exempt_test_files:
                    exempt_test_files.append(rel_changed)
        scope_res = watchdog.check_scope_fence(
            all_worktree_changed,
            scope_allowed_patterns,
            department="build",
            allow_new_test_files=True,
            new_test_files=exempt_test_files,
        )
        if not scope_res["ok"]:
            offending = list(scope_res["offending_paths"])
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="idle",
                active_task_id=None,
                stage_note=f"Watchdog scope violation: {', '.join(offending)[:80]}",
            )
            if getattr(args, "cleanup_on_fail", False):
                worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=False)
            err_scope = {
                "ok": False,
                "gate": "watchdog_scope",
                "error": "scope_fence_violation",
                "offending_paths": offending,
                "allowed_patterns": list(scope_res["allowed_patterns"]),
            }
            print(
                json.dumps(err_scope, indent=2)
                if args.json
                else f"Error: Watchdog scope_fence_violation: {', '.join(offending)}",
                file=sys.stderr,
            )
            return 2

    worktree_diff_loc = watchdog.compute_worktree_diff_loc(wt_real, base_sha)
    churn_res = watchdog.check_diff_churn(
        all_worktree_changed,
        worktree_diff_loc,
        max_files=repo_cfg.watchdog.max_changed_files_per_submit,
        max_loc=repo_cfg.watchdog.max_diff_loc_per_submit,
    )
    allow_large_diff = bool(getattr(args, "allow_large_diff", False))
    if not churn_res["ok"] and not allow_large_diff:
        churn_hint = (
            f"Diff exceeds Layer 1 churn cap ({churn_res['files_count']}/{churn_res['max_files']} files, "
            f"{churn_res['diff_loc']}/{churn_res['max_loc']} LOC). Trim scope or re-run with --allow-large-diff (audited)."
        )
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note=f"Watchdog churn cap exceeded ({churn_res['files_count']} files, {churn_res['diff_loc']} LOC)",
        )
        if getattr(args, "cleanup_on_fail", False):
            worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=False)
        err_churn = {
            "ok": False,
            "gate": "watchdog_churn",
            "error": "diff_churn_exceeded",
            "files_count": churn_res["files_count"],
            "diff_loc": churn_res["diff_loc"],
            "max_files": churn_res["max_files"],
            "max_loc": churn_res["max_loc"],
            "recovery_hint": churn_hint,
        }
        print(
            json.dumps(err_churn, indent=2) if args.json else f"Error: {churn_hint}",
            file=sys.stderr,
        )
        return 2

    def _audit_allow_large_diff(outcome: str, *, proposal_id: str | None = None) -> None:
        if not allow_large_diff:
            return
        actions._append_audit_event(
            repo,
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "action": "submit_allow_large_diff",
                "outcome": outcome,
                "bot_name": bot_spec.name,
                "task_id": task_id,
                "proposal_id": proposal_id,
                "files_count": churn_res["files_count"],
                "diff_loc": churn_res["diff_loc"],
                "detail": "Operator-approved --allow-large-diff override used during bcb submit.",
            },
        )

    if uncommitted_paths:
        add_proc = locking.run_noninteractive_subprocess(
            ["git", "-c", "core.hooksPath=/dev/null", "add", "-A"],
            cwd=wt_real,
            timeout=30.0,
        )
        if add_proc.returncode != 0:
            raise ValueError(f"git add failed in worktree: {add_proc.stderr.strip()}")
        short_msg = summary_md.splitlines()[0].lstrip("# ").strip()[:72] or f"update for {bot_spec.name}"
        commit_proc = locking.run_noninteractive_subprocess(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Better Call Bot",
                "-c",
                "user.email=bcb@local",
                "commit",
                "--no-verify",
                "--no-gpg-sign",
                "-m",
                f"fix({bot_spec.name}): {short_msg}",
            ],
            cwd=wt_real,
            timeout=30.0,
        )
        if commit_proc.returncode != 0:
            raise ValueError(f"git commit failed in worktree: {(commit_proc.stderr or commit_proc.stdout).strip()}")

    patch_text = bundler.export_worktree_patch(wt_real, base_sha)
    if not patch_text.strip():
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note="Empty patch; nothing committed to submit",
        )
        err_empty = {"ok": False, "error": "empty_patch", "detail": "No committed diff found between base commit and worktree HEAD."}
        print(
            json.dumps(err_empty, indent=2) if args.json else "Error: no committed diff found between base commit and worktree HEAD.",
            file=sys.stderr,
        )
        return 2

    files_touched = list(extract_worktree_changed_files(wt_real, base_sha))
    forbidden_committed = _check_paths_allowed(files_touched, verdict.forbidden_paths)
    symlink_committed = _find_worktree_symlink_paths(wt_real, base_sha, files_touched)
    if forbidden_committed or symlink_committed:
        bad_committed = forbidden_committed or symlink_committed
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note=f"Blocked path in diff: {bad_committed[0]}",
        )
        err_blk = {
            "ok": False,
            "error": "forbidden_paths_violation" if forbidden_committed else "symlink_in_worktree_violation",
            "paths": bad_committed,
        }
        print(
            json.dumps(err_blk, indent=2) if args.json else f"Error: blocked path(s) in diff: {', '.join(bad_committed)}",
            file=sys.stderr,
        )
        return 2

    # Layer 2 Task Alignment Gate (`decide_action(kind="align")`, fail-open offline)
    skip_alignment = bool(getattr(args, "skip_alignment", False))
    explicit_check_alignment = bool(getattr(args, "check_alignment", False))
    should_check_alignment = (not skip_alignment) and (
        explicit_check_alignment
        or (is_sprint_worktree and repo_cfg.intelligence.decision.enabled)
    )
    alignment_check_record: dict[str, Any] | None = None
    if skip_alignment:
        alignment_check_record = {
            "claim_boundary": "local_fallback",
            "verdict": "ON_TRACK",
            "confidence": 0.0,
            "matches_goal_prob": 1.0,
            "skipped_reason": "skip_alignment_flag",
        }
        actions._append_audit_event(
            repo,
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "action": "submit_skip_alignment",
                "outcome": "bypassed",
                "bot_name": bot_spec.name,
                "task_id": task_id,
                "detail": "Operator-approved --skip-alignment override used during bcb submit.",
            },
        )
    elif should_check_alignment:
        contract_text = ""
        raw_contract_file = getattr(args, "contract_file", None)
        if raw_contract_file:
            contract_text = _read_redacted_contract_file(str(raw_contract_file))
        align_goal = str(
            (active_sp.get("goal") if is_sprint_worktree and active_sp is not None else None)
            or bot_spec.goal
            or ""
        )
        align_diff_stat = watchdog.compute_worktree_diff_stat(wt_real, base_sha, max_bytes=4096)
        align_res = intelligence.decide_action(
            kind="align",
            config=repo_cfg.intelligence.decision,
            prompt=align_goal,
            summary=summary_md,
            files_touched=files_touched,
            diff_stat=align_diff_stat,
            contract=contract_text,
        )
        cb = str(align_res.get("claim_boundary") or "local_fallback")
        dec = dict(align_res.get("decision") or {})
        verdict_str = str(dec.get("verdict") or "ON_TRACK").strip().upper()
        conf_val = float(dec.get("confidence") or 0.0)
        matches_prob = float(dec.get("matches_goal_prob") if dec.get("matches_goal_prob") is not None else 1.0)
        min_conf = float(repo_cfg.watchdog.alignment_min_confidence)
        if cb != "local_fallback" and verdict_str in ("SCOPE_DRIFT", "INCOMPLETE") and conf_val >= min_conf:
            align_hint = (
                f"Layer 2 Alignment Gate flagged '{verdict_str}' (confidence={conf_val:.2f} >= {min_conf:.2f}). "
                "Align changes with the sprint/task goal or re-run with --skip-alignment if intentional (audited)."
            )
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="idle",
                active_task_id=None,
                stage_note=f"Alignment rejected ({verdict_str}, conf={conf_val:.2f})",
            )
            err_align = {
                "ok": False,
                "gate": "alignment",
                "error": "task_alignment_rejected",
                "verdict": verdict_str,
                "confidence": conf_val,
                "matches_goal_prob": matches_prob,
                "claim_boundary": cb,
                "preserved_worktree": True,
                "worktree_path": str(wt_real),
                "branch_name": wt_branch,
                "recovery_hint": align_hint,
            }
            print(
                json.dumps(err_align, indent=2) if args.json else f"Error: {align_hint}",
                file=sys.stderr,
            )
            return 3
        advisory_downgraded = cb != "local_fallback" and verdict_str in ("SCOPE_DRIFT", "INCOMPLETE") and conf_val < min_conf
        alignment_check_record = {
            "claim_boundary": cb,
            "verdict": "ON_TRACK" if advisory_downgraded else verdict_str,
            "confidence": conf_val,
            "matches_goal_prob": matches_prob,
            "skipped_reason": align_res.get("fallback_reason") if cb == "local_fallback" else None,
        }
        if advisory_downgraded:
            alignment_check_record["advisory_verdict"] = verdict_str

    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="running_tests",
        active_task_id=task_id,
        stage_note=f"Running Gate 2A ({' '.join(repo_cfg.test_command)})...",
    )
    reg_tests = [str(r).strip() for r in (args.regression_test or []) if str(r).strip()]
    oracle_res = oracle.run_oracle(
        wt_real,
        repo_cfg.test_command,
        patch_text=patch_text,
        summary_text=summary_md,
        lint_command=repo_cfg.lint_command or None,
        base_sha=base_sha,
        base_worktree_for_r2g=repo if reg_tests else None,
        regression_tests=reg_tests or None,
        base_root_for_immutability=repo,
        allow_test_edit=allow_test_edit,
    )
    if not oracle_res.passed:
        raw_fail_sig = oracle_res.error_class or "|".join(oracle_res.failure_reasons) or "oracle_failed"
        fail_sig = stop_policy.compute_failure_signature(raw_fail_sig)
        post_ledger = stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=base_sha,
            tokens_used=0,
            status="oracle_failed",
            proposal_created=False,
            failure_sig=fail_sig,
        )
        bot_entry_after = post_ledger.get("bots", {}).get(bot_key, {})
        now_stuck = str(bot_entry_after.get("status") or "").upper() == "STUCK"
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="stuck" if now_stuck else "idle",
            active_task_id=None,
            stage_note=f"Gate 2A failed: {', '.join(oracle_res.failure_reasons)[:80]}",
        )
        if getattr(args, "cleanup_on_fail", False):
            worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=False)
        _audit_allow_test_edit("oracle_failed")
        _audit_allow_large_diff("oracle_failed")
        err_payload = {"ok": False, "gate": "2A", "oracle": oracle_res.to_dict()}
        print(json.dumps(err_payload, indent=2) if args.json else f"Gate 2A failed: {', '.join(oracle_res.failure_reasons)}", file=sys.stderr)
        return 2

    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="scoring",
        active_task_id=task_id,
        stage_note="Scoring diff with Gate 2B judge...",
    )
    blast_loc = bug_hunter._count_patch_loc(patch_text)
    effective_min_oracle = max(bot_spec.gate_thresholds.min_oracle_score, repo_cfg.min_oracle_score)
    judge_res = judge.score_proposal(
        proposal_id=task_id,
        role=verdict.role,
        s_test=oracle_res.s_test,
        patch_text=patch_text,
        blast_radius_loc=blast_loc,
        files_touched=files_touched,
        severity_kind=severity_kind,
        red_to_green_verified=oracle_res.red_to_green_verified,
        full_suite_passed=True,
        min_oracle_score=effective_min_oracle,
        verified_timestamp=time.time(),
    )
    if not judge_res.promoted:
        keep_on_q = bool(getattr(args, "keep_worktree_on_quarantine", False))
        recovery_hint = (
            "Pass --regression-test <path> for Red-to-Green S_strength=1.0 or trim files_touched <= 4."
        )
        stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=base_sha,
            tokens_used=0,
            status="skipped_guard",
            proposal_created=False,
        )
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="idle",
            active_task_id=None,
            stage_note=f"Gate 2B dropped (Q={judge_res.q_score:.2f})",
        )
        if not keep_on_q:
            worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=False)
        _audit_allow_test_edit("quarantined")
        _audit_allow_large_diff("quarantined")
        err_payload: dict[str, Any] = {
            "ok": False,
            "gate": "2B",
            "judge": judge_res.to_dict(),
            "preserved_worktree": keep_on_q,
            "recovery_hint": recovery_hint,
        }
        if keep_on_q:
            err_payload["worktree_path"] = str(wt_real)
            err_payload["branch_name"] = wt_branch
        if args.json:
            print(json.dumps(err_payload, indent=2), file=sys.stderr)
        else:
            preserved_msg = f" Preserved worktree: {wt_real} ({wt_branch})." if keep_on_q else ""
            print(
                f"Gate 2B dropped proposal: {judge_res.rationale} ({recovery_hint}){preserved_msg}",
                file=sys.stderr,
            )
        return 3

    slug_suffix = uuid.uuid4().hex[:8]
    proposal_id = bundler._validate_bundle_id(f"{bot_spec.name}-{slug_suffix}", label="proposal_id")
    judge_res = replace(judge_res, proposal_id=proposal_id)
    bundle_dir = bundler.write_proposal_bundle(
        p_dir,
        proposal_id=proposal_id,
        verdict=verdict,
        base_sha=base_sha,
        branch_name=wt_branch,
        patch_text=patch_text,
        oracle_result=oracle_res,
        judge_result=judge_res,
        summary_md=summary_md,
        bot_execution_id=exec_id,
        rebase_status="UNKNOWN",
        alignment_check=alignment_check_record,
    )
    conflict_map = worktree.tag_proposal_conflicts(repo, p_dir)
    rebase_status = conflict_map.get(proposal_id, "UNKNOWN")
    stop_policy.record_ledger_run(
        ledger_path,
        bot_key,
        trigger_hash=base_sha,
        tokens_used=0,
        status="ok",
        proposal_created=True,
        last_proposal_id=proposal_id,
    )
    stop_policy.record_bot_stage(
        ledger_path,
        bot_key,
        stage="ready",
        active_task_id=task_id,
        active_sprint_id=active_sid if active_sid is not None else stop_policy._UNSET,
        stage_note=f"Ready: {proposal_id} (Q={judge_res.q_score:.2f})",
    )
    worktree.teardown_worktree(repo, wt_real, state_dir=bcb_dir, branch_name=wt_branch, keep_branch=True)
    _audit_allow_test_edit("bundled", proposal_id=proposal_id)
    _audit_allow_large_diff("bundled", proposal_id=proposal_id)

    result: dict[str, Any] = {
        "ok": True,
        "proposal_id": proposal_id,
        "bot_key": bot_key,
        "q_score": judge_res.q_score,
        "s_test": oracle_res.s_test,
        "passed_count": oracle_res.passed_count,
        "red_to_green_verified": oracle_res.red_to_green_verified,
        "rebase_status": rebase_status,
        "bundle_path": str(bundle_dir),
    }
    if alignment_check_record is not None:
        result["alignment_check"] = alignment_check_record
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Submitted bundle '{proposal_id}' (Q={judge_res.q_score:.2f}, "
            f"tests={oracle_res.passed_count}, rebase={rebase_status}) at {bundle_dir}"
        )
    return 0


def _terminal_stage(worker_status: str, escalated_status: str | None) -> str:
    if escalated_status == "STUCK" or worker_status == "STUCK":
        return "stuck"
    if worker_status == "bundled":
        return "ready"
    return "idle"


def _dispatch_worker(
    repo: Path,
    bcb_dir: Path,
    p_dir: Path,
    bot_spec: BotSpec,
    verdict: ActionVerdict,
    repo_cfg: RepoConfig,
    *,
    task: dispatcher.AddressedTask | None = None,
    task_messages: Sequence[Mapping[str, str]] | None = None,
    target_files: Sequence[str] = (),
    notes_override: str | None = None,
    stage_fn: Callable[[str], None] | None = None,
    ledger_out: dict[str, Any] | None = None,
    model_tier_override: str | None = None,
) -> tuple[str, str | None, str, int]:
    """Execute the resolved worker role and return `(status, proposal_id, detail, tokens_used)`."""
    effective_spec = replace(bot_spec, goal=task.goal) if task is not None else bot_spec
    effective_min_oracle = max(
        effective_spec.gate_thresholds.min_oracle_score,
        repo_cfg.min_oracle_score,
    )
    if effective_min_oracle != effective_spec.gate_thresholds.min_oracle_score:
        effective_spec = replace(
            effective_spec,
            gate_thresholds=replace(effective_spec.gate_thresholds, min_oracle_score=effective_min_oracle),
        )
    task_id = task.task_id if task is not None else None
    if notes_override is not None:
        research_notes = notes_override
    elif task is not None:
        research_notes = f"Task ID: {task.task_id}\n\n{task.body}"
    else:
        research_notes = ""

    if effective_spec.role == "project_researcher":
        res = run_project_researcher(
            repo,
            bcb_dir,
            p_dir,
            effective_spec,
            verdict,
            notes=research_notes,
            task_id=task_id,
        )
        return res.status, res.proposal_id, res.detail, 0

    if verdict.resolved_mode == "semi":
        if effective_spec.role == "bug_hunter":
            res = run_bug_hunter(repo, bcb_dir, p_dir, effective_spec, verdict, task_id=task_id)
        elif effective_spec.role == "security_hunter":
            res = run_security_hunter(repo, bcb_dir, p_dir, effective_spec, verdict, task_id=task_id)
        elif effective_spec.role == "recursive_improver":
            res = run_recursive_improver(repo, bcb_dir, p_dir, effective_spec, verdict, task_id=task_id)
        else:
            res = run_project_researcher(
                repo,
                bcb_dir,
                p_dir,
                effective_spec,
                verdict,
                notes=research_notes,
                task_id=task_id,
            )
        return res.status, res.proposal_id, res.detail, 0

    if target_files:
        verify_verdict_alignment(verdict, target_paths=target_files, repo_root=repo)

    # mode: auto code-editing worker invokes bounded LLM bridge per attempt inside worktree retries
    if task_messages is not None:
        base_messages = [{"role": str(m["role"]), "content": str(m["content"])} for m in task_messages]
    elif task is not None:
        base_messages = dispatcher.build_task_messages(bot_spec, task)
    else:
        user_parts = [f"Goal: {bot_spec.goal}"]
        if target_files:
            user_parts.append(f"Target files: {', '.join(target_files)}")
        if notes_override:
            user_parts.append(notes_override)
        base_messages = [
            {"role": "system", "content": bot_spec.instructions or bot_spec.goal},
            {"role": "user", "content": "\n".join(user_parts)},
        ]
    usage_tracker: dict[str, Any] = {
        "tokens_used": 0,
        "cost_usd": 0.0,
        "started_monotonic": time.monotonic(),
    }
    if ledger_out is not None:
        ledger_out.clear()
        ledger_out.update(usage_tracker)
    allowed_targets_norm = {
        _strip_dot_slash_rel(t) for t in target_files if t.strip()
    }

    def _apply_llm_patch(handle: worktree.WorktreeHandle, attempt: int = 0) -> str:
        pre_guard = stop_policy.check_in_run_guards(
            retry_count=attempt,
            turn_count=attempt + 1,
            tokens_used=int(usage_tracker["tokens_used"]),
            cost_usd=float(usage_tracker["cost_usd"]),
            elapsed_seconds=max(0.0, time.monotonic() - float(usage_tracker["started_monotonic"])),
            limits=effective_spec.resource_limits,
        )
        if not pre_guard.allowed:
            raise RuntimeError(f"In-run stop policy triggered: {pre_guard.reason}")
        attempt_messages = list(base_messages)
        if attempt > 0:
            attempt_messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Previous attempt #{attempt} did not pass verification. "
                        "Produce a minimal corrected unified diff against base HEAD."
                    ),
                }
            )
        llm_kwargs: dict[str, Any] = {}
        try:
            sig_params = inspect.signature(invoke_llm).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            if has_varkw or "spent_cost_usd" in sig_params:
                llm_kwargs["spent_cost_usd"] = float(usage_tracker["cost_usd"])
            if has_varkw or "repo_config" in sig_params:
                llm_kwargs["repo_config"] = repo_cfg
            if model_tier_override is not None and (has_varkw or "model_tier_override" in sig_params):
                llm_kwargs["model_tier_override"] = model_tier_override
        except (TypeError, ValueError):
            llm_kwargs = {}
        llm_resp = invoke_llm(verdict, effective_spec, attempt_messages, **llm_kwargs)
        usage_tracker["tokens_used"] = int(usage_tracker["tokens_used"]) + int(llm_resp.total_tokens)
        usage_tracker["cost_usd"] = round(
            float(usage_tracker["cost_usd"]) + float(llm_resp.estimated_cost_usd),
            6,
        )
        if ledger_out is not None:
            ledger_out["tokens_used"] = usage_tracker["tokens_used"]
            ledger_out["cost_usd"] = usage_tracker["cost_usd"]
        post_guard = stop_policy.check_in_run_guards(
            retry_count=attempt,
            turn_count=attempt + 1,
            tokens_used=int(usage_tracker["tokens_used"]),
            cost_usd=float(usage_tracker["cost_usd"]),
            elapsed_seconds=max(0.0, time.monotonic() - float(usage_tracker["started_monotonic"])),
            limits=effective_spec.resource_limits,
        )
        if not post_guard.allowed:
            raise RuntimeError(f"In-run stop policy triggered: {post_guard.reason}")
        # Apply unified diff if model returned one; otherwise summarize observation.
        content = llm_resp.content.strip()
        if content.startswith(("--- ", "diff --git ")):
            proc = locking.run_noninteractive_subprocess(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=handle.path,
                input=content + "\n",
                timeout=30.0,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git apply failed: {(proc.stderr or proc.stdout).strip()}")
            if allowed_targets_norm:
                touched_now = extract_worktree_changed_files(handle.path, handle.base_sha)
                out_of_scope = [
                    p
                    for p in touched_now
                    if _strip_dot_slash_rel(p) not in allowed_targets_norm
                ]
                if out_of_scope:
                    raise RuntimeError(
                        f"Patch touched files outside task target_files: {', '.join(out_of_scope)}"
                    )
        if stage_fn is not None:
            stage_fn("running_tests")
        return content[:500] or f"Executed {effective_spec.role}."

    if effective_spec.role == "bug_hunter":
        res = run_bug_hunter(
            repo,
            bcb_dir,
            p_dir,
            effective_spec,
            verdict,
            task_id=task_id,
            candidate_fn=_apply_llm_patch,
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    elif effective_spec.role == "security_hunter":
        res = run_security_hunter(
            repo,
            bcb_dir,
            p_dir,
            effective_spec,
            verdict,
            task_id=task_id,
            candidate_fn=_apply_llm_patch,
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    elif effective_spec.role == "recursive_improver":
        res = run_recursive_improver(
            repo,
            bcb_dir,
            p_dir,
            effective_spec,
            verdict,
            task_id=task_id,
            candidate_fn=lambda h: _apply_llm_patch(h, 0),
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    else:
        res = run_project_researcher(
            repo,
            bcb_dir,
            p_dir,
            effective_spec,
            verdict,
            notes=research_notes,
            task_id=task_id,
        )
    return res.status, res.proposal_id, res.detail, int(usage_tracker["tokens_used"])


def _read_git_head_and_branch(repo: Path) -> tuple[str, str]:
    head_proc = locking.run_noninteractive_subprocess(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        timeout=15.0,
    )
    branch_proc = locking.run_noninteractive_subprocess(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        timeout=15.0,
    )
    commit_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else "NO_HEAD"
    branch_name = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "main"
    return commit_sha, branch_name


def _read_bundle_metrics(
    p_dir: Path,
    proposal_id: str | None,
    *,
    min_q_score: float = 0.75,
) -> tuple[float | None, str | None, bool]:
    """Return `(q_score, rebase_status, eligible_for_ci_draft_pr)` for a proposal bundle."""
    if not proposal_id:
        return None, None, False
    bundle_dir = p_dir / proposal_id
    if not bundle_dir.is_dir() or bundle_dir.is_symlink():
        return None, None, False
    q_score: float | None = None
    rebase_status: str | None = None
    s_test = 0
    promoted = False
    packet_path = bundle_dir / "state-packet.v1.json"
    judge_path = bundle_dir / "judge.json"
    oracle_path = bundle_dir / "oracle.json"
    if packet_path.is_file():
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        if isinstance(packet, dict):
            raw_rb = packet.get("rebase_status")
            rebase_status = str(raw_rb) if raw_rb is not None else None
    if judge_path.is_file():
        judge_data = json.loads(judge_path.read_text(encoding="utf-8"))
        if isinstance(judge_data, dict):
            if isinstance(judge_data.get("q_score"), (int, float)) and not isinstance(judge_data["q_score"], bool):
                q_score = float(judge_data["q_score"])
            promoted = judge_data.get("promoted") is True and judge_data.get("quarantined") is not True
    if oracle_path.is_file():
        oracle_data = json.loads(oracle_path.read_text(encoding="utf-8"))
        if isinstance(oracle_data, dict) and type(oracle_data.get("s_test")) is int:
            s_test = oracle_data["s_test"]
    eligible = bool(promoted and s_test == 1 and q_score is not None and q_score >= min_q_score)
    return q_score, rebase_status, eligible


def _maybe_open_ci_draft_pr(
    repo: Path,
    p_dir: Path,
    proposal_id: str | None,
    verdict: ActionVerdict,
    worker_status: str,
    *,
    force_draft_pr: bool = False,
    min_q_score: float = 0.75,
) -> dict[str, Any] | None:
    if not force_draft_pr and os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    if verdict.resolved_mode != "auto" or worker_status != "bundled" or not proposal_id:
        return None
    _q_score, _rebase_status, eligible = _read_bundle_metrics(
        p_dir, proposal_id, min_q_score=min_q_score
    )
    if not eligible:
        return None
    outcome, target_ref, detail = actions.create_draft_pr_or_fallback(repo, p_dir, proposal_id)
    return {"outcome": outcome, "target": target_ref, "detail": detail}


def _select_repo_target(
    adapter: Any,
    repo: Path,
    *,
    hub_dir: Path | None = None,
) -> WorkspaceTarget:
    targets = adapter.discover_workspaces()
    repo_real = Path(os.path.realpath(repo))
    for t in targets:
        if Path(os.path.realpath(t.repo_path)) == repo_real:
            return t
    local_eco_fn = getattr(adapter, "_discover_from_local_ecosystem_json", None)
    if callable(local_eco_fn):
        local_targets = local_eco_fn()
        for t in local_targets:
            if Path(os.path.realpath(t.repo_path)) == repo_real:
                return t
    return WorkspaceTarget(
        slug=derive_repo_slug(repo_real.name),
        display_name=repo_real.name or "workspace",
        tag="BCB",
        repo_path=repo_real,
        hub_dir=hub_dir,
    )


def _cmd_run_from_inbox(args: argparse.Namespace, repo: Path) -> int:
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    ledger_path = bcb_dir / "bot-ledger.json"
    repo_cfg = load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    adapter_mode = _resolve_cli_adapter_mode(args)

    hub_dir_path: Path | None = None
    if getattr(args, "hub_dir", None) is not None:
        raw_hub = str(args.hub_dir).strip()
        if not raw_hub:
            err_msg = "Error: --hub-dir must not be empty."
            print(json.dumps({"ok": False, "error": "invalid_hub_dir", "detail": err_msg}) if getattr(args, "json", False) else err_msg, file=sys.stderr)
            return 1
        hub_dir_path = actions.resolve_safe_repo_path(raw_hub)
        if not hub_dir_path.is_dir():
            print(f"Error: hub directory not found at {hub_dir_path}", file=sys.stderr)
            return 1

    if hub_dir_path is not None and adapter_mode != "standalone":
        adapter: Any = resolve_adapter(repo, mode=adapter_mode)
        if adapter.name == "standalone":
            adapter = GoogleEcosystemAdapter(repo, hub_dir=hub_dir_path)
    else:
        adapter = resolve_adapter(repo, mode=adapter_mode)

    target = _select_repo_target(adapter, repo, hub_dir=hub_dir_path)
    if adapter.name == "standalone":
        inbox_dir = adapter.resolve_inbox_dir(target)
        active_hub_base: Path | None = None
    else:
        inbox_dir = adapter.resolve_inbox_dir(target, hub_root=hub_dir_path)
        active_hub_base = hub_dir_path or target.hub_dir or getattr(adapter, "hub_dir", None)
        if active_hub_base is not None and not active_hub_base.is_dir():
            active_hub_base = None

    hub_git_root = (
        active_hub_base
        if (active_hub_base is not None and (active_hub_base / ".git").exists())
        else None
    )

    ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )
    ledger_bots = ledger.get("bots") if isinstance(ledger, dict) else {}
    if not isinstance(ledger_bots, dict):
        ledger_bots = {}

    # Evaluate ActionVerdict strictly from .bots/*.md + config BEFORE scanning/validating inbox tasks.
    bot_verdicts: dict[str, tuple[BotSpec, ActionVerdict]] = {}
    manifest_errors: list[dict[str, Any]] = []
    if args.all:
        if bots_dir.is_dir() and not bots_dir.is_symlink():
            for md in sorted(bots_dir.glob("*.md")):
                try:
                    spec = load_bot_spec(md, bots_dir)
                except (BotSpecError, OSError) as exc:
                    manifest_errors.append(
                        {
                            "filename": md.name,
                            "dispatched": False,
                            "blocked_by": "invalid_manifest",
                            "error": str(exc),
                        }
                    )
                    continue
                if not spec.enabled:
                    continue
                bot_key = _resolve_ide_bot_key(repo, bcb_dir, spec.name)
                led_entry = ledger_bots.get(bot_key)
                if isinstance(led_entry, dict) and led_entry.get("enabled") is False:
                    continue
                verdict = _enforce_baseline_forbidden_paths(
                    evaluate_action_verdict(
                        spec,
                        cli_mode=args.mode,
                        repo_config=repo_cfg,
                        allow_test_edit=args.allow_test_edit,
                    )
                )
                bot_verdicts[spec.name] = (spec, verdict)
                if md.stem != spec.name and md.stem not in bot_verdicts:
                    bot_verdicts[md.stem] = (spec, verdict)
    else:
        assert args.bot is not None
        bot_name = args.bot.strip()
        if not BOT_NAME_RE.match(bot_name):
            print(f"Error: invalid bot name '{args.bot}'.", file=sys.stderr)
            return 1
        spec_path = _resolve_bot_manifest_path(bots_dir, bot_name)
        if spec_path is None:
            print(f"Error: bot manifest not found at {bots_dir / f'{bot_name}.md'}", file=sys.stderr)
            return 1
        spec = load_bot_spec(spec_path, bots_dir)
        verdict = _enforce_baseline_forbidden_paths(
            evaluate_action_verdict(
                spec,
                cli_mode=args.mode,
                repo_config=repo_cfg,
                allow_test_edit=args.allow_test_edit,
            )
        )
        bot_verdicts[spec.name] = (spec, verdict)
        if bot_name != spec.name:
            bot_verdicts[bot_name] = (spec, verdict)
        if spec_path.stem != spec.name and spec_path.stem not in bot_verdicts:
            bot_verdicts[spec_path.stem] = (spec, verdict)

    invalid_tasks: list[dict[str, str]] = []
    tasks = dispatcher.discover_inbox_tasks(
        inbox_dir,
        target_bot=None if args.all else args.bot.strip(),
        claim_mode=args.claim_mode,
        ledger=ledger,
        invalid_tasks=invalid_tasks,
    )
    if args.all:
        tasks = [t for t in tasks if t.target_bot in bot_verdicts]

    commit_sha, branch_name = _read_git_head_and_branch(repo)
    max_tasks = int(args.max_tasks)
    results: list[dict[str, Any]] = [
        *manifest_errors,
        *(
            {
                "filename": inv["filename"],
                "dispatched": False,
                "blocked_by": "invalid_task",
                "error": inv["error"],
            }
            for inv in invalid_tasks
        ),
    ]
    processed = 0
    had_fatal_error = bool(invalid_tasks or manifest_errors)

    for task in tasks:
        if processed >= max_tasks:
            break
        bot_spec, verdict = bot_verdicts[task.target_bot]
        try:
            dispatcher.validate_task_against_verdict(task, verdict, repo)
        except (dispatcher.TaskValidationError, ActionVerdictError, LintError) as exc:
            results.append(
                {
                    "task_id": task.task_id,
                    "bot": bot_spec.name,
                    "dispatched": False,
                    "blocked_by": "task_validation",
                    "error": str(exc),
                }
            )
            had_fatal_error = True
            continue

        try:
            bot_lock_ctx = (
                locking.AtomicFileLock(bcb_dir / f".bot-{bot_spec.name}", timeout_seconds=0.25)
                if not args.dry_run
                else None
            )
            if bot_lock_ctx is not None:
                bot_lock_ctx.acquire()
        except locking.LockTimeoutError:
            results.append(
                {
                    "task_id": task.task_id,
                    "bot": bot_spec.name,
                    "dispatched": False,
                    "blocked_by": "bot_locked",
                    "reason": f"Another '{bot_spec.name}' execution is already in progress.",
                }
            )
            continue

        try:
            curr_ledger = (
                locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
                if ledger_path.exists()
                else {"version": 1, "bots": {}}
            )
            bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_spec.name)
            pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, curr_ledger)
            trigger_hash = dispatcher.compute_task_trigger_hash(
                branch_name, commit_sha, task, bot_spec.manifest_sha256
            )
            sig_for_gate1 = args.signal or task.signal
            gate1 = dispatch.evaluate_gate1(
                bot_key=bot_key,
                role=bot_spec.role,
                ledger=curr_ledger,
                trigger_hash=trigger_hash,
                signal_type=sig_for_gate1,
                changed_files=task.target_files,
                default_tier=bot_spec.model_tier,
            )

            if not pre_dec.allowed:
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "dispatched": False,
                        "blocked_by": "pre_run_guard",
                        "reason": pre_dec.reason,
                    }
                )
                if not args.all or pre_dec.status == "STUCK":
                    had_fatal_error = True
                continue

            if not gate1.should_wake:
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "dispatched": False,
                        "blocked_by": "gate1",
                        "reason": gate1.reason,
                    }
                )
                continue

            if args.dry_run:
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "resolved_mode": verdict.resolved_mode,
                        "verdict_sha256": verdict.verdict_sha256,
                        "dry_run": True,
                        "dispatched": False,
                        "target_files": list(task.target_files),
                    }
                )
                processed += 1
                continue

            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="pulling_inbox",
                active_task_id=task.task_id,
            )
            try:
                claim_res = dispatcher.claim_inbox_task_atomic(
                    task,
                    inbox_dir,
                    ledger_path=ledger_path,
                    hub_git_root=hub_git_root,
                )
            except (dispatcher.TaskValidationError, ActionVerdictError, LintError) as exc:
                stop_policy.record_bot_stage(ledger_path, bot_key, stage="idle", active_task_id=None)
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "claimed": False,
                        "dispatched": False,
                        "blocked_by": "claim_validation",
                        "error": str(exc),
                    }
                )
                had_fatal_error = True
                continue
            if not claim_res.won:
                stop_policy.record_bot_stage(ledger_path, bot_key, stage="idle", active_task_id=None)
                is_benign_race = claim_res.reason.startswith("already_claimed")
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "claimed": False,
                        "reason": claim_res.reason,
                        "dispatched": False,
                        "cas_retries": claim_res.cas_retries,
                    }
                )
                if not is_benign_race:
                    had_fatal_error = True
                    break
                continue

            processed += 1
            assert claim_res.archived_path is not None
            task_messages = dispatcher.build_task_messages(bot_spec, task)

            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="worktree",
                active_task_id=task.task_id,
            )
            usage_box: dict[str, Any] = {}
            try:
                worker_status, prop_id, detail, tokens_used = _dispatch_worker(
                    repo,
                    bcb_dir,
                    p_dir,
                    bot_spec,
                    verdict,
                    repo_cfg,
                    task=task,
                    task_messages=task_messages,
                    target_files=task.target_files,
                    stage_fn=lambda st: stop_policy.record_bot_stage(
                        ledger_path, bot_key, stage=st, active_task_id=task.task_id
                    ),
                    ledger_out=usage_box,
                    model_tier_override=gate1.model_tier,
                )
            except (LLMBridgeError, RuntimeError, OSError, ValueError) as exc:
                sig = stop_policy.compute_failure_signature(str(exc))
                updated_ledger = stop_policy.record_ledger_run(
                    ledger_path,
                    bot_key,
                    trigger_hash=gate1.trigger_hash,
                    tokens_used=int(usage_box.get("tokens_used", 0)),
                    status="error",
                    failure_sig=sig,
                )
                escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
                stop_policy.record_bot_stage(
                    ledger_path,
                    bot_key,
                    stage="stuck" if escalated_status == "STUCK" else "idle",
                    active_task_id=None,
                )
                err_receipt_status: Literal["completed", "quarantined", "stuck"] = (
                    "stuck" if escalated_status == "STUCK" else "quarantined"
                )
                err_worker_status = "STUCK" if escalated_status == "STUCK" else "error"
                dispatcher.complete_claimed_task(
                    claim_res.archived_path,
                    status=err_receipt_status,
                    worker_status=err_worker_status,
                    proposal_id=None,
                    execution_id=claim_res.execution_id,
                )
                if adapter.name == "ecosystem" and active_hub_base is not None:
                    try:
                        adapter.refresh_snapshot(
                            target,
                            git_sha=commit_sha,
                            task_id=task.task_id,
                            bot_name=bot_spec.name,
                            worker_status=err_worker_status,
                            proposal_id=None,
                            execution_id=claim_res.execution_id,
                            hub_root=active_hub_base,
                            archived_receipt_path=claim_res.archived_path,
                        )
                    except (RuntimeError, OSError, ValueError):
                        pass
                results.append(
                    {
                        "task_id": task.task_id,
                        "bot": bot_spec.name,
                        "claimed": True,
                        "execution_id": claim_res.execution_id,
                        "dispatched": True,
                        "worker_status": err_worker_status,
                        "detail": str(exc),
                    }
                )
                had_fatal_error = True
                continue

            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="scoring",
                active_task_id=task.task_id,
            )
            ledger_status = "ok" if worker_status in ("bundled", "draft_staged", "dropped_cosmetic") else worker_status
            fail_sig = None if ledger_status == "ok" else stop_policy.compute_failure_signature(detail)
            updated_ledger = stop_policy.record_ledger_run(
                ledger_path,
                bot_key,
                trigger_hash=gate1.trigger_hash,
                tokens_used=tokens_used,
                status=ledger_status,
                proposal_created=(worker_status == "bundled"),
                last_proposal_id=prop_id,
                failure_sig=fail_sig,
            )
            escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
            final_stage = _terminal_stage(worker_status, escalated_status)
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage=final_stage,
                active_task_id=(prop_id or task.task_id) if final_stage == "ready" else None,
            )

            receipt_status: Literal["completed", "quarantined", "stuck"] = (
                "stuck"
                if (worker_status == "STUCK" or escalated_status == "STUCK")
                else ("quarantined" if worker_status in ("quarantined", "error") else "completed")
            )
            dispatcher.complete_claimed_task(
                claim_res.archived_path,
                status=receipt_status,
                worker_status=worker_status,
                proposal_id=prop_id,
                execution_id=claim_res.execution_id,
            )

            eff_min_q = max(bot_spec.gate_thresholds.min_oracle_score, repo_cfg.min_oracle_score)
            q_score, rebase_status, _eligible = _read_bundle_metrics(
                p_dir, prop_id, min_q_score=eff_min_q
            )
            snapshot_path: Path | None = None
            snapshot_error: str | None = None
            if adapter.name == "ecosystem" and active_hub_base is not None:
                try:
                    snapshot_path = adapter.refresh_snapshot(
                        target,
                        git_sha=commit_sha,
                        task_id=task.task_id,
                        bot_name=bot_spec.name,
                        worker_status=worker_status,
                        proposal_id=prop_id,
                        q_score=q_score,
                        rebase_status=rebase_status,
                        execution_id=claim_res.execution_id,
                        hub_root=active_hub_base,
                        archived_receipt_path=claim_res.archived_path,
                    )
                except (RuntimeError, OSError, ValueError) as exc:
                    snapshot_error = str(exc)
                    had_fatal_error = True

            draft_pr = _maybe_open_ci_draft_pr(
                repo, p_dir, prop_id, verdict, worker_status, min_q_score=eff_min_q
            )

            item: dict[str, Any] = {
                "task_id": task.task_id,
                "bot": bot_spec.name,
                "role": bot_spec.role,
                "resolved_mode": verdict.resolved_mode,
                "verdict_sha256": verdict.verdict_sha256,
                "claimed": True,
                "execution_id": claim_res.execution_id,
                "archived_path": str(claim_res.archived_path),
                "dispatched": True,
                "worker_status": worker_status,
                "proposal_id": prop_id,
                "detail": detail,
            }
            if snapshot_path is not None:
                item["snapshot_path"] = str(snapshot_path)
            if snapshot_error is not None:
                item["snapshot_error"] = snapshot_error
            if draft_pr is not None:
                item["draft_pr"] = draft_pr
            results.append(item)
            if ledger_status != "ok":
                had_fatal_error = True
        finally:
            if bot_lock_ctx is not None:
                bot_lock_ctx.release()

    output = {
        "mode": "from_inbox",
        "adapter": adapter.name,
        "inbox_dir": str(inbox_dir),
        "tasks_discovered": len(tasks),
        "tasks_processed": processed,
        "invalid_tasks": invalid_tasks,
        "results": results,
    }
    print(json.dumps(output, indent=2))
    return 1 if had_fatal_error else 0


def _cmd_run_from_github_event(args: argparse.Namespace, repo: Path) -> int:
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    ledger_path = bcb_dir / "bot-ledger.json"
    repo_cfg = load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))

    default_bot: str | None = None
    if args.bot is not None:
        default_bot = args.bot.strip()
        if not BOT_NAME_RE.match(default_bot):
            print(f"Error: invalid bot name '{args.bot}'.", file=sys.stderr)
            return 1

    raw_ev_name = getattr(args, "event_name", None)
    if raw_ev_name is not None:
        event_name: str | None = raw_ev_name
    else:
        event_name = (os.environ.get("GITHUB_EVENT_NAME") or "").strip() or None
    event_path = Path(args.from_github_event)
    verified_env = (os.environ.get("BCB_VERIFIED_EVENT_PATH") or "").strip()
    orig_env = (os.environ.get("GITHUB_EVENT_PATH") or "").strip()
    if verified_env and orig_env and str(args.from_github_event) == orig_env:
        verified_candidate = Path(verified_env)
        if verified_candidate.is_symlink():
            print(f"Error: BCB_VERIFIED_EVENT_PATH '{verified_candidate}' must not be a symlink.", file=sys.stderr)
            return 1
        event_path = verified_candidate
    trigger_event = github_trigger.parse_and_authorize_github_event(
        event_path,
        event_name=event_name,
        default_bot=default_bot,
        allow_member=repo_cfg.github_allow_member,
    )
    if trigger_event is None:
        print(
            json.dumps(
                {
                    "mode": "from_github_event",
                    "adapter": adapter.name,
                    "dispatched": False,
                    "reason": "ignored_non_command",
                },
                indent=2,
            )
        )
        return 0

    spec_path = _resolve_bot_manifest_path(bots_dir, trigger_event.target_bot)
    if spec_path is None:
        print(f"Error: bot manifest not found at {bots_dir / f'{trigger_event.target_bot}.md'}", file=sys.stderr)
        return 1

    bot_spec = load_bot_spec(spec_path, bots_dir)
    verdict = _enforce_baseline_forbidden_paths(
        evaluate_action_verdict(
            bot_spec,
            cli_mode=args.mode,
            repo_config=repo_cfg,
            allow_test_edit=args.allow_test_edit,
        )
    )
    verdict = github_trigger.enforce_trigger_verdict_paths(verdict)

    bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_spec.name)
    commit_sha, branch_name = _read_git_head_and_branch(repo)
    sig_val = args.signal or trigger_event.signal
    trigger_hash = github_trigger.compute_github_trigger_hash(
        branch_name, commit_sha, trigger_event, bot_spec.manifest_sha256
    )
    trigger_messages = github_trigger.build_github_trigger_messages(bot_spec, trigger_event)
    gh_task_id = f"gh-{trigger_event.event_name}-{trigger_event.number}"

    with locking.AtomicFileLock(bcb_dir / f".bot-{bot_spec.name}", timeout_seconds=1.0):
        ledger = (
            locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            if ledger_path.exists()
            else {"version": 1, "bots": {}}
        )
        pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger)
        gate1 = dispatch.evaluate_gate1(
            bot_key=bot_key,
            role=bot_spec.role,
            ledger=ledger,
            trigger_hash=trigger_hash,
            signal_type=sig_val,
            changed_files=(),
            default_tier=bot_spec.model_tier,
        )

        summary: dict[str, Any] = {
            "mode": "from_github_event",
            "event_name": trigger_event.event_name,
            "number": trigger_event.number,
            "actor": trigger_event.actor,
            "author_association": trigger_event.author_association,
            "bot": bot_spec.name,
            "role": bot_spec.role,
            "adapter": adapter.name,
            "resolved_mode": verdict.resolved_mode,
            "mode_source": verdict.mode_source,
            "verdict_sha256": verdict.verdict_sha256,
            "dry_run": bool(args.dry_run),
            "pre_run_guard": {"allowed": pre_dec.allowed, "status": pre_dec.status, "reason": pre_dec.reason},
            "gate1": {
                "should_wake": gate1.should_wake,
                "classification": gate1.classification,
                "reason": gate1.reason,
                "model_tier": gate1.model_tier,
                "trigger_hash": gate1.trigger_hash,
            },
            "token_budget": bot_spec.resource_limits.max_tokens_per_execution,
        }

        if not pre_dec.allowed:
            summary["dispatched"] = False
            summary["blocked_by"] = "pre_run_guard"
            print(json.dumps(summary, indent=2))
            return 1

        if not gate1.should_wake:
            summary["dispatched"] = False
            summary["blocked_by"] = "gate1"
            print(json.dumps(summary, indent=2))
            return 0

        if args.dry_run:
            summary["dispatched"] = False
            print(json.dumps(summary, indent=2))
            return 0

        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="worktree",
            active_task_id=gh_task_id,
        )
        usage_box: dict[str, Any] = {}
        try:
            worker_status, prop_id, detail, tokens_used = _dispatch_worker(
                repo,
                bcb_dir,
                p_dir,
                bot_spec,
                verdict,
                repo_cfg,
                task_messages=trigger_messages,
                notes_override=trigger_event.framed_context,
                stage_fn=lambda st: stop_policy.record_bot_stage(
                    ledger_path, bot_key, stage=st, active_task_id=gh_task_id
                ),
                ledger_out=usage_box,
                model_tier_override=gate1.model_tier,
            )
        except (LLMBridgeError, RuntimeError, OSError, ValueError) as exc:
            sig = stop_policy.compute_failure_signature(str(exc))
            updated_ledger = stop_policy.record_ledger_run(
                ledger_path,
                bot_key,
                trigger_hash=gate1.trigger_hash,
                tokens_used=int(usage_box.get("tokens_used", 0)),
                status="error",
                failure_sig=sig,
            )
            escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="stuck" if escalated_status == "STUCK" else "idle",
                active_task_id=None,
            )
            summary["dispatched"] = True
            summary["worker_status"] = "error"
            summary["detail"] = str(exc)
            print(json.dumps(summary, indent=2))
            return 1

        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="scoring",
            active_task_id=gh_task_id,
        )
        ledger_status = "ok" if worker_status in ("bundled", "draft_staged", "dropped_cosmetic") else worker_status
        fail_sig = None if ledger_status == "ok" else stop_policy.compute_failure_signature(detail)
        updated_ledger = stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=gate1.trigger_hash,
            tokens_used=tokens_used,
            status=ledger_status,
            proposal_created=(worker_status == "bundled"),
            last_proposal_id=prop_id,
            failure_sig=fail_sig,
        )
        escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
        final_stage = _terminal_stage(worker_status, escalated_status)
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage=final_stage,
            active_task_id=(prop_id or gh_task_id) if final_stage == "ready" else None,
        )
    eff_min_q = max(bot_spec.gate_thresholds.min_oracle_score, repo_cfg.min_oracle_score)
    draft_pr = _maybe_open_ci_draft_pr(
        repo,
        p_dir,
        prop_id,
        verdict,
        worker_status,
        force_draft_pr=True,
        min_q_score=eff_min_q,
    )
    summary["dispatched"] = True
    summary["worker_status"] = worker_status
    summary["proposal_id"] = prop_id
    summary["detail"] = detail
    if draft_pr is not None:
        summary["draft_pr"] = draft_pr
    print(json.dumps(summary, indent=2))
    return 0 if ledger_status == "ok" else 1


def _collect_event_changed_files(
    repo: Path,
    *,
    base_ref: str | None = None,
    files_csv: str | None = None,
    include_working_tree: bool = False,
) -> tuple[list[str], str]:
    """Collect normalized repo-relative changed paths and an optional working-tree content digest."""
    candidates: list[str] = []
    wt_paths: list[str] = []

    if files_csv is not None:
        for raw_item in files_csv.split(","):
            norm = _strip_dot_slash_rel(raw_item)
            if not norm or norm.startswith("/") or "\x00" in norm or ".." in norm.split("/"):
                raise ValueError(f"Invalid relative file path in --files: '{raw_item}'")
            candidates.append(norm)
    else:
        if base_ref is not None:
            ref = base_ref.strip()
            if not ref or ref.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in ref):
                raise ValueError(f"Invalid git base ref '{base_ref}'.")
            diff_proc = locking.run_noninteractive_subprocess(
                ["git", "diff", "--name-only", "-z", ref, "HEAD", "--"],
                cwd=repo,
                timeout=15.0,
            )
            if diff_proc.returncode != 0:
                raise ValueError(f"git diff failed for base ref '{ref}': {diff_proc.stderr.strip()}")
            candidates.extend(p for p in diff_proc.stdout.split("\x00") if p.strip())
        else:
            dt_proc = locking.run_noninteractive_subprocess(
                ["git", "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", "HEAD", "--"],
                cwd=repo,
                timeout=15.0,
            )
            if dt_proc.returncode == 0:
                candidates.extend(p for p in dt_proc.stdout.split("\x00") if p.strip())

    if include_working_tree:
        st_proc = locking.run_noninteractive_subprocess(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=repo,
            timeout=15.0,
        )
        if st_proc.returncode == 0:
            tokens = st_proc.stdout.split("\x00")
            idx = 0
            while idx < len(tokens):
                rec = tokens[idx]
                idx += 1
                if len(rec) < 4:
                    continue
                xy = rec[:2]
                rel = rec[3:]
                if rel:
                    wt_paths.append(rel)
                    candidates.append(rel)
                if ("R" in xy or "C" in xy) and idx < len(tokens):
                    nxt = tokens[idx]
                    idx += 1
                    if nxt:
                        wt_paths.append(nxt)
                        candidates.append(nxt)

    cleaned: list[str] = []
    seen: set[str] = set()

    def _is_forbidden_event_path(norm_path: str) -> bool:
        if norm_path.startswith(".bot-proposals/") or norm_path == ".bot-proposals":
            return True
        return dispatcher._check_always_forbidden_path(norm_path) is not None

    for raw in candidates:
        norm = _strip_dot_slash_rel(raw)
        if not norm or norm.startswith("/") or ".." in norm.split("/") or "\x00" in norm:
            continue
        if _is_forbidden_event_path(norm):
            continue
        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)

    wt_hash = ""
    if include_working_tree and wt_paths:
        h = hashlib.sha256()
        for rel in sorted(set(_strip_dot_slash_rel(p) for p in wt_paths)):
            if not rel or _is_forbidden_event_path(rel) or ".." in rel.split("/"):
                continue
            target = repo / rel
            try:
                if target.is_file() and not target.is_symlink():
                    with target.open("rb") as fh:
                        data = fh.read(262_144)
                    h.update(f"{rel}:{len(data)}:".encode("utf-8"))
                    h.update(hashlib.sha256(data).digest())
                else:
                    h.update(f"{rel}:missing\n".encode("utf-8"))
            except OSError:
                h.update(f"{rel}:err\n".encode("utf-8"))
        wt_hash = h.hexdigest()[:16]

    return sorted(cleaned), wt_hash


def _cmd_run_on_event(args: argparse.Namespace, repo: Path) -> int:
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    if bots_dir.is_symlink():
        raise BotSpecError(f"Invalid .bots directory (symlink forbidden): {bots_dir}", line=1, path=bots_dir)

    repo_cfg = load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    changed_files, wt_hash = _collect_event_changed_files(
        repo,
        base_ref=getattr(args, "base_ref", None),
        files_csv=getattr(args, "files", None),
        include_working_tree=bool(getattr(args, "include_working_tree", False)),
    )

    filter_bot = args.bot.strip() if args.bot is not None else None
    if filter_bot is not None and not BOT_NAME_RE.match(filter_bot):
        print(f"Error: invalid bot name '{args.bot}'.", file=sys.stderr)
        return 1

    ledger_path = bcb_dir / "bot-ledger.json"
    commit_sha, branch_name = _read_git_head_and_branch(repo)
    results: list[dict[str, Any]] = []
    matched_count = 0
    had_error = False

    md_files = sorted(bots_dir.glob("*.md"), key=lambda p: p.name) if bots_dir.is_dir() else []
    for md in md_files:
        try:
            spec = load_bot_spec(md, bots_dir)
        except (BotSpecError, OSError) as exc:
            if filter_bot is None or md.stem == filter_bot:
                had_error = True
                results.append(
                    {
                        "bot": md.stem,
                        "matched_files": [],
                        "dispatched": False,
                        "worker_status": "error",
                        "detail": str(exc),
                    }
                )
            continue
        if filter_bot is not None and spec.name != filter_bot:
            continue
        if not spec.enabled or spec.trigger.type != "event":
            continue
        matched = match_watch_globs(changed_files, spec.trigger.watch_globs)
        if not matched:
            continue
        matched_count += 1
        bot_key = _resolve_ide_bot_key(repo, bcb_dir, spec.name)
        try:
            verdict = _enforce_baseline_forbidden_paths(
                evaluate_action_verdict(
                    spec,
                    cli_mode=args.mode,
                    repo_config=repo_cfg,
                    allow_test_edit=args.allow_test_edit,
                )
            )
        except (BotSpecError, ActionVerdictError, actions.ActionError, ValueError) as exc:
            had_error = True
            results.append(
                {
                    "bot": spec.name,
                    "matched_files": matched,
                    "dispatched": False,
                    "worker_status": "error",
                    "detail": str(exc),
                }
            )
            continue
        sig_payload = f"event:{','.join(matched)}" + (f":{wt_hash}" if wt_hash else "")
        trigger_hash = dispatch.compute_trigger_hash(
            branch_name,
            commit_sha,
            sig_payload,
            spec.manifest_sha256,
        )

        if args.dry_run:
            curr_ledger = (
                locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
                if ledger_path.exists()
                else {"version": 1, "bots": {}}
            )
            pre_dec = stop_policy.check_pre_run_guards(bot_key, spec, curr_ledger)
            gate1 = dispatch.evaluate_gate1(
                bot_key=bot_key,
                role=spec.role,
                ledger=curr_ledger,
                trigger_hash=trigger_hash,
                signal_type="file_event",
                changed_files=matched,
                default_tier=spec.model_tier,
            )
            results.append(
                {
                    "bot": spec.name,
                    "matched_files": matched,
                    "resolved_mode": verdict.resolved_mode,
                    "pre_run_guard": {"allowed": pre_dec.allowed, "status": pre_dec.status, "reason": pre_dec.reason},
                    "gate1": {"should_wake": gate1.should_wake, "reason": gate1.reason, "model_tier": gate1.model_tier},
                    "dispatched": False,
                    "dry_run": True,
                }
            )
            continue

        try:
            lock_cm = locking.AtomicFileLock(bcb_dir / f".bot-{spec.name}", timeout_seconds=1.0)
            lock_cm.__enter__()
        except locking.LockTimeoutError as exc:
            results.append(
                {
                    "bot": spec.name,
                    "matched_files": matched,
                    "dispatched": False,
                    "blocked_by": "bot_locked",
                    "reason": str(exc),
                }
            )
            continue

        try:
            ledger_locked = (
                locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
                if ledger_path.exists()
                else {"version": 1, "bots": {}}
            )
            pre_dec = stop_policy.check_pre_run_guards(bot_key, spec, ledger_locked)
            gate1 = dispatch.evaluate_gate1(
                bot_key=bot_key,
                role=spec.role,
                ledger=ledger_locked,
                trigger_hash=trigger_hash,
                signal_type="file_event",
                changed_files=matched,
                default_tier=spec.model_tier,
            )
            if not pre_dec.allowed:
                results.append(
                    {
                        "bot": spec.name,
                        "matched_files": matched,
                        "dispatched": False,
                        "blocked_by": "pre_run_guard",
                        "reason": pre_dec.reason,
                    }
                )
                continue
            if not gate1.should_wake:
                results.append(
                    {
                        "bot": spec.name,
                        "matched_files": matched,
                        "dispatched": False,
                        "blocked_by": "gate1",
                        "reason": gate1.reason,
                    }
                )
                continue

            task_ref = f"event-{spec.name}"
            stop_policy.record_bot_stage(ledger_path, bot_key, stage="worktree", active_task_id=task_ref)
            usage_box: dict[str, Any] = {}
            try:
                worker_status, prop_id, detail, tokens_used = _dispatch_worker(
                    repo,
                    bcb_dir,
                    p_dir,
                    spec,
                    verdict,
                    repo_cfg,
                    target_files=matched,
                    notes_override=f"Matched event files: {', '.join(matched)}",
                    stage_fn=lambda st: stop_policy.record_bot_stage(
                        ledger_path, bot_key, stage=st, active_task_id=task_ref
                    ),
                    ledger_out=usage_box,
                    model_tier_override=gate1.model_tier,
                )
            except (LLMBridgeError, RuntimeError, OSError, ValueError) as exc:
                had_error = True
                sig = stop_policy.compute_failure_signature(str(exc))
                updated_ledger = stop_policy.record_ledger_run(
                    ledger_path,
                    bot_key,
                    trigger_hash=gate1.trigger_hash,
                    tokens_used=int(usage_box.get("tokens_used", 0)),
                    status="error",
                    failure_sig=sig,
                )
                escalated = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
                stop_policy.record_bot_stage(
                    ledger_path,
                    bot_key,
                    stage="stuck" if escalated == "STUCK" else "idle",
                    active_task_id=None,
                )
                results.append(
                    {
                        "bot": spec.name,
                        "matched_files": matched,
                        "dispatched": True,
                        "worker_status": "error",
                        "detail": str(exc),
                    }
                )
                continue

            stop_policy.record_bot_stage(ledger_path, bot_key, stage="scoring", active_task_id=task_ref)
            ledger_status = "ok" if worker_status in ("bundled", "draft_staged", "dropped_cosmetic") else worker_status
            if ledger_status != "ok":
                had_error = True
            fail_sig = None if ledger_status == "ok" else stop_policy.compute_failure_signature(detail)
            updated_ledger = stop_policy.record_ledger_run(
                ledger_path,
                bot_key,
                trigger_hash=gate1.trigger_hash,
                tokens_used=tokens_used,
                status=ledger_status,
                proposal_created=(worker_status == "bundled"),
                last_proposal_id=prop_id,
                failure_sig=fail_sig,
            )
            escalated = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
            final_stage = _terminal_stage(worker_status, escalated)
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage=final_stage,
                active_task_id=(prop_id or task_ref) if final_stage == "ready" else None,
            )
            results.append(
                {
                    "bot": spec.name,
                    "matched_files": matched,
                    "dispatched": True,
                    "worker_status": worker_status,
                    "proposal_id": prop_id,
                    "detail": detail,
                }
            )
        finally:
            lock_cm.__exit__(None, None, None)

    print(
        json.dumps(
            {
                "mode": "on_event",
                "adapter": adapter.name,
                "changed_files": changed_files,
                "matched_bots": matched_count,
                "dry_run": bool(args.dry_run),
                "results": results,
            },
            indent=2,
        )
    )
    return 1 if had_error else 0


def _cmd_run(args: argparse.Namespace) -> int:
    if getattr(args, "on_event", False):
        if getattr(args, "from_github_event", None) is not None or args.task is not None or args.from_inbox or args.all:
            print(
                "Error: --on-event cannot be combined with --task, --from-inbox, --all, or --from-github-event.",
                file=sys.stderr,
            )
            return 1
        repo = actions.resolve_safe_repo_path(args.repo)
        return _cmd_run_on_event(args, repo)
    if getattr(args, "from_github_event", None) is not None:
        if args.task is not None or args.from_inbox or args.all:
            print("Error: --from-github-event cannot be combined with --task, --from-inbox, or --all.", file=sys.stderr)
            return 1
        repo = actions.resolve_safe_repo_path(args.repo)
        return _cmd_run_from_github_event(args, repo)
    if args.task is not None and args.from_inbox:
        print("Error: cannot combine --task and --from-inbox.", file=sys.stderr)
        return 1
    if args.all and not args.from_inbox:
        print("Error: --all requires --from-inbox.", file=sys.stderr)
        return 1
    if args.all and args.bot is not None:
        print("Error: cannot specify both <bot> and --all.", file=sys.stderr)
        return 1
    if not args.from_inbox and args.bot is None:
        print("Error: <bot> is required unless --from-inbox or --from-github-event is specified.", file=sys.stderr)
        return 1
    if not (1 <= int(args.max_tasks) <= 20):
        print("Error: --max-tasks must be between 1 and 20.", file=sys.stderr)
        return 1

    repo = actions.resolve_safe_repo_path(args.repo)
    if args.from_inbox:
        return _cmd_run_from_inbox(args, repo)

    assert args.bot is not None
    if not BOT_NAME_RE.match(args.bot.strip()):
        print(f"Error: invalid bot name '{args.bot}'.", file=sys.stderr)
        return 1
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    spec_path = _resolve_bot_manifest_path(bots_dir, args.bot.strip())
    if spec_path is None:
        print(f"Error: bot manifest not found at {bots_dir / f'{args.bot.strip()}.md'}", file=sys.stderr)
        return 1

    repo_cfg = load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bot_spec = load_bot_spec(spec_path, bots_dir)
    # Evaluate ActionVerdict strictly from .bots/<name>.md + config BEFORE reading any task payload.
    verdict = _enforce_baseline_forbidden_paths(
        evaluate_action_verdict(
            bot_spec,
            cli_mode=args.mode,
            repo_config=repo_cfg,
            allow_test_edit=args.allow_test_edit,
        )
    )

    task: dispatcher.AddressedTask | None = None
    if args.task is not None:
        task = dispatcher.parse_inline_or_file_task(
            args.task,
            repo_root=repo,
            target_bot=bot_spec.name,
            signal=args.signal or "manual_task",
        )
        dispatcher.validate_task_against_verdict(task, verdict, repo)

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists():
        ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
    else:
        ledger = {"version": 1, "bots": {}}
    bot_key = _resolve_ide_bot_key(repo, bcb_dir, bot_spec.name)
    pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger)

    commit_sha, branch_name = _read_git_head_and_branch(repo)
    sig_val = (args.signal or task.signal) if task is not None else (args.signal or "failing_test")
    trigger_hash = (
        dispatcher.compute_task_trigger_hash(branch_name, commit_sha, task, bot_spec.manifest_sha256)
        if task is not None
        else dispatch.compute_trigger_hash(
            branch_name,
            commit_sha,
            sig_val,
            bot_spec.manifest_sha256,
        )
    )
    gate1 = dispatch.evaluate_gate1(
        bot_key=bot_key,
        role=bot_spec.role,
        ledger=ledger,
        trigger_hash=trigger_hash,
        signal_type=sig_val,
        changed_files=task.target_files if task is not None else (),
        default_tier=bot_spec.model_tier,
    )

    summary: dict[str, Any] = {
        "bot": bot_spec.name,
        "role": bot_spec.role,
        "adapter": adapter.name,
        "resolved_mode": verdict.resolved_mode,
        "mode_source": verdict.mode_source,
        "verdict_sha256": verdict.verdict_sha256,
        "dry_run": bool(args.dry_run),
        "pre_run_guard": {"allowed": pre_dec.allowed, "status": pre_dec.status, "reason": pre_dec.reason},
        "gate1": {
            "should_wake": gate1.should_wake,
            "classification": gate1.classification,
            "reason": gate1.reason,
            "model_tier": gate1.model_tier,
            "trigger_hash": gate1.trigger_hash,
        },
        "token_budget": bot_spec.resource_limits.max_tokens_per_execution,
    }
    if task is not None:
        summary["task_id"] = task.task_id
        summary["target_files"] = list(task.target_files)

    if not pre_dec.allowed:
        summary["dispatched"] = False
        summary["blocked_by"] = "pre_run_guard"
        print(json.dumps(summary, indent=2))
        return 1

    if not gate1.should_wake:
        summary["dispatched"] = False
        summary["blocked_by"] = "gate1"
        print(json.dumps(summary, indent=2))
        return 0

    if args.dry_run:
        summary["dispatched"] = False
        print(json.dumps(summary, indent=2))
        return 0

    active_task_ref = task.task_id if task is not None else bot_spec.name
    with locking.AtomicFileLock(bcb_dir / f".bot-{bot_spec.name}", timeout_seconds=1.0):
        ledger_locked = (
            locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            if ledger_path.exists()
            else {"version": 1, "bots": {}}
        )
        pre_recheck = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger_locked)
        if not pre_recheck.allowed:
            print(
                json.dumps(
                    {
                        **summary,
                        "dispatched": False,
                        "blocked_by": "pre_run_guard",
                        "pre_run_guard": {
                            "allowed": pre_recheck.allowed,
                            "status": pre_recheck.status,
                            "reason": pre_recheck.reason,
                        },
                    },
                    indent=2,
                )
            )
            return 1
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="worktree",
            active_task_id=active_task_ref,
        )
        usage_box: dict[str, Any] = {}
        try:
            if task is not None:
                worker_status, prop_id, detail, tokens_used = _dispatch_worker(
                    repo,
                    bcb_dir,
                    p_dir,
                    bot_spec,
                    verdict,
                    repo_cfg,
                    task=task,
                    task_messages=dispatcher.build_task_messages(bot_spec, task),
                    target_files=task.target_files,
                    stage_fn=lambda st: stop_policy.record_bot_stage(
                        ledger_path, bot_key, stage=st, active_task_id=active_task_ref
                    ),
                    ledger_out=usage_box,
                    model_tier_override=gate1.model_tier,
                )
            else:
                worker_status, prop_id, detail, tokens_used = _dispatch_worker(
                    repo,
                    bcb_dir,
                    p_dir,
                    bot_spec,
                    verdict,
                    repo_cfg,
                    stage_fn=lambda st: stop_policy.record_bot_stage(
                        ledger_path, bot_key, stage=st, active_task_id=active_task_ref
                    ),
                    ledger_out=usage_box,
                    model_tier_override=gate1.model_tier,
                )
        except (LLMBridgeError, RuntimeError, OSError, ValueError) as exc:
            sig = stop_policy.compute_failure_signature(str(exc))
            updated_ledger = stop_policy.record_ledger_run(
                ledger_path,
                bot_key,
                trigger_hash=gate1.trigger_hash,
                tokens_used=int(usage_box.get("tokens_used", 0)),
                status="error",
                failure_sig=sig,
            )
            escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
            stop_policy.record_bot_stage(
                ledger_path,
                bot_key,
                stage="stuck" if escalated_status == "STUCK" else "idle",
                active_task_id=None,
            )
            summary["dispatched"] = True
            summary["worker_status"] = "error"
            summary["detail"] = str(exc)
            print(json.dumps(summary, indent=2))
            return 1

        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage="scoring",
            active_task_id=active_task_ref,
        )
        ledger_status = "ok" if worker_status in ("bundled", "draft_staged", "dropped_cosmetic") else worker_status
        fail_sig = None if ledger_status == "ok" else stop_policy.compute_failure_signature(detail)
        updated_ledger = stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=gate1.trigger_hash,
            tokens_used=tokens_used,
            status=ledger_status,
            proposal_created=(worker_status == "bundled"),
            last_proposal_id=prop_id,
            failure_sig=fail_sig,
        )
        escalated_status = ((updated_ledger.get("bots") or {}).get(bot_key) or {}).get("status")
        final_stage = _terminal_stage(worker_status, escalated_status)
        stop_policy.record_bot_stage(
            ledger_path,
            bot_key,
            stage=final_stage,
            active_task_id=(prop_id or active_task_ref) if final_stage == "ready" else None,
        )
    eff_min_q = max(bot_spec.gate_thresholds.min_oracle_score, repo_cfg.min_oracle_score)
    draft_pr = _maybe_open_ci_draft_pr(repo, p_dir, prop_id, verdict, worker_status, min_q_score=eff_min_q)
    summary["dispatched"] = True
    summary["worker_status"] = worker_status
    summary["proposal_id"] = prop_id
    summary["detail"] = detail
    if draft_pr is not None:
        summary["draft_pr"] = draft_pr
    print(json.dumps(summary, indent=2))
    return 0 if ledger_status == "ok" else 1


def _safe_inspect_watch_thread(repo: Path) -> dict[str, Any]:
    try:
        return watcher.inspect_watch_thread(repo)
    except (LintError, ValueError, OSError) as exc:
        return {
            "status": "error",
            "active": False,
            "exists": False,
            "needs_rotation": False,
            "warning": str(exc),
            "error": str(exc),
        }


def _cmd_status(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    wake_thread = _safe_inspect_watch_thread(repo)

    leases_path = bcb_dir / "leases.json"
    active_leases: list[locking.LeaseRecord] = []
    if leases_path.exists():
        try:
            reg = locking.ProcessLeaseRegistry(leases_path)
            now_ts = time.time()
            active_leases = [
                rec
                for rec in reg.list_active()
                if (now_ts - rec.acquired_at) <= reg.ttl_seconds
                and locking.is_pid_alive(rec.pid, rec.process_start_time)
            ]
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, locking.LockError):
            active_leases = []

    if getattr(args, "all_repos", False) and adapter.name == "ecosystem":
        agg = adapter.aggregate_state(run_conflict_tagger=False)  # type: ignore[attr-defined]
        proposals = agg["proposals"]
        stuck = [
            str(b.get("bot_key"))
            for b in agg["bots"]
            if isinstance(b, dict) and b.get("status") == "STUCK"
        ]
        payload = {
            "repo": str(repo),
            "adapter": adapter.name,
            "all_repos": True,
            "workspaces": agg["workspaces"],
            "bots": agg["bots"],
            "stuck_tasks": stuck,
            "active_leases": [l.to_dict() for l in active_leases],
            "pending_proposals": proposals,
            "wake_thread": wake_thread,
            "exceptions": agg["exceptions"],
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"BCB Status (all-repos: {len(agg['workspaces'])} workspaces): "
                f"{len(proposals)} pending proposals, {len(stuck)} STUCK, {len(active_leases)} leases"
            )
            for prop in proposals:
                ws = prop.get("workspace_slug", "")
                print(
                    f"  - [{ws}] {prop['proposal_id']} [{prop['role']}] "
                    f"Q={prop['q_score']:.3f} ({prop['rebase_status']})"
                )
        return 0

    if bcb_dir.is_symlink():
        raise ValueError(f"State directory '{bcb_dir}' must not be a symlink.")
    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.is_symlink():
        raise ValueError(f"Ledger path '{ledger_path}' must not be a symlink.")
    raw_ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )
    ledger = raw_ledger if isinstance(raw_ledger, Mapping) else {"version": 1, "bots": {}}
    raw_bots = ledger.get("bots")
    raw_bots_map = raw_bots if isinstance(raw_bots, Mapping) else {}

    merged_bots: dict[str, Any] = {}
    for k, v in raw_bots_map.items():
        if not isinstance(v, Mapping):
            continue
        item = dict(v)
        item["stage_log"] = stop_policy.sanitize_stage_log(item.get("stage_log"))
        merged_bots[str(k)] = item
    bots_dir = repo / ".bots"
    if bots_dir.is_dir() and not bots_dir.is_symlink():
        for md in sorted(bots_dir.glob("*.md")):
            try:
                spec_obj = load_bot_spec(md, bots_dir)
            except (BotSpecError, OSError):
                continue
            scoped_key = f"{repo.name}::{spec_obj.name}"
            target_key = (
                scoped_key
                if scoped_key in merged_bots
                else (spec_obj.name if spec_obj.name in merged_bots else scoped_key)
            )
            if target_key not in merged_bots:
                merged_bots[target_key] = {
                    "active_task_id": None,
                    "enabled": bool(spec_obj.enabled),
                    "manifest_enabled": bool(spec_obj.enabled),
                    "last_run_at": None,
                    "runs_today": 0,
                    "stage": "idle",
                    "stage_updated_at": None,
                    "stage_log": [],
                    "status": "idle",
                    "role": spec_obj.role,
                    "mode": spec_obj.mode,
                    "llm_backend": spec_obj.llm_backend,
                }
            else:
                merged_bots[target_key]["manifest_enabled"] = bool(spec_obj.enabled)
                merged_bots[target_key]["enabled"] = bool(
                    merged_bots[target_key].get("enabled", True) and spec_obj.enabled
                )
                merged_bots[target_key].setdefault("role", spec_obj.role)
                merged_bots[target_key].setdefault("mode", spec_obj.mode)
                merged_bots[target_key].setdefault("llm_backend", spec_obj.llm_backend)

    sprint_state: dict[str, Any] | None = None
    try:
        sprint_state = sprint.load_sprint_state(repo)
    except (sprint.SprintError, OSError, json.JSONDecodeError, locking.LockError):
        sprint_state = None

    proposals = bundler.list_proposals(p_dir)
    pending_bot_names = {
        str(p.get("bot_name") or "").strip()
        for p in proposals
        if isinstance(p, Mapping) and str(p.get("bot_name") or "").strip()
    }
    has_active_lease = bool(active_leases)
    now_dt = actions._utc_now()
    for bot_k, entry in merged_bots.items():
        if not isinstance(entry, dict):
            continue
        stage_val = entry.get("stage")
        b_name = str(entry.get("name") or bot_k.split("::")[-1]).strip()
        raw_ts = entry.get("stage_updated_at")
        if stage_val in stop_policy.ACTIVE_BOT_STAGES and not has_active_lease:
            stale_active = True
            if isinstance(raw_ts, str) and raw_ts.strip():
                try:
                    stale_active = (now_dt - stop_policy._parse_iso(raw_ts)).total_seconds() > actions._STAGE_FRESHNESS_SECONDS
                except ValueError:
                    stale_active = True
            if stale_active:
                entry["stage"] = "stuck" if str(entry.get("status") or "").upper() == "STUCK" else "idle"
                entry["active_task_id"] = None
                entry["stage_note"] = None
            continue
        if stage_val != "ready":
            continue
        if b_name in pending_bot_names:
            continue
        stale_ready = True
        if isinstance(raw_ts, str) and raw_ts.strip():
            try:
                stale_ready = (now_dt - stop_policy._parse_iso(raw_ts)).total_seconds() > actions._READONLY_READY_TTL_SECONDS
            except ValueError:
                stale_ready = True
        if stale_ready:
            entry["stage"] = "idle"
            entry["active_task_id"] = None
            entry["stage_note"] = None
    stuck = [k for k, v in merged_bots.items() if isinstance(v, dict) and v.get("status") == "STUCK"]

    payload = {
        "repo": str(repo),
        "adapter": adapter.name,
        "bots": merged_bots,
        "stuck_tasks": stuck,
        "active_leases": [l.to_dict() for l in active_leases],
        "pending_proposals": proposals,
        "wake_thread": wake_thread,
        "sprint_state": sprint_state,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"BCB Status ({repo.name}): {len(proposals)} pending proposals, "
            f"{len(stuck)} STUCK, {len(active_leases)} leases"
        )
        for prop in proposals:
            print(f"  - {prop['proposal_id']} [{prop['role']}] Q={prop['q_score']:.3f} ({prop['rebase_status']})")
    return 0


def _validate_draft_pr_branch(branch: str) -> str:
    cleaned = branch.strip()
    if (
        not _SAFE_BOT_BRANCH_RE.match(cleaned)
        or ".." in cleaned
        or "@{" in cleaned
        or ":" in cleaned
        or cleaned.startswith("-")
    ):
        raise bundler.BundleError(f"Invalid branch_name '{branch}' in state-packet.v1.json.")
    return cleaned


def _cmd_review(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))

    def _review_err(code: str, detail: str) -> int:
        clean = redact_secrets(detail)
        if as_json:
            print(json.dumps({"ok": False, "error": code, "detail": clean}, indent=2), file=sys.stderr)
        else:
            print(clean, file=sys.stderr)
        return 1

    if not any((args.list, args.show, args.apply, args.dismiss, args.revise, args.draft_pr)):
        return _review_err(
            "missing_action",
            "Specify one of --list, --show, --apply, --draft-pr, --revise, or --dismiss.",
        )
    repo = actions.resolve_safe_repo_path(args.repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)

    # Read-only --list and --show must never mutate bundles; mutating review only tags conflicts
    # (never runs reconcile_worktrees, which would wipe active IDE/sprint/quarantined worktrees).
    is_read_only = bool(args.list or args.show)
    if not is_read_only:
        worktree.tag_proposal_conflicts(repo, p_dir)

    if args.list:
        if getattr(args, "all_repos", False) and adapter.name == "ecosystem":
            items = adapter.aggregate_state(run_conflict_tagger=False)["proposals"]  # type: ignore[attr-defined]
        else:
            items = bundler.list_proposals(p_dir)
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "repo_path": str(repo),
                        "count": len(items),
                        "proposals": items,
                    },
                    indent=2,
                )
            )
        else:
            print(json.dumps(items, indent=2))
        return 0

    if args.show:
        _p_root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, args.show, label="proposal_id", must_exist=True
        )
        packet_raw = bundler._read_contained_bundle_text(bundle_dir, "state-packet.v1.json")
        if packet_raw is None:
            return _review_err(
                "missing_state_packet",
                f"proposal '{args.show}' is missing state-packet.v1.json."
                if as_json
                else f"Error: proposal '{args.show}' is missing state-packet.v1.json.",
            )
        judge_raw = bundler._read_contained_bundle_text(bundle_dir, "judge.json")
        oracle_raw = bundler._read_contained_bundle_text(bundle_dir, "oracle.json")
        summary_raw = bundler._read_contained_bundle_text(bundle_dir, "summary.md")
        data: dict[str, Any] = {
            "state_packet": json.loads(packet_raw),
            "judge": json.loads(judge_raw) if judge_raw is not None else None,
            "oracle": json.loads(oracle_raw) if oracle_raw is not None else None,
            "summary": summary_raw if summary_raw is not None else "",
        }
        if as_json:
            data = {"ok": True, "repo_path": str(repo), "proposal_id": args.show, **data}
        print(json.dumps(data, indent=2))
        return 0

    def _proposal_source_bot(proposal_id_arg: str) -> str | None:
        try:
            _, b_dir = bundler._resolve_contained_bundle_dir(
                p_dir, proposal_id_arg, label="proposal_id", must_exist=True
            )
            pkt_txt = bundler._read_contained_bundle_text(b_dir, "state-packet.v1.json")
            if pkt_txt:
                raw_pkt = json.loads(pkt_txt)
                if isinstance(raw_pkt, Mapping):
                    bn = str(raw_pkt.get("bot_name") or "").strip()
                    return bn or None
        except (bundler.BundleError, OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        return None

    if args.apply:
        source_bot = _proposal_source_bot(args.apply)
        dest = bundler.apply_proposal_bundle(repo, p_dir, args.apply)
        actions.record_cli_review_resolution(
            repo,
            p_dir,
            source_bot,
            action="apply",
            proposal_id=args.apply,
            result_path=str(dest),
            detail=f"[cli] Applied '{args.apply}' and archived to {dest}.",
            note=args.reason or "",
        )
        out_apply: dict[str, Any] = {"applied": args.apply, "archived_to": str(dest)}
        if as_json:
            out_apply = {"ok": True, "repo_path": str(repo), "proposal_id": args.apply, **out_apply}
        print(json.dumps(out_apply, indent=2))
        return 0

    if args.dismiss:
        source_bot = _proposal_source_bot(args.dismiss)
        safe_dismiss_reason = redact_secrets(args.reason or "dismissed")
        dest = bundler.dismiss_proposal_bundle(p_dir, args.dismiss, reason=safe_dismiss_reason)
        actions.record_cli_review_resolution(
            repo,
            p_dir,
            source_bot,
            action="dismiss",
            proposal_id=args.dismiss,
            result_path=str(dest),
            detail=f"[cli] Dismissed '{args.dismiss}'; archived to {dest}.",
            note=safe_dismiss_reason,
        )
        out_dis: dict[str, Any] = {"dismissed": args.dismiss, "archived_to": str(dest)}
        if as_json:
            out_dis = {"ok": True, "repo_path": str(repo), "proposal_id": args.dismiss, **out_dis}
        print(json.dumps(out_dis, indent=2))
        return 0

    if args.revise:
        source_bot = _proposal_source_bot(args.revise)
        rev_note = redact_secrets(args.note or "Please revise per desk feedback.")
        dest = bundler.dismiss_proposal_bundle(
            p_dir,
            args.revise,
            reason="revision_requested",
            revision_note=rev_note,
        )
        actions.record_cli_review_resolution(
            repo,
            p_dir,
            source_bot,
            action="revise",
            proposal_id=args.revise,
            result_path=str(dest),
            detail=f"[cli] Requested revision for '{args.revise}'; archived to {dest}.",
            note=rev_note,
        )
        out_rev: dict[str, Any] = {"revise": args.revise, "archived_to": str(dest)}
        if as_json:
            out_rev = {"ok": True, "repo_path": str(repo), "proposal_id": args.revise, **out_rev}
        print(json.dumps(out_rev, indent=2))
        return 0

    if args.draft_pr:
        source_bot = _proposal_source_bot(args.draft_pr)
        draft_note = args.note or args.reason or ""
        try:
            outcome, target_ref, detail = actions.create_draft_pr_or_fallback(
                repo,
                p_dir,
                args.draft_pr,
                note=draft_note,
            )
        except (bundler.BundleError, actions.ActionError, worktree.WorktreeError, LintError, ValueError, OSError) as exc:
            actions.record_cli_review_resolution(
                repo,
                p_dir,
                source_bot,
                action="draft_pr",
                proposal_id=args.draft_pr,
                outcome="error",
                detail=f"[cli] {redact_secrets(str(exc))}",
                note=draft_note,
            )
            msg = redact_secrets(str(exc))
            return _review_err("draft_pr_error", msg if as_json else f"Error: {msg}")
        actions.record_cli_review_resolution(
            repo,
            p_dir,
            source_bot,
            action="draft_pr",
            proposal_id=args.draft_pr,
            outcome=outcome,
            result_path=target_ref,
            detail=f"[cli] {detail}",
            note=draft_note,
        )
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "repo_path": str(repo),
                        "proposal_id": args.draft_pr,
                        "draft_pr": args.draft_pr,
                        "outcome": outcome,
                        "target_ref": target_ref,
                        "detail": detail,
                    },
                    indent=2,
                )
            )
        else:
            print(target_ref)
        return 0

    return _review_err(
        "missing_action",
        "Specify one of --list, --show, --apply, --draft-pr, --revise, or --dismiss.",
    )


def _resolve_schedule_cron(explicit_cron: str | None, repo_path: Path, bot_name: str) -> str:
    if isinstance(explicit_cron, str) and explicit_cron.strip():
        return explicit_cron.strip()
    bots_dir = repo_path / ".bots"
    if (
        isinstance(bot_name, str)
        and BOT_NAME_RE.match(bot_name.strip())
        and bots_dir.is_dir()
        and not bots_dir.is_symlink()
    ):
        spec_path = _resolve_bot_manifest_path(bots_dir, bot_name.strip())
        if spec_path is not None:
            try:
                spec = load_bot_spec(spec_path, bots_dir)
                if spec.trigger.cron:
                    return spec.trigger.cron
            except (BotSpecError, OSError):
                pass
    return "30 1 * * *"


def _cmd_schedule(args: argparse.Namespace) -> int:
    if args.render != "antigravity-sidecar":
        if args.install:
            print("Error: --install is only supported with --render antigravity-sidecar.", file=sys.stderr)
            return 1
        repo_dir = actions.resolve_safe_repo_path(args.repo or ".")
        resolved_cron = _resolve_schedule_cron(args.cron, repo_dir, args.bot)
        rendered = render_schedule(
            args.render,
            repo_path=str(repo_dir),
            bot_name=args.bot,
            cron=resolved_cron,
            tz=args.tz,
            wake=args.wake,
            hub_repo=args.hub_repo,
        )
        print(rendered, end="")
        return 0

    all_repos = True if (args.repo is None and not args.all_repos) else bool(args.all_repos)
    raw_repo = args.repo or "."
    _assert_no_symlinks(Path(raw_repo), label="repo_path")
    repo_dir = actions.resolve_safe_repo_path(raw_repo)
    resolved_cron = _resolve_schedule_cron(args.cron, repo_dir, args.bot)
    adapter = resolve_adapter(repo_dir, mode=_resolve_cli_adapter_mode(args))
    if all_repos:
        targets = adapter.discover_workspaces()
        workspace_paths = [str(t.repo_path) for t in targets] if targets else [str(repo_dir)]
        inbox_paths: list[str] = []
        for t in targets:
            ib = adapter.resolve_inbox_dir(t) if adapter.name == "standalone" else resolve_inbox_dir(t)  # type: ignore[attr-defined]
            inbox_paths.append(str(ib))
        if not inbox_paths:
            inbox_paths = [str(repo_dir / ".bcb" / "inbox")]
    else:
        target = _select_repo_target(adapter, repo_dir)
        workspace_paths = [str(repo_dir)]
        ib = adapter.resolve_inbox_dir(target) if adapter.name == "standalone" else resolve_inbox_dir(target)  # type: ignore[attr-defined]
        inbox_paths = [str(ib)]

    rendered = render_schedule(
        "antigravity-sidecar",
        repo_path=str(repo_dir),
        bot_name=args.bot,
        cron=resolved_cron,
        tz=args.tz,
        wake=args.wake,
        thread_mode=args.thread_mode,
        hub_repo=args.hub_repo,
        all_repos=all_repos,
        workspace_paths=workspace_paths,
        inbox_paths=inbox_paths,
    )
    if args.install:
        cfg_dir = Path(args.config_dir) if args.config_dir is not None else None
        install_info = install_antigravity_sidecar(
            payload_json=rendered,
            config_dir=cfg_dir,
            sidecar_id=args.sidecar_id,
        )
        print(json.dumps(install_info, indent=2))
    else:
        print(rendered, end="")
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    _assert_no_symlinks(Path(args.repo), label="repo_root")
    repo = actions.resolve_safe_repo_path(args.repo)
    adapter_mode = _resolve_cli_adapter_mode(args)

    if getattr(args, "reset_thread", False):
        if getattr(args, "all_repos", False):
            adapter = resolve_adapter(repo, mode=adapter_mode)
            targets = adapter.discover_workspaces()
            results: list[dict[str, Any]] = []
            failure_count = 0
            for target in targets:
                try:
                    res_item = watcher.reset_watch_thread(
                        target.repo_path, dry_run=bool(args.dry_run)
                    )
                except Exception as exc:
                    failure_count += 1
                    res_item = {
                        "status": "error",
                        "repo_path": str(target.repo_path),
                        "reset": False,
                        "detail": str(exc),
                    }
                results.append(res_item)
            if failure_count > 0:
                overall = "error" if results and failure_count == len(results) else "partial_error"
            else:
                overall = "dry_run" if args.dry_run else "ok"
            out = {
                "status": overall,
                "workspaces_scanned": len(targets),
                "reset_count": sum(1 for r in results if r.get("reset") is True),
                "results": results,
            }
            print(json.dumps(out, indent=2))
            return 1 if failure_count > 0 else 0

        reset_res = watcher.reset_watch_thread(repo, dry_run=bool(args.dry_run))
        print(json.dumps(reset_res, indent=2))
        return 0

    hub_dir_path: Path | None = None
    if args.hub_dir is not None:
        raw_hub = str(args.hub_dir).strip()
        if not raw_hub:
            err_msg = "Error: --hub-dir must not be empty."
            print(json.dumps({"ok": False, "error": "invalid_hub_dir", "detail": err_msg}) if getattr(args, "json", False) else err_msg, file=sys.stderr)
            return 1
        hub_dir_path = actions.resolve_safe_repo_path(raw_hub)
    if getattr(args, "all_repos", False):
        result = watcher.run_watch_all_repos(
            repo,
            wake=args.wake,
            hub_repo=args.hub_repo,
            hub_dir=hub_dir_path,
            allow_public_hub=bool(args.allow_public_hub),
            dry_run=bool(args.dry_run),
            adapter_mode=adapter_mode,
            thread_mode=args.thread_mode,
            max_thread_turns=args.max_thread_turns,
            max_thread_age_days=args.max_thread_age_days,
        )
    else:
        result = watcher.run_watch_tick(
            repo,
            wake=args.wake,
            hub_repo=args.hub_repo,
            hub_dir=hub_dir_path,
            allow_public_hub=bool(args.allow_public_hub),
            dry_run=bool(args.dry_run),
            adapter_mode=adapter_mode,
            thread_mode=args.thread_mode,
            max_thread_turns=args.max_thread_turns,
            max_thread_age_days=args.max_thread_age_days,
        )
    print(json.dumps(result, indent=2))
    return 1 if result.get("status") in ("error", "partial_error") else 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    repo = actions.resolve_safe_repo_path(args.repo)
    issues: list[str] = []

    git_proc = locking.run_noninteractive_subprocess(["git", "--version"], timeout=15.0)
    if git_proc.returncode != 0:
        issues.append("git CLI unavailable")
    else:
        wt_check = locking.run_noninteractive_subprocess(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=repo,
            timeout=15.0,
        )
        if wt_check.returncode != 0 or wt_check.stdout.strip().lower() != "true":
            issues.append(f"'{repo}' is not a valid git repository worktree")

    bcb_dir = _state_dir(repo)
    try:
        load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    except BotSpecError as exc:
        issues.append(f"config.yaml error: {redact_secrets(str(exc))}")

    ledger_path = bcb_dir / "bot-ledger.json"
    try:
        ledger = locking.read_regular_json_strict(
            ledger_path, "bot-ledger.json", corrupt_code="ledger_corrupt"
        )
        if ledger is not None:
            if not isinstance(ledger.get("bots"), dict):
                issues.append("bot-ledger.json malformed: missing 'bots' mapping")
            else:
                for b_key, entry in ledger["bots"].items():
                    if isinstance(entry, dict) and entry.get("status") == "STUCK":
                        issues.append(f"ledger bot '{redact_secrets(str(b_key))}' is marked STUCK")
    except locking.LockError as exc:
        issues.append(f"bot-ledger.json error: {redact_secrets(str(exc))}")

    sprint_path = bcb_dir / "sprint.json"
    try:
        locking.read_regular_json_strict(
            sprint_path, "sprint state", corrupt_code="sprint_state_corrupt"
        )
    except locking.LockError as exc:
        issues.append(f"sprint.json error: {redact_secrets(str(exc))}")

    leases_path = bcb_dir / "leases.json"
    stale_leases = 0
    try:
        reg = locking.ProcessLeaseRegistry(leases_path)
        now_ts = time.time()
        for rec in reg.list_active_strict(acquire_lock=False):
            if (now_ts - rec.acquired_at) > reg.ttl_seconds or not locking.is_pid_alive(
                rec.pid, rec.process_start_time
            ):
                stale_leases += 1
    except locking.LockError as exc:
        issues.append(f"leases.json error: {redact_secrets(str(exc))}")

    worktrees_dir = bcb_dir / "worktrees"
    if worktrees_dir.is_symlink():
        issues.append("worktrees directory must not be a symlink")
    elif worktrees_dir.is_dir():
        for entry in worktrees_dir.iterdir():
            if entry.is_symlink():
                issues.append(f"symlink inside worktrees/: {entry.name}")

    bots_dir = repo / ".bots"
    checked_specs = 0
    if bots_dir.is_symlink():
        issues.append(".bots directory must not be a symlink")
    elif bots_dir.is_dir():
        for md in sorted(bots_dir.glob("*.md")):
            checked_specs += 1
            try:
                load_bot_spec(md, bots_dir)
            except BotSpecError as exc:
                issues.append(f"{md.name}: {redact_secrets(str(exc))}")

    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    targets = adapter.discover_workspaces()
    adapter_warnings = list(getattr(adapter, "last_exceptions", []))

    sidecar_dir_arg = getattr(args, "sidecar_dir", None)
    sidecar_checks = inspect_antigravity_sidecars(
        sidecar_dir=Path(sidecar_dir_arg) if sidecar_dir_arg is not None else None
    )
    issues.extend(sidecar_checks.get("errors", []))

    try:
        wake_thread = watcher.inspect_watch_thread(repo)
    except (LintError, ValueError, OSError) as exc:
        red_err = redact_secrets(str(exc))
        issues.append(f"wake_thread error: {red_err}")
        wake_thread = {
            "status": "error",
            "active": False,
            "exists": False,
            "needs_rotation": False,
            "warning": red_err,
            "error": red_err,
        }

    report: dict[str, Any] = {
        "repo": str(repo),
        "adapter": adapter.name,
        "workspaces_discovered": len(targets),
        "adapter_warnings": adapter_warnings,
        "sidecar_checks": sidecar_checks,
        "wake_thread": wake_thread,
        "git": git_proc.stdout.strip() if git_proc.returncode == 0 else "missing",
        "specs_checked": checked_specs,
        "stale_leases": stale_leases,
        "issues": issues,
        "ok": len(issues) == 0,
    }
    print(json.dumps(report, indent=2))
    return 0 if not issues else 1


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level `bcb` argument parser."""
    parser = argparse.ArgumentParser(
        prog="bcb",
        description="Better Call Bot — standalone repository worker engine.",
    )
    parser.add_argument("--version", action="version", version=f"bcb {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_init = sub.add_parser("init", help="Initialize .bcb/, .bots/, and .bot-proposals/ directories.")
    p_init.add_argument("--repo", default=".", help="Target repository path.")

    p_run = sub.add_parser("run", help="Evaluate and run a declarative .bots/<name>.md worker.")
    p_run.add_argument("bot", nargs="?", default=None, help="Bot name (stem of .bots/<name>.md).")
    p_run.add_argument("--repo", default=".")
    p_run.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_run.add_argument("--mode", choices=["semi", "auto"], default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--signal", default=None)
    p_run.add_argument("--allow-test-edit", action="store_true")
    p_run.add_argument("--task", default=None, help="Inline task goal or @path/to/task.md override.")
    p_run.add_argument("--from-inbox", action="store_true", help="Claim and run approved inbox tasks.")
    p_run.add_argument("--all", action="store_true", help="Run inbox tasks across all enabled .bots/*.md specs.")
    p_run.add_argument("--hub-dir", default=None, help="Optional Ecosystem hub root directory.")
    p_run.add_argument("--max-tasks", type=int, default=1, help="Max inbox tasks per invocation (1..20).")
    p_run.add_argument("--claim-mode", choices=["auto", "force-local"], default="auto")
    p_run.add_argument("--from-github-event", default=None, help="Path to GitHub webhook event JSON.")
    p_run.add_argument("--event-name", default=None, help="Optional GitHub event name override.")
    p_run.add_argument("--on-event", action="store_true", help="Match changed files against trigger.type=event watch_globs.")
    p_run.add_argument("--base-ref", default=None, help="Base git ref for --on-event diff.")
    p_run.add_argument("--files", default=None, help="Comma-separated repo-relative paths for --on-event.")
    p_run.add_argument("--include-working-tree", action="store_true", help="Include uncommitted changes in --on-event matching.")

    p_status = sub.add_parser("status", help="Show bot ledger, STUCK tasks, leases, and pending proposals.")
    p_status.add_argument("--repo", default=".")
    p_status.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_status.add_argument("--all-repos", action="store_true")
    p_status.add_argument("--json", action="store_true")

    p_rev = sub.add_parser("review", help="Inspect, apply, draft-PR, revise, or dismiss For Review bundles.")
    p_rev.add_argument("--repo", default=".")
    p_rev.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_rev.add_argument("--all-repos", action="store_true")
    grp = p_rev.add_mutually_exclusive_group()
    grp.add_argument("--list", action="store_true")
    grp.add_argument("--show", metavar="ID")
    grp.add_argument("--apply", metavar="ID")
    grp.add_argument("--draft-pr", metavar="ID")
    grp.add_argument("--revise", metavar="ID")
    grp.add_argument("--dismiss", metavar="ID")
    p_rev.add_argument("--reason", default="")
    p_rev.add_argument("--note", default="")
    p_rev.add_argument("--json", action="store_true", help="Emit consistent structured JSON envelope.")

    p_sched = sub.add_parser("schedule", help="Render non-destructive $0 timer or CI templates.")
    p_sched.add_argument(
        "--render",
        required=True,
        choices=[
            "systemd",
            "launchd",
            "agy-schedule",
            "github-actions",
            "github-inbox",
            "github-pr",
            "antigravity-sidecar",
            "windows-task",
        ],
    )
    p_sched.add_argument("--bot", default="default")
    p_sched.add_argument("--repo", default=None)
    p_sched.add_argument("--all-repos", action="store_true")
    p_sched.add_argument("--cron", default=None)
    p_sched.add_argument("--tz", default="UTC")
    p_sched.add_argument("--wake", choices=["none", "review", "ide"], default="none")
    p_sched.add_argument("--thread-mode", choices=["rolling", "fresh"], default=watcher.DEFAULT_THREAD_MODE)
    p_sched.add_argument("--hub-repo", default=None)
    p_sched.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_sched.add_argument("--install", action="store_true")
    p_sched.add_argument("--config-dir", default=None)
    p_sched.add_argument("--sidecar-id", default="better-call-bot-watch")

    p_watch = sub.add_parser("watch", help="Run bounded ETag hub watch tick and optional Mode 2 wake.")
    p_watch.add_argument("--repo", default=".")
    p_watch.add_argument("--all-repos", action="store_true")
    p_watch.add_argument("--wake", choices=["none", "review", "ide"], default="none")
    p_watch.add_argument("--thread-mode", choices=["rolling", "fresh"], default=watcher.DEFAULT_THREAD_MODE)
    p_watch.add_argument("--max-thread-turns", type=int, default=watcher.DEFAULT_MAX_THREAD_TURNS)
    p_watch.add_argument("--max-thread-age-days", type=int, default=watcher.DEFAULT_MAX_THREAD_AGE_DAYS)
    p_watch.add_argument("--reset-thread", action="store_true")
    p_watch.add_argument("--hub-repo", default=None)
    p_watch.add_argument("--hub-dir", default=None)
    p_watch.add_argument("--allow-public-hub", action="store_true")
    p_watch.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_watch.add_argument("--dry-run", action="store_true")
    p_watch.add_argument("--json", action="store_true", help="Output JSON (default format; accepted for CLI uniformity).")

    p_doc = sub.add_parser("doctor", help="Validate Git, locks, specs, and ToS compliance.")
    p_doc.add_argument("--repo", default=".")
    p_doc.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_doc.add_argument("--sidecar-dir", default=None)
    p_doc.add_argument("--json", action="store_true", help="Output JSON (default format; accepted for CLI uniformity).")

    p_stage = sub.add_parser("stage", help="Record live bot stage and note into .bcb/bot-ledger.json.")
    p_stage.add_argument("bot", help="Bot name (stem of .bots/<name>.md).")
    p_stage.add_argument("stage", choices=list(stop_policy.VALID_BOT_STAGES), help="Lifecycle stage name.")
    p_stage.add_argument("--repo", default=".", help="Target repository path.")
    p_stage.add_argument("--task-id", default=None, help="Optional task identifier.")
    p_stage.add_argument("--note", default=None, help="Single-line activity note (<=140 chars).")
    p_stage.add_argument("--rescue-attempted", action="store_true", help="Mark rescue_attempted=true on this bot ledger entry.")
    p_stage.add_argument("--failure-sig", default=None, help="Optional failure signature when setting stage to stuck.")
    p_stage.add_argument("--json", action="store_true")

    p_wt = sub.add_parser("worktree", help="Enforce ActionVerdict and provision an isolated .bcb/worktrees sandbox.")
    p_wt.add_argument("bot", help="Bot name (stem of .bots/<name>.md).")
    p_wt.add_argument("--repo", default=".", help="Target repository path.")
    p_wt.add_argument("--slug", default=None, help="Short slug for worktree branch name.")
    p_wt.add_argument("--base-ref", default="HEAD", help="Git ref to branch from.")
    p_wt.add_argument("--json", action="store_true")

    p_sub = sub.add_parser("submit", help="Run Gate 2A Oracle + Gate 2B Judge and publish a For Review bundle.")
    p_sub.add_argument("bot", help="Bot name (stem of .bots/<name>.md).")
    p_sub.add_argument("--repo", default=".", help="Target repository path.")
    p_sub.add_argument("--worktree", default=None, help="Path to isolated worktree under .bcb/worktrees/.")
    p_sub.add_argument("--digest-file", default=None, help="Markdown digest path for read-only project_researcher.")
    p_sub.add_argument("--summary", default=None, help="Proposal summary text.")
    p_sub.add_argument("--summary-file", default=None, help="Markdown file containing proposal summary.")
    p_sub.add_argument("--regression-test", action="append", default=[], help="Target test path proving Red-to-Green.")
    p_sub.add_argument(
        "--severity",
        choices=["security_vulnerability", "secret_exposure", "reproducible_crash", "failing_test", "edge_case_or_leak", "refactor_or_digest"],
        default=None,
        help="Optional Gate 2B severity preset override.",
    )
    p_sub.add_argument("--task-id", default=None, help="Optional task identifier.")
    p_sub.add_argument("--cleanup-on-fail", action="store_true", help="Remove worktree if Gate 2A fails.")
    p_sub.add_argument(
        "--keep-worktree-on-quarantine",
        action="store_true",
        help="Preserve worktree & branch when Gate 2B drops a proposal (exit 3).",
    )
    p_sub.add_argument(
        "--allow-test-edit",
        action="store_true",
        help="Explicit owner-approved override permitting edits to existing tests (audited in .bcb/audit.jsonl).",
    )
    p_sub.add_argument(
        "--check-alignment",
        action="store_true",
        help="Enforce Layer 2 semantic goal-vs-diff alignment check via gemini-decision-1 (fail-open offline).",
    )
    p_sub.add_argument(
        "--skip-alignment",
        action="store_true",
        help="Bypass Layer 2 semantic alignment check (audited in .bcb/audit.jsonl).",
    )
    p_sub.add_argument(
        "--allow-large-diff",
        action="store_true",
        help="Bypass Layer 1 diff churn file/LOC caps (audited in .bcb/audit.jsonl).",
    )
    p_sub.add_argument(
        "--contract-file",
        default=None,
        help="Optional non-symlink locked interface contract file for Layer 2 alignment verification.",
    )
    p_sub.add_argument("--json", action="store_true")

    p_sprint = sub.add_parser("sprint", help="Manage shared-worktree multi-bot sprint pipelines (.bcb/sprint.json).")
    sp_sub = p_sprint.add_subparsers(dest="sprint_action", required=True)

    sp_init = sp_sub.add_parser("init", help="Start a new bounded multi-bot sprint.")
    sp_init.add_argument("sprint_id", help="Unique sprint identifier.")
    sp_init.add_argument("--repo", default=".", help="Target repository path.")
    sp_init.add_argument("--goal", required=True, help="Single-line sprint goal.")
    sp_init.add_argument("--owner", default="project-manager", help="Coordinator bot name.")
    sp_init.add_argument("--max-loops", type=int, default=sprint.DEFAULT_MAX_AUDIT_LOOPS, help="Max audit loops (1..5).")
    sp_init.add_argument("--max-parallel", type=int, default=sprint.DEFAULT_MAX_PARALLEL, help="Max concurrent squad bots per department (1..6).")
    sp_init.add_argument("--force-abort", "--force-abort-existing", dest="force_abort_existing", action="store_true", help="Replace an existing active sprint.")
    sp_init.add_argument("--auto-stage", action="store_true", help="Automatically update bot-ledger stages for the sprint owner.")
    sp_init.add_argument("--json", action="store_true")

    sp_att = sp_sub.add_parser("attach-worktree", help="Attach a .bcb/worktrees/<slug> directory to the active sprint.")
    sp_att.add_argument("sprint_id", help="Active sprint identifier.")
    sp_att.add_argument("--repo", default=".", help="Target repository path.")
    sp_att.add_argument("--worktree", required=True, help="Immediate directory inside .bcb/worktrees/.")
    sp_att.add_argument("--owner", default="builder", help="Owner bot name.")
    sp_att.add_argument("--note", default=None, help="Optional handoff note.")
    sp_att.add_argument("--auto-stage", action="store_true", help="Automatically transition outgoing/incoming bot stages.")
    sp_att.add_argument("--json", action="store_true")

    sp_hand = sp_sub.add_parser("handoff", help="Advance or loop sprint phase ownership.")
    sp_hand.add_argument("sprint_id", help="Active sprint identifier.")
    sp_hand.add_argument("--repo", default=".", help="Target repository path.")
    sp_hand.add_argument("--phase", required=True, type=lambda s: s.strip().upper(), choices=list(sprint.VALID_SPRINT_PHASES), help="Target sprint phase.")
    sp_hand.add_argument("--to", required=True, dest="to_bot", help="Target bot name.")
    sp_hand.add_argument("--note", default=None, help="Optional handoff note.")
    sp_hand.add_argument("--auto-stage", action="store_true", help="Automatically transition outgoing bot to ready and incoming bot to phase stage.")
    sp_hand.add_argument("--json", action="store_true")

    sp_fan = sp_sub.add_parser("fanout", help="Dispatch a parallel department squad (1..max_parallel bots).")
    sp_fan.add_argument("sprint_id", help="Active sprint identifier.")
    sp_fan.add_argument("--repo", default=".", help="Target repository path.")
    sp_fan.add_argument("--phase", default=None, type=lambda s: s.strip().upper(), choices=list(sprint.VALID_SPRINT_PHASES), help="Target sprint phase (defaults from --department).")
    sp_fan.add_argument("--department", default=None, type=lambda s: s.strip().lower(), choices=list(sprint.VALID_DEPARTMENTS), help="Department executing this squad (selects enabled team bots if --bots omitted).")
    sp_fan.add_argument("--bots", default=None, help="Comma-separated list of concurrent bot names (e.g. logic-auditor,security-auditor,ux-qa-auditor).")
    sp_fan.add_argument("--bot-owns", action="append", default=[], help="Concurrent BUILD ownership mapping '<bot>=<glob1>,<glob2>' (repeatable).")
    sp_fan.add_argument("--note", default=None, help="Optional squad dispatch note.")
    sp_fan.add_argument("--auto-stage", action="store_true", help="Automatically stage all incoming squad bots concurrently.")
    sp_fan.add_argument("--json", action="store_true")

    sp_chk = sp_sub.add_parser("checkin", help="Check in one finished bot from an active parallel squad.")
    sp_chk.add_argument("sprint_id", help="Active sprint identifier.")
    sp_chk.add_argument("--repo", default=".", help="Target repository path.")
    sp_chk.add_argument("--bot", required=True, help="Bot name checking in.")
    sp_chk.add_argument("--note", default=None, help="Optional check-in summary.")
    sp_chk.add_argument("--auto-stage", action="store_true", help="Automatically settle the bot (idle for read-only depts, ready for build).")
    sp_chk.add_argument("--json", action="store_true")

    sp_stat = sp_sub.add_parser("status", help="Inspect current .bcb/sprint.json state.")
    sp_stat.add_argument("--repo", default=".", help="Target repository path.")
    sp_stat.add_argument("--json", action="store_true")

    sp_comp = sp_sub.add_parser("complete", help="Mark the active sprint completed.")
    sp_comp.add_argument("sprint_id", help="Active sprint identifier.")
    sp_comp.add_argument("--repo", default=".", help="Target repository path.")
    sp_comp.add_argument("--proposal-id", default=None, help="Verified For Review proposal ID produced by this sprint.")
    sp_comp.add_argument("--note", default=None, help="Optional completion note.")
    sp_comp.add_argument("--auto-stage", action="store_true", help="Automatically transition active sprint owner to ready.")
    sp_comp.add_argument("--json", action="store_true")

    sp_abort = sp_sub.add_parser("abort", help="Abort the active sprint.")
    sp_abort.add_argument("sprint_id", help="Active sprint identifier.")
    sp_abort.add_argument("--repo", default=".", help="Target repository path.")
    sp_abort.add_argument("--note", default=None, help="Optional abort reason.")
    sp_abort.add_argument("--auto-stage", action="store_true", help="Automatically transition active sprint owner to idle.")
    sp_abort.add_argument("--json", action="store_true")

    sp_clean = sp_sub.add_parser(
        "clean",
        help="Prune orphaned/aborted .bcb/worktrees and .bcb/caches while preserving active sprints and live leases.",
    )
    sp_clean.add_argument("--repo", default=".", help="Target repository path.")
    sp_clean.add_argument("--dry-run", action="store_true", help="List orphan worktrees and caches without deleting.")
    sp_clean.add_argument("--json", action="store_true")

    # Specialist Bot Factory (`bcb bot create | retire`)
    p_bot = sub.add_parser("bot", help="Create or manage specialist .bots/*.md manifests.")
    bot_sub = p_bot.add_subparsers(dest="bot_action", required=True)
    b_create = bot_sub.add_parser("create", help="Scaffold a validated specialist bot under .bots/<name>.md.")
    b_create.add_argument("name", help="Bot slug matching ^[a-z0-9][a-z0-9-]{0,63}$.")
    b_create.add_argument("--repo", default=".", help="Target repository path.")
    b_create.add_argument("--department", default=None, choices=list(sprint.VALID_DEPARTMENTS), help="Department (command|research|build|audit).")
    b_create.add_argument("--role", default="custom", help="Bot role (default: custom).")
    b_create.add_argument("--mode", default="semi", choices=["semi", "auto"], help="Execution mode (default: semi).")
    b_create.add_argument("--llm-backend", default=None, choices=["ide", "local_http", "official_api"], help="LLM backend.")
    b_create.add_argument("--llm-endpoint", default=None, help="LLM endpoint for local_http/official_api.")
    b_create.add_argument("--model-tier", default="tier_2_balanced", help="Model tier.")
    b_create.add_argument("--model-name", default=None, help="Explicit model ID (defaults to delegated Neon/Hydrogen).")
    b_create.add_argument("--thinking-effort", default=None, choices=list(THINKING_EFFORT_LEVELS), help="Thinking effort (off..max).")
    b_create.add_argument("--ephemeral", action="store_true", help="Mark as sprint-scoped ephemeral specialist for auto-retirement.")
    b_create.add_argument("--sprint-id", default=None, help="Optional sprint ID binding for ephemeral bot.")
    b_create.add_argument("--skill", action="append", default=[], help="Skill name to assign (repeatable).")
    b_create.add_argument("--goal", required=True, help="Single-line bot goal.")
    b_create.add_argument("--instructions", default="", help="Specialist instructions body.")
    b_create.add_argument("--disabled", action="store_true", help="Create manifest disabled.")
    b_create.add_argument("--force", action="store_true", help="Archive prior manifest to .bcb/spec-history/old/ and overwrite.")
    b_create.add_argument("--json", action="store_true")

    b_retire = bot_sub.add_parser("retire", help="Zero-delete archive a bot to .bots/retired/ and settle ledger.")
    b_retire.add_argument("name", help="Bot name to retire.")
    b_retire.add_argument("--repo", default=".", help="Target repository path.")
    b_retire.add_argument("--reason", default="", help="Single-line retirement reason.")
    b_retire.add_argument("--force", action="store_true", help="Retire even if pending unapplied proposals exist.")
    b_retire.add_argument("--json", action="store_true")

    # Progressive Skill Discovery (`bcb skills list`)
    p_skills = sub.add_parser("skills", help="Discover and match installed or repo-local SKILL.md metadata.")
    skills_sub = p_skills.add_subparsers(dest="skills_action", required=True)
    s_list = skills_sub.add_parser("list", help="List or match progressive skill metadata (<=4 KiB header scan).")
    s_list.add_argument("--repo", default=".", help="Target repository path.")
    s_list.add_argument("--match", default="", help="Optional task goal/query to rank relevant skills.")
    s_list.add_argument("--top-k", type=int, default=20, help="Maximum skills to return when matching (1..50).")
    s_list.add_argument(
        "--min-score",
        type=float,
        default=skills.DEFAULT_MIN_SKILL_SCORE,
        help="Minimum relevance score when --match is given (default: 0.75).",
    )
    s_list.add_argument("--json", action="store_true")

    # Opt-in Decision Router / Ranker / Visual QA / Task Alignment (`bcb decide`)
    p_dec = sub.add_parser("decide", help="Run opt-in gemini-decision-1 routing, proposal ranking, visual QA, or goal alignment (fail-open local fallback).")
    p_dec.add_argument("decide_kind", nargs="?", choices=["route", "rank", "visual", "align"], default=None, help="Optional positional decision kind (e.g. 'align').")
    p_dec.add_argument("--repo", default=".", help="Target repository path.")
    p_dec.add_argument("--kind", default=None, choices=["route", "rank", "visual", "align"], help="Decision type.")
    p_dec.add_argument("--prompt", default="", help="Task prompt or visual QA context.")
    p_dec.add_argument("--goal", default="", help="Task/sprint goal text for alignment check (alias for --prompt).")
    p_dec.add_argument("--summary", default="", help="Completed change summary for alignment check.")
    p_dec.add_argument("--worktree", default=None, help="Optional worktree path for alignment diff-stat inspection.")
    p_dec.add_argument("--contract-file", default=None, help="Optional non-symlink locked contract file for alignment check.")
    p_dec.add_argument("--screenshot", default=None, help="Path to non-symlink PNG/JPG screenshot for visual QA.")
    p_dec.add_argument("--phase", default=None, type=lambda s: s.strip().upper(), choices=list(sprint.VALID_SPRINT_PHASES), help="Optional active sprint phase for phase-coherent routing.")
    p_dec.add_argument("--department", default=None, type=lambda s: s.strip().lower(), choices=list(sprint.VALID_DEPARTMENTS), help="Optional target department for phase-coherent routing.")
    p_dec.add_argument("--json", action="store_true")

    # Opt-in Cross-Project Memory (`bcb memory index | query`)
    p_mem = sub.add_parser("memory", help="Opt-in cross-project memory index and semantic/lexical query.")
    mem_sub = p_mem.add_subparsers(dest="memory_action", required=True)
    m_idx = mem_sub.add_parser("index", help="Index sanitized workspace docs, bot specs, and proposal lessons.")
    m_idx.add_argument("--repo", default=".", help="Target repository path.")
    m_idx.add_argument("--all-repos", action="store_true", help="Index all workspaces discovered via active adapter.")
    m_idx.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    m_idx.add_argument("--json", action="store_true")

    m_qry = mem_sub.add_parser("query", help="Query indexed cross-project memory.")
    m_qry.add_argument("query", help="Natural-language query string.")
    m_qry.add_argument("--repo", default=".", help="Repository used to load .bcb/config.yaml.")
    m_qry.add_argument("--image", default=None, help="Optional reference screenshot for multimodal query.")
    m_qry.add_argument("--top-k", type=int, default=5, help="Max results to return (1..20).")
    m_qry.add_argument("--repo-filter", default=None, help="Restrict search to a single repo slug.")
    m_qry.add_argument("--json", action="store_true")

    # Proactive Concurrent Wave Orchestrator (`bcb orchestrate`)
    p_orch = sub.add_parser(
        "orchestrate",
        help="Proactively plan, activate, and render concurrent multi-bot wave sprints.",
    )
    p_orch.add_argument("goal", help="Plain-English goal for the multi-bot sprint.")
    p_orch.add_argument("--repo", default=".", help="Target repository path.")
    p_orch.add_argument("--sprint-id", default=None, help="Optional sprint identifier (auto-generated if omitted).")
    p_orch.add_argument(
        "--department",
        default=None,
        type=lambda s: s.strip().lower(),
        choices=list(sprint.VALID_DEPARTMENTS),
        help="Optional primary department override (command|research|build|audit).",
    )
    p_orch.add_argument(
        "--max-parallel",
        type=int,
        default=sprint.DEFAULT_MAX_PARALLEL,
        help="Max concurrent bots per wave (1..6).",
    )
    p_orch.add_argument(
        "--max-loops",
        type=int,
        default=sprint.DEFAULT_MAX_AUDIT_LOOPS,
        help="Max audit-fix loops (1..5).",
    )
    p_orch.add_argument(
        "--bot-owns",
        action="append",
        default=[],
        help="Optional explicit BUILD ownership mapping '<bot>=<glob1>,<glob2>' (repeatable; scopes Wave 1 strictly to named bots).",
    )
    p_orch.add_argument(
        "--no-contract-freeze",
        action="store_true",
        help="Disable the fast Wave 0.5 Interface Contract Freeze before multi-builder Wave 1.",
    )
    p_orch.add_argument(
        "--no-auto-rescue",
        action="store_true",
        help="Disable bounded 1-Shot Auto-Rescue escalation on builder or alignment failure.",
    )
    p_orch.add_argument(
        "--activate",
        action="store_true",
        help="Bootstrap sprint, worktree (for BUILD), and Wave 1 fanout immediately.",
    )
    p_orch.add_argument(
        "--spawn-ephemeral",
        action="store_true",
        help="When --activate is set, auto-create recommended ephemeral specialist bot(s).",
    )
    p_orch.add_argument(
        "--auto-stage",
        action="store_true",
        help="Update live Workshop .bcb/bot-ledger.json stages during --activate.",
    )
    p_orch.add_argument(
        "--force-abort",
        "--force-abort-existing",
        dest="force_abort_existing",
        action="store_true",
        help="Replace an existing active sprint when --activate is set.",
    )
    p_orch.add_argument(
        "--render-workflow",
        default=None,
        help="Optional .py output path for an Antigravity run_workflow concurrent wave script.",
    )
    p_orch.add_argument("--json", action="store_true")

    # Deterministic Layer 1 Watchdog (`bcb watchdog check | sweep`)
    p_wd = sub.add_parser("watchdog", help="Run deterministic Layer 1 Watchdog scope, read-only, churn, and stall checks.")
    wd_sub = p_wd.add_subparsers(dest="watchdog_action", required=True)

    wd_chk = wd_sub.add_parser("check", help="Validate worktree file-scope fence, read-only guard, and diff churn caps.")
    wd_chk.add_argument("bot", nargs="?", default=None, help="Optional single bot name to scope-check against its sprint owns.")
    wd_chk.add_argument("--repo", default=".", help="Target repository path.")
    wd_chk.add_argument("--worktree", required=True, help="Target isolated git worktree path.")
    wd_chk.add_argument("--sprint", default=None, help="Optional sprint ID whose sprint_owned_globs to enforce.")
    wd_chk.add_argument(
        "--department",
        default="build",
        type=lambda s: s.strip().lower(),
        choices=list(sprint.VALID_DEPARTMENTS),
        help="Department guard mode ('build' enforces owns+churn; 'audit'|'research'|'command' enforce 0 writes).",
    )
    wd_chk.add_argument("--since-sha", default=None, help="Optional base git SHA to diff against.")
    wd_chk.add_argument("--since-snapshot", default=None, help="Optional pre-wave worktree snapshot SHA-256 for read-only verification.")
    wd_chk.add_argument("--snapshot-only", action="store_true", help="Compute and output the worktree snapshot SHA-256 without enforcing scope/churn.")
    wd_chk.add_argument("--owns", action="append", default=[], help="Optional explicit allowed glob pattern (repeatable).")
    wd_chk.add_argument("--json", action="store_true")

    wd_swp = wd_sub.add_parser("sweep", help="Detect stalled active bots in .bcb/bot-ledger.json and optionally trip STUCK.")
    wd_swp.add_argument("--repo", default=".", help="Target repository path.")
    wd_swp.add_argument("--stall-seconds", type=int, default=None, help="Override stall threshold in seconds (defaults to config.watchdog.stage_stall_seconds).")
    wd_swp.add_argument("--auto-trip-stuck", action="store_true", help="Atomically mark stalled active bots STUCK with last_failure_sig=watchdog_stall_timeout.")
    wd_swp.add_argument("--json", action="store_true")

    wd_vis = wd_sub.add_parser("visual-check", help="Run optional local desktop+mobile DOM overlap/overflow check.")
    wd_vis.add_argument("--repo", default=".", help="Target repository path.")
    wd_vis.add_argument("--worktree", default=None, help="Optional worktree path (defaults to --repo).")
    wd_vis_target = wd_vis.add_mutually_exclusive_group(required=True)
    wd_vis_target.add_argument("--html", default=None, help="Worktree-relative .html/.htm file path.")
    wd_vis_target.add_argument("--url", default=None, help="Loopback http(s) URL (127.0.0.1 / ::1 / localhost).")
    wd_vis.add_argument("--timeout", type=int, default=30, help="Hard timeout in seconds (1..30).")
    wd_vis.add_argument("--json", action="store_true")

    return parser


def _cmd_sprint(args: argparse.Namespace) -> int:
    action = args.sprint_action
    staged: dict[str, Any] | None = None
    try:
        repo = actions.resolve_safe_repo_path(args.repo)
        prev_bot_box: dict[str, Any] = {}

        if action == "init":
            if not repo.is_dir():
                raise sprint.SprintError(f"Repository directory '{repo}' does not exist.", code="invalid_repo")
            state = sprint.init_sprint(
                repo,
                args.sprint_id,
                goal=args.goal,
                owner=args.owner,
                max_audit_loops=args.max_loops,
                max_parallel=getattr(args, "max_parallel", sprint.DEFAULT_MAX_PARALLEL),
                force_abort_existing=bool(args.force_abort_existing),
                prev_bot_out=prev_bot_box,
            )
            if getattr(args, "auto_stage", False):
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    prev_bot=prev_bot_box.get("prev_bot"),
                    outgoing_bots=prev_bot_box.get("prev_bots"),
                    outgoing_expected_task_id=prev_bot_box.get("aborted_sprint_id"),
                    next_bot=state["current_bot"],
                    outgoing_stage="idle",
                    note=f"Initialized sprint: {sprint._clip_safe_text(state['goal'], 110)}",
                )
        elif action == "attach-worktree":
            state = sprint.attach_sprint_worktree(
                repo,
                args.sprint_id,
                args.worktree,
                owner=args.owner,
                note=args.note,
                prev_bot_out=prev_bot_box,
            )
            if getattr(args, "auto_stage", False):
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    prev_bot=prev_bot_box.get("prev_bot"),
                    outgoing_bots=prev_bot_box.get("prev_bots"),
                    outgoing_expected_task_id=prev_bot_box.get("aborted_sprint_id"),
                    next_bot=state["current_bot"],
                    note=args.note or f"Worktree attached ({Path(state['shared_worktree']).name})",
                )
        elif action == "handoff":
            state = sprint.handoff_sprint(
                repo,
                args.sprint_id,
                phase=args.phase,
                to_bot=args.to_bot,
                note=args.note,
                prev_bot_out=prev_bot_box,
            )
            if getattr(args, "auto_stage", False):
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    prev_bot=prev_bot_box.get("prev_bot"),
                    outgoing_bots=prev_bot_box.get("prev_bots"),
                    outgoing_expected_task_id=prev_bot_box.get("aborted_sprint_id"),
                    next_bot=state["current_bot"],
                    note=args.note or f"Sprint {state['sprint_id']} ({state['phase']})",
                )
        elif action == "fanout":
            dept_default_phase = {
                "command": "PLAN",
                "research": "RESEARCH",
                "build": "BUILD",
                "audit": "AUDIT",
            }
            target_dept = getattr(args, "department", None)
            resolved_phase = getattr(args, "phase", None) or (
                dept_default_phase.get(target_dept) if target_dept else None
            )
            if not resolved_phase:
                raise sprint.SprintError(
                    "Provide --phase or --department for sprint fanout.",
                    code="invalid_phase",
                )
            bots_list: list[str] = []
            bot_owns: dict[str, list[str]] = {}
            if getattr(args, "bots", None):
                bots_list.extend([b.strip() for b in str(args.bots).split(",") if b.strip()])
            for raw_map in getattr(args, "bot_owns", []) or []:
                if "=" not in str(raw_map):
                    raise sprint.SprintError(
                        f"Invalid --bot-owns '{raw_map}'; expected '<bot>=<glob1>,<glob2>'.",
                        code="invalid_ownership",
                    )
                b_name, raw_pats = str(raw_map).split("=", 1)
                clean_b = b_name.strip()
                pats = [p.strip() for p in raw_pats.split(",") if p.strip()]
                if clean_b not in bots_list:
                    bots_list.append(clean_b)
                bot_owns.setdefault(clean_b, []).extend(pats)
            if not bots_list and target_dept:
                clean_id = sprint._validate_sprint_id(args.sprint_id)
                existing_sp = sprint.load_sprint_state(repo)
                if (
                    existing_sp is None
                    or existing_sp.get("status") != "active"
                    or existing_sp.get("sprint_id") != clean_id
                ):
                    raise sprint.SprintError(
                        f"Active sprint '{clean_id}' not found.",
                        code="sprint_not_active",
                    )
                bots_dir = repo / ".bots"
                if bots_dir.is_symlink():
                    raise sprint.SprintError(
                        f"Bots directory '{bots_dir}' must not be a symlink.",
                        code="symlink_rejected",
                    )
                if not bots_dir.is_dir():
                    raise sprint.SprintError(
                        f"No enabled bots found in department '{target_dept}'.",
                        code="empty_department_squad",
                    )
                ledger_path = _state_dir(repo) / "bot-ledger.json"
                if ledger_path.is_symlink():
                    raise sprint.SprintError(
                        f"Ledger path '{ledger_path}' must not be a symlink.",
                        code="symlink_rejected",
                    )
                ledger_bots: dict[str, Any] = {}
                if ledger_path.is_file():
                    raw_ledger = locking.read_json_locked(
                        ledger_path, default=lambda: {"version": 1, "bots": {}}
                    )
                    if isinstance(raw_ledger, Mapping) and isinstance(raw_ledger.get("bots"), Mapping):
                        ledger_bots = dict(raw_ledger["bots"])
                max_par = int(existing_sp.get("max_parallel", sprint.DEFAULT_MAX_PARALLEL))
                max_par = max(1, min(sprint.MAX_PARALLEL_LIMIT, max_par))
                dept_cands: list[str] = []
                for md in sorted(bots_dir.glob("*.md")):
                    if md.is_symlink() or not md.is_file():
                        continue
                    try:
                        cand_spec = load_bot_spec(md, bots_dir)
                    except (BotSpecError, OSError):
                        continue
                    if not (cand_spec.enabled and cand_spec.department == target_dept):
                        continue
                    scoped_key = f"{repo.name}::{cand_spec.name}"
                    l_entry = ledger_bots.get(scoped_key)
                    if not isinstance(l_entry, Mapping):
                        l_entry = ledger_bots.get(cand_spec.name)
                    if isinstance(l_entry, Mapping):
                        if l_entry.get("enabled") is False:
                            continue
                        l_status = str(l_entry.get("status") or "").strip().upper()
                        l_stage = str(l_entry.get("stage") or "").strip().lower()
                        if l_status in ("STUCK", "ERROR") or l_stage == "stuck":
                            continue
                    dept_cands.append(cand_spec.name)
                bots_list = sorted(dict.fromkeys(dept_cands))[:max_par]
                if not bots_list:
                    raise sprint.SprintError(
                        f"No enabled bots found in department '{target_dept}'.",
                        code="empty_department_squad",
                    )
            state = sprint.fanout_sprint(
                repo,
                args.sprint_id,
                phase=resolved_phase,
                department=target_dept,
                bots=bots_list,
                bot_owns=bot_owns or None,
                note=args.note,
                prev_bots_out=prev_bot_box,
            )
            # Stage immediately after sprint.json commit BEFORE slow skill/memory/decision I/O
            if getattr(args, "auto_stage", False):
                prev_dept = str(prev_bot_box.get("prev_department") or "")
                out_stage = "idle" if prev_dept in ("command", "research", "audit") else "ready"
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    outgoing_bots=prev_bot_box.get("prev_bots"),
                    incoming_bots=[s["bot"] for s in (state.get("active_bots") or [])],
                    outgoing_stage=out_stage,
                    note=args.note or f"Fanout {state.get('active_department')} ({state['phase']})",
                )
            matched_skills_by_bot: dict[str, list[dict[str, Any]]] = {}
            skill_coverage: dict[str, Any] = {
                "min_score": skills.DEFAULT_MIN_SKILL_SCORE,
                "filtered_low_confidence": 0,
                "skill_gap": False,
                "skill_gap_reason": None,
            }
            try:
                all_skill_metas = {s.name: s for s in skills.discover_skills(repo)}
                skill_coverage = skills.assess_skill_coverage(repo, str(state.get("goal") or ""), top_k=5)
                goal_matches = list(skill_coverage.get("matched_skills") or [])
                bots_dir_sp = repo / ".bots"
                for fb in [s["bot"] for s in (state.get("active_bots") or [])]:
                    bot_skill_items: list[dict[str, Any]] = []
                    seen_sk: set[str] = set()
                    sp_file = _resolve_bot_manifest_path(bots_dir_sp, fb) if bots_dir_sp.is_dir() else None
                    if sp_file is not None:
                        try:
                            b_sp = load_bot_spec(sp_file, bots_dir_sp)
                            for sname in b_sp.skills:
                                meta = all_skill_metas.get(sname)
                                if sname not in seen_sk:
                                    seen_sk.add(sname)
                                    bot_skill_items.append(
                                        meta.to_dict() if meta is not None else {"name": sname, "scope": "declared"}
                                    )
                        except (BotSpecError, OSError):
                            pass
                    for gm in goal_matches:
                        gname = str(gm.get("name") or "")
                        if gname and gname not in seen_sk:
                            seen_sk.add(gname)
                            bot_skill_items.append(gm)
                    if bot_skill_items:
                        matched_skills_by_bot[fb] = bot_skill_items
            except (skills.SkillError, OSError, ValueError):
                matched_skills_by_bot = {}

            memory_hints: list[dict[str, Any]] = []
            decision_advice: dict[str, Any] | None = None
            try:
                cfg_p = _state_dir(repo) / "config.yaml"
                sp_repo_cfg = load_repo_config(cfg_p, repo_root=repo) if cfg_p.exists() else RepoConfig()
                if sp_repo_cfg.intelligence.memory.enabled:
                    q_res = intelligence.query_workspace_memory(
                        str(state.get("goal") or ""),
                        config=sp_repo_cfg.intelligence.memory,
                        top_k=3,
                    )
                    memory_hints = list(q_res.get("results") or [])[:3]
                if sp_repo_cfg.intelligence.decision.enabled:
                    decision_advice = intelligence.decide_action(
                        kind="route",
                        config=sp_repo_cfg.intelligence.decision,
                        prompt=str(state.get("goal") or ""),
                        available_bots=[s["bot"] for s in (state.get("active_bots") or [])],
                        current_phase=str(state.get("phase") or ""),
                        target_department=str(state.get("active_department") or ""),
                    )
            except Exception:
                pass
        elif action == "checkin":
            chk_box: dict[str, Any] = {}
            clean_chk_bot = str(args.bot or "").strip()
            state = sprint.checkin_sprint(
                repo,
                args.sprint_id,
                bot=clean_chk_bot,
                note=args.note,
                checked_in_out=chk_box,
            )
            if getattr(args, "auto_stage", False):
                bot_dept = str(chk_box.get("department") or "build")
                out_stage = "idle" if bot_dept in ("command", "research", "audit") else "ready"
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    outgoing_bots=[clean_chk_bot],
                    outgoing_stage=out_stage,
                    note=args.note or f"Checked in {clean_chk_bot}",
                )
        elif action == "status":
            state = sprint.load_sprint_state(repo)
            if args.json:
                print(json.dumps({"ok": True, "sprint_state": state}, indent=2))
            elif state is None:
                print("No sprint state recorded.")
            else:
                pid_sfx = f" proposal={state['proposal_id']}" if state.get("proposal_id") else ""
                active_n = len(state.get("active_bots") or [])
                squad_sfx = f" squad={active_n}" if active_n > 1 else ""
                print(
                    f"Sprint {state['sprint_id']} [{state['status']}] phase={state['phase']} "
                    f"bot={state['current_bot']}{squad_sfx} loop={state['audit_loop']}/{state['max_audit_loops']}{pid_sfx}"
                )
            return 0
        elif action in ("complete", "abort"):
            term_status = "completed" if action == "complete" else "aborted"
            parts_box: dict[str, Any] = {}
            state = sprint.finish_sprint(
                repo,
                args.sprint_id,
                status=term_status,
                proposal_id=getattr(args, "proposal_id", None) if action == "complete" else None,
                note=args.note,
                participants_out=parts_box,
            )
            if getattr(args, "auto_stage", False):
                staged = sprint.auto_stage_sprint_transition(
                    repo,
                    sprint_id=state["sprint_id"],
                    phase=state["phase"],
                    prev_bot=parts_box.get("current_bot") or state.get("current_bot"),
                    settle_participants=parts_box.get("participants"),
                    terminal_status=term_status,
                    note=args.note or (f"Sprint completed ({state['proposal_id']})" if state.get("proposal_id") else f"Sprint {term_status}"),
                )
                retire_summary = actions.retire_sprint_ephemeral_bots(
                    repo,
                    state,
                    reason=f"Auto-retired on sprint {state['sprint_id']} {term_status}",
                )
            else:
                retire_summary = None
            mem_refreshed: dict[str, Any] | None = None
            if action == "complete":
                try:
                    cfg_p = _state_dir(repo) / "config.yaml"
                    sp_repo_cfg = load_repo_config(cfg_p, repo_root=repo) if cfg_p.exists() else RepoConfig()
                    if sp_repo_cfg.intelligence.memory.enabled:
                        mem_refreshed = intelligence.index_workspace_memory(
                            [repo],
                            config=sp_repo_cfg.intelligence.memory,
                        )
                except Exception:
                    mem_refreshed = None
        elif action == "clean":
            if not repo.is_dir():
                raise sprint.SprintError(f"Repository directory '{repo}' does not exist.", code="invalid_repo")
            bcb_dir = _state_dir(repo)
            dry_run = bool(getattr(args, "dry_run", False))
            lease_reg = locking.ProcessLeaseRegistry(bcb_dir / "leases.json")
            progress: dict[str, list[str]] = {"reclaimed_worktrees": [], "removed_caches": [], "removed_run_dirs": []}
            audit_warning: str | None = None
            try:
                try:
                    clean_res = worktree.clean_sprint_artifacts(
                        repo,
                        bcb_dir,
                        lease_reg,
                        dry_run=dry_run,
                        progress_out=progress,
                    )
                finally:
                    if not dry_run and (
                        progress["reclaimed_worktrees"]
                        or progress["removed_caches"]
                        or progress["removed_run_dirs"]
                    ):
                        try:
                            actions._append_audit_event(
                                repo,
                                {
                                    "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                    "action": "sprint_clean",
                                    "outcome": "cleaned",
                                    "reclaimed_worktrees": list(progress["reclaimed_worktrees"]),
                                    "removed_caches": list(progress["removed_caches"]),
                                    "removed_run_dirs": list(progress["removed_run_dirs"]),
                                    "detail": (
                                        f"Pruned {len(progress['reclaimed_worktrees'])} worktree(s), "
                                        f"{len(progress['removed_caches'])} cache dir(s), and "
                                        f"{len(progress['removed_run_dirs'])} run folder(s)."
                                    ),
                                },
                            )
                        except Exception as audit_exc:
                            audit_warning = redact_secrets(str(audit_exc))
            except (worktree.WorktreeError, OSError, locking.LockError) as exc:
                err_code = getattr(exc, "code", None) or "sprint_io_error"
                if getattr(args, "json", False) and (
                    progress["reclaimed_worktrees"]
                    or progress["removed_caches"]
                    or progress["removed_run_dirs"]
                    or audit_warning
                ):
                    err_payload: dict[str, Any] = {
                        "ok": False,
                        "error": err_code,
                        "detail": redact_secrets(str(exc)),
                        "reclaimed_worktrees": list(progress["reclaimed_worktrees"]),
                        "removed_caches": list(progress["removed_caches"]),
                        "removed_run_dirs": list(progress["removed_run_dirs"]),
                    }
                    if audit_warning:
                        err_payload["audit_warning"] = audit_warning
                    print(json.dumps(err_payload), file=sys.stderr)
                    return 1
                raise sprint.SprintError(str(exc), code=err_code) from exc

            clean_out: dict[str, Any] = {
                "ok": True,
                "repo_path": str(repo),
                "dry_run": dry_run,
                "active_sprint_worktree": clean_res["active_sprint_worktree"],
                "reclaimed_worktrees": clean_res["reclaimed_worktrees"],
                "removed_caches": clean_res["removed_caches"],
                "removed_run_dirs": list(clean_res.get("removed_run_dirs") or []),
            }
            if audit_warning:
                clean_out["audit_warning"] = audit_warning
            if args.json:
                print(json.dumps(clean_out, indent=2))
            else:
                verb = "Would prune" if dry_run else "Pruned"
                print(
                    f"{verb} {len(clean_out['reclaimed_worktrees'])} worktree(s), "
                    f"{len(clean_out['removed_caches'])} cache dir(s), and "
                    f"{len(clean_out['removed_run_dirs'])} run folder(s)."
                )
            return 0
        else:
            raise sprint.SprintError(f"Unsupported sprint action '{action}'.", code="invalid_action")
    except sprint.SprintError as exc:
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": exc.code, "detail": err_detail}
        print(json.dumps(err, indent=2) if args.json else f"Error: {err_detail}", file=sys.stderr)
        return (
            2
            if exc.code
            in (
                "sprint_already_active",
                "max_audit_loops_exceeded",
                "parallel_cap_exceeded",
                "ownership_conflict",
                "invalid_ownership",
                "invalid_department",
                "invalid_phase",
                "empty_department_squad",
                "bot_not_active",
                "worktree_escape",
                "worktree_depth",
                "symlink_rejected",
                "invalid_worktree",
                "invalid_proposal_id",
            )
            else 1
        )
    except (
        json.JSONDecodeError,
        locking.LockError,
        actions.ActionError,
        BotSpecError,
        ValueError,
        OSError,
        UnicodeDecodeError,
    ) as exc:
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": "sprint_io_error", "detail": err_detail}
        print(json.dumps(err, indent=2) if args.json else f"Error: {err_detail}", file=sys.stderr)
        return 1

    out: dict[str, Any] = {"ok": True, "sprint_state": state}
    if action == "fanout":
        out["fanned_out"] = [s["bot"] for s in (state.get("active_bots") or [])]
        out["matched_skills"] = matched_skills_by_bot
        out["skill_gap"] = bool(skill_coverage.get("skill_gap", False))
        out["filtered_low_confidence"] = int(skill_coverage.get("filtered_low_confidence", 0))
        if skill_coverage.get("skill_gap_reason"):
            out["skill_gap_reason"] = skill_coverage["skill_gap_reason"]
        if memory_hints:
            out["memory_hints"] = memory_hints
        if decision_advice is not None:
            out["decision_advice"] = decision_advice
    elif action == "checkin":
        out["remaining_active_bots"] = [s["bot"] for s in (state.get("active_bots") or [])]
    elif action in ("complete", "abort"):
        if retire_summary is not None:
            out["retired_bots"] = retire_summary["retired"]
            if retire_summary["skipped"]:
                out["retire_skipped"] = retire_summary["skipped"]
        if mem_refreshed is not None:
            out["memory_refreshed"] = mem_refreshed
    if staged is not None:
        out["auto_staged"] = staged
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        pid_sfx = f" proposal={state['proposal_id']}" if state.get("proposal_id") else ""
        print(
            f"Sprint {state['sprint_id']} [{state['status']}] -> phase={state['phase']} "
            f"bot={state['current_bot']} loop={state['audit_loop']}/{state['max_audit_loops']}{pid_sfx}"
        )
    return 0


def _cmd_bot(args: argparse.Namespace) -> int:
    if args.bot_action == "retire":
        try:
            res = actions.retire_bot(
                args.repo,
                args.name,
                reason=args.reason,
                force=bool(args.force),
            )
        except (actions.ActionError, BotSpecError, LintError, ValueError, OSError) as exc:
            err = {"ok": False, "error": "bot_retire_error", "detail": redact_secrets(str(exc))}
            print(json.dumps(err, indent=2) if args.json else f"Error: {redact_secrets(str(exc))}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Retired bot '{res['bot_name']}' -> {res['retired_path']}")
        return 0

    if args.bot_action != "create":
        print(f"Error: unsupported bot action '{args.bot_action}'.", file=sys.stderr)
        return 1
    try:
        res = actions.create_specialist_bot(
            args.repo,
            name=args.name,
            department=args.department,
            role=args.role,
            mode=args.mode,
            llm_backend=args.llm_backend,
            llm_endpoint=args.llm_endpoint,
            model_tier=args.model_tier,
            model_name=args.model_name,
            thinking_effort=args.thinking_effort,
            ephemeral=bool(args.ephemeral),
            ephemeral_sprint_id=args.sprint_id,
            skills=tuple(args.skill or ()),
            goal=args.goal,
            instructions=args.instructions,
            enabled=not bool(args.disabled),
            force=bool(args.force),
        )
    except (actions.ActionError, BotSpecError, LintError, ValueError, OSError) as exc:
        err = {"ok": False, "error": "bot_create_error", "detail": redact_secrets(str(exc))}
        print(json.dumps(err, indent=2) if args.json else f"Error: {redact_secrets(str(exc))}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Created specialist bot '{res['bot_name']}' ({res['department']} · {res['model_name']}) at {res['path']}")
    return 0


def _cmd_skills(args: argparse.Namespace) -> int:
    if args.skills_action != "list":
        err_msg = f"unsupported skills action '{args.skills_action}'."
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": "invalid_action", "detail": err_msg}, indent=2), file=sys.stderr)
        else:
            print(f"Error: {err_msg}", file=sys.stderr)
        return 1
    try:
        repo = actions.resolve_safe_repo_path(args.repo)
        query = str(getattr(args, "match", "") or "").strip()
        min_score = float(getattr(args, "min_score", skills.DEFAULT_MIN_SKILL_SCORE))
        coverage: dict[str, Any] | None = None
        if query:
            coverage = skills.assess_skill_coverage(
                repo,
                query,
                top_k=int(getattr(args, "top_k", 20)),
                min_score=min_score,
            )
            items = list(coverage["matched_skills"])
        else:
            found = skills.discover_skills(repo)
            items = [s.to_dict() for s in found]
    except (actions.ActionError, skills.SkillError, ValueError, OSError) as exc:
        err = {"ok": False, "error": "skills_list_error", "detail": redact_secrets(str(exc))}
        print(json.dumps(err, indent=2, allow_nan=False) if args.json else f"Error: {redact_secrets(str(exc))}", file=sys.stderr)
        return 2
    if args.json:
        payload: dict[str, Any] = {
            "ok": True,
            "repo_path": str(repo),
            "count": len(items),
            "skills": items,
        }
        if coverage is not None:
            payload["min_score"] = coverage["min_score"]
            payload["skill_gap"] = coverage["skill_gap"]
            payload["skill_gap_reason"] = coverage["skill_gap_reason"]
            payload["filtered_low_confidence"] = coverage["filtered_low_confidence"]
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        for item in items:
            print(f"{item['name']} ({item['scope']}): {item['description']}")
    return 0


def _read_redacted_contract_file(raw_path: str, *, max_bytes: int = 4096) -> str:
    """Safely read `--contract-file` with `O_NOFOLLOW`, redact secrets BEFORE truncating to `max_bytes` UTF-8."""
    cf_path = _assert_no_symlink_file_path(raw_path, "--contract-file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(cf_path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Invalid --contract-file '{raw_path}': must be a regular file.")
        if st.st_size > MAX_NOTE_BYTES:
            raise ValueError(f"Invalid --contract-file '{raw_path}': exceeds {MAX_NOTE_BYTES} byte limit.")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw_bytes = fh.read(MAX_NOTE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    text = raw_bytes.decode("utf-8")
    redacted = redact_secrets(text)
    return watchdog._truncate_utf8_bytes(redacted, max_bytes)


def _resolve_safe_worktree_dir(raw: str, repo: Path, *, label: str = "--worktree") -> Path:
    """Validate a `--worktree` directory path: reject null bytes, `..`, any symlink ancestor, BCB_ALLOWED_ROOT escapes, and verify git repo ownership."""
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError(f"Invalid {label}: path must be non-empty and free of null bytes.")
    if ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Invalid {label} '{raw}': '..' traversal is forbidden.")
    p_abs = Path(os.path.abspath(Path(raw)))
    cur = p_abs
    while True:
        is_os_root_link = (
            (sys.platform == "darwin" and str(cur) in {"/tmp", "/var", "/etc"})
            or str(cur) == "/home"
        )
        if cur.is_symlink() and not is_os_root_link:
            raise ValueError(f"Invalid {label} '{raw}': symlink component '{cur}' is forbidden.")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    try:
        st = os.lstat(p_abs)
    except OSError as exc:
        raise ValueError(f"Invalid {label} '{raw}': directory missing or inaccessible.") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"Invalid {label} '{raw}': must be an existing directory (not symlink/file).")
    wt_real = Path(os.path.realpath(p_abs))
    allowed_root = os.environ.get("BCB_ALLOWED_ROOT", "").strip()
    if allowed_root:
        allowed_real = Path(os.path.realpath(Path(allowed_root).expanduser()))
        try:
            wt_real.relative_to(allowed_real)
        except ValueError as exc:
            raise ValueError(f"Invalid {label} '{raw}': escapes BCB_ALLOWED_ROOT.") from exc
    common_real = worktree.resolve_git_common_dir(wt_real)
    repo_common_real = worktree.resolve_git_common_dir(repo)
    if common_real is None or repo_common_real is None or common_real != repo_common_real:
        raise ValueError(f"Worktree '{raw}' does not belong to repository '{repo}'.")
    return wt_real


def _cmd_decide(args: argparse.Namespace) -> int:
    try:
        kind = getattr(args, "kind", None) or getattr(args, "decide_kind", None)
        if not kind:
            raise ValueError("Specify decision kind via positional 'align|route|rank|visual' or --kind.")
        repo = actions.resolve_safe_repo_path(args.repo)
        cfg = load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)
        available_bots: list[str] = []
        bots_dir = repo / ".bots"
        if bots_dir.is_dir() and not bots_dir.is_symlink():
            for md in sorted(bots_dir.glob("*.md")):
                if md.is_symlink() or not md.is_file():
                    continue
                try:
                    loaded_spec = load_bot_spec(md, bots_dir)
                except (BotSpecError, OSError):
                    continue
                if loaded_spec.enabled:
                    available_bots.append(loaded_spec.name)
        proposals: list[dict[str, Any]] = []
        if kind == "rank":
            state = actions.get_dashboard_state(repo_path=repo, run_conflict_tagger=False)
            proposals = list(state.get("proposals") or [])
        prompt_text = str(getattr(args, "goal", "") or getattr(args, "prompt", "") or "")
        summary_text = str(getattr(args, "summary", "") or "")
        files_touched: list[str] | None = None
        diff_stat = ""
        contract_text = ""
        if kind == "align":
            raw_cf = getattr(args, "contract_file", None)
            if raw_cf:
                contract_text = _read_redacted_contract_file(str(raw_cf))
            raw_wt_arg = getattr(args, "worktree", None)
            if raw_wt_arg:
                wt_real = _resolve_safe_worktree_dir(str(raw_wt_arg), repo, label="--worktree")
                main_head, _ = _read_git_head_and_branch(repo)
                mb_proc = locking.run_noninteractive_subprocess(
                    ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "--no-optional-locks", "merge-base", main_head, "HEAD"],
                    cwd=wt_real,
                    timeout=15.0,
                )
                base_sha = mb_proc.stdout.strip() if mb_proc.returncode == 0 and mb_proc.stdout.strip() else main_head
                files_touched = list(extract_worktree_changed_files(wt_real, base_sha))
                untracked_align = watchdog._list_untracked_files(wt_real)
                diff_stat = watchdog.compute_worktree_diff_stat(
                    wt_real,
                    base_sha,
                    max_bytes=4096,
                    untracked_files=untracked_align,
                )
        res = intelligence.decide_action(
            kind=kind,
            config=cfg.intelligence.decision,
            prompt=prompt_text,
            available_bots=available_bots,
            proposals=proposals,
            screenshot_path=args.screenshot,
            current_phase=getattr(args, "phase", None),
            target_department=getattr(args, "department", None),
            summary=summary_text,
            files_touched=files_touched,
            diff_stat=diff_stat,
            contract=contract_text,
        )
    except (
        actions.ActionError,
        BotSpecError,
        worktree.WorktreeError,
        locking.LockError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        OSError,
        intelligence.sqlite3.Error,
    ) as exc:
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": "decide_error", "detail": err_detail}
        print(json.dumps(err, indent=2) if args.json else f"Error: {err_detail}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"[{res['claim_boundary']}] {json.dumps(res['decision'])}")
    return 0


def _cmd_watchdog(args: argparse.Namespace) -> int:
    try:
        repo = actions.resolve_safe_repo_path(args.repo)
        cfg = load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)
        if args.watchdog_action == "sweep":
            stall_s = args.stall_seconds if args.stall_seconds is not None else cfg.watchdog.stage_stall_seconds
            if isinstance(stall_s, bool) or not isinstance(stall_s, int) or stall_s < 1:
                raise ValueError("--stall-seconds must be a positive integer.")
            res = watchdog.sweep_stalled_bots(
                _state_dir(repo) / "bot-ledger.json",
                stall_seconds=stall_s,
                auto_trip_stuck=bool(getattr(args, "auto_trip_stuck", False)),
            )
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"Watchdog sweep: {len(res['stalled'])} stalled, "
                    f"{len(res['tripped_stuck'])} tripped STUCK."
                )
            return 0

        if args.watchdog_action == "visual-check":
            wt_arg = getattr(args, "worktree", None)
            wt_dir = _resolve_safe_worktree_dir(str(wt_arg), repo, label="--worktree") if wt_arg else repo
            raw_timeout = getattr(args, "timeout", 30)
            if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, int) or not (1 <= raw_timeout <= 30):
                err_msg = "--timeout must be an integer in [1, 30]."
                print(
                    json.dumps({"ok": False, "error": "invalid_timeout", "detail": err_msg}, indent=2)
                    if args.json
                    else f"Error: {err_msg}",
                    file=sys.stderr,
                )
                return 2
            try:
                vis_res = watchdog.run_visual_overlap_check(
                    wt_dir,
                    html_rel_path=getattr(args, "html", None),
                    loopback_url=getattr(args, "url", None),
                    timeout_seconds=raw_timeout,
                )
            except watchdog.VisualCheckContainmentError as exc:
                err_msg = redact_secrets(str(exc))
                print(
                    json.dumps({"ok": False, "error": exc.code, "detail": err_msg}, indent=2)
                    if args.json
                    else f"Error: {err_msg}",
                    file=sys.stderr,
                )
                return 2
            print(json.dumps(vis_res, indent=2) if args.json else (
                f"Visual check skipped ({vis_res.get('reason')})."
                if vis_res.get("skipped")
                else f"Visual check {'passed' if vis_res.get('passed') else 'found issues'} ({len(vis_res.get('issues') or [])})."
            ))
            return 0

        if args.watchdog_action != "check":
            raise ValueError(f"Unsupported watchdog action '{args.watchdog_action}'.")

        wt_real = _resolve_safe_worktree_dir(str(args.worktree), repo, label="--worktree")

        if getattr(args, "snapshot_only", False):
            snap_hash = watchdog.compute_worktree_snapshot_hash(wt_real)
            out_snap = {
                "ok": True,
                "gate": "watchdog_snapshot",
                "snapshot_hash": snap_hash,
            }
            print(json.dumps(out_snap, indent=2) if args.json else snap_hash)
            return 0

        dept = str(getattr(args, "department", "build") or "build").strip().lower()
        since_snap = getattr(args, "since_snapshot", None)

        # Short-circuit read-only snapshot comparison BEFORE running merge-base / diff / extra status subprocesses.
        if dept in watchdog.READONLY_DEPARTMENTS and since_snap:
            cur_snap = watchdog.compute_worktree_snapshot_hash(wt_real)
            if cur_snap == str(since_snap).strip():
                out_ro = {
                    "ok": True,
                    "gate": "watchdog_readonly",
                    "department": dept,
                    "checked_files": [],
                    "files_count": 0,
                    "diff_loc": 0,
                }
                print(json.dumps(out_ro, indent=2) if args.json else f"Watchdog read-only check passed ({dept}).")
                return 0

        since_sha_raw = getattr(args, "since_sha", None)
        if since_sha_raw is not None:
            since_sha = str(since_sha_raw).strip()
            if not re.match(r"^[0-9a-fA-F]{4,64}$", since_sha):
                raise ValueError(f"Invalid --since-sha '{since_sha_raw}'.")
            base_sha = since_sha
        else:
            main_head, _ = _read_git_head_and_branch(repo)
            mb_proc = locking.run_noninteractive_subprocess(
                ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "--no-optional-locks", "merge-base", main_head, "HEAD"],
                cwd=wt_real,
                timeout=15.0,
            )
            base_sha = mb_proc.stdout.strip() if mb_proc.returncode == 0 and mb_proc.stdout.strip() else main_head

        all_changed = list(extract_worktree_changed_files(wt_real, base_sha))

        if dept in watchdog.READONLY_DEPARTMENTS:
            ro_filtered = [p for p in all_changed if not watchdog._is_snapshot_ignored_path(p)]
            ro_changed = (ro_filtered or ["<worktree_mutated>"]) if since_snap else ro_filtered
            ro_res = watchdog.check_scope_fence(ro_changed, (), department=dept)
            if not ro_res["ok"]:
                print(
                    json.dumps(ro_res, indent=2)
                    if args.json
                    else f"Error: Watchdog readonly_violation: {', '.join(ro_res['offending_paths'])}",
                    file=sys.stderr,
                )
                return 2
            out_ro = {
                "ok": True,
                "gate": "watchdog_readonly",
                "department": dept,
                "checked_files": [],
                "files_count": 0,
                "diff_loc": 0,
            }
            print(json.dumps(out_ro, indent=2) if args.json else f"Watchdog read-only check passed ({dept}).")
            return 0

        raw_owns = getattr(args, "owns", None) or []
        req_sid_raw = getattr(args, "sprint", None)
        req_sid = str(req_sid_raw).strip() if req_sid_raw is not None else ""
        target_bot_raw = getattr(args, "bot", None)
        target_bot = str(target_bot_raw).strip() if target_bot_raw is not None else ""
        scope_requested = bool(raw_owns) or (req_sid_raw is not None) or (target_bot_raw is not None)

        allowed_patterns: list[str] = []
        for pat in raw_owns:
            if isinstance(pat, str) and pat.strip():
                allowed_patterns.append(pat.strip())
        if raw_owns and not allowed_patterns:
            raise ValueError("Explicit --owns contained no valid non-empty glob patterns.")

        if not allowed_patterns:
            sp_state = sprint.load_sprint_state(repo)
            if req_sid_raw is not None:
                if not req_sid:
                    raise ValueError("Explicit --sprint must be a non-empty sprint ID.")
                if not isinstance(sp_state, Mapping) or sp_state.get("sprint_id") != req_sid:
                    raise ValueError(
                        f"Sprint '{req_sid}' does not match active sprint state (fail-closed scope fence)."
                    )
            if target_bot_raw is not None and not target_bot:
                raise ValueError("Positional bot argument must be non-empty.")

            if isinstance(sp_state, Mapping) and (not req_sid or sp_state.get("sprint_id") == req_sid):
                owned_map = sp_state.get("sprint_owned_globs")
                if target_bot:
                    if isinstance(owned_map, Mapping) and isinstance(owned_map.get(target_bot), (list, tuple)):
                        for p in owned_map[target_bot]:
                            if isinstance(p, str) and p.strip() and p.strip() not in allowed_patterns:
                                allowed_patterns.append(p.strip())
                    for slot in sp_state.get("active_bots") or ():
                        if isinstance(slot, Mapping) and slot.get("bot") == target_bot:
                            for p in slot.get("owns") or ():
                                if isinstance(p, str) and p.strip() and p.strip() not in allowed_patterns:
                                    allowed_patterns.append(p.strip())
                else:
                    if isinstance(owned_map, Mapping):
                        for pats in owned_map.values():
                            if isinstance(pats, (list, tuple)):
                                for p in pats:
                                    if isinstance(p, str) and p.strip() and p.strip() not in allowed_patterns:
                                        allowed_patterns.append(p.strip())
                    for slot in sp_state.get("active_bots") or ():
                        if isinstance(slot, Mapping):
                            for p in slot.get("owns") or ():
                                if isinstance(p, str) and p.strip() and p.strip() not in allowed_patterns:
                                    allowed_patterns.append(p.strip())

        untracked_wd = watchdog._list_untracked_files(wt_real)
        valid_allowed_patterns = [p for p in allowed_patterns if watchdog._normalize_pattern(p)]
        if scope_requested and not valid_allowed_patterns:
            new_tests = watchdog.discover_net_new_test_files(
                wt_real,
                base_sha,
                all_changed,
                untracked_files=untracked_wd,
            )
            scope_res = watchdog.check_scope_fence(
                all_changed,
                [],
                department="build",
                allow_new_test_files=True,
                new_test_files=new_tests,
            )
            if not scope_res["ok"]:
                print(
                    json.dumps(scope_res, indent=2)
                    if args.json
                    else f"Error: Watchdog scope_fence_violation: {', '.join(scope_res['offending_paths'])}",
                    file=sys.stderr,
                )
                return 2
            raise ValueError(
                "No valid sprint_owned_globs found for requested scope check "
                f"(sprint={req_sid or '<active>'}, bot={target_bot or '<any>'})."
            )

        if valid_allowed_patterns:
            new_tests = watchdog.discover_net_new_test_files(
                wt_real,
                base_sha,
                all_changed,
                untracked_files=untracked_wd,
            )
            scope_res = watchdog.check_scope_fence(
                all_changed,
                valid_allowed_patterns,
                department="build",
                allow_new_test_files=True,
                new_test_files=new_tests,
            )
            if not scope_res["ok"]:
                print(
                    json.dumps(scope_res, indent=2)
                    if args.json
                    else f"Error: Watchdog scope_fence_violation: {', '.join(scope_res['offending_paths'])}",
                    file=sys.stderr,
                )
                return 2

        diff_loc = watchdog.compute_worktree_diff_loc(wt_real, base_sha, untracked_files=untracked_wd)
        churn_res = watchdog.check_diff_churn(
            all_changed,
            diff_loc,
            max_files=cfg.watchdog.max_changed_files_per_submit,
            max_loc=cfg.watchdog.max_diff_loc_per_submit,
        )
        if not churn_res["ok"]:
            print(
                json.dumps(churn_res, indent=2)
                if args.json
                else f"Error: Watchdog diff_churn_exceeded ({churn_res['files_count']} files, {churn_res['diff_loc']} LOC)",
                file=sys.stderr,
            )
            return 2

        out_ok = {
            "ok": True,
            "gate": "watchdog_scope",
            "checked_files": all_changed,
            "files_count": len(all_changed),
            "diff_loc": diff_loc,
            "allowed_patterns": valid_allowed_patterns,
        }
        print(
            json.dumps(out_ok, indent=2)
            if args.json
            else f"Watchdog check passed ({len(all_changed)} files, {diff_loc} LOC)."
        )
        return 0
    except (
        actions.ActionError,
        sprint.SprintError,
        BotSpecError,
        worktree.WorktreeError,
        locking.LockError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        OSError,
    ) as exc:
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": "watchdog_error", "detail": err_detail}
        print(json.dumps(err, indent=2) if getattr(args, "json", False) else f"Error: {err_detail}", file=sys.stderr)
        return 2


def _cmd_memory(args: argparse.Namespace) -> int:
    try:
        repo = actions.resolve_safe_repo_path(args.repo)
        cfg = load_repo_config(repo / ".bcb" / "config.yaml", repo_root=repo)
        if args.memory_action == "index":
            roots: list[Path] = [repo]
            if getattr(args, "all_repos", False):
                adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
                discovered = adapter.discover_workspaces()
                if discovered:
                    roots = [t.repo_path for t in discovered]
            res = intelligence.index_workspace_memory(roots, config=cfg.intelligence.memory)
        elif args.memory_action == "query":
            res = intelligence.query_workspace_memory(
                args.query,
                config=cfg.intelligence.memory,
                top_k=args.top_k,
                repo_filter=args.repo_filter,
                image_path=args.image,
            )
        else:
            raise ValueError(f"Unsupported memory action '{args.memory_action}'.")
    except (actions.ActionError, BotSpecError, ValueError, OSError, intelligence.sqlite3.Error) as exc:
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": "memory_error", "detail": err_detail}
        print(json.dumps(err, indent=2) if args.json else f"Error: {err_detail}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(json.dumps(res, indent=2))
    return 0


def _cmd_orchestrate(args: argparse.Namespace) -> int:
    try:
        wf_path = getattr(args, "render_workflow", None)
        validated_wf_path = (
            orchestrator._assert_safe_workflow_output_path(wf_path)
            if wf_path is not None
            else None
        )
        raw_bot_owns = getattr(args, "bot_owns", None) or []
        if len(raw_bot_owns) > sprint.MAX_PARALLEL_LIMIT * orchestrator.MAX_OWN_PATTERNS_PER_BOT:
            raise orchestrator.OrchestratorError(
                "Too many --bot-owns entries supplied.",
                code="invalid_ownership",
            )
        explicit_owns: dict[str, list[str]] = {}
        for raw_map in raw_bot_owns:
            if not isinstance(raw_map, str) or "=" not in raw_map:
                raise orchestrator.OrchestratorError(
                    f"Invalid --bot-owns '{raw_map}'; expected '<bot>=<glob1>,<glob2>'.",
                    code="invalid_ownership",
                )
            b_part, pats_part = raw_map.split("=", 1)
            b_name = b_part.strip()
            if not BOT_NAME_RE.match(b_name):
                raise orchestrator.OrchestratorError(
                    f"Invalid bot name '{b_name}' in --bot-owns.",
                    code="invalid_ownership",
                )
            pats = [p.strip() for p in pats_part.split(",") if p.strip()]
            if not pats:
                raise orchestrator.OrchestratorError(
                    f"Invalid --bot-owns '{raw_map}'; bot name and at least one path/glob are required.",
                    code="invalid_ownership",
                )
            bucket = explicit_owns.setdefault(b_name, [])
            bucket.extend(pats)
            if len(bucket) > orchestrator.MAX_OWN_PATTERNS_PER_BOT:
                raise orchestrator.OrchestratorError(
                    f"Too many ownership patterns for '{b_name}' (max {orchestrator.MAX_OWN_PATTERNS_PER_BOT}).",
                    code="invalid_ownership",
                )
        if len(explicit_owns) > sprint.MAX_PARALLEL_LIMIT:
            raise orchestrator.OrchestratorError(
                f"Too many distinct bots in --bot-owns (max {sprint.MAX_PARALLEL_LIMIT}).",
                code="invalid_ownership",
            )

        contract_freeze = not bool(getattr(args, "no_contract_freeze", False))
        auto_rescue = False if getattr(args, "no_auto_rescue", False) else None
        if getattr(args, "activate", False):
            plan = orchestrator.activate_orchestration(
                args.repo,
                args.goal,
                sprint_id=args.sprint_id,
                department=args.department,
                max_parallel=args.max_parallel,
                max_audit_loops=args.max_loops,
                explicit_bot_owns=explicit_owns or None,
                contract_freeze=contract_freeze,
                auto_rescue=auto_rescue,
                spawn_ephemeral=bool(getattr(args, "spawn_ephemeral", False)),
                auto_stage=bool(getattr(args, "auto_stage", False)),
                force_abort_existing=bool(getattr(args, "force_abort_existing", False)),
            )
        else:
            plan = orchestrator.plan_orchestration(
                args.repo,
                args.goal,
                sprint_id=args.sprint_id,
                department=args.department,
                max_parallel=args.max_parallel,
                max_audit_loops=args.max_loops,
                explicit_bot_owns=explicit_owns or None,
                contract_freeze=contract_freeze,
                auto_rescue=auto_rescue,
            )

        if validated_wf_path is not None:
            orchestrator.render_antigravity_workflow_script(plan, output_path=validated_wf_path)
            plan["workflow_script_path"] = str(validated_wf_path)
    except (
        orchestrator.OrchestratorError,
        sprint.SprintError,
        actions.ActionError,
        BotSpecError,
        worktree.WorktreeError,
        ValueError,
        OSError,
    ) as exc:
        err_code = getattr(exc, "code", "orchestrate_error")
        err_detail = redact_secrets(str(exc))
        err = {"ok": False, "error": err_code, "detail": err_detail}
        print(json.dumps(err, indent=2) if args.json else f"Error: {err_detail}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        w1 = plan["waves"][0] if plan.get("waves") else {}
        bots_s = ", ".join(w["bot"] for w in (w1.get("workers") or []))
        status_s = "ACTIVATED" if plan.get("activated") else "PLANNED"
        print(
            f"[{status_s}] Sprint {plan['sprint_id']} ({plan['primary_department']}) "
            f"Wave 1 ({w1.get('phase')}): {bots_s}"
        )
        if plan.get("worktree_path"):
            print(f"Worktree: {plan['worktree_path']}")
        if plan.get("workflow_script_path"):
            print(f"Workflow: {plan['workflow_script_path']}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `bcb` CLI."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "review":
            return _cmd_review(args)
        if args.command == "schedule":
            return _cmd_schedule(args)
        if args.command == "watch":
            return _cmd_watch(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "stage":
            return _cmd_stage(args)
        if args.command == "worktree":
            return _cmd_worktree(args)
        if args.command == "submit":
            return _cmd_submit(args)
        if args.command == "sprint":
            return _cmd_sprint(args)
        if args.command == "bot":
            return _cmd_bot(args)
        if args.command == "skills":
            return _cmd_skills(args)
        if args.command == "decide":
            return _cmd_decide(args)
        if args.command == "memory":
            return _cmd_memory(args)
        if args.command == "orchestrate":
            return _cmd_orchestrate(args)
        if args.command == "watchdog":
            return _cmd_watchdog(args)
        parser.print_help()
        return 0
    except (
        BotSpecError,
        ActionVerdictError,
        github_trigger.GitHubTriggerAuthError,
        LintError,
        bundler.BundleError,
        worktree.WorktreeError,
        locking.LockError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        FileNotFoundError,
        OSError,
    ) as exc:
        err_detail = redact_secrets(str(exc))
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": type(exc).__name__, "detail": err_detail}, indent=2), file=sys.stderr)
        else:
            print(f"Error: {err_detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
