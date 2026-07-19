"""Read (and when needed, refresh) the Claude Code OAuth token.

Credentials live at ~/.claude/.credentials.json. Claude Code normally
rotates them, but recent CLI versions often skip refresh in non-interactive
subprocess mode — which left nightshift stuck on an expired access token
and hammering the usage API into HTTP 429.

We therefore refresh ourselves via the public Claude Code OAuth client
(same endpoint/client_id the CLI uses) and write the rotated tokens back.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CREDENTIALS_PATH = Path.home() / ".claude" / ".credentials.json"
CREDENTIALS_LOCK = Path.home() / ".claude" / ".credentials.lock"

# Public Claude Code OAuth client (no secret). Same values the CLI uses.
OAUTH_TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
OAUTH_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"

_LOCK_STALE_SEC = 120


@dataclass
class OAuthCreds:
    access_token: str
    expires_at_ms: int
    subscription_type: str
    rate_limit_tier: str
    refresh_token: str = ""

    @property
    def expired(self) -> bool:
        return time.time() * 1000 >= self.expires_at_ms

    @property
    def minutes_left(self) -> float:
        return (self.expires_at_ms / 1000 - time.time()) / 60


def load_creds(path: Path | None = None) -> OAuthCreds:
    p = path or CREDENTIALS_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    oauth = data["claudeAiOauth"]
    return OAuthCreds(
        access_token=oauth["accessToken"],
        expires_at_ms=oauth.get("expiresAt", 0),
        subscription_type=oauth.get("subscriptionType", "unknown"),
        rate_limit_tier=oauth.get("rateLimitTier", "unknown"),
        refresh_token=oauth.get("refreshToken") or "",
    )


def _acquire_lock(timeout: float = 10.0) -> bool:
    """Best-effort exclusive lock so we don't race Claude Code on single-use
    refresh tokens. Stale locks (crashed writers) are stolen after 120s
    (must exceed the HTTP timeout so a slow refresh isn't interrupted)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            fd = os.open(str(CREDENTIALS_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - CREDENTIALS_LOCK.stat().st_mtime
                if age > _LOCK_STALE_SEC:
                    CREDENTIALS_LOCK.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(0.2)
    return False


def _release_lock() -> None:
    try:
        CREDENTIALS_LOCK.unlink(missing_ok=True)
    except OSError:
        pass


def _write_creds_data(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def refresh_oauth_creds(path: Path | None = None) -> OAuthCreds:
    """Exchange refreshToken for a new access token and persist the result.

    Raises RuntimeError with a short Chinese reason on failure. On success
    returns the updated OAuthCreds (also written to disk).
    """
    p = path or CREDENTIALS_PATH
    if not _acquire_lock():
        try:
            creds = load_creds(p)
            if not creds.expired:
                return creds
        except (OSError, KeyError, ValueError):
            pass
        raise RuntimeError("凭据文件正被占用，稍后重试")

    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        oauth = data.get("claudeAiOauth") or {}
        refresh = oauth.get("refreshToken") or ""
        if not refresh:
            raise RuntimeError(
                "本地没有 refreshToken — 请在终端运行 `claude auth login` 重新登录")

        # Another process may have refreshed while we waited for the lock.
        expires_at = int(oauth.get("expiresAt") or 0)
        if expires_at and time.time() * 1000 < expires_at - 60_000:
            return load_creds(p)

        body = json.dumps({
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": OAUTH_CLIENT_ID,
        }).encode("utf-8")
        req = urllib.request.Request(
            OAUTH_TOKEN_URL,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "claude-nightshift",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                tok = json.load(resp)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:200]
            except Exception:
                pass
            if e.code in (400, 401):
                raise RuntimeError(
                    "refreshToken 无效（需重新登录）— 请运行 `claude auth login`"
                ) from e
            raise RuntimeError(f"OAuth 刷新失败：HTTP {e.code} {detail}") from e
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            raise RuntimeError(f"OAuth 刷新网络错误：{e}") from e

        access = tok.get("access_token")
        if not access:
            raise RuntimeError("OAuth 刷新返回异常（无 access_token）")
        new_refresh = tok.get("refresh_token") or refresh
        expires_in = int(tok.get("expires_in") or 28800)
        oauth["accessToken"] = access
        oauth["refreshToken"] = new_refresh
        oauth["expiresAt"] = int(time.time() * 1000) + expires_in * 1000
        data["claudeAiOauth"] = oauth
        _write_creds_data(data, p)
        return load_creds(p)
    finally:
        _release_lock()
