"""Host platform and per-user secret paths. Stdlib only. No secret values.

Windows reaches ``kraken`` through WSL. Linux and macOS call ``kraken``
on PATH. An existing repo ``.env``, ``hydra_users.db``, or
``hydra_auth_state.json`` stays in the repo. A new install (that file
absent) uses the per-user runtime directory:

- Windows: ``%APPDATA%\\Hydra``
- Linux and macOS: ``$XDG_CONFIG_HOME/hydra`` or ``~/.config/hydra``

This module never reads secret file contents, never moves them, and
never prints key material.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import socket
import sys
import time
from pathlib import Path
from typing import Mapping, MutableMapping, Optional


def _map_host(token: str) -> Optional[str]:
    name = (token or "").strip().lower()
    if name in ("win32", "windows", "cygwin"):
        return "windows"
    if name in ("darwin", "macos"):
        return "darwin"
    if name == "linux" or name.startswith("linux"):
        return "linux"
    return None


def host_name(sys_platform: Optional[str] = None) -> str:
    """``windows``, ``linux``, or ``darwin``.

    ``sys_platform`` is a ``sys.platform`` or ``platform.system()`` value.
    ``None`` reads this interpreter. No network and no operator guess.
    """
    if sys_platform is None:
        mapped = _map_host(sys.platform)
        if mapped:
            return mapped
        mapped = _map_host(platform.system())
        return mapped or "linux"
    return _map_host(sys_platform) or "linux"


def uses_wsl(host: Optional[str] = None) -> bool:
    """True only on Windows, where ``kraken`` is invoked through WSL."""
    return (host or host_name()) == "windows"


def launcher_name(host: Optional[str] = None) -> str:
    host = host or host_name()
    if host == "windows":
        return "start_hydra.bat"
    return "start_hydra.sh"


def platform_fact(host: Optional[str] = None) -> dict:
    """Boot fact for logs and the dashboard state. No secrets."""
    host = host or host_name()
    return {"host": host, "launcher": launcher_name(host)}


def platform_boot_line(host: Optional[str] = None) -> str:
    fact = platform_fact(host)
    return f"  [PLATFORM] {fact['host']} — launcher {fact['launcher']}"


def repo_root() -> Path:
    return Path(__file__).resolve().parent


def runtime_dir(
    host: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Per-user config directory outside the repo. Does not create it."""
    env = os.environ if environ is None else environ
    host = host or host_name()
    home_path = Path(home) if home is not None else Path.home()
    if host == "windows":
        base = (env.get("APPDATA") or "").strip()
        if not base:
            base = str(home_path / "AppData" / "Roaming")
        return Path(base) / "Hydra"
    xdg = (env.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg) / "hydra"
    return home_path / ".config" / "hydra"


def _root(repo: Optional[Path]) -> Path:
    return Path(repo) if repo is not None else repo_root()


def _override(env: Mapping[str, str], key: str) -> str:
    return (env.get(key) or "").strip()


