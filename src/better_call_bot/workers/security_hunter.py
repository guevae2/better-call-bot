"""`security_hunter` worker: vulnerability fixes, semver patch/minor bump cap, and secret redaction."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace
import json
from pathlib import Path, PurePosixPath
import re
import time
import tomllib
import uuid

from better_call_bot.action_gate import ActionVerdict, verify_verdict_alignment
from better_call_bot.gates import judge, oracle, stop_policy
from better_call_bot.linter import redact_secrets
from better_call_bot.spec import BotSpec
from better_call_bot.storage import bundler, worktree
from better_call_bot.workers.base import (
    WorkerRunResult,
    assert_tree_unchanged,
    capture_tree_fingerprint,
    commit_worktree_changes,
    extract_worktree_changed_files,
    reset_worktree_to_base,
    write_semi_draft,
)
from better_call_bot.workers.bug_hunter import _count_patch_loc, _extract_patch_files

_SEMVER_RE = re.compile(
    r"^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?"
    r"((?:[-.]?(?:a|alpha|b|beta|rc|dev|post|pre)\d*|"
    r"-[0-9A-Za-z][0-9A-Za-z.-]*)(?:\+[0-9A-Za-z.-]+)?|"
    r"\+[0-9A-Za-z.-]+)?$"
)
_STRICT_PRERELEASE_SUFFIX_RE = re.compile(
    r"^[-.]?(?:a|alpha|b|beta|rc|c|pre|preview|dev)(?:[.-]?\d+(?:[.-]\d+)*)?$"
)
_PEP503_RE = re.compile(r"[-_.]+")
_DEP_BASENAMES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "package.json",
        "package-lock.json",
        "cargo.toml",
        "cargo.lock",
        "uv.lock",
        "poetry.lock",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)
_REQ_SPEC_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*((?:===|==|>=|<=|~=|!=|>|<)[^;#\n]+)"
)
_BARE_REQ_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(?:;.*)?(?:#.*)?$"
)
_TOML_KV_VER_RE = re.compile(
    r"""^\s*([A-Za-z0-9_.-]+)\s*=\s*(?:"([^"]+)"|'([^']+)'|\{[^}]*?\bversion\s*=\s*["']([^"']+)["'])"""
)
_JSON_KV_VER_RE = re.compile(r"""^\s*"([^"]+)"\s*:\s*"([^"]+)"\s*,?\s*$""")
_LOCK_NAME_RE = re.compile(r"""^\s*name\s*=\s*["']([^"']+)["']""")
_LOCK_VER_RE = re.compile(r"""^\s*version\s*=\s*["']([^"']+)["']""")
_JSON_OBJ_KEY_RE = re.compile(r"""^\s*"([^"]+)"\s*:\s*\{\s*$""")


def _canon_pkg(name: str) -> str:
    cleaned = name.strip().split("[", 1)[0]
    if "node_modules/" in cleaned:
        cleaned = cleaned.rsplit("node_modules/", 1)[-1]
    return _PEP503_RE.sub("-", cleaned).lower()


def _is_dep_file(path_str: str) -> bool:
    name = PurePosixPath(path_str.strip().replace("\\", "/")).name.lower()
    if name in _DEP_BASENAMES:
        return True
    if name.startswith("requirements") and name.endswith((".txt", ".in")):
        return True
    return False


def _parse_semver_detail(ver: str) -> tuple[tuple[int, int, int], bool] | None:
    cleaned = ver.strip()
    m = _SEMVER_RE.fullmatch(cleaned)
    if not m:
        return None
    ver_tuple = (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))
    suffix = (m.group(4) or "").lower()
    after_release = bool(suffix) and _STRICT_PRERELEASE_SUFFIX_RE.fullmatch(suffix) is None
    return ver_tuple, after_release


def _parse_semver(ver: str) -> tuple[int, int, int] | None:
    detail = _parse_semver_detail(ver)
    return detail[0] if detail is not None else None


def _split_union_branches(spec_str: str) -> list[str]:
    parts = [b.strip() for b in spec_str.split("||")]
    if not parts or any(not p for p in parts):
        return []
    return parts


def _upper_max_major(op: str, u: tuple[int, int, int], after_release: bool = False) -> int:
    if op == "<=" or u[1:] != (0, 0) or after_release:
        return u[0]
    return max(0, u[0] - 1)


