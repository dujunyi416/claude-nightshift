import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="ns_test_"))

from nightshift import credentials  # noqa: E402
from nightshift.credentials import load_creds  # noqa: E402

_BLOB = {
    "claudeAiOauth": {
        "accessToken": "tok-abc",
        "expiresAt": 9999999999000,
        "subscriptionType": "pro",
        "rateLimitTier": "default",
    }
}


def _completed(returncode=0, stdout=""):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr="")


class TestExplicitPath(unittest.TestCase):
    def test_explicit_path_reads_that_file_not_keychain(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(_BLOB, f)
            path = Path(f.name)
        try:
            # Even on macOS, an explicit path must never touch the Keychain.
            with mock.patch.object(credentials.subprocess, "run") as run:
                c = load_creds(path)
                run.assert_not_called()
            self.assertEqual(c.access_token, "tok-abc")
            self.assertEqual(c.subscription_type, "pro")
            self.assertFalse(c.expired)
        finally:
            os.unlink(path)

    def test_missing_path_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_creds(Path("/no/such/credentials.json"))


class TestKeychain(unittest.TestCase):
    def test_darwin_prefers_keychain(self):
        with mock.patch.object(credentials.sys, "platform", "darwin"), \
             mock.patch.object(credentials.subprocess, "run",
                               return_value=_completed(0, json.dumps(_BLOB))) as run:
            c = load_creds()
        run.assert_called_once()
        self.assertIn("security", run.call_args.args[0][0])
        self.assertEqual(c.access_token, "tok-abc")

    def test_darwin_falls_back_to_file_when_keychain_empty(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(_BLOB, f)
            path = Path(f.name)
        try:
            with mock.patch.object(credentials.sys, "platform", "darwin"), \
                 mock.patch.object(credentials, "CREDENTIALS_PATH", path), \
                 mock.patch.object(credentials.subprocess, "run",
                                   return_value=_completed(1, "")):
                c = load_creds()
            self.assertEqual(c.access_token, "tok-abc")
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