def resolve_env_file(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    """Active ``.env`` path. Repo file wins when it exists. Else runtime."""
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_ENV_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / ".env"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / ".env"


def resolve_auth_db(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_AUTH_DB_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / "hydra_users.db"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / "hydra_users.db"


def resolve_auth_state(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_AUTH_STATE_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / "hydra_auth_state.json"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / "hydra_auth_state.json"


def apply_runtime_secret_env(
    environ: Optional[MutableMapping[str, str]] = None,
    repo: Optional[Path] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> None:
    """Point the three path vars at the active files when they are unset.

    Does not override an operator or test value. Does not read file
    contents and does not create directories.
    """
    env = os.environ if environ is None else environ
    if not _override(env, "HYDRA_ENV_PATH"):
        env["HYDRA_ENV_PATH"] = str(resolve_env_file(repo=repo, environ=env, host=host, home=home))
    if not _override(env, "HYDRA_AUTH_DB_PATH"):
        env["HYDRA_AUTH_DB_PATH"] = str(
            resolve_auth_db(repo=repo, environ=env, host=host, home=home)
        )
    if not _override(env, "HYDRA_AUTH_STATE_PATH"):
        env["HYDRA_AUTH_STATE_PATH"] = str(
            resolve_auth_state(repo=repo, environ=env, host=host, home=home)
        )


def load_dotenv_file(
    path: Optional[Path] = None,
    *,
    honor_no_dotenv: bool = False,
    environ: Optional[MutableMapping[str, str]] = None,
) -> None:
    """Load KEY=VALUE lines into the environment. Never logs values.

    Blank values and comments are skipped. A matching pair of quotes is
    stripped. An escaped newline in a quoted value becomes a real newline
    so a one-line PEM round-trips. Existing variables win. ``honor_no_dotenv`` is the
    companion gate (``HYDRA_NO_DOTENV=1``); the agent loader leaves it
    false so a test that only blocks the companion reload still sees the
    agent load.
    """
    env = os.environ if environ is None else environ
    if honor_no_dotenv and env.get("HYDRA_NO_DOTENV") == "1":
        return
    target = Path(path) if path is not None else resolve_env_file(environ=env)
    if not target.is_file():
        return
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if "\\n" in value:
            value = value.replace("\\n", "\n")
        key = key.strip()
        if value and key and key not in env:
            env[key] = value


# ─── Agent state-directory lock (advisory) ─────────────────────────────
#
# Live and paper agents in one checkout share a state directory: live
# writes the snapshot and journal in the repo root, paper (and demo, which
# persists nothing) under PAPER_STATE_DIR_NAME. Two writers on one
# directory break the one-resting-order-per-pair rule and the fill
# true-up. `hydra_agent.main` records itself in AGENT_LOCK_NAME there, and
# the dashboard's Settings launcher refuses to start a second agent on a
# held directory (H1, v2.35.1). The agent itself never refuses to boot on
# a lock: a wrong liveness answer must not keep the production watchdog
# down. v2.36's per-profile lock replaces this file.

AGENT_LOCK_NAME = "hydra_agent.lock"
PAPER_STATE_DIR_NAME = ".hydra-paper"
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_INVALID_PARAMETER = 87


# ─── Profiles (opt-in, v2.36 track) ───────────────────────────────────
#
# `hydra run --profile <account>/<mode>` points an agent at
# HYDRA_HOME/profiles/<account>/<mode>/ through HYDRA_STATE_DIR. The override
# applies only to the mode named in HYDRA_STATE_MODE, so a child process that
# inherits the environment in another mode never writes into it. Unset (the
# production launchers), every path is the legacy repo layout.

PROFILE_MODES = ("demo", "paper", "live")


def hydra_home(environ: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    env = os.environ if environ is None else environ
    value = _override(env, "HYDRA_HOME")
    return Path(value) if value else None


def profile_dir(account: str, mode: str, home: Path) -> Path:
    """HYDRA_HOME/profiles/<account>/<mode>. The caller validates both."""
    return Path(home) / "profiles" / account / mode


def state_dir_override(mode: str, environ: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """HYDRA_STATE_DIR when HYDRA_STATE_MODE names ``mode``, else None."""
    env = os.environ if environ is None else environ
    target = _override(env, "HYDRA_STATE_DIR")
    if target and _override(env, "HYDRA_STATE_MODE") == mode:
        return Path(target)
    return None


LEGACY_LIVE_FILES = ("hydra_session_snapshot.json", "hydra_order_journal.json")


def stranded_live_state(profile: Path, repo: Optional[Path] = None) -> list:
    """Legacy live files a NEW live profile would start without.

    Non-empty when ``profile`` has no snapshot yet and the repo root still
    holds live state: starting there would run flat on an account that may
    hold coins, with the breaker peak and the journal left behind.
    """
    if (Path(profile) / "hydra_session_snapshot.json").exists():
        return []
    if moved_state_target("live", repo=repo) is not None:
        return []
    root = _root(repo)
    return [name for name in LEGACY_LIVE_FILES if (root / name).exists()]


def agent_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """State directory a ``live`` or ``paper`` agent in THIS process writes.

    HYDRA_STATE_DIR when it names that mode, else the legacy layout. None
    for demo.
    """
    if mode in ("live", "paper"):
        override = state_dir_override(mode)
        if override is not None:
            return override
    return legacy_state_dir(mode, repo=repo)


STATE_MOVED_NAME = "hydra_state_moved.json"


def repo_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """Where ``mode``'s state sat in the repo layout (live: root, paper: .hydra-paper)."""
    root = _root(repo)
    if mode == "live":
        return root
    if mode == "paper":
        return root / PAPER_STATE_DIR_NAME
    return None


def moved_state_target(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """The profile `hydra migrate` moved ``mode``'s repo state to, or None.

    `hydra migrate` leaves STATE_MOVED_NAME where the state used to be, so a
    launcher still using the repo layout (start_hydra's watchdog) follows the
    state instead of starting flat beside an empty directory. A marker whose
    target is gone is ignored.
    """
    # Tests and the live harness build agents on the repo layout; following
    # an operator's marker would point them at real live state.
    if os.environ.get("HYDRA_IGNORE_STATE_MARKER") == "1":
        return None
    old = repo_state_dir(mode, repo=repo)
    if old is None:
        return None
    try:
        body = json.loads((old / STATE_MOVED_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or body.get("mode") != mode:
        return None
    target = body.get("to")
    if not isinstance(target, str) or not target:
        return None
    path = Path(target)
    return path if path.is_dir() else None


def legacy_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """The repo-layout state directory for ``mode``, ignoring HYDRA_STATE_DIR.

    Follows a `hydra migrate` marker when one is present.
    """
    moved = moved_state_target(mode, repo=repo)
    if moved is not None:
        return moved
    return repo_state_dir(mode, repo=repo)


def agent_lock_path(
    mode: str, repo: Optional[Path] = None, state_dir: Optional[Path] = None
) -> Optional[Path]:
    if state_dir is None:
        state_dir = agent_state_dir(mode, repo=repo)
    return None if state_dir is None else Path(state_dir) / AGENT_LOCK_NAME


def pid_alive(pid) -> bool:
    """True when ``pid`` names a running process. True when unsure.

    Never calls ``os.kill`` on Windows, where any signal other than the
    console events terminates the target.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if host_name() == "windows":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() != _WIN_ERROR_INVALID_PARAMETER
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == _WIN_STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # PermissionError: the process exists under another user.
        return True
    return True


def read_agent_lock(path: Optional[Path]) -> Optional[dict]:
    """The lock's JSON body, or None when absent or unreadable."""
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def agent_lock_holder(
    mode: str, repo: Optional[Path] = None, state_dir: Optional[Path] = None
) -> Optional[dict]:
    """The lock body when another live process holds ``mode``'s directory.

    A lock from this host whose PID is gone is stale and reads as free.
    A lock written on another host cannot be checked and reads as held.
    """
    body = read_agent_lock(agent_lock_path(mode, repo=repo, state_dir=state_dir))
    if not body:
        return None
    pid = body.get("pid")
    if pid == os.getpid():
        return None
    if body.get("host") == socket.gethostname() and not pid_alive(pid):
        return None
    return body


def write_agent_lock(
    mode: str,
    info: Optional[Mapping[str, object]] = None,
    repo: Optional[Path] = None,
) -> Optional[Path]:
    """Record this process in ``mode``'s lock. Returns the path, or None."""
    path = agent_lock_path(mode, repo=repo)
    if path is None:
        return None
    body = {"pid": os.getpid(), "host": socket.gethostname(), "mode": mode}
    body["started_at"] = time.time()
    if info:
        body.update({k: v for k, v in info.items() if k not in body})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return None
    return path


def release_agent_lock(mode: str, repo: Optional[Path] = None) -> None:
    """Remove ``mode``'s lock only when this process wrote it."""
    path = agent_lock_path(mode, repo=repo)
    body = read_agent_lock(path)
    if not body or body.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


def export_lines(style: str, repo: Optional[Path] = None) -> str:
    """Shell assignments for the three paths. Paths only, never values."""
    specs = (
        ("HYDRA_ENV_PATH", resolve_env_file(repo=repo)),
        ("HYDRA_AUTH_DB_PATH", resolve_auth_db(repo=repo)),
        ("HYDRA_AUTH_STATE_PATH", resolve_auth_state(repo=repo)),
    )
    lines = []
    for key, path in specs:
        text = str(path)
        if "\n" in text or "\r" in text:
            continue
        if style == "sh":
            lines.append(f"export {key}={shlex.quote(text)}")
            continue
        if any(ch in text for ch in '%"&|<>^'):
            continue
        lines.append(f"{key}={text}")
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydra_platform",
        description="Print Hydra secret-path assignments. Never prints values.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--export-sh", action="store_true", help="bash export lines for the three paths"
    )
    group.add_argument(
        "--export-cmd", action="store_true", help="cmd KEY=VALUE lines for the three paths"
    )
    args = parser.parse_args(argv)
    sys.stdout.write(export_lines("sh" if args.export_sh else "cmd"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