def _extract_spec_bounds(
    spec_str: str,
) -> tuple[list[tuple[int, int, int]], list[tuple[str, tuple[int, int, int], bool]], bool]:
    """Split a single conjunction version specifier into `(lower_or_exact_versions, upper_bounds, had_invalid_clause)`."""
    lowers: list[tuple[int, int, int]] = []
    uppers: list[tuple[str, tuple[int, int, int], bool]] = []
    had_invalid_clause = False
    clauses = re.split(
        r"\s*,\s*|\s+(?=(?:===|>=|<=|==|!=|~=|>|<|\^|~|=))",
        spec_str.strip(),
    )
    for clause in clauses:
        c = clause.strip()
        if not c:
            had_invalid_clause = True
            continue
        if c.startswith("!="):
            excl = c[2:].strip()
            if not excl or re.search(r"\s", excl):
                had_invalid_clause = True
            continue
        if c.startswith("<="):
            v = _parse_semver(c[2:])
            if v:
                uppers.append(("<=", v, False))
            else:
                had_invalid_clause = True
        elif c.startswith("<"):
            detail = _parse_semver_detail(c[1:])
            if detail:
                uppers.append(("<", detail[0], detail[1]))
            else:
                had_invalid_clause = True
        elif c.startswith("==="):
            v = _parse_semver(c[3:])
            if v:
                lowers.append(v)
                uppers.append(("<=", v, False))
            else:
                had_invalid_clause = True
        elif c.startswith("=="):
            v = _parse_semver(c[2:])
            if v:
                lowers.append(v)
                uppers.append(("<=", v, False))
            else:
                had_invalid_clause = True
        elif c.startswith("^"):
            v = _parse_semver(c[1:])
            if v:
                lowers.append(v)
                if v[0] > 0:
                    uppers.append(("<", (v[0] + 1, 0, 0), False))
                elif v[1] > 0:
                    uppers.append(("<", (0, v[1] + 1, 0), False))
                else:
                    uppers.append(("<", (0, 0, v[2] + 1), False))
            else:
                had_invalid_clause = True
        elif c.startswith("~="):
            raw_v = c[2:].strip()
            v = _parse_semver(raw_v)
            if v:
                lowers.append(v)
                parts_cnt = len(raw_v.lstrip("vV").split("-", 1)[0].split("+", 1)[0].split("."))
                if parts_cnt <= 2:
                    uppers.append(("<", (v[0] + 1, 0, 0), False))
                else:
                    uppers.append(("<", (v[0], v[1] + 1, 0), False))
            else:
                had_invalid_clause = True
        elif c.startswith("~"):
            raw_v = c[1:].strip()
            v = _parse_semver(raw_v)
            if v:
                lowers.append(v)
                parts_cnt = len(raw_v.lstrip("vV").split("-", 1)[0].split("+", 1)[0].split("."))
                if parts_cnt <= 1:
                    uppers.append(("<", (v[0] + 1, 0, 0), False))
                else:
                    uppers.append(("<", (v[0], v[1] + 1, 0), False))
            else:
                had_invalid_clause = True
        elif c.startswith((">=", ">")):
            v = _parse_semver(c[2:] if c.startswith(">=") else c[1:])
            if v:
                lowers.append(v)
            else:
                had_invalid_clause = True
        elif c.startswith("="):
            v = _parse_semver(c[1:])
            if v:
                lowers.append(v)
                uppers.append(("<=", v, False))
            else:
                had_invalid_clause = True
        else:
            # Bare pin (e.g. "1.2.3") constrains upper version to exact tuple.
            v = _parse_semver(c)
            if v:
                lowers.append(v)
                uppers.append(("<=", v, False))
            else:
                had_invalid_clause = True
    return lowers, uppers, had_invalid_clause


