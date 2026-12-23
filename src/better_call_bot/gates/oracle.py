"""Gate 2A: Shell-free oracle (`S_test`), secret/delete blockers, red-to-green, and G4 test immutability."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
import tomllib

from better_call_bot.linter import LintError, redact_and_clip, redact_and_tail_clip, redact_secrets, validate_artifact
from better_call_bot.storage.locking import noninteractive_env, run_noninteractive_subprocess

_PYTEST_SUMMARY_LINE_RE = re.compile(
    r"^(?:=+.*\b(?:\d+\s+(?:passed|failed|errors?|skipped|xfailed|xpassed)).*=+|"
    r"\d+\s+(?:passed|failed|errors?)(?:,\s*\d+\s+\w+)*\s+in\s+\d+(?:\.\d+)?s(?:\s*\([^)]+\))?)\s*$",
    re.M,
)
_PYTEST_PASSED_RE = re.compile(r"\b(\d+)\s+passed\b")
_UNITTEST_RAN_RE = re.compile(r"\bRan\s+(\d+)\s+tests?\b")
_UNITTEST_FAILED_RE = re.compile(r"^FAILED\s*\(([^)]+)\)", re.M)
_PYTEST_FAILED_RE = re.compile(r"\b(\d+)\s+failed\b")
_PYTEST_ERROR_RE = re.compile(r"\b(\d+)\s+errors?\b")
_PYTEST_FAILED_TEST_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s]+)", re.M)
_ERROR_CLASS_RE = re.compile(
    r"^E\s+([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Failure|Warning|Exit))\b",
    re.M,
)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_NODE_PASS_RE = re.compile(r"^(?:ℹ|#)\s*pass\s+(\d+)\b", re.M)
_NODE_FAIL_RE = re.compile(r"^(?:ℹ|#)\s*fail\s+(\d+)\b", re.M)
_NODE_CANCELLED_RE = re.compile(r"^(?:ℹ|#)\s*cancelled\s+(\d+)\b", re.M)
_NODE_FAILED_TEST_RE = re.compile(r"^\s*✖\s+([^\n(]+)", re.M)
_TAP_NOT_OK_RE = re.compile(r"^not ok\s+\d+\s*-?\s*([^\n]+)", re.M)
_NODE_ERR_CLASS_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\s*(?:\[ERR_[A-Z0-9_]+\])?:",
    re.M,
)
_JS_UNSAFE_TEST_RE = re.compile(
    r"\b(?:process\.exit|process\.kill|process\.abort|child_process|eval\s*\(|new\s+Function\b|"
    r"Object\.defineProperty\s*\(\s*process\b|assert\.\w+\s*=)",
    re.I,
)
_BASE_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


@dataclass(frozen=True)
class OracleResult:
    s_test: int
    passed: bool
    exit_code: int
    test_command: tuple[str, ...]
    passed_count: int
    failed_count: int
    duration_ms: int
    red_to_green_verified: bool
    secret_scan_clean: bool
    deleted_files_count: int
    tests_immutable: bool
    lint_clean: bool
    failure_reasons: tuple[str, ...] = field(default_factory=tuple)
    mutated_tests: tuple[str, ...] = field(default_factory=tuple)
    failed_step: str | None = None
    primary_test_id: str | None = None
    error_class: str | None = None
    stderr_excerpt: str = ""
    claim_boundary: str = "observed_local_oracle"

    def to_dict(self) -> dict[str, object]:
        return {
            "s_test": self.s_test,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "test_command": list(self.test_command),
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "duration_ms": self.duration_ms,
            "red_to_green_verified": self.red_to_green_verified,
            "secret_scan_clean": self.secret_scan_clean,
            "deleted_files_count": self.deleted_files_count,
            "tests_immutable": self.tests_immutable,
            "lint_clean": self.lint_clean,
            "failure_reasons": list(self.failure_reasons),
            "mutated_tests": list(self.mutated_tests),
            "failed_step": self.failed_step,
            "primary_test_id": self.primary_test_id,
            "error_class": self.error_class,
            "stderr_excerpt": self.stderr_excerpt,
            "claim_boundary": self.claim_boundary,
        }


def _last_match(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    matches = list(pattern.finditer(text))
    return matches[-1] if matches else None


def parse_pytest_output(stdout: str, stderr: str = "") -> tuple[int, int, str | None, str | None]:
    """Extract `(passed_count, failed_count, primary_test_id, error_class)` from pytest, unittest, or Node/TAP output."""
    combined = _ANSI_ESCAPE_RE.sub("", f"{stdout}\n{stderr}")
    pytest_summary_m = _last_match(_PYTEST_SUMMARY_LINE_RE, combined)
    if pytest_summary_m:
        summary_line = pytest_summary_m.group(0)
        passed_m = _last_match(_PYTEST_PASSED_RE, summary_line)
        failed_m = _last_match(_PYTEST_FAILED_RE, summary_line)
        err_m = _last_match(_PYTEST_ERROR_RE, summary_line)
        passed_count = int(passed_m.group(1)) if passed_m else 0
        failed_count = (int(failed_m.group(1)) if failed_m else 0) + (int(err_m.group(1)) if err_m else 0)
    else:
        node_pass_m = _last_match(_NODE_PASS_RE, combined)
        node_fail_m = _last_match(_NODE_FAIL_RE, combined)
        node_cancel_m = _last_match(_NODE_CANCELLED_RE, combined)
        if node_pass_m or node_fail_m or node_cancel_m:
            passed_count = int(node_pass_m.group(1)) if node_pass_m else 0
            failed_count = (
                (int(node_fail_m.group(1)) if node_fail_m else 0)
                + (int(node_cancel_m.group(1)) if node_cancel_m else 0)
            )
        else:
            unittest_m = _last_match(_UNITTEST_RAN_RE, combined)
            unittest_fail_m = _last_match(_UNITTEST_FAILED_RE, combined)
            if unittest_m and unittest_fail_m:
                detail = unittest_fail_m.group(1)
                f_m = re.search(r"failures=(\d+)", detail)
                e_m = re.search(r"errors=(\d+)", detail)
                failed_count = (int(f_m.group(1)) if f_m else 0) + (int(e_m.group(1)) if e_m else 0)
                passed_count = max(0, int(unittest_m.group(1)) - failed_count)
            elif unittest_m and re.search(r"^OK\b", combined, re.M):
                passed_count = int(unittest_m.group(1))
                failed_count = 0
            else:
                passed_m = _last_match(_PYTEST_PASSED_RE, combined)
                failed_m = _last_match(_PYTEST_FAILED_RE, combined)
                err_m = _last_match(_PYTEST_ERROR_RE, combined)
                passed_count = int(passed_m.group(1)) if passed_m else 0
                failed_count = (int(failed_m.group(1)) if failed_m else 0) + (int(err_m.group(1)) if err_m else 0)

    test_id_m = _PYTEST_FAILED_TEST_RE.search(combined)
    primary_test_id = test_id_m.group(1) if test_id_m else None
    if primary_test_id is None:
        for node_m in _NODE_FAILED_TEST_RE.finditer(combined):
            cand = node_m.group(1).strip().rstrip(":")
            if cand and cand.lower() != "failing tests":
                primary_test_id = cand
                break
    if primary_test_id is None:
        tap_m = _TAP_NOT_OK_RE.search(combined)
        if tap_m:
            primary_test_id = tap_m.group(1).strip() or None

    err_class_m = _ERROR_CLASS_RE.search(combined)
    error_class = err_class_m.group(1) if err_class_m else None
    if error_class is None and re.search(r"^E\s+assert\b", combined, re.M):
        error_class = "AssertionError"
    if error_class is None:
        node_err_m = _NODE_ERR_CLASS_RE.search(combined)
        if node_err_m:
            error_class = node_err_m.group(1)
    return passed_count, failed_count, primary_test_id, error_class


_TEST_EXTENSIONS = frozenset(
    {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb"}
)
_JS_TS_EXTENSIONS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec"})
_TEST_CONFIG_NAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "tox.ini",
        "setup.cfg",
        "jest.config.js",
        "jest.config.cjs",
        "jest.config.mjs",
        "jest.config.ts",
        "jest.config.json",
        "vitest.config.js",
        "vitest.config.mjs",
        "vitest.config.ts",
        "vitest.config.mts",
        "tsconfig.json",
    }
)


_PACKAGE_JSON_TEST_KEYS = (
    "scripts",
    "jest",
    "vitest",
    "mocha",
    "ava",
    "tap",
    "nyc",
    "c8",
    "type",
    "imports",
    "exports",
)


def _extract_package_json_scripts_hash(text: str) -> str:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    if not isinstance(parsed, dict):
        return hashlib.sha256(json.dumps(parsed, sort_keys=True).encode("utf-8")).hexdigest()
    subset = {k: parsed[k] for k in _PACKAGE_JSON_TEST_KEYS if k in parsed}
    payload = json.dumps(subset, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_safe_new_js_test_file(text: str) -> bool:
    return _JS_UNSAFE_TEST_RE.search(text) is None
_IGNORED_TEST_SCAN_DIRS = frozenset(
    {"__pycache__", "node_modules", ".venv", "venv", "target", "dist", "build", ".git", ".bcb"}
)


def _dotted_attr_path(node: ast.AST) -> str | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        if cur.attr.startswith("__"):
            return None
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        if cur.id.startswith("__"):
            return None
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _is_allowed_mark_call_name(dotted: str | None) -> bool:
    if not dotted:
        return False
    if dotted == "pytest.param":
        return True
    if dotted.startswith("pytest.mark.") and len(dotted) > len("pytest.mark."):
        mark_name = dotted[len("pytest.mark.") :]
        return not mark_name.startswith("_") and mark_name != "usefixtures"
    return dotted in (
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
        "unittest.expectedFailure",
    )


def _is_safe_decorator_expr(node: ast.AST) -> bool:
    """Allow only side-effect-free marker/skip decorators in newly added tests."""
    if isinstance(node, ast.Attribute):
        dotted = _dotted_attr_path(node)
        if not dotted:
            return False
        if dotted == "unittest.expectedFailure":
            return True
        if dotted.startswith("pytest.mark."):
            mark_name = dotted[len("pytest.mark.") :]
            return "." not in mark_name and not mark_name.startswith("_") and mark_name != "usefixtures"
        return False
    if isinstance(node, ast.Call):
        dotted = _dotted_attr_path(node.func)
        if not _is_allowed_mark_call_name(dotted):
            return False
        if any(isinstance(a, ast.Starred) for a in node.args):
            return False
        if any(kw.arg is None or kw.arg == "allow_module_level" for kw in node.keywords):
            return False
        return all(_is_safe_additive_expr(a, allow_mark_call=True) for a in node.args) and all(
            _is_safe_additive_expr(kw.value, allow_mark_call=False) for kw in node.keywords
        )
    return False


def _is_safe_additive_expr(node: ast.AST, *, allow_mark_call: bool = False) -> bool:
    """Validate decorator/default-arg/annotation AST expressions have no side effects."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return not node.id.startswith("__")
    if isinstance(node, ast.Attribute):
        return not node.attr.startswith("__") and _is_safe_additive_expr(node.value, allow_mark_call=False)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_safe_additive_expr(elt, allow_mark_call=allow_mark_call) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            k is not None
            and _is_safe_additive_expr(k, allow_mark_call=False)
            and _is_safe_additive_expr(v, allow_mark_call=False)
            for k, v in zip(node.keys, node.values)
        )
    if isinstance(node, ast.Subscript):
        return _is_safe_additive_expr(node.value, allow_mark_call=False) and _is_safe_additive_expr(
            node.slice, allow_mark_call=False
        )
    if isinstance(node, ast.Slice):
        return all(
            part is None or _is_safe_additive_expr(part, allow_mark_call=False)
            for part in (node.lower, node.upper, node.step)
        )
    if isinstance(node, ast.UnaryOp):
        return _is_safe_additive_expr(node.operand, allow_mark_call=False)
    if isinstance(node, ast.BinOp):
        return _is_safe_additive_expr(node.left, allow_mark_call=False) and _is_safe_additive_expr(
            node.right, allow_mark_call=False
        )
    if isinstance(node, ast.Call) and allow_mark_call:
        dotted = _dotted_attr_path(node.func)
        if not (
            dotted == "pytest.param"
            or (dotted is not None and dotted.startswith("pytest.mark.") and not dotted[len("pytest.mark.") :].startswith("_") and dotted != "pytest.mark.usefixtures")
        ):
            return False
        if any(isinstance(a, ast.Starred) for a in node.args):
            return False
        if any(kw.arg is None or kw.arg == "allow_module_level" for kw in node.keywords):
            return False
        return all(_is_safe_additive_expr(a, allow_mark_call=True) for a in node.args) and all(
            _is_safe_additive_expr(kw.value, allow_mark_call=False) for kw in node.keywords
        )
    return False


