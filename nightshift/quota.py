"""Quota tracking via the OAuth usage endpoint (what claude-hud-style
statuslines use as their fallback source).

GET https://api.anthropic.com/api/oauth/usage
  Authorization: Bearer <token from ~/.claude/.credentials.json>
  anthropic-beta: oauth-2025-04-20

Response (observed 2026-06):
  {"five_hour": {"utilization": 59.0, "resets_at": "2026-06-10T21:40:00+00:00"},
   "seven_day": {"utilization": 36.0, "resets_at": "..."}, ...}

This endpoint is undocumented and community-discovered; it may change or
rate-limit (429). We therefore cache responses, back off on errors, and can
fall back to a snapshot file written by our optional statusline hook.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .config import DATA_DIR, find_claude_cmd, load_config
from .credentials import load_creds

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"

# Suppress the cmd console window pythonw spawns when launching claude.cmd.
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CACHE_PATH = DATA_DIR / "usage_cache.json"
SNAPSHOT_PATH = DATA_DIR / "usage_snapshot.json"  # written by statusline hook
BACKOFF_PATH = DATA_DIR / "usage_backoff.json"

# When the usage API returns 429 we back off until this timestamp (5 minutes).
# Also mirrored to BACKOFF_PATH so tray / CLI / watch share the same gate.
_api_backoff_until: float = 0.0
_BACKOFF_SEC = 300


@dataclass
class Window:
    """One rate-limit window (5-hour session or 7-day weekly)."""

    utilization: float | None  # percent, 0-100+
    resets_at: datetime | None

    @property
    def active(self) -> bool:
        """A window is active if it has usage and hasn't reset yet."""
        return (
            self.utilization is not None
            and self.utilization > 0
            and self.resets_at is not None
            and self.resets_at > datetime.now(timezone.utc)
        )

    @property
    def exhausted(self) -> bool:
        return self.active and (self.utilization or 0) >= 100

    def seconds_to_reset(self) -> float | None:
        if self.resets_at is None:
            return None
        return (self.resets_at - datetime.now(timezone.utc)).total_seconds()


@dataclass
class UsageSnapshot:
    five_hour: Window
    seven_day: Window
    fetched_at: datetime
    source: str = "api"  # api | cache | cache(stale) | statusline
    raw: dict = field(default_factory=dict)
    stale_reason: str = ""  # non-empty when source is cache(stale)


def _parse_window(block: dict | None) -> Window:
    if not block:
        return Window(utilization=None, resets_at=None)
    resets = block.get("resets_at")
    resets_dt = None
    if resets:
        resets_dt = datetime.fromisoformat(resets)
        if resets_dt.tzinfo is None:
            resets_dt = resets_dt.replace(tzinfo=timezone.utc)
    return Window(utilization=block.get("utilization"), resets_at=resets_dt)


def parse_usage(raw: dict, source: str = "api",
                fetched_at: datetime | None = None) -> UsageSnapshot:
    return UsageSnapshot(
        five_hour=_parse_window(raw.get("five_hour")),
        seven_day=_parse_window(raw.get("seven_day")),
        fetched_at=fetched_at or datetime.now(timezone.utc),
        source=source,
        raw=raw,
    )


def _read_cache(ttl: float) -> UsageSnapshot | None:
    try:
        cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        age = time.time() - cached["ts"]
        if age <= ttl:
            return parse_usage(
                cached["raw"], source="cache",
                fetched_at=datetime.fromtimestamp(cached["ts"], timezone.utc),
            )
    except (OSError, json.JSONDecodeError, KeyError, ValueError):
        pass
    return None


def _write_cache(raw: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        json.dumps({"ts": time.time(), "raw": raw}), encoding="utf-8"
    )


def _read_statusline_snapshot(max_age_sec: float = 600) -> UsageSnapshot | None:
    """Fallback: rate_limits captured from Claude Code's statusline stdin."""
    try:
        snap = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        if time.time() - snap["ts"] <= max_age_sec:
            return parse_usage(
                snap["raw"], source="statusline",
                fetched_at=datetime.fromtimestamp(snap["ts"], timezone.utc),
            )
    except (OSError, json.JSONDecodeError, KeyError, ValueError):
        pass
    return None


def _refresh_token_bg() -> None:
    """Refresh OAuth in a daemon thread. Prefer the direct token endpoint;
    fall back to spawning `claude --version` (rarely sufficient on recent
    CLIs, but harmless)."""
    def _run() -> None:
        try:
            from .credentials import refresh_oauth_creds
            refresh_oauth_creds()
            return
        except Exception:
            pass
        try:
            import subprocess
            claude = find_claude_cmd(load_config())
            subprocess.run([claude, "--version"], capture_output=True, timeout=30,
                           creationflags=_CREATE_NO_WINDOW)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True,
                     name="nightshift-token-refresh").start()


