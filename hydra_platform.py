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
import os
import platform
import shlex
import sys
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
