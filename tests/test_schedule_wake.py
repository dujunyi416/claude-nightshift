import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="ns_test_"))

from nightshift import schedule_mac  # noqa: E402


class TestWakeMath(unittest.TestCase):
    def test_lead_and_midnight_wrap(self):
        self.assertEqual(schedule_mac._wake_hhmmss(7, 0), "06:58:00")
        self.assertEqual(schedule_mac._wake_hhmmss(0, 1), "23:59:00")
        self.assertEqual(schedule_mac._wake_hhmmss(0, 0), "23:58:00")


class TestPrivilegedRouting(unittest.TestCase):
    """gui=True must use the native osascript auth dialog, never sudo —
    even when stdin is a tty (the tray inherits the shell's tty)."""

    def _record(self):
        calls = []

        def fake_run(args, **kw):
            calls.append(args[0])
            return mock.Mock(returncode=0, stdout="", stderr="")

        return calls, fake_run

    def test_gui_true_uses_osascript_despite_tty(self):
        calls, fake_run = self._record()
        tty = mock.Mock(isatty=mock.Mock(return_value=True))
        with mock.patch.object(schedule_mac.subprocess, "run", fake_run), \
             mock.patch.object(schedule_mac.sys, "stdin", tty):
            schedule_mac.set_wake(7, 0, gui=True)
        self.assertEqual(calls[-1], "osascript")

    def test_cli_with_tty_uses_sudo(self):
        calls, fake_run = self._record()
        tty = mock.Mock(isatty=mock.Mock(return_value=True))
        with mock.patch.object(schedule_mac.subprocess, "run", fake_run), \
             mock.patch.object(schedule_mac.sys, "stdin", tty):
            schedule_mac.clear_wake(gui=False)
        self.assertEqual(calls[-1], "sudo")


class TestRegisterWakeGating(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ns_agents_"))
        self.calls = []

        def fake_run(args, **kw):
            self.calls.append(args[0])
            return mock.Mock(returncode=0, stdout="", stderr="")

        self._p = [
            mock.patch.object(schedule_mac, "AGENTS_DIR", self.tmp),
            mock.patch.object(schedule_mac.subprocess, "run", fake_run),
        ]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()

    def test_wake_false_never_touches_pmset(self):
        schedule_mac.register_daily("warmup", "07:00", wake=False)
        self.assertNotIn("sudo", self.calls)
        self.assertNotIn("osascript", self.calls)
        self.assertNotIn("/usr/bin/pmset", self.calls)
        self.assertIn("launchctl", self.calls)

    def test_unregister_never_touches_pmset(self):
        schedule_mac.register_daily("warmup", "07:00", wake=False)
        self.calls.clear()
        schedule_mac.unregister_all()
        self.assertNotIn("sudo", self.calls)
        self.assertNotIn("osascript", self.calls)

    def test_wake_true_gui_sets_pmset_via_osascript(self):
        schedule_mac.register_daily("warmup", "07:00", wake=True, gui=True)
        self.assertIn("osascript", self.calls)


if __name__ == "__main__":
    unittest.main()
