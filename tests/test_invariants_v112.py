"""Phase 17 (`v1.12.0`) automated AST, redaction, and contract invariant CI gate (`FR-P17-13`, `FR-P17-19`, `FR-P17-20`)."""

from __future__ import annotations

import ast
import asyncio
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import typing
import warnings

import pytest

from better_call_bot import actions, cli, linter, mcp_server, orchestrator, skills, sprint

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src" / "better_call_bot"
PROTECTED_STATE_FILES = ("sprint.json", "leases.json", "bot-ledger.json")
REDACT_FN_NAMES = frozenset({"_redact_text", "redact_secrets"})
DASHBOARD_MAX_BYTES = 491_520


def _is_redact_call(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        fn = node.func
        fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
        if fn_name in REDACT_FN_NAMES:
            return fn_name
    return None


def _is_slice_index(slice_node: ast.AST) -> bool:
    if isinstance(slice_node, ast.Slice):
        return True
    if isinstance(slice_node, ast.Call) and isinstance(slice_node.func, ast.Name) and slice_node.func.id == "slice":
        return True
    return False


def _expr_has_redacted_origin(node: ast.AST, tainted: set[str]) -> str | None:
    direct = _is_redact_call(node)
    if direct:
        return direct
    if isinstance(node, ast.Name) and node.id in tainted:
        return node.id
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return _expr_has_redacted_origin(node.func.value, tainted)
    if isinstance(node, ast.BinOp):
        return _expr_has_redacted_origin(node.left, tainted) or _expr_has_redacted_origin(node.right, tainted)
    if isinstance(node, ast.JoinedStr):
        for val in node.values:
            if isinstance(val, ast.FormattedValue):
                orig = _expr_has_redacted_origin(val.value, tainted)
                if orig:
                    return orig
    return None


def _find_raw_redacted_slices(
    source: str,
    filename: str = "<mem>",
    *,
    skip_funcs: frozenset[str] = frozenset(),
) -> list[str]:
    """Return violations where `redact_secrets(...)` / `_redact_text(...)` (direct, chained, binop, f-string, or local-var) is sliced."""
    tree = ast.parse(source, filename=filename)
    hits: list[str] = []

    def _scan_scope(stmts: list[ast.stmt], parent_tainted: set[str]) -> set[str]:
        tainted = set(parent_tainted)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if stmt.name in skip_funcs:
                    continue
                _scan_scope(stmt.body, set())
                continue
            if isinstance(stmt, ast.ClassDef):
                _scan_scope(stmt.body, set())
                continue
            # Check expressions inside this statement BEFORE updating taint (catches `r = r[:40]`).
            for node in _iter_non_scope_nodes(stmt):
                if isinstance(node, ast.Subscript) and _is_slice_index(node.slice):
                    origin = _expr_has_redacted_origin(node.value, tainted)
                    if origin:
                        hits.append(f"{filename}:{getattr(node, 'lineno', 0)} raw slice on {origin}")
            if isinstance(stmt, ast.Assign):
                src_tag = _expr_has_redacted_origin(stmt.value, tainted)
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        if src_tag:
                            tainted.add(tgt.id)
                        else:
                            tainted.discard(tgt.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                if _expr_has_redacted_origin(stmt.value, tainted):
                    tainted.add(stmt.target.id)
                else:
                    tainted.discard(stmt.target.id)
            for child_body in _iter_child_bodies(stmt):
                tainted |= _scan_scope(child_body, tainted)
        return tainted

    _scan_scope(tree.body, set())
    return hits


def _iter_non_scope_nodes(stmt: ast.stmt) -> list[ast.AST]:
    out: list[ast.AST] = []
    stack: list[ast.AST] = [stmt]
    while stack:
        cur = stack.pop()
        if cur is not stmt and isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(cur)
        for child in ast.iter_child_nodes(cur):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.stmt) and cur is stmt:
                continue
            stack.append(child)
    return out


def _iter_child_bodies(stmt: ast.stmt) -> list[list[ast.stmt]]:
    bodies: list[list[ast.stmt]] = []
    for field in ("body", "orelse", "finalbody"):
        val = getattr(stmt, field, None)
        if isinstance(val, list) and val and isinstance(val[0], ast.stmt):
            bodies.append(val)
    if isinstance(stmt, ast.Try):
        for h in stmt.handlers:
            if h.body:
                bodies.append(h.body)
    return bodies


def _find_direct_state_json_loads(source: str, filename: str = "<mem>") -> list[str]:
    """Return violations where protected `.bcb/*.json` files bypass `locking.read_regular_json_strict`."""
    tree = ast.parse(source, filename=filename)
    hits: list[str] = []
    imported_loads: set[str] = set()
    imported_load: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "json":
            for alias in node.names:
                if alias.name == "loads":
                    imported_loads.add(alias.asname or alias.name)
                elif alias.name == "load":
                    imported_load.add(alias.asname or alias.name)

    def _expr_is_state_path(val_node: ast.AST, path_vars: set[str]) -> bool:
        val_src = ast.unparse(val_node)
        if any(name in val_src for name in PROTECTED_STATE_FILES):
            return True
        return isinstance(val_node, ast.Name) and val_node.id in path_vars

    def _expr_reads_state(val_node: ast.AST, path_vars: set[str], raw_vars: set[str]) -> bool:
        val_src = ast.unparse(val_node)
        mentions = any(name in val_src for name in PROTECTED_STATE_FILES) or any(
            isinstance(sub, ast.Name) and (sub.id in path_vars or sub.id in raw_vars)
            for sub in ast.walk(val_node)
        )
        return mentions and (".read_text(" in val_src or ".read_bytes(" in val_src or "open(" in val_src or (isinstance(val_node, ast.Name) and val_node.id in raw_vars))

    def _scan_scope(
        stmts: list[ast.stmt],
        parent_paths: set[str],
        parent_raw: set[str],
    ) -> tuple[set[str], set[str]]:
        state_path_vars = set(parent_paths)
        state_raw_vars = set(parent_raw)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                _scan_scope(stmt.body, set(), set())
                continue
            if isinstance(stmt, ast.With):
                for item in stmt.items:
                    if isinstance(item.optional_vars, ast.Name) and _expr_reads_state(item.context_expr, state_path_vars, state_raw_vars):
                        state_raw_vars.add(item.optional_vars.id)
            for node in _iter_non_scope_nodes(stmt):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                is_loads = (
                    (isinstance(fn, ast.Attribute) and fn.attr == "loads" and isinstance(fn.value, ast.Name) and fn.value.id == "json")
                    or (isinstance(fn, ast.Name) and fn.id in imported_loads)
                )
                is_load = (
                    (isinstance(fn, ast.Attribute) and fn.attr == "load" and isinstance(fn.value, ast.Name) and fn.value.id == "json")
                    or (isinstance(fn, ast.Name) and fn.id in imported_load)
                )
                if not (is_loads or is_load):
                    continue
                target_nodes: list[ast.AST] = list(node.args[:1])
                for kw in node.keywords:
                    if kw.arg in ("s", "fp"):
                        target_nodes.append(kw.value)
                if not target_nodes:
                    continue
                t0 = target_nodes[0]
                if is_loads and _expr_reads_state(t0, state_path_vars, state_raw_vars):
                    hits.append(f"{filename}:{getattr(node, 'lineno', 0)} direct json.loads on protected state file")
                elif is_load and _expr_reads_state(t0, state_path_vars, state_raw_vars):
                    hits.append(f"{filename}:{getattr(node, 'lineno', 0)} direct json.load on protected state file")
            if isinstance(stmt, ast.Assign):
                is_path = _expr_is_state_path(stmt.value, state_path_vars) and not _expr_reads_state(stmt.value, state_path_vars, state_raw_vars)
                is_raw = _expr_reads_state(stmt.value, state_path_vars, state_raw_vars)
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        if is_raw:
                            state_raw_vars.add(tgt.id)
                            state_path_vars.discard(tgt.id)
                        elif is_path:
                            state_path_vars.add(tgt.id)
                            state_raw_vars.discard(tgt.id)
                        else:
                            state_path_vars.discard(tgt.id)
                            state_raw_vars.discard(tgt.id)
            for child_body in _iter_child_bodies(stmt):
                cp, cr = _scan_scope(child_body, state_path_vars, state_raw_vars)
                state_path_vars |= cp
                state_raw_vars |= cr
        return state_path_vars, state_raw_vars

    _scan_scope(tree.body, set(), set())
    return hits


def _extract_rendered_redactor() -> tuple[object, object, object]:
    plan = {
        "sprint_id": "sp-inv",
        "repo_path": "/tmp/inv-repo",
        "goal": "Invariant check",
        "primary_department": "build",
        "max_audit_loops": 2,
        "test_command": ["pytest", "-q"],
        "bcb_cli_argv": ["bcb"],
        "worktree_path": "/tmp/inv-wt",
        "branch_name": "bcb/sp-inv",
        "task_id": "task-inv",
        "waves": [{"wave": 1, "phase": "BUILD", "workers": []}],
    }
    script = orchestrator.render_antigravity_workflow_script(plan)
    tree = ast.parse(script)
    keep = [
        node for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("_SECRET_PATTERNS", "_ANSI_CSI_RE") for t in node.targets))
        or (isinstance(node, ast.FunctionDef) and node.name in ("_redact_text", "_clip_no_split_tag", "_clean_field"))
    ]
    ns: dict[str, object] = {}
    mod = ast.Module(body=keep, type_ignores=[])
    ast.fix_missing_locations(mod)
    exec(compile(mod, "<rendered_redactor>", "exec"), ns)
    return ns["_redact_text"], ns["_clip_no_split_tag"], ns["_clean_field"]