def check_semver_bump_allowed(old_ver: str, new_ver: str) -> tuple[bool, str]:
    """Allow patch/minor dependency bumps; reject major version increases, union widening, or upper-bound removal."""
    old_branch_strs = _split_union_branches(old_ver)
    new_branch_strs = _split_union_branches(new_ver)
    if not old_branch_strs or not new_branch_strs:
        return False, f"unparseable_semver:{old_ver}->{new_ver}"

    old_branches = [_extract_spec_bounds(b) for b in old_branch_strs]
    new_branches = [_extract_spec_bounds(b) for b in new_branch_strs]
    if any(bad for _, _, bad in old_branches) or any(bad for _, _, bad in new_branches):
        return False, f"unparseable_semver:{old_ver}->{new_ver}"

    old_all_lowers = [v for lowers, _, _ in old_branches for v in lowers]
    old_t = min(old_all_lowers) if old_all_lowers else None
    if old_t is None:
        return False, f"unparseable_semver:{old_ver}->{new_ver}"

    old_all_have_uppers = all(bool(uppers) for _, uppers, _ in old_branches)
    old_max_major = (
        max(
            min(_upper_max_major(op, u, after_rel) for op, u, after_rel in uppers)
            for _, uppers, _ in old_branches
        )
        if old_all_have_uppers
        else None
    )

    best_new_t: tuple[int, int, int] | None = None
    for b_lowers, b_uppers, _ in new_branches:
        if old_all_have_uppers and not b_uppers:
            return False, f"major_upper_bound_dropped:{old_ver}->{new_ver}"
        if old_max_major is not None and b_uppers:
            branch_max_major = min(_upper_max_major(op, u, after_rel) for op, u, after_rel in b_uppers)
            if branch_max_major > old_max_major:
                return False, f"major_upper_bound_widened:{old_ver}->{new_ver}"

        if old_all_lowers and not b_lowers:
            return False, f"downgrade_blocked:{old_ver}->{new_ver}"
        candidates = b_lowers if b_lowers else ([b_uppers[0][1]] if b_uppers else [])
        if not candidates:
            return False, f"unparseable_semver:{old_ver}->{new_ver}"
        for cand in candidates:
            if cand[0] > old_t[0]:
                return False, f"major_bump_blocked:{old_ver}->{new_ver}"
        b_max = max(candidates)
        if b_max < old_t:
            return False, f"downgrade_blocked:{old_ver}->{new_ver}"
        if best_new_t is None or b_max > best_new_t:
            best_new_t = b_max

    assert best_new_t is not None
    if best_new_t[1] > old_t[1]:
        return True, "minor"
    if best_new_t[2] > old_t[2]:
        return True, "patch"
    return True, "unchanged"


def _extract_dep_entries_from_line(
    raw_line: str,
    *,
    filename: str,
    context_pkg: str | None,
) -> list[tuple[str, str]]:
    """Extract `(canonical_pkg, version_spec)` entries from a single manifest/lockfile line."""
    fname = PurePosixPath(filename).name.lower()
    stripped = raw_line.strip()
    if not stripped or stripped.startswith("#"):
        return []

    if fname == "package.json" or fname == "package-lock.json":
        m = _JSON_KV_VER_RE.match(stripped)
        if m:
            key, val = m.group(1), m.group(2)
            if key == "version" and context_pkg:
                return [(_canon_pkg(context_pkg), val)]
            if key not in ("name", "version", "lockfileVersion", "license", "description") and any(
                ch.isdigit() for ch in val
            ):
                return [(_canon_pkg(key), val)]
        return []

    if fname in ("uv.lock", "cargo.lock", "poetry.lock"):
        m_ver = _LOCK_VER_RE.match(stripped)
        if m_ver and context_pkg:
            return [(_canon_pkg(context_pkg), m_ver.group(1))]

    # Quoted PEP 508 entries inside pyproject.toml arrays, e.g. `"urllib3>=1.26.0,<2.0.0",`
    unquoted = stripped.rstrip(",").strip()
    if (unquoted.startswith('"') and unquoted.endswith('"')) or (
        unquoted.startswith("'") and unquoted.endswith("'")
    ):
        inner = unquoted[1:-1]
        m_req = _REQ_SPEC_RE.match(inner)
        if m_req:
            return [(_canon_pkg(m_req.group(1)), m_req.group(2).strip())]

    m_req = _REQ_SPEC_RE.match(stripped)
    if m_req:
        return [(_canon_pkg(m_req.group(1)), m_req.group(2).strip())]

    m_toml = _TOML_KV_VER_RE.match(stripped)
    if m_toml:
        pkg = m_toml.group(1)
        ver = m_toml.group(2) or m_toml.group(3) or m_toml.group(4) or ""
        if pkg not in ("python", "requires-python", "version", "edition", "rust-version") and any(
            ch.isdigit() for ch in ver
        ):
            return [(_canon_pkg(pkg), ver)]

    return []


