"""Terminal CLI (`bcb`) with full parity for init, run, status, review, schedule, and doctor."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Literal

from better_call_bot import __version__
from better_call_bot.action_gate import ActionVerdict, ActionVerdictError, evaluate_action_verdict
from better_call_bot.adapters import resolve_adapter
from better_call_bot.gates import dispatch, stop_policy
from better_call_bot.linter import LintError
from better_call_bot.scheduler import render_schedule
from better_call_bot.spec import BOT_NAME_RE, BotSpec, BotSpecError, RepoConfig, load_bot_spec, load_repo_config
from better_call_bot.storage import bundler, locking, worktree
from better_call_bot.workers import (
    LLMBridgeError,
    invoke_llm,
    run_bug_hunter,
    run_project_researcher,
    run_recursive_improver,
    run_security_hunter,
)

_SAFE_BOT_BRANCH_RE = re.compile(r"^bot/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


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
    repo = Path(args.repo).resolve()
    bcb_dir = _state_dir(repo)
    bots_dir = repo / ".bots"
    p_dir = _proposals_dir(repo)

    bcb_dir.mkdir(parents=True, exist_ok=True)
    bots_dir.mkdir(parents=True, exist_ok=True)
    p_dir.mkdir(parents=True, exist_ok=True)

    cfg_path = bcb_dir / "config.yaml"
    if not cfg_path.exists():
        cfg_path.write_text(
            "version: 1\n"
            "default_mode: semi\n"
            "worker_overrides: {}\n"
            "oracle:\n"
            "  test_command: [\"pytest\", \"-q\"]\n"
            "  lint_command: []\n"
            "judge:\n"
            "  min_oracle_score: 0.75\n"
            "  borderline_critique_enabled: false\n",
            encoding="utf-8",
        )
    ledger_path = bcb_dir / "bot-ledger.json"
    if not ledger_path.exists():
        locking.atomic_write_json(ledger_path, {"version": 1, "bots": {}})

    print(f"Initialized BCB workspace in {repo}")
    return 0


def _dispatch_worker(
    repo: Path,
    bcb_dir: Path,
    p_dir: Path,
    bot_spec: BotSpec,
    verdict: ActionVerdict,
    repo_cfg: RepoConfig,
) -> tuple[str, str | None, str, int]:
    """Execute the resolved worker role and return `(status, proposal_id, detail, tokens_used)`."""
    if bot_spec.role == "project_researcher":
        res = run_project_researcher(repo, bcb_dir, p_dir, bot_spec, verdict)
        return res.status, res.proposal_id, res.detail, 0

    if verdict.resolved_mode == "semi":
        if bot_spec.role == "bug_hunter":
            res = run_bug_hunter(repo, bcb_dir, p_dir, bot_spec, verdict)
        elif bot_spec.role == "security_hunter":
            res = run_security_hunter(repo, bcb_dir, p_dir, bot_spec, verdict)
        elif bot_spec.role == "recursive_improver":
            res = run_recursive_improver(repo, bcb_dir, p_dir, bot_spec, verdict)
        else:
            res = run_project_researcher(repo, bcb_dir, p_dir, bot_spec, verdict)
        return res.status, res.proposal_id, res.detail, 0

    # mode: auto code-editing worker invokes bounded LLM bridge to propose worktree changes
    messages = [
        {"role": "system", "content": bot_spec.instructions or bot_spec.goal},
        {"role": "user", "content": f"Goal: {bot_spec.goal}"},
    ]
    llm_resp = invoke_llm(verdict, bot_spec, messages)
    tokens_used = llm_resp.total_tokens

    def _apply_llm_patch(handle: worktree.WorktreeHandle, _attempt: int = 0) -> str:
        # Apply unified diff if model returned one; otherwise summarize observation.
        content = llm_resp.content.strip()
        if content.startswith(("--- ", "diff --git ")):
            proc = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=handle.path,
                input=content,
                capture_output=True,
                text=True,
                shell=False,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git apply failed: {(proc.stderr or proc.stdout).strip()}")
        return content[:500] or f"Executed {bot_spec.role}."

    if bot_spec.role == "bug_hunter":
        res = run_bug_hunter(
            repo,
            bcb_dir,
            p_dir,
            bot_spec,
            verdict,
            candidate_fn=_apply_llm_patch,
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    elif bot_spec.role == "security_hunter":
        res = run_security_hunter(
            repo,
            bcb_dir,
            p_dir,
            bot_spec,
            verdict,
            candidate_fn=_apply_llm_patch,
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    elif bot_spec.role == "recursive_improver":
        res = run_recursive_improver(
            repo,
            bcb_dir,
            p_dir,
            bot_spec,
            verdict,
            candidate_fn=lambda h: _apply_llm_patch(h, 0),
            test_command=repo_cfg.test_command,
            lint_command=repo_cfg.lint_command or None,
        )
    else:
        res = run_project_researcher(repo, bcb_dir, p_dir, bot_spec, verdict)
    return res.status, res.proposal_id, res.detail, tokens_used


def _cmd_run(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not BOT_NAME_RE.match(args.bot.strip()):
        print(f"Error: invalid bot name '{args.bot}'.", file=sys.stderr)
        return 1
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)
    bots_dir = repo / ".bots"
    spec_path = bots_dir / f"{args.bot.strip()}.md"
    if not spec_path.exists():
        print(f"Error: bot manifest not found at {spec_path}", file=sys.stderr)
        return 1

    repo_cfg = load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bot_spec = load_bot_spec(spec_path, bots_dir)
    verdict = evaluate_action_verdict(
        bot_spec,
        cli_mode=args.mode,
        repo_config=repo_cfg,
        allow_test_edit=args.allow_test_edit,
    )

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists():
        ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
    else:
        ledger = {"version": 1, "bots": {}}
    bot_key = f"{repo.name}::{bot_spec.name}"
    pre_dec = stop_policy.check_pre_run_guards(bot_key, bot_spec, ledger)

    head_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    branch_proc = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    commit_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else "NO_HEAD"
    branch_name = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "main"

    trigger_hash = dispatch.compute_trigger_hash(
        branch_name,
        commit_sha,
        args.signal,
        bot_spec.manifest_sha256,
    )
    gate1 = dispatch.evaluate_gate1(
        bot_key=bot_key,
        role=bot_spec.role,
        ledger=ledger,
        trigger_hash=trigger_hash,
        signal_type=args.signal,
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

    try:
        worker_status, prop_id, detail, tokens_used = _dispatch_worker(
            repo, bcb_dir, p_dir, bot_spec, verdict, repo_cfg
        )
    except (LLMBridgeError, RuntimeError, OSError, ValueError) as exc:
        sig = stop_policy.compute_failure_signature(str(exc))
        stop_policy.record_ledger_run(
            ledger_path,
            bot_key,
            trigger_hash=gate1.trigger_hash,
            tokens_used=0,
            status="error",
            failure_sig=sig,
        )
        summary["dispatched"] = True
        summary["worker_status"] = "error"
        summary["detail"] = str(exc)
        print(json.dumps(summary, indent=2))
        return 1

    ledger_status = "ok" if worker_status in ("bundled", "draft_staged", "dropped_cosmetic") else worker_status
    fail_sig = None if ledger_status == "ok" else stop_policy.compute_failure_signature(detail)
    stop_policy.record_ledger_run(
        ledger_path,
        bot_key,
        trigger_hash=gate1.trigger_hash,
        tokens_used=tokens_used,
        status=ledger_status,
        proposal_created=(worker_status == "bundled"),
        last_proposal_id=prop_id,
        failure_sig=fail_sig,
    )
    summary["dispatched"] = True
    summary["worker_status"] = worker_status
    summary["proposal_id"] = prop_id
    summary["detail"] = detail
    print(json.dumps(summary, indent=2))
    return 0 if ledger_status == "ok" else 1


def _cmd_status(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)

    leases_path = bcb_dir / "leases.json"
    active_leases: list[locking.LeaseRecord] = []
    if leases_path.exists():
        reg = locking.ProcessLeaseRegistry(leases_path)
        now_ts = time.time()
        active_leases = [
            rec
            for rec in reg.list_active()
            if (now_ts - rec.acquired_at) <= reg.ttl_seconds
            and locking.is_pid_alive(rec.pid, rec.process_start_time)
        ]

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

    ledger_path = bcb_dir / "bot-ledger.json"
    ledger = (
        locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
        if ledger_path.exists()
        else {"version": 1, "bots": {}}
    )

    proposals = bundler.list_proposals(p_dir)
    stuck = [k for k, v in (ledger.get("bots") or {}).items() if isinstance(v, dict) and v.get("status") == "STUCK"]

    payload = {
        "repo": str(repo),
        "adapter": adapter.name,
        "bots": ledger.get("bots", {}),
        "stuck_tasks": stuck,
        "active_leases": [l.to_dict() for l in active_leases],
        "pending_proposals": proposals,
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
    repo = Path(args.repo).resolve()
    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    bcb_dir = _state_dir(repo)
    p_dir = _proposals_dir(repo)

    # Read-only --list and --show must never mutate/reclaim active worktrees.
    is_read_only = bool(args.list or args.show)
    if not is_read_only:
        leases = locking.ProcessLeaseRegistry(bcb_dir / "leases.json")
        worktree.reconcile_worktrees(repo, bcb_dir, leases)
        worktree.tag_proposal_conflicts(repo, p_dir)

    if args.list:
        if getattr(args, "all_repos", False) and adapter.name == "ecosystem":
            items = adapter.aggregate_state(run_conflict_tagger=False)["proposals"]  # type: ignore[attr-defined]
        else:
            items = bundler.list_proposals(p_dir)
        print(json.dumps(items, indent=2))
        return 0

    if args.show:
        _p_root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, args.show, label="proposal_id", must_exist=True
        )
        packet_path = bundle_dir / "state-packet.v1.json"
        if not packet_path.is_file():
            print(f"Error: proposal '{args.show}' is missing state-packet.v1.json.", file=sys.stderr)
            return 1
        judge_path = bundle_dir / "judge.json"
        oracle_path = bundle_dir / "oracle.json"
        summary_path = bundle_dir / "summary.md"
        data = {
            "state_packet": json.loads(packet_path.read_text(encoding="utf-8")),
            "judge": json.loads(judge_path.read_text(encoding="utf-8")) if judge_path.is_file() else None,
            "oracle": json.loads(oracle_path.read_text(encoding="utf-8")) if oracle_path.is_file() else None,
            "summary": summary_path.read_text(encoding="utf-8") if summary_path.is_file() else "",
        }
        print(json.dumps(data, indent=2))
        return 0

    if args.apply:
        dest = bundler.apply_proposal_bundle(repo, p_dir, args.apply)
        print(json.dumps({"applied": args.apply, "archived_to": str(dest)}, indent=2))
        return 0

    if args.dismiss:
        dest = bundler.dismiss_proposal_bundle(p_dir, args.dismiss, reason=args.reason or "dismissed")
        print(json.dumps({"dismissed": args.dismiss, "archived_to": str(dest)}, indent=2))
        return 0

    if args.revise:
        dest = bundler.dismiss_proposal_bundle(
            p_dir,
            args.revise,
            reason="revision_requested",
            revision_note=args.note or "Please revise per desk feedback.",
        )
        print(json.dumps({"revise": args.revise, "archived_to": str(dest)}, indent=2))
        return 0

    if args.draft_pr:
        _p_root, bundle_dir = bundler._resolve_contained_bundle_dir(
            p_dir, args.draft_pr, label="proposal_id", must_exist=True
        )
        verified = bundler.verify_bundle_integrity(bundle_dir)
        branch = _validate_draft_pr_branch(str(verified["state_packet"].get("branch_name", "")))
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        push_proc = subprocess.run(
            ["git", "push", "-u", "origin", "--", refspec],
            cwd=repo,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if push_proc.returncode != 0:
            print(f"Error pushing branch '{branch}': {push_proc.stderr.strip()}", file=sys.stderr)
            return 1
        pr_proc = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--draft",
                "--head",
                branch,
                "--title",
                f"BCB: {args.draft_pr}",
                "--body",
                verified["summary"],
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if pr_proc.returncode != 0:
            print(f"Error opening Draft PR: {pr_proc.stderr.strip()}", file=sys.stderr)
            return 1
        print(pr_proc.stdout.strip())
        return 0

    print("Specify one of --list, --show, --apply, --draft-pr, --revise, or --dismiss.", file=sys.stderr)
    return 1


def _cmd_schedule(args: argparse.Namespace) -> int:
    rendered = render_schedule(
        args.render,
        repo_path=str(Path(args.repo).resolve()),
        bot_name=args.bot,
        cron=args.cron,
    )
    print(rendered, end="")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    issues: list[str] = []

    git_proc = subprocess.run(["git", "--version"], capture_output=True, text=True, shell=False, check=False)
    if git_proc.returncode != 0:
        issues.append("git CLI unavailable")
    else:
        wt_check = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=repo,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if wt_check.returncode != 0 or wt_check.stdout.strip().lower() != "true":
            issues.append(f"'{repo}' is not a valid git repository worktree")

    bcb_dir = _state_dir(repo)
    try:
        load_repo_config(bcb_dir / "config.yaml", repo_root=repo)
    except BotSpecError as exc:
        issues.append(f"config.yaml error: {exc}")

    ledger_path = bcb_dir / "bot-ledger.json"
    if ledger_path.exists():
        try:
            ledger = locking.read_json_locked(ledger_path, default=lambda: {"version": 1, "bots": {}})
            if not isinstance(ledger, dict) or not isinstance(ledger.get("bots"), dict):
                issues.append("bot-ledger.json malformed: missing 'bots' mapping")
            else:
                for b_key, entry in ledger["bots"].items():
                    if isinstance(entry, dict) and entry.get("status") == "STUCK":
                        issues.append(f"ledger bot '{b_key}' is marked STUCK")
        except (OSError, json.JSONDecodeError, locking.LockError) as exc:
            issues.append(f"bot-ledger.json error: {exc}")

    leases_path = bcb_dir / "leases.json"
    stale_leases = 0
    if leases_path.exists():
        try:
            reg = locking.ProcessLeaseRegistry(leases_path)
            now_ts = time.time()
            for rec in reg.list_active():
                if (now_ts - rec.acquired_at) > reg.ttl_seconds or not locking.is_pid_alive(
                    rec.pid, rec.process_start_time
                ):
                    stale_leases += 1
        except (OSError, json.JSONDecodeError, KeyError, ValueError, locking.LockError) as exc:
            issues.append(f"leases.json error: {exc}")

    worktrees_dir = bcb_dir / "worktrees"
    if worktrees_dir.is_symlink():
        issues.append("worktrees directory must not be a symlink")
    elif worktrees_dir.is_dir():
        for entry in worktrees_dir.iterdir():
            if entry.is_symlink():
                issues.append(f"symlink inside worktrees/: {entry.name}")

    bots_dir = repo / ".bots"
    checked_specs = 0
    if bots_dir.is_dir():
        for md in sorted(bots_dir.glob("*.md")):
            checked_specs += 1
            try:
                load_bot_spec(md, bots_dir)
            except BotSpecError as exc:
                issues.append(f"{md.name}: {exc}")

    adapter = resolve_adapter(repo, mode=_resolve_cli_adapter_mode(args))
    targets = adapter.discover_workspaces()
    adapter_warnings = list(getattr(adapter, "last_exceptions", []))

    report: dict[str, Any] = {
        "repo": str(repo),
        "adapter": adapter.name,
        "workspaces_discovered": len(targets),
        "adapter_warnings": adapter_warnings,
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
    p_run.add_argument("bot", help="Bot name (stem of .bots/<name>.md).")
    p_run.add_argument("--repo", default=".")
    p_run.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_run.add_argument("--mode", choices=["semi", "auto"], default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--signal", default="failing_test")
    p_run.add_argument("--allow-test-edit", action="store_true")

    p_status = sub.add_parser("status", help="Show bot ledger, STUCK tasks, leases, and pending proposals.")
    p_status.add_argument("--repo", default=".")
    p_status.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)
    p_status.add_argument("--all-repos", action="store_true")
    p_status.add_argument("--json", action="store_true")

    p_rev = sub.add_parser("review", help="Inspect, apply, draft-PR, revise, or dismiss Morning Review bundles.")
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

    p_sched = sub.add_parser("schedule", help="Render non-destructive $0 timer or CI templates.")
    p_sched.add_argument("--render", required=True, choices=["systemd", "launchd", "agy-schedule", "github-actions"])
    p_sched.add_argument("--bot", required=True)
    p_sched.add_argument("--repo", default=".")
    p_sched.add_argument("--cron", default="30 1 * * *")

    p_doc = sub.add_parser("doctor", help="Validate Git, locks, specs, and ToS compliance.")
    p_doc.add_argument("--repo", default=".")
    p_doc.add_argument("--adapter", choices=["auto", "standalone", "ecosystem"], default=None)

    return parser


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
        if args.command == "doctor":
            return _cmd_doctor(args)
        parser.print_help()
        return 0
    except (
        BotSpecError,
        ActionVerdictError,
        LintError,
        bundler.BundleError,
        worktree.WorktreeError,
        locking.LockError,
        ValueError,
        FileNotFoundError,
        OSError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
