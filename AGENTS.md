# AGENTS.md

## Cursor Cloud specific instructions

**Product:** "Sleep Well" (CLI/package/data dir still named `nightshift`) — a quota-aware
automation tool for Claude Code subscriptions. It is a single Python package, **not** a
monorepo. There is no backend server, database, or Docker stack; all state lives under
`~/.nightshift/` (override with `NIGHTSHIFT_HOME`).

**Runtime:** Python 3.10+ (VM has 3.12). Core package is **zero-dependency** (stdlib only).
The startup update script runs `pip install -e .` (editable/dev install). See `README.md`
and `pyproject.toml` for the canonical command list.

### Running the app
- Use `python -m nightshift <cmd>` (works regardless of PATH). The `nightshift` console
  script is installed to `~/.local/bin`, which is not on PATH by default.
- Cross-platform core commands work here: `config`, `add`, `queue`, `remove`, `sessions`,
  `learn`. The "bedtime queue" workflow (`add` → `queue` → `remove`) needs no network or
  Claude login and is the reliable way to exercise core functionality on Linux.
- Commands that hit Anthropic's usage API or spawn the `claude` CLI (`status`, `warmup`,
  `run`, `resume`, `watch`) require a real Claude Code login at
  `~/.claude/.credentials.json` plus network + a Pro/Max subscription. Without it, `status`
  raises `FileNotFoundError` on the missing credentials file (expected).

### Known platform limitations on this Linux VM (do NOT "fix" as bugs)
- **Windows-first tool.** Scheduling (`schedule`/`unschedule`) and the schedule section of
  the web panel shell out to `powershell`, which does not exist on Linux. This makes the
  web panel's `/api/state` endpoint 500/reset even though the panel HTML (`GET /`) serves
  fine (`nightshift tray`, `http://127.0.0.1:8377`).
- **Tray extras (`pip install -e '.[tray]'`)** pull in `pystray`, which imports GTK at
  module load and crashes on this headless VM (`Namespace Gtk not available`). Do NOT add
  tray extras to the update script. The web panel is designed to work without them.

### Tests
- `python -m unittest discover -s tests` (see `README.md`).
- 65/67 pass. Two pre-existing failures are unrelated to environment setup:
  - `test_quota.TestFetchUsageForceRaises.test_force_raises_on_network_error` — a test
    isolation bug: the preceding 429 test leaves a rate-limit backoff state that leaks into
    this test. Passes when run in isolation.
  - `test_resume.TestResolveLaunchCwd.test_climbs_to_project_root_when_recorded_is_subdir`
    — asserts Windows path resolution (`C:\proj\root`) that only holds on Windows.

### Lint / build
- No linter/formatter is configured (no ruff/flake8/black/mypy/pre-commit).
- Build: `python -m build` produces the sdist + wheel; `pip install -e .` is the dev install.
