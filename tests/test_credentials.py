import json
import os
import tempfile
import unittest
import urllib.error
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("NIGHTSHIFT_HOME", tempfile.mkdtemp(prefix="ns_test_"))

from nightshift import credentials as creds  # noqa: E402


class TestRefreshOauth(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ns_creds_"))
        self.path = self.tmp / ".credentials.json"
        self.lock = self.tmp / ".credentials.lock"
        self._orig_path = creds.CREDENTIALS_PATH
        self._orig_lock = creds.CREDENTIALS_LOCK
        creds.CREDENTIALS_PATH = self.path
        creds.CREDENTIALS_LOCK = self.lock

    def tearDown(self):
        creds.CREDENTIALS_PATH = self._orig_path
        creds.CREDENTIALS_LOCK = self._orig_lock

    def _write(self, refresh="rt-old", expires_at=0):
        data = {
            "claudeAiOauth": {
                "accessToken": "at-old",
                "refreshToken": refresh,
                "expiresAt": expires_at,
                "subscriptionType": "pro",
                "rateLimitTier": "default",
            }
        }
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_refresh_writes_new_tokens(self):
        self._write(expires_at=0)
        payload = json.dumps({
            "access_token": "at-new",
            "refresh_token": "rt-new",
            "expires_in": 3600,
        }).encode()

        class _Resp(BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with patch("urllib.request.urlopen", return_value=_Resp(payload)):
            out = creds.refresh_oauth_creds(self.path)
        self.assertEqual(out.access_token, "at-new")
        self.assertFalse(out.expired)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["claudeAiOauth"]["refreshToken"], "rt-new")
        self.assertFalse(self.lock.exists())

    def test_missing_refresh_token_raises(self):
        self._write(refresh="")
        with self.assertRaises(RuntimeError) as cm:
            creds.refresh_oauth_creds(self.path)
        self.assertIn("refreshToken", str(cm.exception))

    def test_invalid_grant_raises_login_hint(self):
        self._write()
        err = urllib.error.HTTPError(
            creds.OAUTH_TOKEN_URL, 400, "Bad", {},
            BytesIO(b'{"error":"invalid_grant"}'))
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(RuntimeError) as cm:
                creds.refresh_oauth_creds(self.path)
        self.assertIn("login", str(cm.exception).lower())


if __name__ == "__main__":
    unittest.main()
