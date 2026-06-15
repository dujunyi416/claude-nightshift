import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="ns_test_"))

from nightshift import schedule_posix as sp  # noqa: E402


class FakeCrontab:
    """In-memory stand-in for the `crontab` command. `crontab -l` reads the
    store (exit 1 when empty, like a user with no crontab); `crontab -` writes
    whatever is piped in."""

    def __init__(self, initial: str = ""):
        self.store = initial

    def run(self, argv, capture_output=False, text=False, input=None):
        if argv[-1] == "-l":
            if not self.store:
                return SimpleNamespace(returncode=1, stdout="",
                                       stderr="no crontab for tester\n")
            return SimpleNamespace(returncode=0, stdout=self.store, stderr="")
        if argv[-1] == "-":
            self.store = input
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=2, stdout="", stderr="unexpected")


def _patch(fake: FakeCrontab):
    """Patch the crontab binary lookup, subprocess, and the environment-derived
    PATH/log helpers so assertions don't depend on the host."""
    return (
        mock.patch.object(sp, "_crontab_bin", return_value="/usr/bin/crontab"),
        mock.patch.object(sp, "subprocess",
                          SimpleNamespace(run=fake.run)),
        mock.patch.object(sp, "_runtime_path", return_value="/opt/bin:/usr/bin"),
        mock.patch.object(sp, "_log_path", side_effect=lambda k: f"/tmp/{k}.log"),
    )


class TestBuildCronLine(unittest.TestCase):
    def test_fields_and_marker(self):
        line = sp.build_cron_line("warmup", "06:00", python="/usr/bin/python",
                                  path="/opt/bin", log="/tmp/warmup.log")
        self.assertTrue(line.startswith("0 6 * * * "))
        self.assertIn('PATH="/opt/bin"', line)
        self.assertIn("-m nightshift warmup", line)
        self.assertIn('>> "/tmp/warmup.log" 2>&1', line)
        self.assertTrue(line.rstrip().endswith("# ClaudeNightshift:warmup"))

    def test_minute_and_hour_not_zero_padded_for_cron(self):
        # cron wants numeric fields; "07" is fine but plain ints read cleaner.
        line = sp.build_cron_line("run", "23:05", python="py", path="p",
                                  log="l")
        self.assertTrue(line.startswith("5 23 * * * "))

    def test_percent_is_escaped(self):
        line = sp.build_cron_line("warmup", "06:00", python="py",
                                  path="/has/%/sign", log="l")
        self.assertNotIn("/has/%/sign", line)
        self.assertIn(r"/has/\%/sign", line)


class TestRegisterAndList(unittest.TestCase):
    def test_register_appends_and_preserves_existing(self):
        fake = FakeCrontab("0 * * * * echo keep-me\n")
        patches = _patch(fake)
        with patches[0], patches[1], patches[2], patches[3]:
            ok = sp.register_daily("warmup", "6:0")
        self.assertTrue(ok)
        self.assertIn("echo keep-me", fake.store)
        self.assertIn("# ClaudeNightshift:warmup", fake.store)
        # HH:MM normalised to 06:00 -> "0 6" in cron.
        self.assertIn("0 6 * * *", fake.store)

    def test_reregister_same_kind_replaces_not_duplicates(self):
        fake = FakeCrontab()
        patches = _patch(fake)
        with patches[0], patches[1], patches[2], patches[3]:
            sp.register_daily("warmup", "06:00")
            sp.register_daily("warmup", "07:30")
        managed = [ln for ln in fake.store.splitlines()
                   if "ClaudeNightshift:warmup" in ln]
        self.assertEqual(len(managed), 1)
        self.assertIn("30 7 * * *", managed[0])

    def test_two_kinds_coexist(self):
        fake = FakeCrontab()
        patches = _patch(fake)
        with patches[0], patches[1], patches[2], patches[3]:
            sp.register_daily("warmup", "06:00")
            sp.register_daily("run", "01:15")
            listing = sp.list_tasks()
        self.assertIn("warmup   daily at 06:00", listing)
        self.assertIn("run      daily at 01:15", listing)

    def test_invalid_time_rejected(self):
        fake = FakeCrontab()
        patches = _patch(fake)
        with patches[0], patches[1], patches[2], patches[3]:
            self.assertFalse(sp.register_daily("warmup", "now"))
        self.assertEqual(fake.store, "")


class TestUnregister(unittest.TestCase):
    def test_removes_only_managed_lines(self):
        fake = FakeCrontab()
        patches = _patch(fake)
        with patches[0], patches[1], patches[2], patches[3]:
            sp.register_daily("warmup", "06:00")
            sp.register_daily("run", "01:00")
            fake.store = "0 * * * * echo keep-me\n" + fake.store
            removed = sp.unregister_all()
        self.assertEqual(removed, 2)
        self.assertIn("echo keep-me", fake.store)
        self.assertNotIn("ClaudeNightshift", fake.store)


class TestNoCron(unittest.TestCase):
    def test_register_without_crontab_fails_cleanly(self):
        with mock.patch.object(sp, "_crontab_bin", return_value=None):
            self.assertFalse(sp.register_daily("warmup", "06:00"))
            self.assertEqual(sp.unregister_all(), 0)
            self.assertIn("cron not found", sp.list_tasks())


if __name__ == "__main__":
    unittest.main()