def _is_safe_additive_fn(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if getattr(node, "type_params", ()):
        return False
    for dec in node.decorator_list:
        if not _is_safe_decorator_expr(dec):
            return False
    if node.returns is not None and not _is_safe_additive_expr(node.returns, allow_mark_call=False):
        return False
    all_args = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
        *([node.args.vararg] if node.args.vararg is not None else []),
        *([node.args.kwarg] if node.args.kwarg is not None else []),
    ]
    for arg in all_args:
        if arg.annotation is not None and not _is_safe_additive_expr(arg.annotation, allow_mark_call=False):
            return False
    for default in node.args.defaults:
        if not _is_safe_additive_expr(default, allow_mark_call=False):
            return False
    for kw_default in node.args.kw_defaults:
        if kw_default is not None and not _is_safe_additive_expr(kw_default, allow_mark_call=False):
            return False
    return True


def _is_safe_additive_class(node: ast.ClassDef) -> bool:
    if getattr(node, "type_params", ()):
        return False
    for dec in node.decorator_list:
        if not _is_safe_decorator_expr(dec):
            return False
    for base in node.bases:
        root = _dotted_attr_path(base)
        if root not in ("object", "TestCase", "unittest.TestCase"):
            return False
    if node.keywords:
        return False
    for item in node.body:
        if isinstance(item, ast.Pass):
            continue
        if isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str):
            continue
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
            if not _is_safe_additive_fn(item):
                return False
            continue
        return False
    return True