def test_ast_no_raw_redacted_slices_in_src_and_negative_meta() -> None:
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = str(py_file.relative_to(REPO_ROOT))
        skip_funcs = (
            frozenset({"redact_and_clip", "redact_and_tail_clip", "redact_and_clip_utf8"})
            if rel.endswith("better_call_bot/linter.py")
            else frozenset()
        )
        violations.extend(_find_raw_redacted_slices(py_file.read_text(encoding="utf-8"), rel, skip_funcs=skip_funcs))

    plan = {
        "sprint_id": "sp-inv",
        "repo_path": "/tmp/inv-repo",
        "goal": "Invariant check",
        "primary_department": "build",
        "max_audit_loops": 2,
        "test_command": ["pytest", "-q"],
        "bcb_cli_argv": ["bcb"],
        "worktree_path": "/tmp/inv-wt",
        "branch_name": "bcb/sp-inv",
        "task_id": "task-inv",
        "waves": [{"wave": 1, "phase": "BUILD", "workers": []}],
    }
    wf_src = orchestrator.render_antigravity_workflow_script(plan)
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(wf_src, "<rendered_workflow>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    violations.extend(_find_raw_redacted_slices(wf_src, "<rendered_workflow>"))
    assert violations == [], "Raw slices on redacted text found:\n" + "\n".join(violations)

    # Negative meta-tests prove the AST gate catches direct, chained, local-var, and slice(...) cases.
    assert _find_raw_redacted_slices("x = redact_secrets(s)[:120]\n")
    assert _find_raw_redacted_slices("x = _redact_text(s)[:40]\n")
    assert _find_raw_redacted_slices("x = redact_secrets(s).strip()[:40]\n")
    assert _find_raw_redacted_slices("x = redact_secrets(s)[slice(0, 40)]\n")
    assert _find_raw_redacted_slices("r = redact_secrets(s)\nx = r[:40]\n")
    assert _find_raw_redacted_slices("r = redact_secrets(s)\nr = r[:40]\n")
    assert _find_raw_redacted_slices("if True:\n    r = redact_secrets(s)\nx = r[:40]\n")
    assert _find_raw_redacted_slices('x = (redact_secrets(s) + "!")[:40]\n')
    assert _find_raw_redacted_slices('x = f"{redact_secrets(s)}"[:40]\n')
    assert _find_raw_redacted_slices("x = sprint._clip_safe_text(redact_secrets(s), 120)\n") == []


def test_ast_no_direct_state_json_loads_in_src_and_negative_meta() -> None:
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = str(py_file.relative_to(REPO_ROOT))
        if rel.endswith("storage/locking.py"):
            continue
        violations.extend(_find_direct_state_json_loads(py_file.read_text(encoding="utf-8"), rel))
    assert violations == [], "Non-strict state file loaders found:\n" + "\n".join(violations)

    # Negative meta-tests prove unapproved direct json.loads / json.load / from-import / s= / var path are rejected.
    assert _find_direct_state_json_loads('data = json.loads((bcb_dir / "sprint.json").read_text(encoding="utf-8"))\n', "fake.py")
    assert _find_direct_state_json_loads('data = json.loads(s=(bcb_dir / "sprint.json").read_text())\n', "fake.py")
    assert _find_direct_state_json_loads('from json import loads\ndata = loads((bcb_dir / "leases.json").read_text())\n', "fake.py")
    assert _find_direct_state_json_loads('p = bcb_dir / "sprint.json"\ndata = json.loads(p.read_text())\n', "fake.py")
    assert _find_direct_state_json_loads('p = bcb_dir / "sprint.json"\nraw = p.read_text()\ndata = json.loads(raw)\n', "fake.py")
    assert _find_direct_state_json_loads('s = (bcb_dir / "sprint.json").read_text()\ndata = json.loads(s=s)\n', "fake.py")
    assert _find_direct_state_json_loads('with open(bcb_dir / "sprint.json") as fh:\n    data = json.load(fh)\n', "fake.py")
    assert _find_direct_state_json_loads('data = json.load(open(bcb_dir / "bot-ledger.json"))\n', "fake.py")
    assert _find_direct_state_json_loads('data = locking.read_regular_json_strict(p, "sprint.json")\n') == []


@pytest.mark.parametrize(
    "raw_secret",
    [
        "AIzaSyInvariantTestSecret1234567890abcdef",
        "AQ.Ab8RN6InvariantTokenValue12345678901234",
        "sk-invarianttestsecretkey1234567890abcdef",
        "ghp_InvariantSecretToken1234567890abcdef12",
    ],
)
@pytest.mark.parametrize(
    "wrapper",
    [
        "{tok}",
        "\x1b[31m{tok}\x1b[0m",
        "\x1b[1;33m{tok}\x00\x07\x1b[0m",
        "\x9b31m{tok}\x9b0m",
        "\x0b{tok}\u2028tail",
    ],
)
def test_redaction_matrix_across_sanitizers(tmp_path: Path, raw_secret: str, wrapper: str) -> None:
    payload = f"prefix {wrapper.format(tok=raw_secret)} suffix"

    assert raw_secret not in linter.redact_secrets(payload)
    assert raw_secret not in linter.redact_and_clip(payload, 2000)
    assert raw_secret not in sprint._clip_safe_text(linter.redact_secrets(payload), 2000)
    assert raw_secret not in orchestrator._sanitize_single_line(payload, max_len=2000, field="goal")

    wf_redact, _, _ = _extract_rendered_redactor()
    assert raw_secret not in wf_redact(payload)  # type: ignore[operator]

    art = orchestrator.write_handoff_artifact(tmp_path, "sp-matrix", "goal.md", payload)
    written = Path(art["path"]).read_text(encoding="utf-8")
    assert raw_secret not in written
    assert "[REDACTED" in written


def test_ansi_split_secrets_and_benign_bracket_preservation(tmp_path: Path) -> None:
    samples = [
        ("sk-proj-1234\x1b[31m5678901234567890", "5678901234567890"),
        ("API_KEY=abcd1234\x1b[0m56789012", "56789012"),
        ("tok=sk-\x9d0;hi\x9c1234567890abcdef1234", "1234567890abcdef1234"),
        ("x\x1b(Bsk-1234567890abcdef1234", "1234567890abcdef1234"),
        ("tok=sk-\x1bPfoo\x1b\\1234567890abcdef1234", "1234567890abcdef1234"),
        ("tok=sk-\x1b]0;abc\n1234567890abcdef1234", "1234567890abcdef1234"),
    ]
    wf_redact, wf_clip, wf_clean = _extract_rendered_redactor()
    for raw, frag in samples:
        for out in (
            linter.redact_secrets(raw),
            orchestrator._sanitize_single_line(raw, max_len=240),
            wf_redact(raw),  # type: ignore[operator]
            wf_clean(raw, 240),  # type: ignore[operator]
        ):
            assert frag not in out and "[REDACTED" in out, f"Leak for {raw!r} -> {out!r}"
        art = orchestrator.write_handoff_artifact(tmp_path, "sp-ansi", "goal.md", raw)
        disk = Path(art["path"]).read_text(encoding="utf-8")
        assert frag not in disk and "[REDACTED" in disk, f"Artifact leak for {raw!r} -> {disk!r}"

    # Verify redact_and_tail_clip never leaves broken leading fragments at any cut inside [REDACTED:...].
    tail_src = ("a " * 30) + "sk-1234567890abcdef1234 end"
    tail_red = linter.redact_secrets(tail_src)
    r_start = tail_red.index("[REDACTED")
    r_end = tail_red.index("]", r_start)
    for cut in range(r_start + 1, r_end + 1):
        res_tail = linter.redact_and_tail_clip(tail_src, len(tail_red) - cut)
        assert "REDACTED" not in res_tail and not res_tail.startswith(("D:", "ED:", "CTED", "]"))

    # Benign trailing '[' preservation across clippers
    assert linter.redact_and_clip("value=[123456", 7) == "value=["
    assert wf_clip("value=[123456", 7) == "value=["  # type: ignore[operator]

    # ANSI-prefix truncation leak guard in skills.assess_skill_coverage and orchestrator sanitizers
    ansi_query = ("\x1b[31m" * 202) + "sk-1234567890abcdef1234"
    cov = skills.assess_skill_coverage(tmp_path, ansi_query)
    assert "1234567890" not in cov["query"]
    big_ansi = ("\x1b[31m" * 3274) + "sk-1234567890abcdef1234"
    assert "1234567890" not in orchestrator._sanitize_single_line(big_ansi, max_len=240)
    assert "1234567890" not in wf_clean(big_ansi, 240)  # type: ignore[operator]


def test_app_preview_action_enum_parity_and_live_mcp_call(tmp_path: Path) -> None:
    ann = typing.get_type_hints(mcp_server.app_preview_action)["action"]
    enum_values = set(typing.get_args(ann))
    assert enum_values == set(actions.VALID_ACTIONS), f"MCP enum drift: {enum_values ^ set(actions.VALID_ACTIONS)}"

    repo = tmp_path / "mcp_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True, capture_output=True)
    (repo / "README.md").write_text("# hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    cli.main(["init", "--repo", str(repo)])

    res = asyncio.run(
        mcp_server.mcp.call_tool("app_preview_action", {"action": "clean_orphans", "repo_path": str(repo)})
    )
    payload = res.structured_content if hasattr(res, "structured_content") and res.structured_content else (res[1] if isinstance(res, tuple) and len(res) > 1 else {})
    assert isinstance(payload, dict) and "approval_id" in payload, f"Unexpected MCP tool result: {res!r}"


def test_locked_contracts_mcp_tools_ui_state_bundle_and_compileall() -> None:
    # 1. Exact 7 MCP tools in mcp_server.py
    mcp_src = (SRC_ROOT / "mcp_server.py").read_text(encoding="utf-8")
    tree = ast.parse(mcp_src)
    tool_fns = [
        n.name for n in tree.body
        if isinstance(n, ast.FunctionDef)
        and any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr == "tool"
            for d in n.decorator_list
        )
    ]
    assert len(tool_fns) == 7, f"Expected exact 7 MCP tools, got {len(tool_fns)}: {tool_fns}"

    # 2. Exact 5 ui_state keys
    ui_state = actions._default_ui_state()
    assert set(ui_state.keys()) == {"selected_repo", "active_tab", "expanded_id", "filter_role", "workshop_theme"}
    assert len(ui_state) == 5

    # 3. dashboard.html size budget & no unsafe sinks in ui/src/
    dash_html = SRC_ROOT / "static" / "dashboard.html"
    size_bytes = dash_html.stat().st_size
    assert size_bytes <= DASHBOARD_MAX_BYTES, f"dashboard.html is {size_bytes} B > {DASHBOARD_MAX_BYTES} B"

    ui_src_dir = REPO_ROOT / "ui" / "src"
    banned = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write|localStorage|sessionStorage)\b|\beval\s*\(|\bnew\s+Function\b")
    for src_file in sorted(ui_src_dir.rglob("*")):
        if src_file.is_file() and src_file.suffix in {".ts", ".css", ".html"}:
            m = banned.search(src_file.read_text(encoding="utf-8"))
            assert m is None, f"Unsafe UI sink '{m.group(0)}' in {src_file}"

    # 4. Zero SyntaxWarning across src/better_call_bot
    proc = subprocess.run(
        [sys.executable, "-W", "error::SyntaxWarning", "-m", "compileall", "-q", str(SRC_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"compileall failed:\n{proc.stdout}\n{proc.stderr}"
    assert importlib.util.find_spec("better_call_bot") is not None
