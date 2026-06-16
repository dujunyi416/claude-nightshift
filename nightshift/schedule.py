"""Platform dispatcher for the scheduling backend.

Re-exports register_daily / unregister_all / list_tasks from the right OS
backend so callers (gui.py, cli.py) import from one stable place.
"""

from __future__ import annotations

import sys

if sys.platform == "win32":
    from .schedule_win import register_daily, unregister_all, list_tasks
elif sys.platform == "darwin":
    from .schedule_mac import register_daily, unregister_all, list_tasks
else:
    def register_daily(kind: str, hhmm: str, extra_args: str = "",
                       wake: bool = False, gui: bool = False) -> bool:
        print("automatic scheduling not implemented for this OS; use cron.")
        return False

    def unregister_all() -> int:
        print("removed 0 scheduled task(s).")
        return 0

    def list_tasks() -> str:
        return "scheduling not supported on this OS (use cron)."

__all__ = ["register_daily", "unregister_all", "list_tasks"]
