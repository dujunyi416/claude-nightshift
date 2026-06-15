"""Linux/macOS scheduling via the user crontab.

The Windows build drives Task Scheduler (see schedule_win.py). On every other
platform the portable equivalent is cron, so this module installs, lists, and
removes daily entries in the *user* crontab. Each managed entry carries a
trailing marker comment so it is easy to spot and safe to remove in bulk:

    0 6 * * * PATH="..." "/usr/bin/python" -m nightshift warmup >> "<log>" 2>&1  # ClaudeNightshift:warmup

This module mirrors schedule_win's public interface - register_daily,
unregister_all, list_tasks - so cli.py can pick a backend by platform.

Unlike a Windows task, cron cannot wake a sleeping machine: the host has to be
powered on (or woken by a separate RTC / systemd timer) for the entry to fire.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .config import DATA_DIR, find_claude_cmd, load_config

MARKER = "ClaudeNightshift"


def _crontab_bin() -> str | None:
    return shutil.which("crontab")


def _runtime_path() -> str:
    """PATH to bake into the cron entry. cron runs with a bare PATH (often just
    /usr/bin:/bin), so warmup's shutil.which('claude') would miss a CLI in
    /usr/local/bin or a node/venv shim dir. Front-load the directories of the
    current python and the resolved claude binary, then the usual fallbacks."""
    dirs: list[str] = []

    def _add(d: str) -> None:
        if d and d not in dirs:
            dirs.append(d)

    _add(os.path.dirname(os.path.abspath(sys.executable)))
    try:
        _add(os.path.dirname(os.path.abspath(find_claude_cmd(load_config()))))
    except FileNotFoundError:
        pass  # warmup will report the missing CLI when it runs
    for d in ("/usr/local/bin", "/usr/bin", "/bin"):
        _add(d)
    return ":".join(dirs)


def _log_path(kind: str) -> str:
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return str(log_dir / f"task_{kind}.log")


def build_cron_line(kind: str, hhmm: str, extra_args: str = "",
                    python: str | None = None, path: str | None = None,
                    log: str | None = None) -> str:
    """Render one managed crontab line. Kept pure (string in, string out) so
    it can be unit-tested without touching a real crontab."""
    hh, mm = (int(x) for x in hhmm.split(":"))
    python = python or sys.executable
    path = path if path is not None else _runtime_path()
    log = log if log is not None else _log_path(kind)
    cmd = f'PATH="{path}" "{python}" -m nightshift {kind}'
    if extra_args:
        cmd += f" {extra_args}"
    cmd += f' >> "{log}" 2>&1'
    # cron treats an unescaped '%' as a newline in the command; escape them.
    cmd = cmd.replace("%", r"\%")
    return f"{mm} {hh} * * * {cmd}  # {MARKER}:{kind}"


def _is_managed(line: str, kind: str | None = None) -> bool:
    s = line.rstrip()
    if kind is None:
        return f"# {MARKER}:" in s
    return s.endswith(f"# {MARKER}:{kind}")


def _read_crontab() -> list[str]:
    """The user's current crontab as a list of lines. An empty list covers
    both 'no crontab yet' and any read error (we don't want to clobber an
    unreadable crontab on write, so callers only ever append/filter)."""
    res = subprocess.run([_crontab_bin() or "crontab", "-l"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return []  # typically "no crontab for <user>"
    return res.stdout.splitlines()


def _write_crontab(lines: list[str]) -> bool:
    content = "\n".join(lines)
    if content:
        content += "\n"
    res = subprocess.run([_crontab_bin() or "crontab", "-"],
                         input=content, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"failed to update crontab: {res.stderr.strip()[:300]}")
        return False
    return True


def register_daily(kind: str, hhmm: str, extra_args: str = "") -> bool:
    """Register (or replace) a daily cron entry. kind: 'warmup' or 'run'.

    Re-registering the same kind overwrites the previous entry rather than
    leaving a duplicate, matching the Windows backend's behaviour."""
    if _crontab_bin() is None:
        print("cron not found: the 'crontab' command is not installed. "
              "Install it (e.g. 'apt install cron', 'dnf install cronie') "
              "and make sure the cron service is running, then retry.")
        return False
    try:
        hh, mm = hhmm.split(":")
        hhmm = f"{int(hh):02d}:{int(mm):02d}"
    except (ValueError, AttributeError):
        print(f"invalid time {hhmm!r}; expected HH:MM")
        return False

    line = build_cron_line(kind, hhmm, extra_args)
    lines = [ln for ln in _read_crontab() if not _is_managed(ln, kind)]
    lines.append(line)
    if not _write_crontab(lines):
        return False
    print(f"scheduled: daily '{kind}' at {hhmm} via cron")
    print(f"  crontab entry: {line}")
    print("  note: cron will not wake a sleeping machine; keep it powered on "
          "(or arrange an RTC / systemd wake timer).")
    return True


def unregister_all() -> int:
    if _crontab_bin() is None:
        print("cron not found; nothing to remove.")
        return 0
    lines = _read_crontab()
    kept = [ln for ln in lines if not _is_managed(ln)]
    removed = len(lines) - len(kept)
    if removed and not _write_crontab(kept):
        return 0
    noun = "entry" if removed == 1 else "entries"
    print(f"removed {removed} scheduled cron {noun}.")
    return removed


def list_tasks() -> str:
    if _crontab_bin() is None:
        return "cron not found; no scheduled tasks."
    managed = [ln for ln in _read_crontab() if _is_managed(ln)]
    if not managed:
        return "no nightshift tasks scheduled."
    rows = []
    for ln in managed:
        fields = ln.split()
        mm, hh = int(fields[0]), int(fields[1])
        kind = ln.rstrip().split(f"# {MARKER}:")[-1].strip()
        rows.append(f"{kind:<8} daily at {hh:02d}:{mm:02d}")
    return "\n".join(rows)