def validate_dependency_bumps(patch_text: str) -> list[str]:
    """Scan dependency/lockfile diffs for disallowed major bumps; return list of violation strings."""
    violations: list[str] = []
    removed: dict[tuple[str, str], list[str]] = defaultdict(list)
    added: dict[tuple[str, str], list[str]] = defaultdict(list)
    current_file = ""
    in_dep_file = False
    context_pkg: str | None = None

    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            in_dep_file = _is_dep_file(current_file)
            context_pkg = None
            continue
        if not in_dep_file:
            continue
        if line.startswith("@@ "):
            context_pkg = None
            continue

        body = line[1:] if line[:1] in (" ", "+", "-") else line
        m_name = _LOCK_NAME_RE.match(body)
        if m_name:
            context_pkg = m_name.group(1)
        else:
            m_obj = _JSON_OBJ_KEY_RE.match(body)
            if m_obj and m_obj.group(1) not in ("dependencies", "devDependencies", "packages"):
                context_pkg = m_obj.group(1)

        if line.startswith("-") and not line.startswith("---"):
            for pkg, ver in _extract_dep_entries_from_line(
                line[1:], filename=current_file, context_pkg=context_pkg
            ):
                removed[(current_file, pkg)].append(ver)
        elif line.startswith("+") and not line.startswith("+++"):
            for pkg, ver in _extract_dep_entries_from_line(
                line[1:], filename=current_file, context_pkg=context_pkg
            ):
                added[(current_file, pkg)].append(ver)

    for (fname, pkg), new_vers in added.items():
        old_vers = removed.get((fname, pkg), [])
        for idx, new_ver in enumerate(new_vers):
            if idx < len(old_vers):
                ok, reason = check_semver_bump_allowed(old_vers[idx], new_ver)
                if not ok:
                    violations.append(f"{pkg}:{reason}")
    return violations


