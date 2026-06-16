"""Read the Claude Code OAuth token.

Claude Code stores its OAuth token differently per platform:
- macOS: in the login Keychain (service "Claude Code-credentials").
- Linux/Windows: in ~/.claude/.credentials.json.

We never refresh or modify the token ourselves; Claude Code rotates it whenever
the CLI runs. On macOS we therefore read straight from the Keychain so we always
see the freshly rotated token — reading a one-off file export would go stale the
moment Claude Code rotates the Keychain copy. If the token has expired, the fix
is simply to run any `claude` command (which our warmup ping does anyway).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CREDENTIALS_PATH = Path.home() / ".claude" / ".credentials.json"
KEYCHAIN_SERVICE = "Claude Code-credentials"


@dataclass
class OAuthCreds:
    access_token: str
    expires_at_ms: int
    subscription_type: str
    rate_limit_tier: str

    @property
    def expired(self) -> bool:
        return time.time() * 1000 >= self.expires_at_ms

    @property
    def minutes_left(self) -> float:
        return (self.expires_at_ms / 1000 - time.time()) / 60


def _read_keychain() -> dict | None:
    """Return the parsed credentials blob from the macOS Keychain, or None."""
    try:
        r = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def _read_file(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def load_creds(path: Path | None = None) -> OAuthCreds:
    """Load Claude Code OAuth credentials.

    On macOS the Keychain is preferred (always the freshly rotated token), with
    the JSON file as a fallback. On other platforms the file is the source of
    truth. An explicit ``path`` forces reading that file (used by tests)."""
    data: dict | None = None
    if path is not None:
        data = _read_file(path)
    else:
        if sys.platform == "darwin":
            data = _read_keychain()
        if data is None:
            data = _read_file(CREDENTIALS_PATH)

    if data is None:
        where = str(path) if path is not None else (
            f"Keychain '{KEYCHAIN_SERVICE}' or {CREDENTIALS_PATH}"
            if sys.platform == "darwin" else str(CREDENTIALS_PATH))
        raise FileNotFoundError(f"no Claude Code credentials found in {where}")

    oauth = data["claudeAiOauth"]
    return OAuthCreds(
        access_token=oauth["accessToken"],
        expires_at_ms=oauth.get("expiresAt", 0),
        subscription_type=oauth.get("subscriptionType", "unknown"),
        rate_limit_tier=oauth.get("rateLimitTier", "unknown"),
    )
