"""Non-destructive `$0` schedule template renderer (`systemd`, `launchd`, `/schedule`, GitHub Actions, sidecar, Windows Task)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from itertools import product
import json
import math
import os
from pathlib import Path
import plistlib
import posixpath
import re
import shlex
import shutil
import tempfile
from typing import Any, Literal
from urllib.parse import unquote, urlparse
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import yaml

from better_call_bot.storage import locking

ScheduleTarget = Literal[
    "systemd",
    "launchd",
    "agy-schedule",
    "github-actions",
    "github-inbox",
    "github-pr",
    "antigravity-sidecar",
    "windows-task",
]
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SIDECAR_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_IANA_TZ_RE = re.compile(r"^[A-Za-z]+(?:/[A-Za-z0-9_-]+)+$")
_HUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SHELL_META_RE = re.compile(r"[;|&$`<>()'\"\\!\n\r\t\x00\u2028\u2029]")
_SHELL_META_ALLOW_WIN_BS_RE = re.compile(r"[;|&$`<>()'\"!\n\r\t\x00\u2028\u2029]")
_WINDOWS_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:\\")
_CRON_TOKEN_RE = re.compile(r"^(?:\*(?:/(\d+))?|(\d+)(?:-(\d+))?(?:/(\d+))?)$")
WILDCARD_GRANT_RE = re.compile(r"[\*\?]|\$\(|`|&&|\|\||[;|&<>'\"\\!\n\r\t\x00\u2028\u2029]")
_MCP_GRANT_RE = re.compile(r"^mcp\(([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\)$")
_READ_FILE_GRANT_RE = re.compile(r"^read_file\(([^()]+)\)$")
_WRITE_FILE_GRANT_RE = re.compile(r"^write_file\(([^()]+)\)$")
_COMMAND_GRANT_RE = re.compile(r"^command\(([^()]+)\)$")
_ALLOWED_READONLY_GRANT_COMMANDS = frozenset(
    {
        "bcb status",
        "bcb review --list",
        "bcb review --show",
        "bcb doctor",
        "bcb watch --dry-run",
    }
)
_LEGACY_PERMISSION_KEYS = frozenset({"mode", "allow_new_conversation", "pointer_prompt_only"})
_DISALLOWED_TZ_PREFIXES = ("posix/", "right/", "SystemV/", "Etc/GMT")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029" for ch in value)

_DOW_NAMES = {
    0: "Sun",
    1: "Mon",
    2: "Tue",
    3: "Wed",
    4: "Thu",
    5: "Fri",
    6: "Sat",
    7: "Sun",
}


def _validate_cron_field(field_str: str, min_val: int, max_val: int, label: str) -> list[str]:
    if not field_str:
        raise ValueError(f"Empty cron {label} field.")
    tokens = field_str.split(",")
    for tok in tokens:
        m = _CRON_TOKEN_RE.match(tok)
        if not m:
            raise ValueError(f"Invalid cron {label} token '{tok}'.")
        star_step, start_s, end_s, range_step = m.groups()
        if star_step is not None:
            step = int(star_step)
            if step < 1 or step > (max_val - min_val + 1):
                raise ValueError(f"Cron {label} step out of range in '{tok}'.")
        elif start_s is not None:
            start = int(start_s)
            if not (min_val <= start <= max_val):
                raise ValueError(f"Cron {label} value {start} out of {min_val}..{max_val}.")
            if end_s is not None:
                end = int(end_s)
                if not (min_val <= end <= max_val) or end < start:
                    raise ValueError(f"Cron {label} range {start}-{end} invalid.")
            if range_step is not None:
                step = int(range_step)
                if step < 1:
                    raise ValueError(f"Cron {label} step must be >= 1 in '{tok}'.")
    return tokens


def validate_cron_expression(cron: str) -> tuple[str, str, str, str, str]:
    """Strictly validate a 5-field POSIX cron expression."""
    if not isinstance(cron, str) or _has_control_chars(cron):
        raise ValueError(f"Invalid cron expression '{cron}': control/newline characters forbidden.")
    parts = cron.strip().split()
    if len(parts) != 5:
        raise ValueError(f"Invalid cron expression '{cron}': expected exactly 5 fields.")
    minute, hour, dom, month, dow = parts
    _validate_cron_field(minute, 0, 59, "minute")
    _validate_cron_field(hour, 0, 23, "hour")
    _validate_cron_field(dom, 1, 31, "day-of-month")
    _validate_cron_field(month, 1, 12, "month")
    _validate_cron_field(dow, 0, 7, "day-of-week")
    return minute, hour, dom, month, dow


def _systemd_dow_spec(field_str: str) -> str | None:
    """Convert a POSIX cron day-of-week field to systemd OnCalendar weekday spec, or None for all days."""
    expanded = _expand_cron_values(field_str, 0, 7, is_dow=True)
    if expanded is None:
        return None
    # Systemd orders weekdays Mon..Sun (1..7); map POSIX Sunday (0) -> 7.
    systemd_days = sorted({7 if v == 0 else v for v in expanded})
    if len(systemd_days) == 7:
        return None
    ranges: list[str] = []
    start = prev = systemd_days[0]
    for day in systemd_days[1:]:
        if day == prev + 1:
            prev = day
        else:
            if prev - start >= 2:
                ranges.append(f"{_DOW_NAMES[start]}..{_DOW_NAMES[prev]}")
            elif prev > start:
                ranges.append(f"{_DOW_NAMES[start]},{_DOW_NAMES[prev]}")
            else:
                ranges.append(_DOW_NAMES[start])
            start = prev = day
    if prev - start >= 2:
        ranges.append(f"{_DOW_NAMES[start]}..{_DOW_NAMES[prev]}")
    elif prev > start:
        ranges.append(f"{_DOW_NAMES[start]},{_DOW_NAMES[prev]}")
    else:
        ranges.append(_DOW_NAMES[start])
    return ",".join(ranges)


def _systemd_field(field_str: str, min_val: int, *, pad: int = 2, is_dow: bool = False) -> str:
    if is_dow:
        dow_spec = _systemd_dow_spec(field_str)
        return "*" if dow_spec is None else dow_spec
    out: list[str] = []
    for tok in field_str.split(","):
        if tok == "*":
            out.append("*")
        elif tok.startswith("*/"):
            step = int(tok[2:])
            base = f"{min_val:0{pad}d}" if pad > 1 else str(min_val)
            out.append(f"{base}/{step}")
        elif "/" in tok:
            rng, step_s = tok.split("/", 1)
            step = int(step_s)
            if "-" in rng:
                a_s, b_s = rng.split("-", 1)
                a, b = int(a_s), int(b_s)
                a_fmt = f"{a:0{pad}d}" if pad > 1 else str(a)
                b_fmt = f"{b:0{pad}d}" if pad > 1 else str(b)
                out.append(f"{a_fmt}..{b_fmt}/{step}")
            else:
                a = int(rng)
                out.append(f"{a:0{pad}d}/{step}" if pad > 1 else f"{a}/{step}")
        elif "-" in tok:
            a_s, b_s = tok.split("-", 1)
            a, b = int(a_s), int(b_s)
            a_fmt = f"{a:0{pad}d}" if pad > 1 else str(a)
            b_fmt = f"{b:0{pad}d}" if pad > 1 else str(b)
            out.append(f"{a_fmt}..{b_fmt}")
        else:
            v = int(tok)
            out.append(f"{v:0{pad}d}" if pad > 1 else str(v))
    return ",".join(out)


def _cron_to_systemd_calendar(cron: str) -> str:
    minute, hour, dom, month, dow = validate_cron_expression(cron)
    h = _systemd_field(hour, 0, pad=2)
    m = _systemd_field(minute, 0, pad=2)
    mo = _systemd_field(month, 1, pad=2)
    d = _systemd_field(dom, 1, pad=2)
    date_part = f"*-{mo}-{d}"
    dow_part = _systemd_dow_spec(dow)
    if dow_part is not None:
        return f"{dow_part} {date_part} {h}:{m}:00"
    return f"{date_part} {h}:{m}:00"


def _expand_cron_values(field_str: str, min_val: int, max_val: int, *, is_dow: bool = False) -> list[int] | None:
    """Return `None` for wildcard `*`, or expanded sorted integer list."""
    if field_str == "*":
        return None
    vals: set[int] = set()
    for tok in field_str.split(","):
        if tok == "*":
            for v in range(min_val, max_val + 1):
                vals.add(0 if (is_dow and v == 7) else v)
        elif tok.startswith("*/"):
            step = int(tok[2:])
            for v in range(min_val, max_val + 1, step):
                vals.add(0 if (is_dow and v == 7) else v)
        else:
            rng, *step_part = tok.split("/", 1)
            step = int(step_part[0]) if step_part else 1
            if "-" in rng:
                a_s, b_s = rng.split("-", 1)
                a, b = int(a_s), int(b_s)
            else:
                a = int(rng)
                b = max_val if step_part else a
            for v in range(a, min(max_val, b) + 1, step):
                vals.add(0 if (is_dow and v == 7) else v)
    return sorted(vals)


def _cron_to_launchd_intervals(cron: str) -> list[dict[str, int]] | dict[str, int]:
    minute, hour, dom, month, dow = validate_cron_expression(cron)
    fields: list[tuple[str, list[int] | None]] = [
        ("Month", _expand_cron_values(month, 1, 12)),
        ("Day", _expand_cron_values(dom, 1, 31)),
        ("Weekday", _expand_cron_values(dow, 0, 7, is_dow=True)),
        ("Hour", _expand_cron_values(hour, 0, 23)),
        ("Minute", _expand_cron_values(minute, 0, 59)),
    ]
    active = [(k, vs) for k, vs in fields if vs is not None]
    if not active:
        return {}
    total_combos = math.prod(len(vs) for _k, vs in active)
    if total_combos > 256:
        raise ValueError(f"Cron expression '{cron}' expands to {total_combos} launchd intervals (>256).")
    combos = list(product(*(vs for _k, vs in active)))
    keys = [k for k, _vs in active]
    entries = [{k: v for k, v in zip(keys, combo)} for combo in combos]
    return entries[0] if len(entries) == 1 else entries


def _validate_single_line_path(value: str, label: str, *, allow_spaces: bool = True) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    cleaned = value.strip()
    meta_re = _SHELL_META_ALLOW_WIN_BS_RE if _WINDOWS_DRIVE_PATH_RE.match(cleaned) else _SHELL_META_RE
    if _has_control_chars(cleaned) or meta_re.search(cleaned):
        raise ValueError(f"Invalid {label} '{value}': forbidden control or shell metacharacters.")
    if not allow_spaces and any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid {label} '{value}': whitespace is not allowed.")
    return cleaned


def _cron_to_interval_minutes(cron: str) -> int:
    minute, hour, _dom, _month, _dow = validate_cron_expression(cron)
    if minute == "*" and hour == "*":
        return 1
    if minute.startswith("*/") and hour == "*":
        return max(1, int(minute[2:]))
    if minute.isdigit() and hour == "*":
        return 60
    if minute.isdigit() and hour.startswith("*/"):
        return max(60, int(hour[2:]) * 60)
    if minute.isdigit() and hour.isdigit():
        return 1440
    if "," in minute and hour == "*":
        vals = sorted({int(x) for x in minute.split(",") if x.isdigit()})
        if len(vals) >= 2:
            diffs = [b - a for a, b in zip(vals, vals[1:]) if b > a]
            if diffs:
                return max(1, min(diffs))
    return 5


def _resolve_uv_bin() -> str:
    uv_bin = shutil.which("uv") or "uv"
    if _has_control_chars(uv_bin):
        raise ValueError("Resolved uv binary path contains forbidden control characters.")
    return uv_bin


def _validate_hub_repo(hub_repo: str | None) -> str | None:
    if hub_repo is None:
        return None
    if not isinstance(hub_repo, str) or not hub_repo.strip():
        raise ValueError("hub_repo must be a non-empty 'owner/repo' string.")
    cleaned = hub_repo.strip()
    if _has_control_chars(cleaned) or _SHELL_META_RE.search(cleaned) or ".." in cleaned or not _HUB_REPO_RE.match(cleaned):
        raise ValueError(f"Invalid hub_repo '{hub_repo}': expected 'owner/repo'.")
    return cleaned


def _windows_quote_arg(arg: str) -> str:
    if any(ch.isspace() or ch == '"' for ch in arg):
        # Proper Windows CommandLineToArgvW quoting: double backslashes preceding '"' and at end.
        out: list[str] = ['"']
        bs_count = 0
        for ch in arg:
            if ch == "\\":
                bs_count += 1
            elif ch == '"':
                out.append("\\" * (bs_count * 2 + 1))
                out.append('"')
                bs_count = 0
            else:
                if bs_count:
                    out.append("\\" * bs_count)
                    bs_count = 0
                out.append(ch)
        if bs_count:
            out.append("\\" * (bs_count * 2))
        out.append('"')
        return "".join(out)
    return arg


def _assert_no_symlinks(path: Path, *, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Invalid {label} '{path}': symlinks are forbidden.")
    for anc in path.parents:
        if not anc.parts or anc == Path("."):
            continue
        if path.is_absolute() and len(anc.parts) <= 2:
            break
        if anc.is_symlink():
            raise ValueError(f"Invalid {label} '{path}': symlink ancestor '{anc}' is forbidden.")


def validate_iana_timezone(tz: str) -> str:
    """Validate an IANA timezone name (`UTC` or strict `Area/Location`), rejecting offsets/abbreviations."""
    if not isinstance(tz, str) or not tz or _has_control_chars(tz) or any(ch.isspace() for ch in tz):
        raise ValueError(f"Invalid IANA timezone '{tz}': control characters and whitespace are forbidden.")
    if tz != "UTC":
        if tz.startswith(_DISALLOWED_TZ_PREFIXES) or not _IANA_TZ_RE.match(tz):
            raise ValueError(
                f"Invalid IANA timezone '{tz}': expected 'UTC' or 'Area/Location' (no offsets or abbreviations)."
            )
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown IANA timezone '{tz}'.") from exc
    return tz


def resolve_antigravity_config_dir(config_dir: Path | str | None = None) -> Path:
    """Resolve `<config_dir>` (default `~/.gemini/config`) with control-char and symlink guards."""
    if config_dir is None:
        candidate = Path.home() / ".gemini" / "config"
    else:
        if not isinstance(config_dir, (Path, str)):
            raise ValueError("config_dir must be a Path or string.")
        raw = str(config_dir)
        if not raw.strip() or _has_control_chars(raw):
            raise ValueError(f"Invalid config_dir '{config_dir}': empty or contains control characters.")
        if ".." in raw.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid config_dir '{config_dir}': '..' traversal is forbidden.")
        candidate = Path(raw.strip())
    _assert_no_symlinks(candidate, label="config_dir")
    return Path(os.path.realpath(candidate))


def _is_broad_or_relative_grant_path(target: str) -> bool:
    norm = target.replace("\\", "/")
    if not norm or ".." in norm.split("/"):
        return True
    if norm.startswith("//"):
        return True
    drv_match = re.match(r"^/?([A-Za-z]:)(.*)$", norm)
    if drv_match is not None:
        tail = drv_match.group(2)
        if not tail.startswith("/"):
            return True
        collapsed = posixpath.normpath(tail)
        return collapsed in ("", ".", "/", "//")
    if not norm.startswith("/"):
        return True
    collapsed = posixpath.normpath(norm)
    return collapsed in ("", ".", "/", "//")


def _validate_access_grants(grants: Sequence[str], *, allow_write: bool = False) -> list[str]:
    """Validate Mode 2 `access_grants` against the strict read-only allowlist and wildcard denylist."""
    if isinstance(grants, (str, bytes)) or not isinstance(grants, Sequence):
        raise ValueError("access_grants must be a sequence of grant strings.")
    validated: list[str] = []
    seen: set[str] = set()
    for raw in grants:
        if not isinstance(raw, str) or not raw.strip() or _has_control_chars(raw):
            raise ValueError(f"Invalid access grant '{raw}': expected non-empty printable string.")
        cleaned = raw.strip()
        if WILDCARD_GRANT_RE.search(cleaned):
            raise ValueError(f"Rejected unsafe access grant '{cleaned}': wildcards or shell metacharacters forbidden.")
        if cleaned.startswith("write_file("):
            if not allow_write:
                raise ValueError(f"Rejected write_file grant '{cleaned}' in strict read-only profile.")
            m_write = _WRITE_FILE_GRANT_RE.match(cleaned)
            if m_write is None or _is_broad_or_relative_grant_path(m_write.group(1)):
                raise ValueError(f"Invalid write_file grant '{cleaned}'.")
        elif (m_read := _READ_FILE_GRANT_RE.match(cleaned)) is not None:
            if _is_broad_or_relative_grant_path(m_read.group(1)):
                raise ValueError(f"Rejected broad or relative read_file grant '{cleaned}'.")
        elif (m_mcp := _MCP_GRANT_RE.match(cleaned)) is not None:
            if ".." in m_mcp.group(1):
                raise ValueError(f"Invalid mcp grant '{cleaned}'.")
        elif (m_cmd := _COMMAND_GRANT_RE.match(cleaned)) is not None:
            cmd_str = m_cmd.group(1).strip()
            if cmd_str not in _ALLOWED_READONLY_GRANT_COMMANDS:
                raise ValueError(f"Rejected non-allowlisted command grant '{cleaned}'.")
        else:
            raise ValueError(f"Unsupported or unsafe access grant '{cleaned}'.")
        if cleaned not in seen:
            seen.add(cleaned)
            validated.append(cleaned)
    return validated


def _resolve_bcb_project_root(project_root: str | Path | None, fallback_repo: str) -> str:
    if project_root is not None:
        cleaned = _validate_single_line_path(str(project_root), "project_root", allow_spaces=True)
        p = Path(cleaned)
        _assert_no_symlinks(p, label="project_root")
        return str(Path(os.path.realpath(p)))
    repo_candidate = Path(__file__).resolve().parents[2]
    if (repo_candidate / "pyproject.toml").is_file():
        return str(repo_candidate)
    return fallback_repo


def _resolve_clean_dir_list(
    raw_paths: Sequence[str | Path],
    *,
    label: str,
) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for item in raw_paths:
        cleaned = _validate_single_line_path(str(item), label, allow_spaces=True)
        if ".." in cleaned.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid {label} '{item}': '..' traversal is forbidden.")
        p = Path(cleaned)
        _assert_no_symlinks(p, label=label)
        real_p = Path(os.path.realpath(p))
        if real_p not in seen:
            seen.add(real_p)
            resolved.append(real_p)
    return resolved


def render_schedule(
    target: ScheduleTarget,
    *,
    repo_path: str = ".",
    bot_name: str = "default",
    cron: str = "*/5 * * * *",
    bcb_bin: str = "bcb",
    command_bin: str | None = None,
    tz: str = "UTC",
    wake: Literal["none", "review", "ide"] = "none",
    thread_mode: Literal["rolling", "fresh"] = "rolling",
    hub_repo: str | None = None,
    all_repos: bool = False,
    workspace_paths: Sequence[str | Path] | None = None,
    inbox_paths: Sequence[str | Path] | None = None,
    project_root: str | Path | None = None,
    grant_profile: Literal["read_only", "read_plus_dry_run", "mcp_only"] = "read_only",
) -> str:
    """Render a non-destructive schedule template without enabling any live background service."""
    clean_bot = bot_name.strip()
    if not _SAFE_NAME_RE.match(clean_bot):
        raise ValueError(f"Invalid bot_name '{bot_name}'.")
    clean_repo = _validate_single_line_path(repo_path, "repo_path", allow_spaces=True)
    effective_bin = command_bin if command_bin is not None else bcb_bin
    clean_bin = _validate_single_line_path(effective_bin, "bcb_bin", allow_spaces=False)
    clean_cron = " ".join(validate_cron_expression(cron))
    clean_tz = validate_iana_timezone(tz)
    if wake not in ("none", "review", "ide"):
        raise ValueError(f"Invalid wake mode '{wake}'; expected 'none', 'review', or 'ide'.")
    if not isinstance(thread_mode, str) or thread_mode not in ("rolling", "fresh"):
        raise ValueError(f"Invalid thread_mode '{thread_mode}'; expected 'rolling' or 'fresh'.")
    if grant_profile not in ("read_only", "read_plus_dry_run", "mcp_only"):
        raise ValueError(f"Invalid grant_profile '{grant_profile}'.")
    clean_hub_repo = _validate_hub_repo(hub_repo)

    if target == "systemd":
        on_cal = _cron_to_systemd_calendar(clean_cron)
        sd_repo = clean_repo.replace("%", "%%")
        sd_exec = f"{shlex.quote(clean_bin)} run {shlex.quote(clean_bot)} --repo {shlex.quote(clean_repo)}".replace(
            "%", "%%"
        )
        return (
            f"# ~/.config/systemd/user/bcb-{clean_bot}.service\n"
            "[Unit]\n"
            f"Description=Better Call Bot ({clean_bot})\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"WorkingDirectory={sd_repo}\n"
            f"ExecStart={sd_exec}\n\n"
            f"# ~/.config/systemd/user/bcb-{clean_bot}.timer\n"
            "[Unit]\n"
            f"Description=Timer for Better Call Bot ({clean_bot})\n\n"
            "[Timer]\n"
            f"OnCalendar={on_cal}\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )

    if target == "launchd":
        cal_interval = _cron_to_launchd_intervals(clean_cron)
        payload: dict[str, Any] = {
            "Label": f"dev.better-call-bot.{clean_bot}",
            "WorkingDirectory": clean_repo,
            "ProgramArguments": [clean_bin, "run", clean_bot, "--repo", clean_repo],
            "RunAtLoad": False,
        }
        if cal_interval:
            payload["StartCalendarInterval"] = cal_interval
        else:
            payload["StartInterval"] = 60
        return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")

    if target == "agy-schedule":
        cmd_str = f"{shlex.quote(clean_bin)} run {shlex.quote(clean_bot)} --repo {shlex.quote(clean_repo)}"
        return (
            f"/schedule {shlex.quote(clean_cron)} "
            f"Run {cmd_str} and report any new proposals or STUCK flags.\n"
        )

    if target == "github-actions":
        run_cmd = f"uv run --python 3.12 {shlex.quote(clean_bin)} run {shlex.quote(clean_bot)} --repo ."
        workflow: dict[str, Any] = {
            "name": f"BCB Scheduled Worker ({clean_bot})",
            "on": {
                "schedule": [{"cron": clean_cron}],
                "workflow_dispatch": {},
            },
            "permissions": {"contents": "read"},
            "jobs": {
                "bcb-worker": {
                    "runs-on": "ubuntu-latest",
                    "steps": [
                        {"uses": "actions/checkout@v4"},
                        {"uses": "astral-sh/setup-uv@v4"},
                        {"name": "Run bounded BCB worker", "run": run_cmd},
                    ],
                }
            },
        }
        return yaml.safe_dump(workflow, sort_keys=False)

    if target == "github-inbox":
        run_cmd = f"uv run --python 3.12 {shlex.quote(clean_bin)} run --all --from-inbox --repo ."
        workflow = {
            "name": "BCB Async Inbox Dispatcher",
            "on": {
                "push": {
                    "branches": ["main"],
                    "paths": [
                        "projects/*/inbox/*.md",
                        ".bcb/inbox/*.md",
                        "!projects/*/inbox/old/**",
                        "!projects/*/snapshot.md",
                    ],
                },
                "workflow_dispatch": {},
            },
            "permissions": {"contents": "read"},
            "jobs": {
                "bcb-inbox": {
                    "runs-on": "ubuntu-latest",
                    "if": (
                        "github.actor != 'github-actions[bot]' && "
                        "!contains(github.event.head_commit.message, 'X-Bot-Execution-ID:')"
                    ),
                    "steps": [
                        {"uses": "actions/checkout@v4"},
                        {"uses": "astral-sh/setup-uv@v4"},
                        {"name": "Dispatch approved inbox tasks", "run": run_cmd},
                    ],
                }
            },
        }
        return yaml.safe_dump(workflow, sort_keys=False)

    if target == "github-pr":
        pr_if = (
            "!endsWith(github.actor, '[bot]') && ("
            "(github.event_name == 'issue_comment' && "
            "contains(fromJSON('[\"OWNER\",\"COLLABORATOR\"]'), github.event.comment.author_association) && "
            "startsWith(github.event.comment.body, '/bcb ')) || "
            "(github.event_name == 'issues' && "
            "(github.event.label.name == 'bcb:run' || startsWith(github.event.label.name, 'bcb:'))) || "
            "(github.event_name == 'pull_request' && "
            "github.event.pull_request.head.repo.fork == false && "
            "github.event.pull_request.head.repo.full_name == github.repository && "
            "(github.event.label.name == 'bcb:run' || startsWith(github.event.label.name, 'bcb:')))"
            ")"
        )
        run_cmd = (
            f"uv run --python 3.12 {shlex.quote(clean_bin)} run "
            f'--from-github-event "$GITHUB_EVENT_PATH" --repo . {shlex.quote(clean_bot)}'
        )
        workflow = {
            "name": f"BCB GitHub Trigger ({clean_bot})",
            "on": {
                "issues": {"types": ["labeled"]},
                "issue_comment": {"types": ["created"]},
                "pull_request": {"types": ["labeled"]},
            },
            "permissions": {"contents": "read", "pull-requests": "read"},
            "jobs": {
                "bcb-trigger": {
                    "runs-on": "ubuntu-latest",
                    "if": pr_if,
                    "steps": [
                        {
                            "name": "Verify same-repo PR for issue_comment",
                            "if": "github.event_name == 'issue_comment' && github.event.issue.pull_request != null",
                            "env": {
                                "GH_TOKEN": "${{ github.token }}",
                                "BCB_REPO": "${{ github.repository }}",
                                "BCB_PR_NUMBER": "${{ github.event.issue.number }}",
                            },
                            "run": (
                                'pr_json="$(gh api "repos/${BCB_REPO}/pulls/${BCB_PR_NUMBER}")"\n'
                                'head_repo="$(printf "%s" "$pr_json" | python3 -c "import json,sys; d=json.load(sys.stdin); print(((d.get(\'head\') or {}).get(\'repo\') or {}).get(\'full_name\') or \'\')")"\n'
                                'is_fork="$(printf "%s" "$pr_json" | python3 -c "import json,sys; d=json.load(sys.stdin); print(\'false\' if ((d.get(\'head\') or {}).get(\'repo\') or {}).get(\'fork\') is False else \'true\')")"\n'
                                'if [ "$is_fork" != "false" ] || [ "$head_repo" != "$BCB_REPO" ]; then\n'
                                '  echo "Refusing fork or mismatched PR head repo" >&2\n'
                                "  exit 1\n"
                                "fi\n"
                                'out_ev="${RUNNER_TEMP}/bcb-verified-event.json"\n'
                                'printf "%s" "$pr_json" | OUT_EV="$out_ev" python3 -c "import json,os,sys; ev=json.load(open(os.environ[\'GITHUB_EVENT_PATH\'],encoding=\'utf-8\')); ev[\'pull_request\']=json.load(sys.stdin); open(os.environ[\'OUT_EV\'],\'w\',encoding=\'utf-8\').write(json.dumps(ev))" || exit 1\n'
                                'echo "BCB_VERIFIED_EVENT_PATH=${out_ev}" >> "$GITHUB_ENV"'
                            ),
                        },
                        {
                            "name": "Verify labeler permission for labeled events",
                            "if": "github.event_name == 'issues' || github.event_name == 'pull_request'",
                            "env": {
                                "GH_TOKEN": "${{ github.token }}",
                                "BCB_REPO": "${{ github.repository }}",
                                "BCB_SENDER": "${{ github.event.sender.login }}",
                            },
                            "run": (
                                'perm="$(gh api "repos/${BCB_REPO}/collaborators/${BCB_SENDER}/permission" --jq \'.permission // ""\')"\n'
                                'case "$perm" in\n'
                                '  admin) assoc="OWNER" ;;\n'
                                '  maintain|write) assoc="COLLABORATOR" ;;\n'
                                '  *) echo "Refusing unauthorized labeler permission: $perm" >&2; exit 1 ;;\n'
                                'esac\n'
                                'out_ev="${RUNNER_TEMP}/bcb-verified-event.json"\n'
                                'BCB_ASSOC="$assoc" OUT_EV="$out_ev" python3 -c "import json,os; ev=json.load(open(os.environ[\'GITHUB_EVENT_PATH\'],encoding=\'utf-8\')); ev[\'sender_author_association\']=os.environ[\'BCB_ASSOC\']; open(os.environ[\'OUT_EV\'],\'w\',encoding=\'utf-8\').write(json.dumps(ev))"\n'
                                'echo "BCB_VERIFIED_EVENT_PATH=${out_ev}" >> "$GITHUB_ENV"'
                            ),
                        },
                        {"uses": "actions/checkout@v4"},
                        {"uses": "astral-sh/setup-uv@v4"},
                        {"name": "Run authorized GitHub trigger", "run": run_cmd},
                    ],
                }
            },
        }
        return yaml.safe_dump(workflow, sort_keys=False)

    if target == "antigravity-sidecar":
        uv_bin = _resolve_uv_bin()
        if ".." in clean_repo.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid repo_path '{repo_path}': '..' traversal is forbidden.")
        _assert_no_symlinks(Path(clean_repo), label="repo_path")
        abs_repo = str(Path(os.path.realpath(clean_repo)))
        bcb_project = _resolve_bcb_project_root(project_root, abs_repo)
        argv: list[str] = [
            f"CRON_TZ={clean_tz} {clean_cron}",
            uv_bin,
            "--project",
            bcb_project,
            "run",
            "--python",
            "3.12",
            clean_bin,
            "watch",
        ]
        if all_repos:
            argv.extend(["--all-repos", "--repo", abs_repo])
        else:
            argv.extend(["--repo", abs_repo])
        argv.extend(["--wake", wake])
        if wake != "none":
            argv.extend(["--thread-mode", thread_mode])
        if clean_hub_repo is not None:
            argv.extend(["--hub-repo", clean_hub_repo])

        scope_label = "multi-repo " if all_repos else ""
        if wake == "review":
            display_name = "Better Call Bot Auto-Handoff"
            description = f"Zero-token {scope_label}watch poll with Mode 2 review wake for Better Call Bot ({clean_bot})."
        elif wake == "ide":
            display_name = "Better Call Bot IDE Wake"
            description = f"Zero-token {scope_label}watch poll with Mode 2 IDE wake for Better Call Bot ({clean_bot})."
        else:
            display_name = "Better Call Bot Auto-Sync"
            description = f"Zero-token background {scope_label}watch poll for Better Call Bot ({clean_bot})."

        sidecar: dict[str, Any] = {
            "display_name": display_name,
            "description": description,
            "builtin": "schedule",
            "restart_policy": "always",
            "args": argv,
        }
        if wake != "none":
            ws_list = _resolve_clean_dir_list(
                workspace_paths if workspace_paths else [abs_repo],
                label="workspace_path",
            )
            workspace_uris = [ws.as_uri() for ws in ws_list]
            if grant_profile == "mcp_only":
                raw_grants = ["mcp(better-call-bot_bcb/open_bcb_dashboard)"]
            else:
                raw_grants = [f"read_file({(ws / '.bot-proposals').as_posix()})" for ws in ws_list]
                if inbox_paths:
                    for ib in _resolve_clean_dir_list(inbox_paths, label="inbox_path"):
                        raw_grants.append(f"read_file({ib.as_posix()})")
                else:
                    for ws in ws_list:
                        raw_grants.append(f"read_file({(ws / '.bcb' / 'inbox').as_posix()})")
                raw_grants.extend(
                    [
                        "mcp(better-call-bot_bcb/open_bcb_dashboard)",
                        "command(bcb status)",
                        "command(bcb review --list)",
                        "command(bcb review --show)",
                    ]
                )
                if grant_profile == "read_plus_dry_run":
                    raw_grants.append("command(bcb watch --dry-run)")
            sidecar["agent_permissions"] = {
                "workspace_uris": workspace_uris,
                "access_grants": _validate_access_grants(raw_grants),
            }
        return json.dumps(sidecar, indent=2) + "\n"

    if target == "windows-task":
        uv_bin = _resolve_uv_bin()
        bcb_project = _resolve_bcb_project_root(project_root, clean_repo)
        interval_minutes = _cron_to_interval_minutes(clean_cron)
        win_args: list[str] = [
            "--project",
            bcb_project,
            "run",
            "--python",
            "3.12",
            clean_bin,
            "watch",
            "--repo",
            clean_repo,
            "--wake",
            wake,
        ]
        if clean_hub_repo is not None:
            win_args.extend(["--hub-repo", clean_hub_repo])
        args_str = " ".join(_windows_quote_arg(a) for a in win_args)
        desc = f"Better Call Bot ({clean_bot}) watch tick ({clean_cron})"
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo>\n"
            f"    <Description>{xml_escape(desc)}</Description>\n"
            f"    <URI>\\BetterCallBot\\bcb-watch-{xml_escape(clean_bot)}</URI>\n"
            "  </RegistrationInfo>\n"
            "  <Triggers>\n"
            "    <TimeTrigger>\n"
            "      <Repetition>\n"
            f"        <Interval>PT{interval_minutes}M</Interval>\n"
            "        <StopAtDurationEnd>false</StopAtDurationEnd>\n"
            "      </Repetition>\n"
            "      <StartBoundary>2026-01-01T00:00:00</StartBoundary>\n"
            "      <Enabled>false</Enabled>\n"
            "    </TimeTrigger>\n"
            "  </Triggers>\n"
            "  <Principals>\n"
            '    <Principal id="Author">\n'
            "      <LogonType>InteractiveToken</LogonType>\n"
            "      <RunLevel>LeastPrivilege</RunLevel>\n"
            "    </Principal>\n"
            "  </Principals>\n"
            "  <Settings>\n"
            "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
            "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
            "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
            "    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>\n"
            "    <Enabled>false</Enabled>\n"
            "  </Settings>\n"
            "  <Actions Context=\"Author\">\n"
            "    <Exec>\n"
            f"      <Command>{xml_escape(uv_bin)}</Command>\n"
            f"      <Arguments>{xml_escape(args_str)}</Arguments>\n"
            f"      <WorkingDirectory>{xml_escape(clean_repo)}</WorkingDirectory>\n"
            "    </Exec>\n"
            "  </Actions>\n"
            "</Task>\n"
        )

    raise ValueError(f"Unsupported schedule target '{target}'.")


def _atomic_write_text_local(path: Path, text: str) -> Path:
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


def _validate_sidecar_id(sidecar_id: str) -> str:
    if not isinstance(sidecar_id, str) or not sidecar_id.strip():
        raise ValueError("sidecar_id must be a non-empty string.")
    cleaned = sidecar_id.strip()
    if cleaned == "old" or not SIDECAR_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid sidecar_id '{sidecar_id}': must match ^[a-z0-9][a-z0-9-]{{0,63}}$ and not be 'old'."
        )
    return cleaned


def _extract_wake_from_args_strict(args: Sequence[str]) -> str | None:
    found: list[str] = []
    skip_next = False
    for idx, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok == "--wake":
            if idx + 1 >= len(args):
                raise ValueError("Sidecar args contain dangling '--wake' without a value.")
            found.append(str(args[idx + 1]))
            skip_next = True
        elif tok.startswith("--wake="):
            found.append(tok.split("=", 1)[1])
    if len(found) > 1:
        raise ValueError("Sidecar args contain duplicate '--wake' flags.")
    return found[0] if found else None


def _extract_wake_from_args_safe(args: Any) -> str:
    if not isinstance(args, list):
        return "unknown"
    wake_val = "unknown"
    skip_next = False
    for idx, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if not isinstance(tok, str):
            continue
        if tok == "--wake":
            if idx + 1 < len(args) and isinstance(args[idx + 1], str):
                wake_val = args[idx + 1]
                skip_next = True
        elif tok.startswith("--wake="):
            wake_val = tok.split("=", 1)[1]
    return wake_val


def _extract_thread_mode_from_args_strict(args: Sequence[str]) -> str | None:
    found: list[str] = []
    skip_next = False
    for idx, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok == "--thread-mode":
            if idx + 1 >= len(args):
                raise ValueError("Sidecar args contain dangling '--thread-mode' without a value.")
            found.append(str(args[idx + 1]))
            skip_next = True
        elif tok.startswith("--thread-mode="):
            found.append(tok.split("=", 1)[1])
    if len(found) > 1:
        raise ValueError("Sidecar args contain duplicate '--thread-mode' flags.")
    return found[0] if found else None


def _extract_thread_mode_from_args_safe(args: Any) -> str:
    if not isinstance(args, list):
        return "unknown"
    thread_mode_val: str | None = None
    skip_next = False
    for idx, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if not isinstance(tok, str):
            continue
        if tok == "--thread-mode":
            if idx + 1 < len(args) and isinstance(args[idx + 1], str):
                thread_mode_val = args[idx + 1]
                skip_next = True
            else:
                return "unknown"
        elif tok.startswith("--thread-mode="):
            thread_mode_val = tok.split("=", 1)[1]
    return thread_mode_val if thread_mode_val is not None else "rolling"


def _validate_file_uri(uri: str) -> None:
    if _has_control_chars(uri):
        raise ValueError(f"Invalid workspace_uri '{uri}': control characters forbidden.")
    parsed = urlparse(uri)
    if (
        parsed.scheme != "file"
        or parsed.netloc not in ("", "localhost")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"Invalid workspace_uri '{uri}'; expected local 'file:///...' URI.")
    decoded = unquote(parsed.path)
    if _has_control_chars(decoded) or _is_broad_or_relative_grant_path(decoded):
        raise ValueError(f"Invalid workspace_uri '{uri}'; broad, empty, or traversal path forbidden.")


def _parse_cron_tz_arg(arg0: str) -> tuple[str, str]:
    if not isinstance(arg0, str) or not arg0.startswith("CRON_TZ="):
        raise ValueError("Sidecar args[0] must start with 'CRON_TZ=<IANA> <5-field-cron>'.")
    rest = arg0[len("CRON_TZ=") :]
    parts = rest.split(None, 1)
    if len(parts) != 2:
        raise ValueError(f"Invalid CRON_TZ schedule entry '{arg0}'.")
    tz_part, cron_part = parts
    clean_tz = validate_iana_timezone(tz_part)
    clean_cron = " ".join(validate_cron_expression(cron_part))
    return clean_tz, clean_cron


def _validate_sidecar_document(doc: Any) -> tuple[str, str]:
    if not isinstance(doc, dict):
        raise ValueError("Sidecar JSON must be an object.")
    if doc.get("builtin") != "schedule":
        raise ValueError("Sidecar JSON must set 'builtin' to 'schedule'.")
    if doc.get("restart_policy") != "always":
        raise ValueError("Sidecar JSON must set 'restart_policy' to 'always'.")
    display_name = doc.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip() or _has_control_chars(display_name):
        raise ValueError("Sidecar JSON must include a valid printable 'display_name'.")
    raw_args = doc.get("args")
    if not isinstance(raw_args, list) or len(raw_args) < 2 or not all(isinstance(a, str) for a in raw_args):
        raise ValueError("Sidecar JSON 'args' must be a list of strings with CRON_TZ and executable.")
    for a in raw_args:
        if _has_control_chars(a):
            raise ValueError("Sidecar JSON 'args' must not contain control characters.")
    _parse_cron_tz_arg(raw_args[0])
    exe_name = Path(raw_args[1].replace("\\", "/")).name.lower()
    is_allowed_exe = exe_name in ("uv", "uv.exe", "bcb", "bcb.exe") or bool(
        re.match(r"^python(?:3(?:\.\d+)?)?(?:\.exe)?$", exe_name)
    )
    if not is_allowed_exe:
        raise ValueError(
            f"Sidecar JSON 'args[1]' must be uv, bcb, or python (got executable '{raw_args[1]}')."
        )

    wake = _extract_wake_from_args_strict(raw_args)
    if wake is None:
        wake = "review" if "agent_permissions" in doc else "none"
    if wake not in ("none", "review", "ide"):
        raise ValueError(f"Invalid sidecar wake mode '{wake}'.")

    thread_mode = _extract_thread_mode_from_args_strict(raw_args)
    if thread_mode is not None and thread_mode not in ("rolling", "fresh"):
        raise ValueError(f"Invalid sidecar thread_mode '{thread_mode}'; expected 'rolling' or 'fresh'.")

    if "agent_permissions" in doc:
        perms = doc["agent_permissions"]
        if not isinstance(perms, dict):
            raise ValueError("Sidecar 'agent_permissions' must be a JSON object.")
        legacy_hits = sorted(_LEGACY_PERMISSION_KEYS.intersection(perms.keys()))
        if legacy_hits:
            raise ValueError(f"Legacy unsupported keys in agent_permissions: {', '.join(legacy_hits)}.")
        ws_uris = perms.get("workspace_uris")
        if not isinstance(ws_uris, list) or not ws_uris or not all(isinstance(u, str) for u in ws_uris):
            raise ValueError("Sidecar 'agent_permissions.workspace_uris' must be a non-empty list of file:// URIs.")
        for uri in ws_uris:
            _validate_file_uri(uri)
        if "access_grants" not in perms:
            raise ValueError("Sidecar 'agent_permissions' must include 'access_grants'.")
        _validate_access_grants(perms["access_grants"])
    return display_name.strip(), wake


def _archive_sidecar_to_old(sidecar_path: Path, old_dir: Path) -> Path:
    if not sidecar_path.is_file() or sidecar_path.is_symlink():
        raise ValueError(f"Cannot archive non-file or symlink sidecar '{sidecar_path}'.")
    old_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    with locking.AtomicFileLock(old_dir / ".archive"):
        candidate = old_dir / f"sidecar-{stamp}.json"
        counter = 1
        while candidate.exists() or candidate.is_symlink():
            candidate = old_dir / f"sidecar-{stamp}-{counter}.json"
            counter += 1
        raw_bytes = sidecar_path.read_bytes()
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".sidecar-arch.", suffix=".tmp", dir=str(old_dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(tmp_fd, "wb") as fh:
                fh.write(raw_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, candidate)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return candidate


def install_antigravity_sidecar(
    *,
    payload_json: str,
    config_dir: Path | None = None,
    sidecar_id: str = "better-call-bot-watch",
) -> dict[str, Any]:
    """Safely install `sidecar.json` under `<config_dir>/sidecars/<sidecar_id>/` without touching config.json."""
    clean_id = _validate_sidecar_id(sidecar_id)
    cfg_dir = resolve_antigravity_config_dir(config_dir)

    if not isinstance(payload_json, str) or not payload_json.strip():
        raise ValueError("payload_json must be a non-empty JSON string.")
    try:
        doc = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid sidecar JSON payload: {exc}") from exc
    display_name, wake = _validate_sidecar_document(doc)

    sidecars_dir = cfg_dir / "sidecars"
    target_dir = sidecars_dir / clean_id
    old_dir = target_dir / "old"
    sidecar_path = target_dir / "sidecar.json"
    for p, lbl in (
        (sidecars_dir, "sidecars_dir"),
        (target_dir, "sidecar_dir"),
        (old_dir, "old_dir"),
        (sidecar_path, "sidecar_path"),
    ):
        if p.is_symlink():
            raise ValueError(f"Invalid {lbl} '{p}': symlinks are forbidden.")

    target_dir.mkdir(parents=True, exist_ok=True)
    archived_previous: Path | None = None
    with locking.AtomicFileLock(target_dir / ".sidecar-install"):
        for p, lbl in (
            (sidecars_dir, "sidecars_dir"),
            (target_dir, "sidecar_dir"),
            (old_dir, "old_dir"),
            (sidecar_path, "sidecar_path"),
        ):
            if p.is_symlink():
                raise ValueError(f"Invalid {lbl} '{p}': symlinks are forbidden.")
        if sidecar_path.exists():
            archived_previous = _archive_sidecar_to_old(sidecar_path, old_dir)
        _atomic_write_text_local(sidecar_path, json.dumps(doc, indent=2) + "\n")

    requires_project_id = wake in ("review", "ide") or "agent_permissions" in doc
    snippet_entry: dict[str, Any] = {"enabled": True}
    if requires_project_id:
        snippet_entry["projectId"] = "<your-antigravity-project-id>"
    config_snippet = json.dumps({"sidecars": {clean_id: snippet_entry}}, indent=2)

    return {
        "sidecar_id": clean_id,
        "sidecar_path": str(sidecar_path),
        "archived_previous": str(archived_previous) if archived_previous is not None else None,
        "display_name": display_name,
        "wake": wake,
        "requires_project_id": requires_project_id,
        "dashboard_link": "[Open Automations Dashboard](sidecar://dashboard)",
        "config_snippet": config_snippet,
    }


def _check_executable_exists(exe_arg: str) -> bool:
    if not exe_arg or _has_control_chars(exe_arg):
        return False
    if "/" in exe_arg or "\\" in exe_arg:
        p = Path(exe_arg)
        return p.is_file() and os.access(p, os.X_OK)
    return shutil.which(exe_arg) is not None


def _is_bcb_sidecar(sidecar_id: str, doc: dict[str, Any]) -> bool:
    if sidecar_id.startswith(("better-call-bot", "bcb")):
        return True
    disp = str(doc.get("display_name") or "").lower()
    if "better call bot" in disp:
        return True
    raw_args = doc.get("args")
    if isinstance(raw_args, list):
        for item in raw_args:
            if isinstance(item, str) and (item == "bcb" or "better-call-bot" in item):
                return True
    return False


def inspect_antigravity_sidecars(
    *,
    config_dir: Path | None = None,
    sidecar_dir: Path | None = None,
    agentapi_bin: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Strictly read-only inspection of BCB sidecars, permissions, `CRON_TZ`, executable, and `projectId`."""
    from better_call_bot import watcher

    warnings: list[str] = []
    errors: list[str] = []
    sidecars_report: list[dict[str, Any]] = []
    resolved_agentapi = watcher._resolve_agentapi_bin(agentapi_bin)

    if sidecar_dir is not None:
        raw_sd = str(sidecar_dir)
        if not raw_sd.strip() or _has_control_chars(raw_sd) or ".." in raw_sd.replace("\\", "/").split("/"):
            raise ValueError(f"Invalid sidecar_dir '{sidecar_dir}'.")
        sd_path = Path(raw_sd.strip())
        _assert_no_symlinks(sd_path, label="sidecar_dir")
        sd_real = Path(os.path.realpath(sd_path))
        has_direct_sidecars = sd_real.is_dir() and any(
            not child.is_symlink() and child.is_dir() and (child / "sidecar.json").exists()
            for child in sd_real.iterdir()
        )
        if (sd_real / "sidecars").is_dir() and not has_direct_sidecars:
            cfg_dir = sd_real
            sidecars_root = sd_real / "sidecars"
        else:
            sidecars_root = sd_real
            cfg_dir = sd_real.parent
    else:
        cfg_dir = resolve_antigravity_config_dir(config_dir)
        sidecars_root = cfg_dir / "sidecars"

    config_sidecars: dict[str, Any] = {}
    config_json_path = cfg_dir / "config.json"
    if config_json_path.is_symlink():
        errors.append(f"config.json must not be a symlink: {config_json_path}")
    elif config_json_path.is_file():
        try:
            cfg_doc = json.loads(config_json_path.read_text(encoding="utf-8"))
            if isinstance(cfg_doc, dict) and isinstance(cfg_doc.get("sidecars"), dict):
                config_sidecars = cfg_doc["sidecars"]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"Malformed config.json '{config_json_path}': {exc}")

    if sidecars_root.is_symlink():
        errors.append(f"Sidecars directory must not be a symlink: {sidecars_root}")
        return {
            "config_dir": str(cfg_dir),
            "sidecars_dir": str(sidecars_root),
            "sidecars_checked": 0,
            "agentapi_bin": resolved_agentapi,
            "sidecars": sidecars_report,
            "warnings": warnings,
            "errors": errors,
        }

    if not sidecars_root.is_dir():
        return {
            "config_dir": str(cfg_dir),
            "sidecars_dir": str(sidecars_root),
            "sidecars_checked": 0,
            "agentapi_bin": resolved_agentapi,
            "sidecars": sidecars_report,
            "warnings": warnings,
            "errors": errors,
        }

    for entry in sorted(sidecars_root.iterdir(), key=lambda p: p.name):
        if entry.name == "old":
            continue
        is_explicit_or_bcb_name = sidecar_dir is not None or entry.name.startswith(("better-call-bot", "bcb"))
        if entry.is_symlink():
            if is_explicit_or_bcb_name:
                errors.append(f"Sidecar directory must not be a symlink: {entry}")
            continue
        if not entry.is_dir():
            continue
        sc_path = entry / "sidecar.json"
        if sc_path.is_symlink():
            if is_explicit_or_bcb_name:
                errors.append(f"sidecar.json must not be a symlink: {sc_path}")
            continue
        if not sc_path.is_file():
            continue

        try:
            doc = json.loads(sc_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            if is_explicit_or_bcb_name:
                errors.append(f"Malformed sidecar JSON '{sc_path}': {exc}")
            continue

        if not isinstance(doc, dict):
            if is_explicit_or_bcb_name:
                errors.append(f"Sidecar JSON '{sc_path}' must be a JSON object.")
            continue

        if not _is_bcb_sidecar(entry.name, doc) and sidecar_dir is None:
            continue

        sc_errors: list[str] = []
        sc_warnings: list[str] = []
        try:
            display_name, wake = _validate_sidecar_document(doc)
        except ValueError as exc:
            sc_errors.append(str(exc))
            display_name = str(doc.get("display_name") or entry.name)
            wake = _extract_wake_from_args_safe(doc.get("args"))

        raw_args = doc.get("args")
        if isinstance(raw_args, list) and len(raw_args) >= 2 and isinstance(raw_args[1], str):
            if not _check_executable_exists(raw_args[1]):
                sc_errors.append(f"Sidecar '{entry.name}' executable not found or not executable: {raw_args[1]}")

        cfg_entry = config_sidecars.get(entry.name) if isinstance(config_sidecars, dict) else None
        enabled_in_cfg = isinstance(cfg_entry, dict) and cfg_entry.get("enabled") is True
        has_proj_id = isinstance(cfg_entry, dict) and isinstance(cfg_entry.get("projectId"), str) and bool(cfg_entry.get("projectId", "").strip())

        is_mode2 = wake in ("review", "ide") or "agent_permissions" in doc
        if is_mode2:
            if resolved_agentapi is None:
                sc_warnings.append(
                    f"Mode 2 sidecar '{entry.name}' configured, but 'agentapi' binary was not found on PATH or fallback bin."
                )
            if not enabled_in_cfg:
                sc_warnings.append(
                    f"Sidecar '{entry.name}' is not enabled in {config_json_path}; enable it manually in Antigravity Automations."
                )
            if not has_proj_id:
                sc_warnings.append(
                    f"Mode 2 sidecar '{entry.name}' has no projectId configured in {config_json_path}."
                )

        covers_repo = False
        if repo_root is not None and isinstance(raw_args, list):
            str_args = [str(a) for a in raw_args]
            if "--all-repos" in str_args:
                covers_repo = True
            else:
                repo_real = os.path.realpath(repo_root)
                for idx, tok in enumerate(str_args):
                    repo_arg: str | None = None
                    if tok == "--repo" and idx + 1 < len(str_args):
                        repo_arg = str_args[idx + 1]
                    elif tok.startswith("--repo=") and len(tok) > len("--repo="):
                        repo_arg = tok[len("--repo=") :]
                    if repo_arg is not None:
                        try:
                            if os.path.realpath(repo_arg) == repo_real:
                                covers_repo = True
                                break
                        except OSError:
                            pass

        raw_cron = doc.get("cron")
        if (not isinstance(raw_cron, str) or not raw_cron.strip()) and isinstance(cfg_entry, dict):
            raw_cron = cfg_entry.get("cron") or cfg_entry.get("schedule")
        raw_env = doc.get("env") if isinstance(doc.get("env"), dict) else {}
        raw_tz = raw_env.get("CRON_TZ") if isinstance(raw_env, dict) else None
        if isinstance(raw_args, list) and raw_args and isinstance(raw_args[0], str):
            try:
                arg_tz, arg_cron = _parse_cron_tz_arg(raw_args[0])
                if not isinstance(raw_cron, str) or not raw_cron.strip():
                    raw_cron = arg_cron
                if not isinstance(raw_tz, str) or not raw_tz.strip():
                    raw_tz = arg_tz
            except ValueError:
                pass

        errors.extend(sc_errors)
        warnings.extend(sc_warnings)
        sidecars_report.append(
            {
                "sidecar_id": entry.name,
                "path": str(sc_path),
                "display_name": display_name,
                "wake": wake,
                "thread_mode": _extract_thread_mode_from_args_safe(raw_args),
                "cron": str(raw_cron) if isinstance(raw_cron, str) else None,
                "tz": str(raw_tz) if isinstance(raw_tz, str) else None,
                "enabled_in_config": enabled_in_cfg,
                "has_project_id": has_proj_id,
                "covers_repo": covers_repo,
                "valid": len(sc_errors) == 0,
                "errors": sc_errors,
                "warnings": sc_warnings,
            }
        )

    return {
        "config_dir": str(cfg_dir),
        "sidecars_dir": str(sidecars_root),
        "sidecars_checked": len(sidecars_report),
        "agentapi_bin": resolved_agentapi,
        "sidecars": sidecars_report,
        "warnings": warnings,
        "errors": errors,
    }


def _has_symlink_component(target: Path, base: Path) -> bool:
    """Return True if any path segment below `base` up to `target` is a symlink."""
    cur = target
    base_str = str(base)
    while True:
        if cur.is_symlink():
            return True
        if str(cur) == base_str or cur.parent == cur:
            break
        cur = cur.parent
    return False


def inspect_schedule_status(
    repo_root: Path,
    *,
    config_dir: Path | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Strictly read-only schedule summary across sidecars, systemd timers, launchd plists, and CI workflows."""
    sidecars: list[dict[str, Any]] = []
    systemd_timers: list[dict[str, Any]] = []
    launchd_agents: list[str] = []
    workflows: list[str] = []

    try:
        sc_rep = inspect_antigravity_sidecars(config_dir=config_dir, repo_root=repo_root)
        for item in sc_rep.get("sidecars") or ():
            if not isinstance(item, dict):
                continue
            sidecars.append(
                {
                    "sidecar_id": item.get("sidecar_id"),
                    "cron": item.get("cron"),
                    "tz": item.get("tz"),
                    "wake": item.get("wake"),
                    "enabled": bool(item.get("enabled_in_config")),
                    "covers_repo": bool(item.get("covers_repo")),
                    "valid": bool(item.get("valid")),
                }
            )
    except (OSError, ValueError):
        pass

    try:
        resolved_home = Path(home_dir) if home_dir is not None else Path.home()
    except (OSError, RuntimeError):
        resolved_home = None

    if resolved_home is not None:
        try:
            systemd_dir = resolved_home / ".config" / "systemd" / "user"
            if not _has_symlink_component(systemd_dir, resolved_home) and systemd_dir.is_dir():
                wants_dir = systemd_dir / "timers.target.wants"
                wants_safe = not _has_symlink_component(wants_dir, systemd_dir)
                for timer in sorted(systemd_dir.glob("bcb-*.timer"), key=lambda p: p.name):
                    if timer.is_symlink():
                        continue
                    is_enabled = wants_safe and (wants_dir / timer.name).exists()
                    systemd_timers.append({"name": timer.name, "enabled": is_enabled})
        except OSError:
            pass

        try:
            launch_dir = resolved_home / "Library" / "LaunchAgents"
            if not _has_symlink_component(launch_dir, resolved_home) and launch_dir.is_dir():
                for plist in sorted(launch_dir.glob("dev.better-call-bot.*.plist"), key=lambda p: p.name):
                    if not plist.is_symlink() and plist.is_file():
                        launchd_agents.append(plist.name)
        except OSError:
            pass

    try:
        wf_dir = repo_root / ".github" / "workflows"
        if not _has_symlink_component(wf_dir, repo_root) and wf_dir.is_dir():
            for wf in sorted(wf_dir.iterdir(), key=lambda p: p.name):
                if wf.suffix.lower() not in (".yml", ".yaml") or wf.is_symlink() or not wf.is_file():
                    continue
                try:
                    txt = wf.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "bcb run" in txt or "bcb watch" in txt:
                    workflows.append(wf.name)
    except OSError:
        pass

    active_sidecars = sum(1 for s in sidecars if s["enabled"] and s["valid"] and s["covers_repo"])
    installed_sidecars = sum(1 for s in sidecars if s["covers_repo"])
    active_systemd = sum(1 for t in systemd_timers if t["enabled"])
    active_count = active_sidecars + active_systemd + len(launchd_agents) + len(workflows)
    installed_count = installed_sidecars + len(systemd_timers) + len(launchd_agents) + len(workflows)

    if active_count > 0:
        summary = f"Active ({active_count})"
    elif installed_count > 0:
        summary = f"Installed ({installed_count}, paused)"
    else:
        summary = "Not scheduled"

    return {
        "sidecars": sidecars,
        "systemd_timers": systemd_timers,
        "launchd_agents": launchd_agents,
        "workflows": workflows,
        "active_count": active_count,
        "installed_count": installed_count,
        "summary": summary,
    }
