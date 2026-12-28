"""`hydra` command: setup checks and launch wrappers (audit section 9, v2.36.0).

Subcommands:

    hydra doctor [--for demo|paper|live] [--json]
        One screen of what this machine has and lacks: Python, packages,
        Node and the dashboard build, kraken-cli against the pin, the
        secret files in use and their permissions, accounts, agent locks,
        ports, and which AI provider keys are present. Read-only: it never
        creates the users DB or the auth state file, never contacts an
        exchange, and never prints a secret (presence and permissions only).
        Exits 1 when anything the chosen mode needs is missing.

    hydra run --profile <account>/<mode> [--home DIR] [--resume] [--yes] [-- agent args]
        Starts `hydra_agent.py` for one account in one mode with its state in
        HYDRA_HOME/profiles/<account>/<mode>/ (opt-in; the production
        launchers keep the repo layout). Live asks for the typed word LIVE
        unless --yes, refuses a profile another agent holds, and refuses an
        empty live profile while live state still sits in the repo root,
        because starting flat on an account that holds coins loses track of
        them. Demo needs no home: it saves nothing.

    hydra migrate --account <name> [--home DIR] [--apply]
        Moves the repo layout's live state (repo root) and paper state
        (.hydra-paper/) into HYDRA_HOME/profiles/<name>/{live,paper}/. Dry run
        unless --apply. Refuses while any agent runs (Operating Rule 2: locks
        and :8765), refuses a target profile that already has a snapshot,
        and checks each snapshot's paper flag against its target. With
        --apply it backs everything up to HYDRA_HOME/backup/<time>/, copies,
        verifies, and only then deletes the originals, leaving a
        hydra_state_moved.json marker so repo-layout launchers (start_hydra)
        follow the state instead of starting flat. The users DB, auth state
        and hydra_history.sqlite (shared public OHLC) stay where they are,
        and nothing is re-encrypted.

    hydra shortcuts [--apply]
        Checks that Hydra Trader points at this checkout and that no Hydra
        shortcut still points at another install. Windows writes a desktop
        .lnk and a Start Menu shortcut (favicon.ico). Linux writes a
        Freedesktop entry on the desktop and in the applications directory
        (favicon.png, Terminal=true). macOS writes ~/Applications/Hydra
        Trader.app and the same bundle on the desktop. --apply removes the
        old shortcuts, writes these over, and checks again. It does not
        delete a source tree. A machine with no Desktop folder still gets
        the menu entry.

    hydra setup [--no-npm]
        Idempotent first-run steps: installs the dashboard's npm packages
        when Node is present and they are missing, creates HYDRA_HOME when
        it is set, prints how to get kraken-cli when it is missing (it never
        downloads or runs a binary itself), then runs doctor. The account,
        the Kraken key and AI keys are set in the dashboard's first-run
        screen and Settings.

Run it as `python hydra_cli.py doctor`, or `hydra doctor` after
`pip install -e .`. Stdlib only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

import hydra_platform

MIN_PYTHON = (3, 11)
REQUIRED_PACKAGES = ("jwt", "passlib", "bcrypt", "cryptography", "websockets", "yaml")
AI_KEYS = (("Anthropic", "ANTHROPIC_API_KEY"), ("xAI", "XAI_API_KEY"))
PORTS = (8765, 3000)

OK, WARN, FAIL = "ok", "warn", "fail"


class Report:
    def __init__(self) -> None:
        self.rows: List[Dict[str, str]] = []

    def add(self, status: str, area: str, text: str) -> None:
        self.rows.append({"status": status, "area": area, "text": text})

    @property
    def failed(self) -> bool:
        return any(r["status"] == FAIL for r in self.rows)


def _run(cmd: List[str], timeout: float = 10.0) -> Optional[str]:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return (out.stdout or out.stderr or "").strip()


def check_python(rep: Report) -> None:
    v = sys.version_info
    text = f"Python {v.major}.{v.minor}.{v.micro} ({sys.executable})"
    rep.add(OK if (v.major, v.minor) >= MIN_PYTHON else FAIL, "python", text)
    missing = [m for m in REQUIRED_PACKAGES if importlib.util.find_spec(m) is None]
    if missing:
        rep.add(
            FAIL,
            "python",
            "missing packages: " + ", ".join(missing) + " (pip install -r requirements.txt)",
        )
    else:
        rep.add(OK, "python", "requirements.txt packages import")


def check_dashboard(rep: Report, repo: Path) -> None:
    node = _run(["node", "--version"])
    if not node:
        rep.add(WARN, "dashboard", "Node.js not found; the dashboard needs Node 20.19+")
    else:
        rep.add(OK, "dashboard", f"Node {node}")
    dash = repo / "dashboard"
    if not (dash / "node_modules").is_dir():
        rep.add(WARN, "dashboard", "dashboard/node_modules missing (cd dashboard && npm ci)")
    else:
        rep.add(OK, "dashboard", "dashboard dependencies installed")


def check_kraken_cli(rep: Report, needed: bool) -> None:
    from hydra_kraken_cli import KRAKEN_CLI_PINNED, WSL_DISTRO, KrakenCLI

    if hydra_platform.uses_wsl():
        if shutil.which("wsl") is None:
            rep.add(
                FAIL if needed else WARN,
                "kraken-cli",
                "WSL is not installed (wsl --install, then reboot)",
            )
            return
        where = f"WSL distro '{WSL_DISTRO}'"
    else:
        where = "PATH"
    ran, out = KrakenCLI._version_output(timeout=15)
    if not ran:
        rep.add(
            FAIL if needed else WARN,
            "kraken-cli",
            f"not found on {where}; paper and live need v{KRAKEN_CLI_PINNED}",
        )
        return
    m = re.search(r"\d+\.\d+\.\d+", out)
    found = m.group(0) if m else "unparsed"
    if found == KRAKEN_CLI_PINNED:
        rep.add(OK, "kraken-cli", f"v{found} on {where} (the pin)")
    else:
        rep.add(
            WARN, "kraken-cli", f"v{found} on {where}; Hydra is tested against v{KRAKEN_CLI_PINNED}"
        )


def _mode_of(path: Path) -> Optional[int]:
    try:
        return path.stat().st_mode & 0o777
    except OSError:
        return None


def check_secrets(rep: Report, repo: Path) -> Optional[Path]:
    """Report which secret files are in use. Returns the users DB path.

    Uses the active profile (an existing file wins over a path that names
    nothing). Does not create those files.
    """
    specs = (
        ("env file", hydra_platform.active_secret_path("env", repo=repo)),
        ("users DB", hydra_platform.active_secret_path("db", repo=repo)),
        ("auth state", hydra_platform.active_secret_path("state", repo=repo)),
    )
    db_path = None
    for label, path in specs:
        if label == "users DB":
            db_path = path
        in_repo = path.exists() and repo.resolve() in path.resolve().parents
        where = "in the repo" if in_repo else "outside the repo"
        if not path.exists():
            rep.add(OK, "secrets", f"{label}: {path} (not created yet)")
            continue
        mode = _mode_of(path)
        if os.name != "nt" and mode is not None and mode & 0o077 and label != "env file":
            rep.add(WARN, "secrets", f"{label}: {path} is mode {mode:o}; run chmod 600 on it")
        else:
            rep.add(OK, "secrets", f"{label}: {path} ({where})")
    return db_path


def check_encryption_key(rep: Report, repo: Path) -> None:
    """Is the Fernet key usable? Reads the state file; never writes it."""
    value = os.environ.get("HYDRA_ENCRYPTION_KEY")
    source = "HYDRA_ENCRYPTION_KEY"
    if not value:
        state = hydra_platform.active_secret_path("state", repo=repo)
        if not state.exists():
            rep.add(OK, "secrets", "encryption key: created on first sign-in")
            return
        try:
            value = json.loads(state.read_text(encoding="utf-8")).get("encryption_key")
        except (OSError, ValueError, AttributeError):
            value = None
        source = "auth state file"
    if not value:
        rep.add(WARN, "secrets", f"encryption key: none in the {source}; saved keys cannot be read")
        return
    try:
        from cryptography.fernet import Fernet

        Fernet(value.encode() if isinstance(value, str) else value)
    except Exception:
        rep.add(FAIL, "secrets", f"encryption key in the {source} is not a valid Fernet key")
        return
    rep.add(OK, "secrets", f"encryption key: usable ({source})")


def check_accounts(rep: Report, db_path: Optional[Path], mode: str) -> None:
    if db_path is None or not db_path.exists():
        rep.add(WARN, "accounts", "no users DB yet; the first dashboard visit sets up the account")
        return
    try:
        # as_uri() keeps mode=ro on Windows. A raw file:C:\\... URI can
        # miss the read-only flag and create a second database.
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            rows = conn.execute("SELECT username, role, setup_confirmed FROM users").fetchall()
            keys = conn.execute(
                "SELECT COUNT(*) FROM api_keys WHERE exchange = 'kraken'"
            ).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as e:
        rep.add(FAIL, "accounts", f"users DB unreadable: {type(e).__name__}")
        return
    confirmed = [r for r in rows if int(r[2] or 0) == 1]
    admins = [r for r in confirmed if r[1] == "admin"]
    if not confirmed:
        rep.add(WARN, "accounts", "local setup is still pending")
    else:
        rep.add(OK, "accounts", f"{len(confirmed)} account(s), {len(admins)} admin(s)")
    lowered: Dict[str, int] = {}
    for r in rows:
        lowered[r[0].lower()] = lowered.get(r[0].lower(), 0) + 1
    dupes = sorted(k for k, n in lowered.items() if n > 1)
    if dupes:
        rep.add(WARN, "accounts", "names that differ only by case: " + ", ".join(dupes))
    if mode == "live":
        env_key = bool(os.environ.get("KRAKEN_API_KEY"))
        if keys or env_key:
            rep.add(OK, "accounts", "a Kraken key is saved or in the environment")
        else:
            rep.add(FAIL, "accounts", "live needs a Kraken spot key (Settings, or KRAKEN_API_KEY)")


def check_locks(rep: Report) -> None:
    for mode in ("live", "paper"):
        holder = hydra_platform.agent_lock_holder(mode)
        if holder:
            rep.add(
                OK,
                "agents",
                f"{mode} agent running: PID {holder.get('pid')}, port {holder.get('ws_port')}",
            )
        else:
            rep.add(OK, "agents", f"no {mode} agent holds its state directory")


def _port_in_use(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def check_ports(rep: Report) -> None:
    for port in PORTS:
        if _port_in_use(port):
            label = "agent WS" if port == 8765 else "dashboard dev server"
            rep.add(
                OK, "ports", f":{port} in use ({label} is running, or another process holds it)"
            )
        else:
            rep.add(OK, "ports", f":{port} free")


def check_ai(rep: Report, repo: Path) -> None:
    env_file = hydra_platform.active_secret_path("env", repo=repo)
    from_file = set()
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                name, sep, value = line.partition("=")
                if sep and value.strip() and not name.strip().startswith("#"):
                    from_file.add(name.strip())
        except (OSError, UnicodeDecodeError):
            pass
    connected = []
    for label, key in AI_KEYS:
        if os.environ.get(key) or key in from_file:
            connected.append(label)
    if connected:
        rep.add(OK, "ai", "provider keys present: " + ", ".join(connected))
    else:
        rep.add(
            OK,
            "ai",
            "no AI provider key: guardrails run rules-only and companions cannot answer",
        )


def doctor(mode: str = "demo", repo: Optional[Path] = None) -> Report:
    repo = Path(repo) if repo is not None else hydra_platform.repo_root()
    rep = Report()
    check_python(rep)
    check_dashboard(rep, repo)
    check_kraken_cli(rep, needed=mode in ("paper", "live"))
    db_path = check_secrets(rep, repo)
    check_encryption_key(rep, repo)
    check_accounts(rep, db_path, mode)
    check_locks(rep)
    check_ports(rep)
    check_ai(rep, repo)
    check_shortcuts(rep, repo)
    return rep


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _shortcut_script() -> Path:
    return hydra_platform.repo_root() / "create_shortcut.ps1"


def _run_shortcut_ps(args: List[str]) -> subprocess.CompletedProcess:
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(_shortcut_script()),
        *args,
    ]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=_NO_WINDOW,
    )


def read_shortcuts() -> dict:
    """{'desktop': str, 'shortcuts': [entry, ...]}. Windows only."""
    import tempfile

    handle = tempfile.NamedTemporaryFile(prefix="hydra_shortcuts_", suffix=".json", delete=False)
    handle.close()
    out_path = Path(handle.name)
    try:
        proc = _run_shortcut_ps(["-Mode", "dump", "-OutFile", str(out_path)])
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(detail or f"shortcut dump exited {proc.returncode}")
        payload = json.loads(out_path.read_text(encoding="utf-8-sig"))
    finally:
        out_path.unlink(missing_ok=True)
    shortcuts = payload.get("shortcuts") or []
    if isinstance(shortcuts, dict):
        shortcuts = [shortcuts]
    seen = set()
    unique = []
    for entry in shortcuts:
        key = os.path.normcase(str(entry.get("path") or ""))
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    payload["shortcuts"] = unique
    return payload


def _apply_shortcut_change(kind: str, entry: dict) -> None:
    link = Path(str(entry.get("path") or ""))
    if link.suffix.lower() != ".lnk":
        raise RuntimeError(f"refusing to {kind} a non-shortcut: {link}")
    if kind == "remove":
        proc = _run_shortcut_ps(["-Mode", "remove", "-LinkPath", str(link)])
    else:
        proc = _run_shortcut_ps(
            [
                "-Mode",
                "write",
                "-LinkPath",
                str(link),
                "-TargetPath",
                str(entry["target"]),
                "-WorkingDirectory",
                str(entry["workdir"]),
                "-IconLocation",
                str(entry["icon"]),
                "-Description",
                str(entry.get("description") or hydra_platform.DESKTOP_SHORTCUT_DESCRIPTION),
            ]
        )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail or f"shortcut {kind} exited {proc.returncode}")


def probe_installed_python(repo: Path) -> List[str]:
    """The venv interpreter must be the one the launchers will run."""
    py = hydra_platform.venv_python(repo)
    if not py.is_file():
        return [f"installed python missing: {py}"]
    code = (
        "import importlib.metadata as m, sys\n"
        "print(sys.executable)\n"
        "print(m.version('hydra-agent'))\n"
    )
    proc = subprocess.run(
        [str(py), "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(repo),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit {proc.returncode}"
        return [f"installed python could not import hydra-agent: {tail}"]
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if len(lines) < 2:
        return ["installed python did not report its path and package version"]
    if Path(lines[0]).resolve() != py.resolve():
        return [f"installed python ran {lines[0]}, expected {py}"]
    return [f"python {py} (hydra-agent {lines[1]})"]


def _dedupe_shortcuts(entries: list) -> list:
    seen = set()
    unique = []
    for entry in entries:
        key = hydra_platform.shortcut_identity(entry.get("path") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique


def _posix_program_dirs(host: str, desktop: Optional[Path]) -> List[Path]:
    dirs: List[Path] = []
    if desktop is not None and desktop.is_dir():
        dirs.append(desktop)
    menu_parent = hydra_platform.menu_program_path(host).parent
    if menu_parent.is_dir():
        dirs.append(menu_parent)
    if host == "linux":
        autostart = Path.home() / ".config" / "autostart"
        if autostart.is_dir():
            dirs.append(autostart)
    return dirs


def _list_posix_programs(directory: Path) -> List[Path]:
    found: List[Path] = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return found
    for child in children:
        if child.name.startswith("."):
            continue
        kind = hydra_platform.program_kind(child)
        if kind == "desktop" or (kind in {"app", "command"} and "hydra" in child.name.lower()):
            found.append(child)
            continue
        if not child.is_dir() or kind == "app":
            continue
        try:
            nested = list(child.iterdir())
        except OSError:
            continue
        for grandchild in nested:
            gkind = hydra_platform.program_kind(grandchild)
            named = "hydra" in grandchild.name.lower()
            if gkind == "desktop" or (gkind in {"app", "command"} and named):
                found.append(grandchild)
    return found


def discover_programs() -> dict:
    """{'desktop': Path|None, 'menu': Path, 'found': [entry, ...]} for this host."""
    host = hydra_platform.host_name()
    if host == "windows":
        payload = read_shortcuts()
        desktop = Path(payload["desktop"]) if payload.get("desktop") else None
        if desktop is not None and not desktop.is_dir():
            desktop = None
        found = payload["shortcuts"]
    else:
        desktop = hydra_platform.desktop_dir(host)
        found = []
        for directory in _posix_program_dirs(host, desktop):
            for path in _list_posix_programs(directory):
                try:
                    found.append(hydra_platform.load_program(path))
                except (OSError, UnicodeDecodeError, ValueError):
                    found.append(
                        {
                            "path": str(path),
                            "name": path.name,
                            "target": "",
                            "workdir": "",
                            "icon": "",
                            "description": "",
                        }
                    )
    return {
        "desktop": desktop,
        "menu": hydra_platform.menu_program_path(host),
        "found": _dedupe_shortcuts(found),
    }


def _write_program(entry: dict) -> None:
    kind = hydra_platform.program_kind(entry["path"])
    if kind == "lnk":
        _apply_shortcut_change("write", entry)
        return
    hydra_platform.save_program(entry)


def _remove_program(path: str, allowed: dict, host: Optional[str] = None) -> None:
    ident = hydra_platform.shortcut_identity(path)
    entry = allowed.get(ident)
    if entry is None:
        raise RuntimeError(f"refusing to delete a shortcut the scan did not see: {path}")
    if not hydra_platform.is_hydra_launcher_shortcut(entry, host):
        raise RuntimeError(f"refusing to delete non-Hydra shortcut {path}")
    target = Path(path)
    if target.is_symlink():
        target.unlink()
        return
    if target.is_dir():
        if target.suffix.lower() != ".app" or not hydra_platform.is_hydra_mac_app(target):
            raise RuntimeError(f"refusing to delete directory {path}")
        shutil.rmtree(target)
        return
    if target.suffix.lower() not in {".lnk", ".desktop", ".command"}:
        raise RuntimeError(f"refusing to delete {path}")
    if target.exists():
        target.unlink()


def _launcher_marker_problems(repo: Path) -> List[str]:
    problems = []
    expected = (
        ("start_hydra.bat", ".venv\\Scripts\\python.exe"),
        ("start_hydra.sh", ".venv/bin/python"),
    )
    for name, marker in expected:
        text = (repo / name).read_text(encoding="utf-8")
        if marker not in text:
            problems.append(f"{name} does not run the installed .venv python")
    return problems


def refresh_shortcuts(repo: Path, apply: bool) -> tuple:
    """(log lines, problems). apply rewrites shortcuts, then both paths re-read them."""
    repo = Path(repo).resolve()
    host = hydra_platform.host_name()
    discovered = discover_programs()
    desktop = discovered["desktop"]
    menu = discovered["menu"]
    found = discovered["found"]
    log: List[str] = []
    if apply:
        plan = hydra_platform.plan_shortcut_refresh(found, repo, desktop, host=host, also=[menu])
        allowed = {hydra_platform.shortcut_identity(entry.get("path")): entry for entry in found}
        for path in plan["remove"]:
            _remove_program(path, allowed, host=host)
            log.append(f"shortcuts: removed {path}")
        log.append(f"shortcuts: removed {len(plan['remove'])} old shortcut(s)")
        for entry in plan["write"]:
            _write_program(entry)
            log.append(f"shortcuts: wrote {entry['path']}")
            log.append(f"  target  {entry['target']}")
            log.append(f"  icon    {entry['icon']}")
        discovered = discover_programs()
        found = discovered["found"]
        desktop = discovered["desktop"]
    problems = hydra_platform.shortcut_problems(found, repo, desktop, host=host, required=[menu])
    probe = probe_installed_python(repo)
    if probe and probe[0].startswith("python "):
        log.extend(probe)
    else:
        problems.extend(probe)
    problems.extend(_launcher_marker_problems(repo))
    return log, problems


def check_shortcuts(rep: Report, repo: Path) -> None:
    try:
        _log, problems = refresh_shortcuts(repo, apply=False)
    except (OSError, RuntimeError, json.JSONDecodeError, subprocess.SubprocessError) as e:
        rep.add(FAIL, "shortcut", f"could not read desktop shortcuts ({type(e).__name__})")
        return
    if problems:
        for problem in problems:
            rep.add(FAIL, "shortcut", problem)
        return
    rep.add(OK, "shortcut", "Hydra Trader points at this install")


def shortcuts_command(apply: bool, repo: Optional[Path] = None) -> int:
    repo = Path(repo) if repo is not None else hydra_platform.repo_root()
    try:
        log, problems = refresh_shortcuts(repo, apply=apply)
    except (OSError, RuntimeError, json.JSONDecodeError, subprocess.SubprocessError) as e:
        print(f"shortcuts: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    for line in log:
        print(line)
    for problem in problems:
        print(f"  FAIL  {problem}")
    if problems:
        print("result: old shortcut or install check failed")
        return 1
    print("result: desktop shortcut matches this install")
    return 0


LIVE_CONFIRM_PHRASE = "LIVE"


class RunError(Exception):
    """A refusal with the message to print."""


def parse_profile(text: str):
    """`account/mode` -> (account, mode). Raises RunError on a bad value."""
    from hydra_auth import USERNAME_RULE, username_ok

    account, sep, mode = (text or "").partition("/")
    if not sep or mode not in hydra_platform.PROFILE_MODES:
        raise RunError("Use --profile <account>/<demo|paper|live>, e.g. --profile jon/paper")
    if not username_ok(account):
        raise RunError(f"Profile account: {USERNAME_RULE}.")
    return account, mode


def plan_run(
    profile: str,
    home: Optional[str] = None,
    resume: bool = False,
    extra: Optional[List[str]] = None,
    repo: Optional[Path] = None,
):
    """(argv, env, state_dir) for `hydra run`, or RunError. Starts nothing."""
    repo = Path(repo) if repo is not None else hydra_platform.repo_root()
    account, mode = parse_profile(profile)
    home_path = Path(home) if home else hydra_platform.hydra_home()
    env = {k: v for k, v in os.environ.items() if k not in ("HYDRA_STATE_DIR", "HYDRA_STATE_MODE")}
    state_dir: Optional[Path] = None
    if mode != "demo":
        if home_path is None:
            raise RunError(
                f"A {mode} profile keeps state under HYDRA_HOME. Set HYDRA_HOME or pass --home."
            )
        state_dir = hydra_platform.profile_dir(account, mode, home_path)
        holder = hydra_platform.agent_lock_holder(mode, state_dir=state_dir)
        if holder:
            raise RunError(
                f"{account}/{mode} is already running (PID {holder.get('pid')}). Stop it first."
            )
        if mode == "live":
            legacy = hydra_platform.stranded_live_state(state_dir, repo=repo)
            if legacy:
                raise RunError(
                    "Live state is still in the repo root ("
                    + ", ".join(legacy)
                    + "). Starting this empty profile would run flat on an account that may "
                    f"hold coins. Stop the agent and run `hydra migrate --account {account} "
                    "--apply` first, or keep using start_hydra."
                )
        env["HYDRA_STATE_DIR"] = str(state_dir)
        env["HYDRA_STATE_MODE"] = mode
        env["HYDRA_HOME"] = str(home_path)
    argv = [sys.executable, str(repo / "hydra_agent.py"), "--user", account]
    if mode == "paper":
        argv.append("--paper")
    elif mode == "demo":
        argv.append("--demo")
    if resume and mode != "demo":
        argv.append("--resume")
    argv.extend(extra or [])
    return argv, env, state_dir


def run(args) -> int:
    try:
        argv, env, state_dir = plan_run(args.profile, args.home, args.resume, args.agent_args)
    except RunError as e:
        print(f"hydra run: {e}", file=sys.stderr)
        return 2
    _account, mode = parse_profile(args.profile)
    if mode == "live" and not args.yes:
        print(f"LIVE: {args.profile} places REAL limit orders on Kraken.")
        try:
            typed = input(f"Type {LIVE_CONFIRM_PHRASE} to continue: ").strip()
        except EOFError:
            typed = ""
        if typed != LIVE_CONFIRM_PHRASE:
            print("hydra run: not confirmed; nothing started.", file=sys.stderr)
            return 2
    if state_dir is not None:
        state_dir.mkdir(parents=True, exist_ok=True)
        print(f"hydra run: {args.profile} state in {state_dir}")
    proc = subprocess.Popen(argv, env=env, cwd=str(Path(argv[1]).parent))
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            # The agent got the same Ctrl+C and is saving its state.
            # subprocess.call would kill it a quarter second in.
            pass


MIGRATE_LIVE_PATTERNS = (
    "hydra_session_snapshot.json",
    "hydra_order_journal.json",
    "hydra_order_journal_backfill.json",
    "hydra_order_journal.json.backup-*",
    "hydra_preferences.json",
    "hydra_params_*.json",
    "hydra_orders_*.json",
    "competition_results_*.json",
)
_MIGRATE_SKIP_SUFFIXES = (".tmp", ".harness_stash")


def _migrate_sources(mode: str, repo: Path) -> List[Path]:
    old = hydra_platform.repo_state_dir(mode, repo=repo)
    if old is None or not old.is_dir():
        return []
    if mode == "live":
        found = set()
        for pattern in MIGRATE_LIVE_PATTERNS:
            found.update(p for p in old.glob(pattern) if p.is_file())
    else:
        found = {p for p in old.iterdir() if p.is_file()}
    skip = {hydra_platform.AGENT_LOCK_NAME, hydra_platform.STATE_MOVED_NAME}
    return sorted(
        p for p in found if p.name not in skip and not p.name.endswith(_MIGRATE_SKIP_SUFFIXES)
    )


def _snapshot_problem(path: Path, mode: str) -> Optional[str]:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"{path.name} does not parse ({type(e).__name__})"
    if not isinstance(body, dict):
        return f"{path.name} is not a snapshot object"
    flag = body.get("paper")
    if flag is not None and bool(flag) != (mode == "paper"):
        return f"{path.name} says paper={flag} but is moving to the {mode} profile"
    return None


def plan_migrate(account: str, home: Optional[str] = None, repo: Optional[Path] = None) -> dict:
    """{mode: {"target", "files": [(src, size)], "note"}} or RunError. Moves nothing."""
    from hydra_auth import USERNAME_RULE, username_ok

    repo = Path(repo) if repo is not None else hydra_platform.repo_root()
    if not username_ok(account):
        raise RunError(f"--account: {USERNAME_RULE}.")
    home_path = Path(home) if home else hydra_platform.hydra_home()
    if home_path is None:
        raise RunError("Set HYDRA_HOME or pass --home: profiles live there.")
    if _port_in_use(8765):
        raise RunError("Something answers on :8765. Stop the agent first (Operating Rule 2).")
    plan: dict = {}
    for mode in ("live", "paper"):
        target = hydra_platform.profile_dir(account, mode, home_path)
        entry = {"target": target, "files": [], "note": ""}
        plan[mode] = entry
        moved = hydra_platform.moved_state_target(mode, repo=repo)
        if moved is not None:
            entry["note"] = f"already moved to {moved}"
            continue
        old = hydra_platform.repo_state_dir(mode, repo=repo)
        holder = hydra_platform.agent_lock_holder(mode, state_dir=old)
        if holder:
            raise RunError(
                f"A {mode} agent (PID {holder.get('pid')}) holds {old}. Stop it first "
                "(Operating Rule 2)."
            )
        files = _migrate_sources(mode, repo)
        if not files:
            entry["note"] = "nothing to move"
            continue
        if (target / "hydra_session_snapshot.json").exists():
            raise RunError(f"{target} already has a snapshot; refusing to overwrite it.")
        snap = next((p for p in files if p.name == "hydra_session_snapshot.json"), None)
        if snap is not None:
            problem = _snapshot_problem(snap, mode)
            if problem:
                raise RunError(problem)
        entry["files"] = [(p, p.stat().st_size) for p in files]
    return plan


def _verify_copy(src: Path, dst: Path) -> bool:
    try:
        if src.stat().st_size != dst.stat().st_size:
            return False
        if dst.suffix == ".json":
            json.loads(dst.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return True


def apply_migrate(plan: dict, account: str, home: Path, repo: Optional[Path] = None) -> List[str]:
    """Back up, copy, verify, delete originals, leave markers. Returns log lines."""
    import time as _time

    repo = Path(repo) if repo is not None else hydra_platform.repo_root()
    stamp = _time.strftime("%Y%m%dT%H%M%S")
    log: List[str] = []
    for mode, entry in plan.items():
        files = entry["files"]
        if not files:
            continue
        target: Path = entry["target"]
        backup = Path(home) / "backup" / stamp / mode
        backup.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        for src, _size in files:
            shutil.copy2(src, backup / src.name)
        copied = []
        for src, _size in files:
            dst = target / src.name
            shutil.copy2(src, dst)
            if not _verify_copy(src, dst):
                raise RunError(
                    f"copy of {src.name} did not verify; originals kept, backup in {backup}"
                )
            copied.append(src)
        # Marker first, then delete: a crash in between leaves both copies and
        # a marker pointing at the verified one.
        old = hydra_platform.repo_state_dir(mode, repo=repo)
        marker = {
            "mode": mode,
            "to": str(target.resolve()),
            "account": account,
            "moved_at": _time.time(),
            "files": [p.name for p in copied],
            "backup": str(backup.resolve()),
        }
        (old / hydra_platform.STATE_MOVED_NAME).write_text(json.dumps(marker), encoding="utf-8")
        for src in copied:
            src.unlink()
        log.append(f"{mode}: moved {len(copied)} file(s) to {target} (backup {backup})")
    return log


def migrate(args) -> int:
    try:
        plan = plan_migrate(args.account, args.home)
    except RunError as e:
        print(f"hydra migrate: {e}", file=sys.stderr)
        return 2
    for mode, entry in plan.items():
        if not entry["files"]:
            print(f"{mode}: {entry['note']}")
            continue
        total = sum(size for _p, size in entry["files"])
        print(f"{mode}: {len(entry['files'])} file(s), {total:,} bytes -> {entry['target']}")
        for p, size in entry["files"]:
            print(f"    {p.name}  ({size:,} bytes)")
    if not any(entry["files"] for entry in plan.values()):
        return 0
    if not args.apply:
        print("dry run: nothing moved. Re-run with --apply to move it.")
        return 0
    home = Path(args.home) if args.home else hydra_platform.hydra_home()
    try:
        for line in apply_migrate(plan, args.account, home):
            print(line)
    except (RunError, OSError) as e:
        print(f"hydra migrate: {e}", file=sys.stderr)
        return 1
    print(
        "done. start_hydra follows the marker; or run "
        f"`hydra run --profile {args.account}/live --resume`."
    )
    return 0


KRAKEN_CLI_HINT_POSIX = (
    "kraken-cli is not installed. Paper and live need v{pin}: see "
    "https://github.com/krakenfx/kraken-cli/releases (put `kraken` on PATH). "
    "Demo works without it."
)
KRAKEN_CLI_HINT_WSL = (
    "kraken-cli is not in WSL distro '{distro}'. Install WSL if needed "
    "(`wsl --install`, admin, then reboot), then install kraken-cli v{pin} inside "
    "that distro. Demo works without it."
)


def setup(args) -> int:
    from hydra_kraken_cli import KRAKEN_CLI_PINNED, WSL_DISTRO, KrakenCLI

    repo = hydra_platform.repo_root()
    dash = repo / "dashboard"
    npm = shutil.which("npm")
    if args.no_npm:
        print("setup: dashboard packages skipped (--no-npm)")
    elif (dash / "node_modules").is_dir():
        print("setup: dashboard packages already installed")
    elif npm is None:
        print("setup: Node.js/npm not found; install Node 20.19+ for the dashboard")
    else:
        print("setup: installing dashboard packages (npm ci)...")
        code = subprocess.call([npm, "ci", "--no-audit", "--no-fund"], cwd=str(dash))
        if code != 0:
            print(f"setup: npm ci exited {code}", file=sys.stderr)
            return 1
    home = hydra_platform.hydra_home()
    if home is not None:
        (home / "profiles").mkdir(parents=True, exist_ok=True)
        print(f"setup: HYDRA_HOME ready at {home}")
    ran, _out = KrakenCLI._version_output(timeout=15)
    if not ran:
        hint = KRAKEN_CLI_HINT_WSL if hydra_platform.uses_wsl() else KRAKEN_CLI_HINT_POSIX
        print("setup: " + hint.format(pin=KRAKEN_CLI_PINNED, distro=WSL_DISTRO))
    print()
    rep = doctor("demo", repo)
    _print(rep, "demo")
    print()
    print("next: start_demo.sh (Windows: start_demo.bat), open http://localhost:3000, and sign in.")
    return 1 if rep.failed else 0


def _print(rep: Report, mode: str) -> None:
    marks = {OK: "  ok ", WARN: " warn", FAIL: " FAIL"}
    print(f"hydra doctor - readiness for {mode}")
    for r in rep.rows:
        print(f"{marks[r['status']]}  {r['area']:<10} {r['text']}")
    print("result: " + ("problems found" if rep.failed else "ready"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="hydra", description="Hydra setup checks and launchers")
    sub = parser.add_subparsers(dest="command", required=True)
    doc = sub.add_parser("doctor", help="read-only check of this machine's setup")
    doc.add_argument("--for", dest="mode", choices=("demo", "paper", "live"), default="demo")
    doc.add_argument("--json", action="store_true", help="machine-readable output")
    run_p = sub.add_parser("run", help="start an agent for one account and mode")
    run_p.add_argument("--profile", required=True, help="<account>/<demo|paper|live>")
    run_p.add_argument("--home", default=None, help="HYDRA_HOME for this run")
    run_p.add_argument("--resume", action="store_true", help="resume the profile's snapshot")
    run_p.add_argument("--yes", action="store_true", help="skip the live confirmation")
    run_p.add_argument("agent_args", nargs=argparse.REMAINDER, help="-- then hydra_agent.py flags")
    st = sub.add_parser("setup", help="idempotent first-run steps, then doctor")
    st.add_argument("--no-npm", action="store_true", help="skip the dashboard npm install")
    sc = sub.add_parser(
        "shortcuts",
        help="check the desktop program points at this install; --apply rewrites it",
    )
    sc.add_argument(
        "--apply",
        action="store_true",
        help="remove old Hydra shortcuts and write this install over the desktop one",
    )
    mig = sub.add_parser("migrate", help="move repo-layout state into a profile")
    mig.add_argument("--account", required=True, help="the profile account that owns this state")
    mig.add_argument("--home", default=None, help="HYDRA_HOME to move into")
    mig.add_argument("--apply", action="store_true", help="move it (default: dry run)")
    args = parser.parse_args(argv)
    if args.command == "migrate":
        return migrate(args)
    if args.command == "setup":
        return setup(args)
    if args.command == "shortcuts":
        return shortcuts_command(args.apply)
    if args.command == "run":
        if args.agent_args and args.agent_args[0] == "--":
            args.agent_args = args.agent_args[1:]
        return run(args)
    if args.command == "doctor":
        rep = doctor(args.mode)
        if args.json:
            print(json.dumps({"mode": args.mode, "ok": not rep.failed, "checks": rep.rows}))
        else:
            _print(rep, args.mode)
        return 1 if rep.failed else 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
