"""macOS launchd integration.

Creates per-kind LaunchAgents that run the warmup ping (or the queue runner)
on a daily schedule, mirroring the Windows Task Scheduler backend
(schedule_win.py) with the same public interface:

    register_daily(kind, hhmm, extra_args="", wake=False) -> bool
    unregister_all() -> int
    list_tasks() -> str

Agents are labelled "com.claudenightshift.<kind>" and live in
~/Library/LaunchAgents so they are easy to find and remove in bulk.

Wake-from-sleep: launchd alone runs a *missed* StartCalendarInterval job once
the Mac next wakes, but it does NOT wake the machine. Passing ``wake=True``
additionally programs a system wake via ``pmset repeat wakeorpoweron`` a couple
of minutes before the job time, so the Mac powers on / wakes even from sleep.
``pmset`` requires sudo, so wake setup will prompt for a password (or fail
gracefully with the exact command to run by hand). Note ``pmset repeat`` holds a
single system-wide repeating event, so enabling wake replaces any existing
repeat schedule.
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

from .config import DATA_DIR

LABEL_PREFIX = "com.claudenightshift"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
# Wake this many minutes before the job so the Mac is fully awake when it fires.
WAKE_LEAD_MIN = 2


def _plist_path(kind: str) -> Path:
    return AGENTS_DIR / f"{LABEL_PREFIX}.{kind}.plist"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def _wake_hhmmss(hh: int, mm: int) -> str:
    """Return HH:MM:SS shifted WAKE_LEAD_MIN minutes earlier (wrapping a day)."""
    total = (hh * 60 + mm - WAKE_LEAD_MIN) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}:00"


def _run_privileged(pmset_args: list[str], manual_hint: str,
                   gui: bool = False) -> bool:
    """Run `pmset <args>` as root with the least possible friction.

    - ``gui=True`` (called from the tray/web panel) ALWAYS uses AppleScript's
      "with administrator privileges", which pops the native macOS
      authentication dialog. We must not use sudo here: a panel button click has
      no terminal to type a password into, and `sudo` would block the request
      thread forever even though the tray process happens to have inherited a
      tty from the shell that launched it.
    - Otherwise (the CLI): use `sudo` only when stdin is a real tty so the
      password prompt is answerable inline; if there is no tty (piped/headless)
      fall back to the GUI dialog rather than hanging on a sudo prompt.

    Neither path edits sudoers or leaves any persistent privilege. Returns True
    on success; on failure prints the exact command to run by hand."""
    pmset = "/usr/bin/pmset"
    use_gui = gui or not (sys.stdin and sys.stdin.isatty())
    try:
        if use_gui:
            script = f'do shell script "{pmset} {" ".join(pmset_args)}" ' \
                     f'with administrator privileges'
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=120,
            )
        else:
            result = subprocess.run(
                ["sudo", pmset, *pmset_args],
                capture_output=True, text=True, timeout=120,
            )
        if result.returncode == 0:
            return True
    except subprocess.TimeoutExpired:
        pass
    print(f"could not change wake schedule automatically. Run this yourself:\n"
          f"  {manual_hint}")
    return False


def set_wake(hh: int, mm: int, gui: bool = False) -> bool:
    """Program a daily system wake via pmset (needs admin). Returns success."""
    when = _wake_hhmmss(hh, mm)
    args = ["repeat", "wakeorpoweron", "MTWRFSU", when]
    ok = _run_privileged(args, f"sudo pmset {' '.join(args)}", gui=gui)
    if ok:
        print(f"wake: Mac will power on / wake daily at {when} (pmset repeat)")
    return ok


def clear_wake(gui: bool = False) -> bool:
    """Cancel the pmset repeat schedule (needs admin). Returns success."""
    ok = _run_privileged(["repeat", "cancel"], "sudo pmset repeat cancel",
                         gui=gui)
    if ok:
        print("wake: cleared pmset repeat schedule")
    return ok


def register_daily(kind: str, hhmm: str, extra_args: str = "",
                   wake: bool = False, gui: bool = False) -> bool:
    """Register (or replace) a daily LaunchAgent. kind: 'warmup' or 'run'.

    If ``wake`` is True, also program a system wake via pmset so the job runs
    even when the Mac is asleep (requires admin). ``gui=True`` forces the native
    macOS auth dialog for that admin step (used by the tray)."""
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
        if wake:
            set_wake(hh, mm, gui=gui)
        else:
            print("  note: launchd runs a missed job on next wake but does not "
                  "wake the Mac from sleep (pass wake=True / --wake for that).")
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
    # Note: we deliberately do NOT touch `pmset repeat` here. It is a single
    # system-wide setting that may be the user's own, and cancelling it needs
    # admin. Clear the wake explicitly with `nightshift unschedule --wake`.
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