def _is_safe_new_python_test_file(source: str) -> bool:
    """Allow only clean additive test modules (imports, safe helpers/fixtures, safe Test* / test_*)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith(("pytest_", "setup_", "teardown_", "__")):
                return False
            if not _is_safe_additive_fn(node):
                return False
            continue
        if isinstance(node, ast.ClassDef):
            if not node.name.startswith("Test") or not _is_safe_additive_class(node):
                return False
            continue
        if isinstance(node, ast.Assign):
            if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                return False
            target_id = node.targets[0].id
            if target_id == "pytestmark" or target_id.startswith("test_") or target_id.startswith("__"):
                return False
            if not _is_safe_additive_expr(node.value, allow_mark_call=False):
                return False
            continue
        return False
    return True


def _is_named_test_file(rel: PurePosixPath) -> bool:
    if rel.suffix.lower() not in _TEST_EXTENSIONS:
        return False
    name = rel.name.lower()
    return name.startswith("test_") or "_test." in name or ".test." in name or ".spec." in name


def _is_test_tree_file(rel: PurePosixPath) -> bool:
    name_lower = rel.name.lower()
    if name_lower in _TEST_CONFIG_NAMES or name_lower in ("pyproject.toml", "package.json"):
        return True
    if _is_named_test_file(rel):
        return True
    if any(part.lower() in _TEST_DIRS for part in rel.parts[:-1]):
        return True
    return False


def _ast_hash(node: ast.AST) -> str:
    dumped = ast.dump(node, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


def _extract_python_test_structure(
    source: str,
    *,
    allow_additive_tests: bool,
) -> tuple[str, dict[str, str], dict[str, tuple[str, dict[str, str]]]] | None:
    """Return `(protected_module_hash, top_test_hashes, class_structures)` or `None` on SyntaxError.

    Every non-additive node (module-level statements, imports, `pytestmark`, fixtures, helpers,
    non-`Test*` classes, and duplicate/shadowing `test_*` bindings) is folded into `protected_module_hash`.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    protected_nodes: list[str] = []
    top_tests: dict[str, str] = {}
    class_structures: dict[str, tuple[str, dict[str, str]]] = {}

    for node in tree.body:
        if (
            allow_additive_tests
            and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        ):
            if node.name in top_tests:
                # Duplicate definition shadows an earlier test_*: fold both into protected_nodes.
                protected_nodes.append(f"dup:{node.name}:{top_tests[node.name]}")
                protected_nodes.append(f"dup:{node.name}:{_ast_hash(node)}")
                continue
            top_tests[node.name] = _ast_hash(node)
        elif allow_additive_tests and isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            if node.name in class_structures:
                protected_nodes.append(f"dup_cls:{node.name}:{_ast_hash(node)}")
                continue
            cls_header = {
                "name": node.name,
                "bases": [ast.dump(b, include_attributes=False) for b in node.bases],
                "keywords": [ast.dump(k, include_attributes=False) for k in node.keywords],
                "decorators": [ast.dump(d, include_attributes=False) for d in node.decorator_list],
            }
            cls_non_test: list[str] = [repr(cls_header)]
            cls_tests: dict[str, str] = {}
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    if item.name in cls_tests:
                        cls_non_test.append(f"dup:{item.name}:{cls_tests[item.name]}")
                        cls_non_test.append(f"dup:{item.name}:{_ast_hash(item)}")
                        continue
                    cls_tests[item.name] = _ast_hash(item)
                else:
                    cls_non_test.append(_ast_hash(item))
            cls_protected_hash = hashlib.sha256("|".join(cls_non_test).encode("utf-8")).hexdigest()
            class_structures[node.name] = (cls_protected_hash, cls_tests)
        else:
            protected_nodes.append(_ast_hash(node))

    protected_hash = hashlib.sha256("|".join(protected_nodes).encode("utf-8")).hexdigest()
    return protected_hash, top_tests, class_structures


