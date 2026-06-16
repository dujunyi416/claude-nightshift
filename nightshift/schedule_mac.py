"""macOS launchd integration.

Creates per-kind LaunchAgents that run the warmup ping (or the queue runner)
on a daily schedule, mirroring the Windows Task Scheduler backend
(schedule_win.py) with the same public interface:

    register_daily(kind, hhmm, extra_args="") -> bool
    unregister_all() -> int
    list_tasks() -> str

Agents are labelled "com.claudenightshift.<kind>" and live in
~/Library/LaunchAgents so they are easy to find and remove in bulk.

Limitation vs Windows: launchd runs a *missed* StartCalendarInterval job once
the Mac next wakes, but it does NOT wake the machine from sleep (the Windows
-WakeToRun has no no-sudo launchd equivalent).
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

from .config import DATA_DIR

LABEL_PREFIX = "com.claudenightshift"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"


def _plist_path(kind: str) -> Path:
    return AGENTS_DIR / f"{LABEL_PREFIX}.{kind}.plist"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def register_daily(kind: str, hhmm: str, extra_args: str = "") -> bool:
    """Register (or replace) a daily LaunchAgent. kind: 'warmup' or 'run'."""
    try:
        hh, mm = hhmm.split(":")
        hh, mm = int(hh), int(mm)
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError
        hhmm = f"{hh:02d}:{mm:02d}"
    except (ValueError, AttributeError):
        print(f"invalid time {hhmm!r}; expected HH:MM")
        return False

    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    log = DATA_DIR / "logs" / f"task_{kind}.log"
    plist_path = _plist_path(kind)
    label = f"{LABEL_PREFIX}.{kind}"

    program_args = [sys.executable, "-m", "nightshift", kind]
    if extra_args:
        program_args.extend(extra_args.split())

    plist = {
        "Label": label,
        "ProgramArguments": program_args,
        "StartCalendarInterval": {"Hour": hh, "Minute": mm},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "RunAtLoad": False,
    }
    with plist_path.open("wb") as f:
        plistlib.dump(plist, f)

    # Replace any existing agent: unload (ignore failure) then load.
    _launchctl("unload", str(plist_path))
    result = _launchctl("load", str(plist_path))
    ok = result.returncode == 0
    if ok:
        print(f"scheduled: '{label}' daily at {hhmm}")
        print(f"  action: {' '.join(program_args)}")
        print("  note: launchd runs a missed job on next wake but does not "
              "wake the Mac from sleep.")
    else:
        print(f"failed to register agent: {result.stderr.strip()[:300]}")
    return ok


def unregister_all() -> int:
    n = 0
    for plist_path in sorted(AGENTS_DIR.glob(f"{LABEL_PREFIX}.*.plist")):
        _launchctl("unload", str(plist_path))
        try:
            plist_path.unlink()
        except OSError:
            continue
        n += 1
    print(f"removed {n} scheduled task(s).")
    return n


def list_tasks() -> str:
    lines = []
    for plist_path in sorted(AGENTS_DIR.glob(f"{LABEL_PREFIX}.*.plist")):
        try:
            with plist_path.open("rb") as f:
                data = plistlib.load(f)
        except (OSError, plistlib.InvalidFileException):
            continue
        label = data.get("Label", plist_path.stem)
        cal = data.get("StartCalendarInterval", {}) or {}
        hh = cal.get("Hour", 0)
        mm = cal.get("Minute", 0)
        lines.append(f"{label}  daily at {int(hh):02d}:{int(mm):02d}")
    return "\n".join(lines) if lines else "no nightshift tasks scheduled."
