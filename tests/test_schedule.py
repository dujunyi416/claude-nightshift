import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="ns_test_"))

from nightshift import schedule_mac  # noqa: E402


def _ok(*a, **k):
    return mock.Mock(returncode=0, stdout="", stderr="")


class TestDispatcher(unittest.TestCase):
    def test_dispatcher_exposes_the_interface(self):
        import importlib
        import nightshift.schedule as sched
        importlib.reload(sched)
        for name in ("register_daily", "unregister_all", "list_tasks"):
            self.assertTrue(callable(getattr(sched, name)))


class TestLaunchdBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ns_agents_"))
        self._patches = [
            mock.patch.object(schedule_mac, "AGENTS_DIR", self.tmp),
            mock.patch.object(schedule_mac, "_launchctl", _ok),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_register_creates_plist_with_schedule(self):
        ok = schedule_mac.register_daily("warmup", "07:05")
        self.assertTrue(ok)
        plists = list(self.tmp.glob("com.claudenightshift.*.plist"))
        self.assertEqual(len(plists), 1)
        import plistlib
        data = plistlib.loads(plists[0].read_bytes())
        self.assertEqual(data["StartCalendarInterval"],
                         {"Hour": 7, "Minute": 5})
        self.assertEqual(data["ProgramArguments"][1:],
                         ["-m", "nightshift", "warmup"])

    def test_invalid_time_rejected(self):
        self.assertFalse(schedule_mac.register_daily("warmup", "99:99"))
        self.assertFalse(schedule_mac.register_daily("warmup", "nope"))

    def test_list_and_unregister(self):
        schedule_mac.register_daily("warmup", "06:30")
        self.assertIn("daily at 06:30", schedule_mac.list_tasks())
        self.assertEqual(schedule_mac.unregister_all(), 1)
        self.assertEqual(schedule_mac.list_tasks(),
                         "no nightshift tasks scheduled.")


if __name__ == "__main__":
    unittest.main()