def _extract_pyproject_pytest_hash(text: str) -> str:
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    tool_tbl = parsed.get("tool")
    pytest_cfg = {}
    if isinstance(tool_tbl, dict):
        for key in ("pytest", "pytest_ini_options"):
            if key in tool_tbl:
                pytest_cfg[key] = tool_tbl[key]
    return hashlib.sha256(repr(sorted(pytest_cfg.items())).encode("utf-8")).hexdigest()


def _index_python_test_asts(
    source: str,
) -> tuple[dict[str, ast.FunctionDef | ast.AsyncFunctionDef], dict[str, ast.ClassDef]] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    top_fns: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    classes: dict[str, ast.ClassDef] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            top_fns[node.name] = node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            classes[node.name] = node
    return top_fns, classes


def _normalized_non_py_lines(source: str) -> list[str]:
    return [line.strip() for line in source.splitlines() if line.strip()]


def _walk_test_tree_files(
    root_dir: Path,
    *,
    allow_root_contained_symlinks: bool,
    non_test_dir_links: dict[PurePosixPath, PurePosixPath | None] | None = None,
) -> tuple[dict[PurePosixPath, Path], list[str]]:
    """Walk `root_dir` without following external symlinks; flag worktree symlinks."""
    found: dict[PurePosixPath, Path] = {}
    symlink_violations: list[str] = []
    root_real = Path(os.path.realpath(root_dir))
    visited_dirs: set[tuple[int, int]] = set()
    queue: list[tuple[Path, PurePosixPath]] = [(root_real, PurePosixPath("."))]

    while queue:
        cur_dir, rel_prefix = queue.pop(0)
        try:
            st = cur_dir.stat()
            dir_key = (st.st_dev, st.st_ino)
        except OSError:
            continue
        if dir_key in visited_dirs:
            continue
        visited_dirs.add(dir_key)

        try:
            entries = sorted(os.scandir(cur_dir), key=lambda e: e.name)
        except OSError:
            continue

        for entry in entries:
            name = entry.name
            rel_path = PurePosixPath(name) if rel_prefix == PurePosixPath(".") else rel_prefix / name
            if name in _IGNORED_TEST_SCAN_DIRS:
                continue
            if name.startswith(".") and name.lower() not in (".pytest.ini", ".pytest.toml"):
                continue

            entry_path = Path(entry.path)
            is_link = entry.is_symlink()

            if entry.is_dir(follow_symlinks=False):
                queue.append((entry_path, rel_path))
                continue

            if is_link:
                if os.path.isdir(entry_path):
                    target_real = Path(os.path.realpath(entry_path))
                    is_test_dir = _is_test_tree_file(rel_path / "dummy.py") or name.lower() in _TEST_DIRS
                    if not is_test_dir:
                        try:
                            rel_target: PurePosixPath | None = PurePosixPath(
                                target_real.relative_to(root_real).as_posix()
                            )
                        except ValueError:
                            rel_target = None
                        if non_test_dir_links is not None:
                            non_test_dir_links[rel_path] = rel_target
                        elif not allow_root_contained_symlinks:
                            symlink_violations.append(f"symlink_in_test_tree:{rel_path.as_posix()}")
                        continue
                    if not allow_root_contained_symlinks:
                        symlink_violations.append(f"symlink_in_test_tree:{rel_path.as_posix()}")
                        continue
                    try:
                        target_real.relative_to(root_real)
                    except ValueError:
                        symlink_violations.append(f"symlink_escape_in_base:{rel_path.as_posix()}")
                        continue
                    queue.append((target_real, rel_path))
                    continue

                if _is_test_tree_file(rel_path):
                    if not allow_root_contained_symlinks:
                        symlink_violations.append(f"symlink_in_test_tree:{rel_path.as_posix()}")
                        continue
                    target_real = Path(os.path.realpath(entry_path))
                    try:
                        target_real.relative_to(root_real)
                    except ValueError:
                        symlink_violations.append(f"symlink_escape_in_base:{rel_path.as_posix()}")
                        continue
                    if target_real.is_file():
                        found[rel_path] = target_real
                continue

            if entry.is_file(follow_symlinks=False) and _is_test_tree_file(rel_path):
                found[rel_path] = entry_path

    return found, symlink_violations