def _refresh_token_sync(timeout: float = 20.0) -> bool:
    """Refresh OAuth synchronously before a user-initiated API call.

    Returns True if credentials are usable afterwards (either already fresh
    or successfully rotated)."""
    try:
        from .credentials import load_creds as _load, refresh_oauth_creds
        creds = _load()
        if not creds.expired:
            return True
        refresh_oauth_creds()
        return not _load().expired
    except Exception:
        try:
            import subprocess
            claude = find_claude_cmd(load_config())
            r = subprocess.run([claude, "--version"],
                               capture_output=True, timeout=timeout,
                               creationflags=_CREATE_NO_WINDOW)
            if r.returncode != 0:
                return False
            return not load_creds().expired
        except Exception:
            return False


def _explain_fetch_error(e: Exception) -> str:
    """Translate a fetch failure into a short Chinese reason for the UI."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401:
            return "token 已过期（HTTP 401）"
        if e.code == 429:
            return "被限流（HTTP 429），稍后再试"
        return f"HTTP {e.code}"
    if isinstance(e, json.JSONDecodeError):
        return "返回内容不是合法 JSON"
    reason = getattr(e, "reason", None) or e
    return f"网络错误：{reason}"


def _load_backoff() -> float:
    """In-memory first, then the on-disk stamp shared across processes."""
    global _api_backoff_until
    now = time.time()
    if _api_backoff_until > now:
        return _api_backoff_until
    try:
        data = json.loads(BACKOFF_PATH.read_text(encoding="utf-8"))
        until = float(data.get("until", 0))
        if until > now:
            _api_backoff_until = until
            return until
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return 0.0


def _set_backoff(seconds: float = _BACKOFF_SEC) -> float:
    global _api_backoff_until
    until = time.time() + seconds
    _api_backoff_until = until
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        BACKOFF_PATH.write_text(
            json.dumps({"until": until}), encoding="utf-8")
    except OSError:
        pass
    return until


def _clear_backoff() -> None:
    global _api_backoff_until
    _api_backoff_until = 0.0
    try:
        BACKOFF_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _ensure_fresh_creds(*, sync: bool):
    """Load creds; if expired, optionally rotate via OAuth refresh first."""
    creds = load_creds()
    if not creds.expired:
        return creds
    if sync:
        _refresh_token_sync()
        try:
            creds = load_creds()
        except (OSError, KeyError, ValueError):
            pass
    else:
        _refresh_token_bg()
    return creds


def _http_get_usage(access_token: str) -> dict:
    req = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "claude-nightshift",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def fetch_usage(force: bool = False, ttl: float | None = None) -> UsageSnapshot:
    """Fetch quota, preferring fresh cache, then the API, then fallbacks.

    When force=True the API failure is raised (no silent fallback to stale
    cache) — callers asking for fresh data deserve to know it didn't happen.
    When force=False we degrade gracefully through stale cache and the
    statusline snapshot before raising.
    """
    cfg = load_config()
    ttl = ttl if ttl is not None else cfg["quota"]["cache_ttl_sec"]

    if not force:
        cached = _read_cache(ttl)
        if cached:
            return cached

    def _stale_with_reason(reason: str) -> UsageSnapshot | None:
        snap = _read_cache(ttl=86400)
        if snap:
            snap.source = "cache(stale)"
            snap.stale_reason = reason
            return snap
        snap = _read_statusline_snapshot(max_age_sec=86400)
        if snap:
            snap.stale_reason = reason
            return snap
        return None

    def _fail_or_stale(reason: str) -> UsageSnapshot:
        if force:
            raise RuntimeError(reason)
        stale = _stale_with_reason(reason)
        if stale:
            return stale
        raise RuntimeError(reason)

    # Honor the 429 back-off in both modes. Without this, a user spamming
    # "立即刷新" with force=True hammers the API and keeps the back-off alive
    # indefinitely. Also stop falling through to the API when there is no
    # stale cache — that was re-triggering 429s and making the app unusable.
    backoff_until = _load_backoff()
    if time.time() < backoff_until:
        secs = max(1, int(backoff_until - time.time()))
        return _fail_or_stale(f"API 限流退避中（HTTP 429），{secs} 秒后再试")

    try:
        creds = load_creds()
    except (OSError, KeyError, ValueError) as e:
        return _fail_or_stale(
            f"读不到 Claude OAuth 凭据（{e}）— 请先在终端运行 `claude` 登录")

    if creds.expired:
        if force:
            # User-initiated refresh: rotate the token synchronously so the
            # API call below actually has a fresh one. Otherwise force=True
            # just guarantees a 401 → triggers 429 → "刷新失败".
            creds = _ensure_fresh_creds(sync=True)
            if creds.expired:
                return _fail_or_stale(
                    "token 已过期，且自动刷新失败 — "
                    "请在终端运行 `claude auth login` 重新登录后再点刷新")
        else:
            stale = _stale_with_reason("token 已过期，正在后台刷新")
            if stale:
                _refresh_token_bg()
                return stale
            # No stale data: rotate sync so the API call below has a chance.
            creds = _ensure_fresh_creds(sync=True)
            if creds.expired:
                return _fail_or_stale(
                    "token 已过期，且自动刷新失败 — "
                    "请在终端运行 `claude auth login` 后重试")

    try:
        raw = _http_get_usage(creds.access_token)
        _write_cache(raw)
        _clear_backoff()
        return parse_usage(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError,
            json.JSONDecodeError) as e:
        # One sync retry on 401: local expiresAt can lag behind the server.
        if isinstance(e, urllib.error.HTTPError) and e.code == 401:
            if _refresh_token_sync():
                try:
                    creds = load_creds()
                    raw = _http_get_usage(creds.access_token)
                    _write_cache(raw)
                    _clear_backoff()
                    return parse_usage(raw)
                except (urllib.error.URLError, urllib.error.HTTPError, OSError,
                        json.JSONDecodeError, KeyError, ValueError):
                    pass
            else:
                _refresh_token_bg()
        if isinstance(e, urllib.error.HTTPError) and e.code == 429:
            _set_backoff()
        reason = _explain_fetch_error(e)
        return _fail_or_stale(reason)


def weekly_projection(s: UsageSnapshot,
                      now: datetime | None = None) -> dict | None:
    """Budget view of the 7-day window: at the current burn rate, when does
    the weekly quota run out (or how much will be used by reset)?

    Returns None when there's no usable data, or a dict:
      {"used": %, "elapsed_h": h, "projected_at_reset": %,
       "exhaust_at": datetime|None, "reliable": bool}
    """
    w = s.seven_day
    if w.utilization is None or w.resets_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    start = w.resets_at - timedelta(days=7)
    elapsed_h = (now - start).total_seconds() / 3600
    if elapsed_h <= 0:
        return None
    burn_per_h = w.utilization / elapsed_h
    projected = burn_per_h * 168
    exhaust_at = None
    if burn_per_h > 0:
        eta = start + timedelta(hours=100 / burn_per_h)
        if eta < w.resets_at:
            exhaust_at = eta
    return {
        "used": w.utilization,
        "elapsed_h": elapsed_h,
        "projected_at_reset": projected,
        "exhaust_at": exhaust_at,
        # Early in the window a few heavy hours wildly skew the rate.
        "reliable": elapsed_h >= 12,
    }


def format_snapshot(s: UsageSnapshot) -> str:
    """Human-readable multi-line summary in local time."""
    lines = []
    now_local = datetime.now().astimezone()
    offset = now_local.strftime("%z")
    offset = f"UTC{offset[:3]}:{offset[3:]}" if offset else ""
    lines.append(
        f"Quota as of {now_local:%Y-%m-%d %H:%M} {offset} (source: {s.source})"
    )
    for label, w in (("5-hour window", s.five_hour), ("7-day window ", s.seven_day)):
        if w.utilization is None:
            lines.append(f"  {label}: no data")
            continue
        state = "ACTIVE" if w.active else "idle"
        if w.exhausted:
            state = "EXHAUSTED"
        line = f"  {label}: {w.utilization:5.1f}% used [{state}]"
        secs = w.seconds_to_reset()
        if w.resets_at and secs is not None and secs > 0:
            local = w.resets_at.astimezone()
            h, m = divmod(int(secs // 60), 60)
            line += f"  resets {local:%a %H:%M} (in {h}h{m:02d}m)"
        lines.append(line)
    if not s.five_hour.active:
        lines.append("  note: no active 5h window - your next message starts one.")
    if "stale" in s.source or s.source == "statusline":
        if s.stale_reason:
            lines.append(f"  warning: {s.stale_reason}")
        else:
            try:
                if load_creds().expired:
                    lines.append(
                        "  warning: OAuth token expired, live data unavailable - "
                        "Sleep Well will auto-refresh, or run `claude auth login`."
                    )
            except (OSError, KeyError, ValueError):
                pass
    return "\n".join(lines)
