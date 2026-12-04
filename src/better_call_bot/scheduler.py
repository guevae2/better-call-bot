"""Non-destructive `$0` schedule template renderer (`systemd`, `launchd`, `/schedule`, GitHub Actions, sidecar, Windows Task)."""

from __future__ import annotations

from itertools import product
import json
import plistlib
import re
import shlex
import shutil
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape
import yaml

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
_HUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SHELL_META_RE = re.compile(r"[;|&$`<>()'\"\\!\n\r\t\x00\u2028\u2029]")
_CRON_TOKEN_RE = re.compile(r"^(?:\*(?:/(\d+))?|(\d+)(?:-(\d+))?(?:/(\d+))?)$")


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


def _systemd_field(field_str: str, min_val: int, *, pad: int = 2, is_dow: bool = False) -> str:
    out: list[str] = []
    for tok in field_str.split(","):
        if tok == "*":
            out.append("*")
        elif tok.startswith("*/"):
            step = int(tok[2:])
            if is_dow:
                vals = [_DOW_NAMES[v] for v in range(min_val, 7, step)]
                out.append(",".join(vals))
            else:
                base = f"{min_val:0{pad}d}" if pad > 1 else str(min_val)
                out.append(f"{base}/{step}")
        elif "/" in tok:
            rng, step_s = tok.split("/", 1)
            step = int(step_s)
            if "-" in rng:
                a_s, b_s = rng.split("-", 1)
                a, b = int(a_s), int(b_s)
                if is_dow:
                    out.append(",".join(_DOW_NAMES[v] for v in range(a, b + 1, step)))
                else:
                    a_fmt = f"{a:0{pad}d}" if pad > 1 else str(a)
                    b_fmt = f"{b:0{pad}d}" if pad > 1 else str(b)
                    out.append(f"{a_fmt}..{b_fmt}/{step}")
            else:
                a = int(rng)
                out.append(_DOW_NAMES[a] if is_dow else (f"{a:0{pad}d}/{step}" if pad > 1 else f"{a}/{step}"))
        elif "-" in tok:
            a_s, b_s = tok.split("-", 1)
            a, b = int(a_s), int(b_s)
            if is_dow:
                out.append(f"{_DOW_NAMES[a]}..{_DOW_NAMES[b]}")
            else:
                a_fmt = f"{a:0{pad}d}" if pad > 1 else str(a)
                b_fmt = f"{b:0{pad}d}" if pad > 1 else str(b)
                out.append(f"{a_fmt}..{b_fmt}")
        else:
            v = int(tok)
            if is_dow:
                out.append(_DOW_NAMES[v])
            else:
                out.append(f"{v:0{pad}d}" if pad > 1 else str(v))
    return ",".join(out)


def _cron_to_systemd_calendar(cron: str) -> str:
    minute, hour, dom, month, dow = validate_cron_expression(cron)
    h = _systemd_field(hour, 0, pad=2)
    m = _systemd_field(minute, 0, pad=2)
    mo = _systemd_field(month, 1, pad=2)
    d = _systemd_field(dom, 1, pad=2)
    date_part = f"*-{mo}-{d}"
    if dow != "*":
        dow_part = _systemd_field(dow, 0, pad=1, is_dow=True)
        return f"{dow_part} {date_part} {h}:{m}:00"
    return f"{date_part} {h}:{m}:00"


def _expand_cron_values(field_str: str, min_val: int, max_val: int, *, is_dow: bool = False) -> list[int] | None:
    """Return `None` for wildcard `*`, or expanded sorted integer list."""
    if field_str == "*":
        return None
    vals: set[int] = set()
    for tok in field_str.split(","):
        if tok.startswith("*/"):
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
                a = b = int(rng)
            for v in range(a, b + 1, step):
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
    combos = list(product(*(vs for _k, vs in active)))
    if len(combos) > 256:
        raise ValueError(f"Cron expression '{cron}' expands to {len(combos)} launchd intervals (>256).")
    keys = [k for k, _vs in active]
    entries = [{k: v for k, v in zip(keys, combo)} for combo in combos]
    return entries[0] if len(entries) == 1 else entries


def _validate_single_line_path(value: str, label: str, *, allow_spaces: bool = True) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    cleaned = value.strip()
    if _has_control_chars(cleaned) or _SHELL_META_RE.search(cleaned):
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
        escaped = arg.replace('"', '\\"')
        return f'"{escaped}"'
    return arg


def render_schedule(
    target: ScheduleTarget,
    *,
    repo_path: str = ".",
    bot_name: str = "default",
    cron: str = "*/5 * * * *",
    bcb_bin: str = "bcb",
    wake: Literal["none", "review"] = "none",
    hub_repo: str | None = None,
) -> str:
    """Render a non-destructive schedule template without enabling any live background service."""
    clean_bot = bot_name.strip()
    if not _SAFE_NAME_RE.match(clean_bot):
        raise ValueError(f"Invalid bot_name '{bot_name}'.")
    clean_repo = _validate_single_line_path(repo_path, "repo_path", allow_spaces=True)
    clean_bin = _validate_single_line_path(bcb_bin, "bcb_bin", allow_spaces=False)
    clean_cron = " ".join(validate_cron_expression(cron))
    if wake not in ("none", "review"):
        raise ValueError(f"Invalid wake mode '{wake}'; expected 'none' or 'review'.")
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
            "contains(fromJSON('[\"OWNER\",\"COLLABORATOR\"]'), github.event.issue.author_association) && "
            "(github.event.label.name == 'bcb:run' || startsWith(github.event.label.name, 'bcb:'))) || "
            "(github.event_name == 'pull_request' && "
            "contains(fromJSON('[\"OWNER\",\"COLLABORATOR\"]'), github.event.pull_request.author_association) && "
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
            "permissions": {"contents": "read"},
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
                                'head_repo="$(gh api "repos/${BCB_REPO}/pulls/${BCB_PR_NUMBER}" --jq \'.head.repo.full_name // ""\')"\n'
                                'is_fork="$(gh api "repos/${BCB_REPO}/pulls/${BCB_PR_NUMBER}" --jq \'.head.repo.fork\')"\n'
                                'if [ "$is_fork" != "false" ] || [ "$head_repo" != "$BCB_REPO" ]; then\n'
                                '  echo "Refusing fork or mismatched PR head repo" >&2\n'
                                "  exit 1\n"
                                "fi"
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
        argv: list[str] = [
            f"CRON_TZ=UTC {clean_cron}",
            uv_bin,
            "--project",
            clean_repo,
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
            argv.extend(["--hub-repo", clean_hub_repo])
        display_name = (
            "Better Call Bot Auto-Handoff"
            if wake == "review"
            else "Better Call Bot Auto-Sync"
        )
        description = (
            f"Zero-token watch poll with Mode 2 review wake for Better Call Bot ({clean_bot})."
            if wake == "review"
            else f"Zero-token background watch poll for Better Call Bot ({clean_bot})."
        )
        sidecar: dict[str, Any] = {
            "display_name": display_name,
            "description": description,
            "builtin": "schedule",
            "restart_policy": "always",
            "args": argv,
        }
        if wake != "none":
            sidecar["agent_permissions"] = {
                "mode": wake,
                "allow_new_conversation": True,
                "pointer_prompt_only": True,
            }
        return json.dumps(sidecar, indent=2) + "\n"

    if target == "windows-task":
        uv_bin = _resolve_uv_bin()
        interval_minutes = _cron_to_interval_minutes(clean_cron)
        win_args: list[str] = [
            "--project",
            clean_repo,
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