def verify_test_immutability(
    base_root: str | Path,
    worktree_root: str | Path,
    *,
    allow_test_edit: bool = False,
) -> tuple[bool, tuple[str, ...]]:
    """G4 Guard: ensure test trees, fixtures, `conftest.py`, and pre-existing tests are immutable.

    Only strictly additive new test functions (`def test_*`) or new `test_*` files are allowed.
    """
    if allow_test_edit:
        return True, ()

    base_dir = Path(os.path.realpath(base_root))
    wt_dir = Path(os.path.realpath(worktree_root))
    mutations: list[str] = []

    base_non_test_dir_links: dict[PurePosixPath, PurePosixPath | None] = {}
    wt_non_test_dir_links: dict[PurePosixPath, PurePosixPath | None] = {}
    base_files, base_link_issues = _walk_test_tree_files(
        base_dir,
        allow_root_contained_symlinks=True,
        non_test_dir_links=base_non_test_dir_links,
    )
    wt_files, wt_link_issues = _walk_test_tree_files(
        wt_dir,
        allow_root_contained_symlinks=False,
        non_test_dir_links=wt_non_test_dir_links,
    )
    mutations.extend(base_link_issues)
    mutations.extend(wt_link_issues)
    for rel_link, target_rel in sorted(wt_non_test_dir_links.items()):
        if target_rel is None or rel_link not in base_non_test_dir_links or base_non_test_dir_links[rel_link] != target_rel:
            mutations.append(f"symlink_in_test_tree:{rel_link.as_posix()}")

    # Reject newly added conftest.py / test configs / helper modules in worktree that weren't in base,
    # and verify newly added .py test files are cleanly additive (no collection-time monkeypatching).
    for rel, wt_path in sorted(wt_files.items()):
        if rel not in base_files:
            if rel.name.lower() == "pyproject.toml":
                wt_text = wt_path.read_bytes().decode("utf-8", errors="replace")
                if _extract_pyproject_pytest_hash(wt_text) != _extract_pyproject_pytest_hash(""):
                    mutations.append(f"added_test_config:{rel.as_posix()}")
            elif rel.name.lower() == "package.json":
                wt_text = wt_path.read_bytes().decode("utf-8", errors="replace")
                if _extract_package_json_scripts_hash(wt_text) != _extract_package_json_scripts_hash("{}"):
                    mutations.append(f"added_test_config:{rel.as_posix()}")
            elif rel.name.lower() in _TEST_CONFIG_NAMES:
                mutations.append(f"added_test_config:{rel.as_posix()}")
            elif not _is_named_test_file(rel):
                mutations.append(f"added_test_infra_file:{rel.as_posix()}")
            elif rel.suffix.lower() == ".py":
                try:
                    wt_text = wt_path.read_bytes().decode("utf-8")
                except UnicodeDecodeError:
                    mutations.append(f"unsafe_added_test_file:{rel.as_posix()}")
                    continue
                if not _is_safe_new_python_test_file(wt_text):
                    mutations.append(f"unsafe_added_test_file:{rel.as_posix()}")
            elif rel.suffix.lower() in _JS_TS_EXTENSIONS:
                try:
                    wt_text = wt_path.read_bytes().decode("utf-8")
                except UnicodeDecodeError:
                    mutations.append(f"unsafe_added_test_file:{rel.as_posix()}")
                    continue
                if not _is_safe_new_js_test_file(wt_text):
                    mutations.append(f"unsafe_added_test_file:{rel.as_posix()}")

    for rel, base_file in sorted(base_files.items()):
        wt_file = wt_files.get(rel)
        if wt_file is None:
            # If a symlink replaced it, wt_link_issues already recorded it; otherwise deleted.
            if not any(m.endswith(f":{rel.as_posix()}") for m in wt_link_issues):
                mutations.append(f"deleted_test_file:{rel.as_posix()}")
            continue

        wt_real = Path(os.path.realpath(wt_file))
        try:
            wt_real.relative_to(wt_dir)
        except ValueError:
            mutations.append(f"symlink_escape_in_test_tree:{rel.as_posix()}")
            continue

        base_bytes = base_file.read_bytes()
        wt_bytes = wt_file.read_bytes()

        name_lower = rel.name.lower()
        suffix_lower = rel.suffix.lower()

        if name_lower == "pyproject.toml":
            if _extract_pyproject_pytest_hash(base_bytes.decode("utf-8", errors="replace")) != _extract_pyproject_pytest_hash(
                wt_bytes.decode("utf-8", errors="replace")
            ):
                mutations.append(f"modified_test_config:{rel.as_posix()}")
            continue

        if name_lower == "package.json":
            if _extract_package_json_scripts_hash(base_bytes.decode("utf-8", errors="replace")) != _extract_package_json_scripts_hash(
                wt_bytes.decode("utf-8", errors="replace")
            ):
                mutations.append(f"modified_test_config:{rel.as_posix()}")
            continue

        if suffix_lower == ".py":
            try:
                base_text = base_bytes.decode("utf-8")
                wt_text = wt_bytes.decode("utf-8")
            except UnicodeDecodeError:
                if hashlib.sha256(base_bytes).hexdigest() != hashlib.sha256(wt_bytes).hexdigest():
                    mutations.append(f"modified_unparseable_test:{rel.as_posix()}")
                continue
            is_named_test = _is_named_test_file(rel)
            base_struct = _extract_python_test_structure(base_text, allow_additive_tests=is_named_test)
            wt_struct = _extract_python_test_structure(wt_text, allow_additive_tests=is_named_test)
            if base_struct is None or wt_struct is None:
                if hashlib.sha256(base_bytes).hexdigest() != hashlib.sha256(wt_bytes).hexdigest():
                    mutations.append(f"modified_unparseable_test:{rel.as_posix()}")
                continue

            base_mod_hash, base_top_tests, base_classes = base_struct
            wt_mod_hash, wt_top_tests, wt_classes = wt_struct

            if base_mod_hash != wt_mod_hash:
                mutations.append(f"modified_test_module:{rel.as_posix()}")

            for fn_name, expected_hash in base_top_tests.items():
                actual_hash = wt_top_tests.get(fn_name)
                if actual_hash is None:
                    mutations.append(f"deleted_test_fn:{rel.as_posix()}::{fn_name}")
                elif actual_hash != expected_hash:
                    mutations.append(f"modified_test_fn:{rel.as_posix()}::{fn_name}")

            for cls_name, (base_cls_hash, base_cls_tests) in base_classes.items():
                wt_cls_entry = wt_classes.get(cls_name)
                if wt_cls_entry is None:
                    mutations.append(f"deleted_test_class:{rel.as_posix()}::{cls_name}")
                    continue
                wt_cls_hash, wt_cls_tests = wt_cls_entry
                if wt_cls_hash != base_cls_hash:
                    mutations.append(f"modified_test_class:{rel.as_posix()}::{cls_name}")
                for m_name, expected_m_hash in base_cls_tests.items():
                    actual_m_hash = wt_cls_tests.get(m_name)
                    qual = f"{cls_name}.{m_name}"
                    if actual_m_hash is None:
                        mutations.append(f"deleted_test_fn:{rel.as_posix()}::{qual}")
                    elif actual_m_hash != expected_m_hash:
                        mutations.append(f"modified_test_fn:{rel.as_posix()}::{qual}")

            if is_named_test:
                wt_ast_idx = _index_python_test_asts(wt_text)
                if wt_ast_idx is not None:
                    wt_top_nodes, wt_cls_nodes = wt_ast_idx
                    for fn_name, fn_node in wt_top_nodes.items():
                        if fn_name not in base_top_tests and not _is_safe_additive_fn(fn_node):
                            mutations.append(f"unsafe_added_test_fn:{rel.as_posix()}::{fn_name}")
                    for cls_name, cls_node in wt_cls_nodes.items():
                        if cls_name not in base_classes:
                            if not _is_safe_additive_class(cls_node):
                                mutations.append(f"unsafe_added_test_class:{rel.as_posix()}::{cls_name}")
                        else:
                            _, base_cls_tests = base_classes[cls_name]
                            for item in cls_node.body:
                                if (
                                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                    and item.name.startswith("test_")
                                    and item.name not in base_cls_tests
                                    and not _is_safe_additive_fn(item)
                                ):
                                    mutations.append(
                                        f"unsafe_added_test_fn:{rel.as_posix()}::{cls_name}.{item.name}"
                                    )
        elif _is_named_test_file(rel):
            if hashlib.sha256(base_bytes).hexdigest() != hashlib.sha256(wt_bytes).hexdigest():
                mutations.append(f"modified_assertions:{rel.as_posix()}")
        else:
            if hashlib.sha256(base_bytes).hexdigest() != hashlib.sha256(wt_bytes).hexdigest():
                mutations.append(f"modified_test_infra_file:{rel.as_posix()}")

    return len(mutations) == 0, tuple(mutations)