def _extract_structured_deps_from_file(path: Path) -> dict[str, list[str]]:
    """Parse structured TOML/JSON/requirements manifest or lockfile into `{canon_pkg: [specs...]}`."""
    deps: dict[str, list[str]] = defaultdict(list)
    if not path.is_file() or path.is_symlink():
        return deps
    name = path.name.lower()
    raw = path.read_text(encoding="utf-8", errors="replace")

    if name.endswith(".toml") or name in ("uv.lock", "cargo.lock", "poetry.lock"):
        try:
            data = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            return deps
        if not isinstance(data, dict):
            return deps
        # PEP 621 pyproject.toml
        proj = data.get("project")
        if isinstance(proj, dict):
            for req in proj.get("dependencies") or []:
                if isinstance(req, str):
                    m = _REQ_SPEC_RE.match(req)
                    if m:
                        deps[_canon_pkg(m.group(1))].append(m.group(2).strip())
                    else:
                        bm = _BARE_REQ_RE.match(req)
                        if bm:
                            deps[_canon_pkg(bm.group(1))].append("")
            opt = proj.get("optional-dependencies")
            if isinstance(opt, dict):
                for group_reqs in opt.values():
                    if isinstance(group_reqs, list):
                        for req in group_reqs:
                            if isinstance(req, str):
                                m = _REQ_SPEC_RE.match(req)
                                if m:
                                    deps[_canon_pkg(m.group(1))].append(m.group(2).strip())
                                else:
                                    bm = _BARE_REQ_RE.match(req)
                                    if bm:
                                        deps[_canon_pkg(bm.group(1))].append("")
        # Cargo.toml / Poetry dependencies tables
        for sec in ("dependencies", "dev-dependencies", "build-dependencies"):
            tbl = data.get(sec)
            if isinstance(tbl, dict):
                for k, v in tbl.items():
                    if isinstance(v, str):
                        deps[_canon_pkg(k)].append(v)
                    elif isinstance(v, dict) and isinstance(v.get("version"), str):
                        deps[_canon_pkg(k)].append(v["version"])
        tool = data.get("tool")
        if isinstance(tool, dict) and isinstance(tool.get("poetry"), dict):
            for sec in ("dependencies", "dev-dependencies"):
                tbl = tool["poetry"].get(sec)
                if isinstance(tbl, dict):
                    for k, v in tbl.items():
                        if k == "python":
                            continue
                        if isinstance(v, str):
                            deps[_canon_pkg(k)].append(v)
                        elif isinstance(v, dict) and isinstance(v.get("version"), str):
                            deps[_canon_pkg(k)].append(v["version"])
        # uv.lock / Cargo.lock / poetry.lock [[package]]
        for pkg_entry in data.get("package") or []:
            if isinstance(pkg_entry, dict) and isinstance(pkg_entry.get("name"), str) and isinstance(
                pkg_entry.get("version"), str
            ):
                deps[_canon_pkg(pkg_entry["name"])].append(pkg_entry["version"])
        return deps

    if name.endswith(".json"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return deps
        if not isinstance(data, dict):
            return deps
        for sec in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            tbl = data.get(sec)
            if isinstance(tbl, dict):
                for k, v in tbl.items():
                    if isinstance(v, str):
                        deps[_canon_pkg(k)].append(v)
                    elif isinstance(v, dict) and isinstance(v.get("version"), str):
                        deps[_canon_pkg(k)].append(v["version"])
        pkgs = data.get("packages")
        if isinstance(pkgs, dict):
            for k, v in pkgs.items():
                if isinstance(v, dict) and isinstance(v.get("version"), str):
                    pkg_name = v.get("name") or k
                    if pkg_name:
                        deps[_canon_pkg(str(pkg_name))].append(str(v["version"]))
        return deps

    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _REQ_SPEC_RE.match(s)
        if m:
            deps[_canon_pkg(m.group(1))].append(m.group(2).strip())
        else:
            bm = _BARE_REQ_RE.match(s)
            if bm:
                deps[_canon_pkg(bm.group(1))].append("")
    return deps


def validate_worktree_dependency_bumps(
    base_root: Path,
    worktree_root: Path,
    patch_text: str,
) -> list[str]:
    """Combine structured manifest/lockfile comparison with diff-level semver checks."""
    violations = list(validate_dependency_bumps(patch_text))
    seen = set(violations)
    for rel_file in _extract_patch_files(patch_text):
        if not _is_dep_file(rel_file):
            continue
        old_deps = _extract_structured_deps_from_file(base_root / rel_file)
        new_deps = _extract_structured_deps_from_file(worktree_root / rel_file)
        for pkg, new_vers in new_deps.items():
            old_vers = old_deps.get(pkg, [])
            for idx, new_ver in enumerate(new_vers):
                if idx < len(old_vers) and old_vers[idx] != new_ver:
                    ok, reason = check_semver_bump_allowed(old_vers[idx], new_ver)
                    if not ok:
                        msg = f"{pkg}:{reason}"
                        if msg not in seen:
                            seen.add(msg)
                            violations.append(msg)
    return violations


def run_security_hunter(
    repo_root: str | Path,
    state_dir: str | Path,
    proposals_dir: str | Path,
    spec: BotSpec,
    verdict: ActionVerdict,
    *,
    task_id: str | None = None,
    slug: str = "security-fix",
    candidate_fn: Callable[[worktree.WorktreeHandle, int], str] | None = None,
    test_command: Sequence[str] = ("pytest", "-q"),
    lint_command: Sequence[str] | None = None,
    regression_tests: Sequence[str] = (),
    base_ref: str = "HEAD",
    execution_id: str | None = None,
) -> WorkerRunResult:
    """Execute `security_hunter` with semver major-bump blocking and secret redaction."""
    verify_verdict_alignment(verdict, mode=verdict.resolved_mode)
    root = Path(repo_root)
    state = Path(state_dir)
    p_dir = Path(proposals_dir)
    exec_id = execution_id or str(uuid.uuid4())
    t_id = task_id or f"sec-{uuid.uuid4().hex[:8]}"

    if verdict.resolved_mode == "semi":
        before_fp = capture_tree_fingerprint(root)
        body = redact_secrets(
            f"Security audit draft for `{verdict.bot_name}`.\n\nGoal: {spec.goal}\n"
        )
        draft_path = write_semi_draft(
            state,
            task_id=t_id,
            verdict=verdict,
            title=f"Security Audit Draft: {slug}",
            body_markdown=body,
            execution_id=exec_id,
        )
        assert_tree_unchanged(root, before_fp)
        return WorkerRunResult(
            status="draft_staged",
            role="security_hunter",
            mode="semi",
            proposal_id=t_id,
            draft_path=draft_path,
            detail="Staged redacted security_hunter semi draft.",
        )

    verify_verdict_alignment(verdict, requested_tools=["write_worktree_file"])
    if candidate_fn is None:
        raise ValueError("mode: auto requires candidate_fn.")

    tracker = stop_policy.FailureTracker()
    last_oracle: oracle.OracleResult | None = None

    with worktree.managed_worktree(root, state, t_id, "security_hunter", slug, base_ref=base_ref) as (
        handle,
        teardown_opts,
    ):
        for attempt in range(spec.resource_limits.max_retries + 1):
            if attempt > 0:
                reset_worktree_to_base(handle.path, handle.base_sha)
            raw_summary = candidate_fn(handle, attempt) or f"Patched security issue {slug}."
            safe_summary = redact_secrets(raw_summary)
            committed = commit_worktree_changes(handle.path, f"sec({slug}): attempt {attempt + 1}")
            files_touched = extract_worktree_changed_files(handle.path, handle.base_sha)
            verify_verdict_alignment(verdict, target_paths=files_touched, repo_root=handle.path)
            raw_patch = bundler.export_worktree_patch(handle.path, handle.base_sha) if committed else ""

            bump_violations = validate_worktree_dependency_bumps(root, handle.path, raw_patch)
            if bump_violations:
                return WorkerRunResult(
                    status="error",
                    role="security_hunter",
                    mode="auto",
                    proposal_id=t_id,
                    detail=f"Disallowed dependency bump: {', '.join(bump_violations)}",
                )

            raw_oracle = oracle.run_oracle(
                handle.path,
                test_command,
                patch_text=raw_patch,
                summary_text=safe_summary,
                lint_command=lint_command,
                base_sha=handle.base_sha,
                base_worktree_for_r2g=root if regression_tests else None,
                regression_tests=regression_tests,
                base_root_for_immutability=root,
                allow_test_edit=verdict.allow_test_edit,
                env=handle.env,
            )
            last_oracle = replace(
                raw_oracle,
                stderr_excerpt=redact_secrets(raw_oracle.stderr_excerpt),
                failure_reasons=tuple(redact_secrets(r) for r in raw_oracle.failure_reasons),
            )
            if last_oracle.s_test == 1 and not committed:
                last_oracle = replace(
                    last_oracle,
                    s_test=0,
                    passed=False,
                    failed_step="no_changes",
                    error_class="EmptyPatch",
                    failure_reasons=(*last_oracle.failure_reasons, "no_changes_committed"),
                )

            if last_oracle.s_test == 1:
                loc_changed = _count_patch_loc(raw_patch)
                j_res = judge.score_proposal(
                    proposal_id=t_id,
                    role="security_hunter",
                    s_test=1,
                    patch_text=raw_patch,
                    blast_radius_loc=loc_changed,
                    files_touched=files_touched,
                    severity_kind="security_vulnerability",
                    red_to_green_verified=last_oracle.red_to_green_verified or bool(regression_tests),
                    full_suite_passed=True,
                    min_oracle_score=spec.gate_thresholds.min_oracle_score,
                    verified_timestamp=time.time(),
                )
                if j_res.promoted:
                    bundle_dir = bundler.write_proposal_bundle(
                        p_dir,
                        proposal_id=t_id,
                        verdict=verdict,
                        base_sha=handle.base_sha,
                        branch_name=handle.branch_name,
                        patch_text=raw_patch,
                        oracle_result=last_oracle,
                        judge_result=j_res,
                        summary_md=f"# Security Fix Proposal: {slug}\n\n{safe_summary}\n",
                        bot_execution_id=exec_id,
                    )
                    teardown_opts["keep_branch"] = verdict.delivery in ("draft_pr", "both")
                    return WorkerRunResult(
                        status="bundled",
                        role="security_hunter",
                        mode="auto",
                        proposal_id=t_id,
                        proposal_dir=bundle_dir,
                        oracle_result=last_oracle,
                        judge_result=j_res,
                        detail=j_res.rationale,
                    )
                bundler.write_quarantine_bundle(
                    state / "quarantine",
                    task_id=t_id,
                    patch_text=redact_secrets(raw_patch),
                    oracle_result=last_oracle,
                    judge_result=j_res,
                    reason=redact_secrets(j_res.rationale),
                )
                return WorkerRunResult(
                    status="quarantined",
                    role="security_hunter",
                    mode="auto",
                    proposal_id=t_id,
                    oracle_result=last_oracle,
                    judge_result=j_res,
                    detail=j_res.rationale,
                )

            redacted_err = redact_secrets(last_oracle.stderr_excerpt or "|".join(last_oracle.failure_reasons))
            stop_dec = tracker.record_failure(redacted_err, max_retries=spec.resource_limits.max_retries)
            if not stop_dec.allowed:
                return WorkerRunResult(
                    status="STUCK",
                    role="security_hunter",
                    mode="auto",
                    proposal_id=t_id,
                    oracle_result=last_oracle,
                    detail=stop_dec.reason,
                )
        return WorkerRunResult(
            status="STUCK",
            role="security_hunter",
            mode="auto",
            proposal_id=t_id,
            oracle_result=last_oracle,
            detail="max_retries_exhausted",
        )
