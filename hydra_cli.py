"""`hydra` command: setup checks and launch wrappers (audit section 9, v2.36 track).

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
        rep.add(WARN, "dashboard", "Node.js not found; the dashboard needs Node 18+")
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
    """Report which secret files are in use. Returns the users DB path."""
    specs = (
        ("env file", hydra_platform.resolve_env_file(repo=repo)),
        ("users DB", hydra_platform.resolve_auth_db(repo=repo)),
        ("auth state", hydra_platform.resolve_auth_state(repo=repo)),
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
        state = hydra_platform.resolve_auth_state(repo=repo)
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
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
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
    env_file = hydra_platform.resolve_env_file(repo=repo)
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
    return rep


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
                    "hold coins. Stop the agent and move that state into the profile first "
                    "(hydra migrate, planned), or keep using start_hydra."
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
    return subprocess.call(argv, env=env, cwd=str(Path(argv[1]).parent))


def _print(rep: Report, mode: str) -> None:
    marks = {OK: "  ok ", WARN: " warn", FAIL: " FAIL"}
    print(f"hydra doctor — readiness for {mode}")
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
    args = parser.parse_args(argv)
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