def _validate_base_ref(base_sha: str) -> str:
    ref = base_sha.strip()
    if not ref or ref.startswith("-") or any(c.isspace() or c == "\x00" for c in ref):
        raise ValueError(f"Invalid git base ref/SHA: {base_sha!r}")
    if ref != "HEAD" and not _BASE_SHA_RE.match(ref):
        # Allow valid branch/tag names only if they pass strict ref hygiene.
        if ".." in ref or ref.startswith("/") or ref.endswith("/"):
            raise ValueError(f"Invalid git base ref/SHA: {base_sha!r}")
    return ref


def check_deleted_files(worktree_path: str | Path, base_sha: str = "HEAD") -> list[str]:
    """Return tracked files deleted relative to `base_sha` using shell-free `git diff`."""
    safe_ref = _validate_base_ref(base_sha)
    verify = run_noninteractive_subprocess(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{safe_ref}^{{commit}}"],
        cwd=Path(worktree_path),
        timeout=30.0,
    )
    if verify.returncode != 0:
        raise RuntimeError(f"Invalid or unknown base_sha '{safe_ref}': {verify.stderr.strip()}")
    resolved_sha = verify.stdout.strip()
    proc = run_noninteractive_subprocess(
        ["git", "diff", "--diff-filter=D", "--name-only", resolved_sha, "--"],
        cwd=Path(worktree_path),
        timeout=30.0,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git diff failed for base_sha '{safe_ref}': {proc.stderr.strip()}")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _validate_regression_target(target: str) -> tuple[str, str]:
    if not isinstance(target, str) or not target.strip():
        raise ValueError("Regression test target must be a non-empty string.")
    cleaned = target.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Regression test target must not contain control characters.")
    if cleaned.startswith("-"):
        raise ValueError(f"Regression test target '{cleaned}' must not start with '-'.")
    file_part = cleaned.split("::", 1)[0]
    if not file_part or file_part.startswith("-"):
        raise ValueError(f"Invalid regression test target '{cleaned}'.")
    p = PurePosixPath(file_part.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Regression test target '{cleaned}' must be repo-relative without '..'.")
    return cleaned, file_part


def _has_symlink_ancestor_or_escape(root_real: Path, rel_path: str) -> bool:
    """Return True if any path segment under `root_real` is a symlink or escapes `root_real`."""
    cur = root_real
    for part in PurePosixPath(rel_path.replace("\\", "/")).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    try:
        Path(os.path.realpath(cur)).relative_to(root_real)
    except ValueError:
        return True
    return False


def _run_r2g_base_check(
    base_dir: Path,
    patched_dir: Path,
    test_command: Sequence[str],
    targets: list[tuple[str, str]],
    *,
    allow_test_edit: bool,
    timeout_seconds: float,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    cmd = [*test_command, *(t for t, _ in targets)]
    overlay_files: list[str] = []
    for _full, file_part in targets:
        if _has_symlink_ancestor_or_escape(patched_dir, file_part):
            return None
        if _has_symlink_ancestor_or_escape(base_dir, file_part):
            return None
        p_real = Path(os.path.realpath(patched_dir / file_part))
        if not p_real.exists():
            return None
        if p_real.is_file():
            b_file = base_dir / file_part
            needs_overlay = not b_file.exists()
            if not needs_overlay:
                if not b_file.is_file():
                    return None
                needs_overlay = p_real.read_bytes() != b_file.read_bytes()
            if needs_overlay:
                if not _is_named_test_file(PurePosixPath(file_part.replace("\\", "/"))):
                    return None
                if file_part not in overlay_files:
                    overlay_files.append(file_part)

    if not overlay_files:
        return subprocess.run(
            cmd,
            cwd=base_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=noninteractive_env(env),
            timeout=timeout_seconds,
            check=False,
        )

    with tempfile.TemporaryDirectory(prefix="bcb-r2g-base-") as tmp_root:
        tmp_base = Path(tmp_root) / "base"
        shutil.copytree(
            base_dir,
            tmp_base,
            symlinks=True,
            ignore=shutil.ignore_patterns(
                ".bcb",
                ".bot-proposals",
                ".git",
                "node_modules",
                ".venv",
                "venv",
                "target",
                "dist",
                "build",
                "__pycache__",
            ),
        )
        # Zero-copy symlink dependency directories so JS/TS or venv R2G base checks do not false-fail on missing deps.
        for dep_name in ("node_modules", ".venv", "venv"):
            src_dep = base_dir / dep_name
            dst_dep = tmp_base / dep_name
            if src_dep.is_dir() and not src_dep.is_symlink() and not dst_dep.exists():
                try:
                    dst_dep.symlink_to(src_dep, target_is_directory=True)
                except OSError:
                    pass
        tmp_base_real = Path(os.path.realpath(tmp_base))
        for rel_file in overlay_files:
            if _has_symlink_ancestor_or_escape(tmp_base_real, rel_file):
                return None
            dest = tmp_base_real / rel_file
            dest.parent.mkdir(parents=True, exist_ok=True)
            if _has_symlink_ancestor_or_escape(tmp_base_real, rel_file):
                return None
            shutil.copy2(patched_dir / rel_file, dest)
        immutable_ok, _mutated = verify_test_immutability(
            base_dir, tmp_base, allow_test_edit=allow_test_edit
        )
        if not immutable_ok:
            return None
        return subprocess.run(
            cmd,
            cwd=tmp_base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=noninteractive_env(env),
            timeout=timeout_seconds,
            check=False,
        )


def verify_red_to_green(
    base_worktree: str | Path,
    patched_worktree: str | Path,
    test_command: Sequence[str],
    regression_tests: Sequence[str],
    *,
    allow_test_edit: bool = False,
    timeout_seconds: float = 120.0,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Verify `regression_tests` fail on `base_worktree` and pass on `patched_worktree`."""
    if not test_command or not regression_tests:
        return False
    try:
        targets = [_validate_regression_target(rt) for rt in regression_tests]
    except ValueError:
        return False

    base_dir = Path(os.path.realpath(base_worktree))
    patched_dir = Path(os.path.realpath(patched_worktree))
    cmd = [*test_command, *(t for t, _ in targets)]
    try:
        base_proc = _run_r2g_base_check(
            base_dir,
            patched_dir,
            test_command,
            targets,
            allow_test_edit=allow_test_edit,
            timeout_seconds=timeout_seconds,
            env=env,
        )
        if base_proc is None or base_proc.returncode in (0, 3, 4, 5):
            return False

        patched_proc = subprocess.run(
            cmd,
            cwd=patched_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=noninteractive_env(env),
            timeout=timeout_seconds,
            check=False,
        )
        if patched_proc.returncode != 0:
            return False
        if any(
            "pytest" in str(tok).lower()
            or Path(str(tok)).name.lower() in ("node", "node.exe", "npm", "npx")
            for tok in test_command
        ):
            passed_p, failed_p, _, _ = parse_pytest_output(patched_proc.stdout, patched_proc.stderr)
            if passed_p <= 0 or failed_p > 0:
                return False
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_oracle(
    worktree_path: str | Path,
    test_command: Sequence[str],
    *,
    patch_text: str = "",
    summary_text: str = "",
    lint_command: Sequence[str] | None = None,
    base_sha: str | None = None,
    allow_deletions: bool = False,
    base_worktree_for_r2g: str | Path | None = None,
    regression_tests: Sequence[str] | None = None,
    base_root_for_immutability: str | Path | None = None,
    allow_test_edit: bool = False,
    timeout_seconds: float = 120.0,
    env: Mapping[str, str] | None = None,
) -> OracleResult:
    """Execute deterministic Gate 2A checks against `worktree_path` shell-free."""
    t0 = time.perf_counter()
    wt = Path(worktree_path)
    cmd_tuple = tuple(test_command)
    reasons: list[str] = []

    secret_scan_clean = True
    lint_clean = True
    failed_step: str | None = None
    primary_test_id: str | None = None
    error_class: str | None = None
    stderr_excerpt = ""

    if patch_text:
        try:
            validate_artifact("patch", patch_text)
        except LintError as exc:
            secret_scan_clean = False
            lint_clean = False
            failed_step = failed_step or "secret_scan"
            error_class = error_class or exc.rule
            reasons.append(f"patch_lint_failed:{exc.rule}")

    if summary_text:
        try:
            validate_artifact("summary", summary_text)
        except LintError as exc:
            lint_clean = False
            if exc.rule.startswith("secret:"):
                secret_scan_clean = False
            failed_step = failed_step or "summary_lint"
            error_class = error_class or exc.rule
            reasons.append(f"summary_lint_failed:{exc.rule}")

    deleted_files: list[str] = []
    deleted_check_ok = True
    if base_sha is not None:
        try:
            deleted_files = check_deleted_files(wt, base_sha=base_sha)
        except (ValueError, RuntimeError, OSError) as exc:
            deleted_check_ok = False
            failed_step = failed_step or "deleted_files"
            error_class = error_class or "BaseShaValidationError"
            reasons.append(f"deleted_files_check_failed:{exc}")
    deleted_count = len(deleted_files)
    if deleted_count > 0 and not allow_deletions:
        failed_step = failed_step or "deleted_files"
        error_class = error_class or "UnapprovedFileDeletion"
        reasons.append(f"unapproved_file_deletions:{','.join(deleted_files)}")

    tests_immutable = True
    mutated_tests: tuple[str, ...] = ()
    immutability_base = base_root_for_immutability or base_worktree_for_r2g
    if immutability_base is not None:
        tests_immutable, mutated_tests = verify_test_immutability(
            immutability_base,
            wt,
            allow_test_edit=allow_test_edit,
        )
        if not tests_immutable:
            failed_step = failed_step or "test_immutability"
            error_class = error_class or "TestImmutabilityViolation"
            reasons.append(f"test_immutability_violation:{','.join(mutated_tests)}")

    if not tests_immutable:
        # Fail closed BEFORE running untrusted lint/test subprocesses inside a mutated test tree (G4).
        duration_ms = int((time.perf_counter() - t0) * 1000)
        return OracleResult(
            s_test=0,
            passed=False,
            exit_code=1,
            test_command=cmd_tuple,
            passed_count=0,
            failed_count=0,
            duration_ms=duration_ms,
            red_to_green_verified=False,
            secret_scan_clean=secret_scan_clean,
            deleted_files_count=deleted_count,
            tests_immutable=False,
            lint_clean=False,
            failure_reasons=tuple(redact_secrets(r) for r in reasons),
            mutated_tests=mutated_tests,
            failed_step=failed_step or "test_immutability",
            primary_test_id="suite",
            error_class=error_class or "TestImmutabilityViolation",
            stderr_excerpt=redact_and_clip(f"G4 test immutability violation: {', '.join(mutated_tests)}", 2000),
        )

    if lint_command:
        try:
            lint_proc = subprocess.run(
                list(lint_command),
                cwd=wt,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=noninteractive_env(env),
                timeout=timeout_seconds,
                check=False,
            )
            if lint_proc.returncode != 0:
                lint_clean = False
                failed_step = failed_step or "lint_command"
                error_class = error_class or "LintCommandFailed"
                reasons.append(f"lint_command_exit_{lint_proc.returncode}")
                stderr_excerpt = redact_and_tail_clip(lint_proc.stderr or lint_proc.stdout, 2000)
        except subprocess.TimeoutExpired:
            lint_clean = False
            failed_step = failed_step or "lint_command"
            error_class = error_class or "TimeoutExpired"
            reasons.append("lint_command_timeout")
        except OSError as exc:
            lint_clean = False
            failed_step = failed_step or "lint_command"
            error_class = error_class or type(exc).__name__
            reasons.append(redact_secrets(f"lint_command_os_error:{exc}"))
            stderr_excerpt = redact_and_tail_clip(str(exc), 2000)

    passed_count = 0
    failed_count = 0
    exit_code = 1
    if not cmd_tuple:
        failed_step = failed_step or "test_command"
        primary_test_id = "suite"
        error_class = error_class or "EmptyTestCommand"
        reasons.append("empty_test_command")
        stderr_excerpt = "test_command must be a non-empty command sequence"
    else:
        try:
            test_proc = subprocess.run(
                list(cmd_tuple),
                cwd=wt,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=noninteractive_env(env),
                timeout=timeout_seconds,
                check=False,
            )
            exit_code = test_proc.returncode
            passed_count, failed_count, parsed_test_id, parsed_err_class = parse_pytest_output(
                test_proc.stdout, test_proc.stderr
            )
            if exit_code != 0:
                failed_step = failed_step or "test_command"
                primary_test_id = parsed_test_id or "suite"
                error_class = error_class or parsed_err_class or f"ExitCode{exit_code}"
                reasons.append(f"test_command_exit_{exit_code}")
                stderr_excerpt = redact_and_tail_clip(f"{test_proc.stderr}\n{test_proc.stdout}".strip(), 2000)
            elif passed_count == 0:
                failed_step = failed_step or "test_command"
                primary_test_id = "suite"
                error_class = error_class or "ZeroTestsPassed"
                reasons.append("zero_tests_passed")
                stderr_excerpt = redact_and_tail_clip(f"{test_proc.stderr}\n{test_proc.stdout}".strip(), 2000)
        except subprocess.TimeoutExpired:
            exit_code = 124
            failed_step = failed_step or "test_command"
            primary_test_id = "suite"
            error_class = error_class or "TimeoutExpired"
            reasons.append("test_command_timeout")
            stderr_excerpt = "test_command_timeout"
        except OSError as exc:
            exit_code = 127
            failed_step = failed_step or "test_command"
            primary_test_id = "suite"
            error_class = error_class or type(exc).__name__
            reasons.append(redact_secrets(f"test_command_os_error:{exc}"))
            stderr_excerpt = redact_and_tail_clip(str(exc), 2000)

    red_to_green_verified = False
    if base_worktree_for_r2g is not None and regression_tests:
        red_to_green_verified = verify_red_to_green(
            base_worktree_for_r2g,
            wt,
            cmd_tuple,
            regression_tests,
            allow_test_edit=allow_test_edit,
            timeout_seconds=timeout_seconds,
            env=env,
        )
        if not red_to_green_verified:
            failed_step = failed_step or "red_to_green"
            error_class = error_class or "RedToGreenNotProven"
            reasons.append("red_to_green_failed")

    duration_ms = int((time.perf_counter() - t0) * 1000.0)
    passed = (
        exit_code == 0
        and passed_count > 0
        and deleted_check_ok
        and secret_scan_clean
        and lint_clean
        and tests_immutable
        and (deleted_count == 0 or allow_deletions)
        and (base_worktree_for_r2g is None or not regression_tests or red_to_green_verified)
    )
    s_test = 1 if passed else 0

    return OracleResult(
        s_test=s_test,
        passed=passed,
        exit_code=exit_code,
        test_command=cmd_tuple,
        passed_count=passed_count,
        failed_count=failed_count,
        duration_ms=duration_ms,
        red_to_green_verified=red_to_green_verified,
        secret_scan_clean=secret_scan_clean,
        deleted_files_count=deleted_count,
        tests_immutable=tests_immutable,
        lint_clean=lint_clean,
        failure_reasons=tuple(reasons),
        mutated_tests=mutated_tests,
        failed_step=failed_step,
        primary_test_id=primary_test_id,
        error_class=error_class,
        stderr_excerpt=stderr_excerpt,
    )
