"""Read the Claude Code OAuth token.

We never refresh or modify the token ourselves; Claude Code rotates it
whenever the CLI runs. If the token has expired, the fix is simply to run
any `claude` command (which our warmup ping does anyway).

Storage location is platform-dependent:
  * macOS: the macOS Keychain (service "Claude Code-credentials"). The file
    ~/.claude/.credentials.json may exist but is NOT kept in sync — reading it
    on macOS gives a stale, perpetually "expired" token even after the CLI has
    rotated the real one. So we prefer the Keychain there.
  * Linux/other: ~/.claude/.credentials.json.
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


def _parse_oauth(data: dict) -> OAuthCreds:
    oauth = data["claudeAiOauth"]
    return OAuthCreds(
        access_token=oauth["accessToken"],
        expires_at_ms=oauth.get("expiresAt", 0),
        subscription_type=oauth.get("subscriptionType", "unknown"),
        rate_limit_tier=oauth.get("rateLimitTier", "unknown"),
    )


def _read_keychain() -> dict | None:
    """Return the parsed credentials blob from the macOS Keychain, or None."""
    try:
        r = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return None
        return json.loads(r.stdout)
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def load_creds(path: Path | None = None) -> OAuthCreds:
    # An explicit path always wins (tests, custom setups).
    if path is None and sys.platform == "darwin":
        kc = _read_keychain()
        if kc is not None:
            return _parse_oauth(kc)
        # Keychain unavailable: fall through to the file (may be stale).
    p = path or CREDENTIALS_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    return _parse_oauth(data)
