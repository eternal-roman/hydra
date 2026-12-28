"""Hydra WebSocket Server."""

import asyncio
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, Optional

import hydra_auth
import hydra_platform
from hydra_coinbase_key import _COINBASE_KEY_NAME, normalize_coinbase_secret

# ═══════════════════════════════════════════════════════════════
# WEBSOCKET BROADCAST SERVER (for React Dashboard)
# ═══════════════════════════════════════════════════════════════

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def peer_is_local(websocket) -> bool:
    """True for an in-process call or a loopback socket.

    Setup is confirmed on this machine. A connected socket always has
    remote_address; only the direct handler path does not.
    """
    remote = getattr(websocket, "remote_address", None)
    if not remote:
        return True
    host = remote[0] if isinstance(remote, (tuple, list)) else remote
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    host = host.strip().lower().split("%", 1)[0]
    if host.startswith("::ffff:"):
        host = host[7:]
    if host.startswith("127."):
        return True
    return host in _LOOPBACK_HOSTS


# Kraken key material is one base64-ish token. A Coinbase secret is an
# EC PEM stored on one quoted line. Neither form is logged.
_KRAKEN_ENV_VALUE = re.compile(r"^[A-Za-z0-9+/=_-]+$")
_PROFILE_EXCHANGES = frozenset({"kraken", "coinbase", "anthropic", "xai"})
_AI_PROVIDERS = frozenset({"anthropic", "xai"})
_AI_KEY_VALUE = re.compile(r"^[A-Za-z0-9_-]{20,300}$")


# One username rule for setup, add-account and the CLI (M3, v2.36.0).
_username_ok = hydra_auth.username_ok

DEFAULT_WS_PORT = 8765
AGENT_MODES = ("demo", "paper", "live")
# Typed by the operator before a Settings launch may trade real money.
LIVE_CONFIRM_PHRASE = "LIVE"
AGENT_PORT_RANGE = range(8766, 8800)
AGENT_SCRIPT = hydra_platform.repo_root() / "hydra_agent.py"

# H4 (interim, v2.36.0): commands a signed-in browser may send to an engine
# whose state it may not view. Each acts on the caller's own account only and
# returns no engine state. Everything else (state, companions, research)
# needs `_view_denied` to pass.
ACCOUNT_COMMANDS = frozenset(
    {"save_keys", "change_password", "start_agent", "stop_agent", "add_user"}
)
ENGINE_NOT_YOURS = (
    "This engine belongs to another account. Settings can start a demo or paper engine of your own."
)

LOGIN_FAILURE_WINDOW_S = 120.0
LOGIN_FAILURE_LIMIT = 5
_LOGIN_FAILURE_KEYS_MAX = 1024
LOGIN_FAILED_ERROR = (
    "Invalid credentials. Reset the password on this machine from this screen, "
    "or run: python hydra_auth.py reset-password <username>"
)
RESET_STAYS_LOCAL_ERROR = "Password reset stays on this machine."
RESET_MISMATCH_ERROR = "Passwords do not match."
RESET_UNKNOWN_USER_ERROR = "No account with that username."
RESET_SAVED_MESSAGE = "Password updated. Sign in with the new password."
PROFILES_STAY_LOCAL_ERROR = "Profiles stay on this machine."
CREATE_STAYS_LOCAL_ERROR = "New accounts stay on this machine."
CREATE_SAVED_MESSAGE = "Account saved. Sign in with that username and password."
DEFAULT_LOGIN_CONFIRMED_ERROR = "This machine already has an account. Sign in with that password."
# Sign-in and these local-only messages do not wait on the process token.
# The local-only set is the same peer gate as setup: a non-loopback socket
# is answered before the handler, so binding 0.0.0.0 does not open it.
_PUBLIC_MESSAGES = frozenset(
    {
        "login",
        "setup_status",
        "confirm_setup",
        "reset_password",
        "default_login",
        "local_profiles",
        "create_local_user",
        "resume_session",
    }
)
_LOCAL_ONLY_MESSAGES = _PUBLIC_MESSAGES - {"login"}


def _remote_local_reply(msg_type: str) -> dict:
    """Fixed reply for a non-local socket. It does not read the database."""
    if msg_type == "setup_status":
        return {"success": True, "setup_pending": False}
    if msg_type == "confirm_setup":
        return {"success": False, "error": "Setup stays on this machine."}
    if msg_type == "reset_password":
        return {"success": False, "error": RESET_STAYS_LOCAL_ERROR}
    if msg_type == "local_profiles":
        return {"success": False, "error": PROFILES_STAY_LOCAL_ERROR}
    if msg_type == "create_local_user":
        return {"success": False, "error": CREATE_STAYS_LOCAL_ERROR}
    if msg_type == "resume_session":
        return {"success": False, "error": "Sign in on this machine."}
    return {"success": False, "error": "Invalid credentials."}


def token_file_names(port: int) -> tuple:
    """Token file names for a WS port (H2, v2.36.0).

    Every process writes ``hydra_ws_token_<port>.json``. Only the default
    port also writes the legacy ``hydra_ws_token.json``, so an agent that
    Settings starts on 8766 can no longer overwrite the token the
    dashboard needs for the agent on 8765.
    """
    names = [f"hydra_ws_token_{int(port)}.json"]
    if int(port) == DEFAULT_WS_PORT:
        names.append("hydra_ws_token.json")
    return tuple(names)


def _token_root() -> Path:
    # Tests point this at a temp dir so a suite run never rewrites the
    # live dashboard's token. Unset: the working directory, as before.
    return Path(os.environ.get("HYDRA_WS_TOKEN_DIR") or ".")


def _signal_stop(proc) -> None:
    """Ask a child agent to shut down through its own handler.

    POSIX: SIGTERM, which the agent traps to flush the snapshot. Windows:
    CTRL_BREAK_EVENT to the child's own process group; `terminate()` there
    is TerminateProcess and skips shutdown.
    """
    if proc.poll() is not None:
        return
    if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            return
        except Exception:
            pass
    proc.terminate()


def _env_line_ok(name: str, value: str) -> None:
    if not isinstance(value, str) or not value or "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError("invalid env value")
    if any(ch in value for ch in "\"'`$|&;<>"):
        raise ValueError("invalid env value")
    if name.startswith("KRAKEN_") and not _KRAKEN_ENV_VALUE.fullmatch(value):
        raise ValueError("invalid env value")
    if name == "COINBASE_API_KEY" and not _COINBASE_KEY_NAME.fullmatch(value):
        raise ValueError("invalid env value")
    if name == "COINBASE_API_SECRET" and (
        not value.startswith("-----BEGIN ") or "\\n" not in value
    ):
        raise ValueError("invalid env value")


class DashboardBroadcaster:
    """Async WebSocket server that broadcasts agent state to dashboard clients.

    Phase 6 refactor (v2.10.0): adds message-type discrimination for the
    backtest observer, experiment library, and review stream.

    Outbound:
      - `broadcast(state)` — live per-tick state. Sends BOTH the legacy
        raw state dict and the wrapped `{"type": "state", "data": state}`
        form. Existing dashboards keep reading raw; the current dashboard
        reads wrapped.
      - `broadcast_message(type, payload)` — new type-discriminated
        message (e.g., backtest_progress). Always wrapped; legacy
        dashboards ignore unknown shapes.

    Inbound (Phase 6 additive):
      - `register_handler(type, fn)` — route JSON messages matching
        `{"type": type, ...}` to `fn(payload) -> Optional[dict]`. The
        return dict is sent back as `{"type": f"{type}_ack", ...reply}`.
      - Unknown message types are silently ignored (we don't want the
        dashboard DoS'ing the agent via malformed messages).

    Threading: the asyncio loop runs in a daemon thread. `broadcast_*`
    is thread-safe (uses run_coroutine_threadsafe). Handlers execute
    on the asyncio loop thread, so long work should be handed off
    (handlers in this codebase return quickly — they queue into
    BacktestWorkerPool).
    """

    # Origins allowed to initiate browser-side WS connections. Non-browser
    # clients (tests, CLI tools) send no Origin header and are permitted.
    ALLOWED_ORIGIN_PREFIXES = (
        "http://localhost:",
        "http://127.0.0.1:",
        "https://localhost:",
        "https://127.0.0.1:",
    )

    # Token file paths — written at startup so the dashboard (served by
    # Vite at dashboard/public/*) can fetch it via HTTP, and tests/CLI
    # tools can read it directly from the Hydra root.
    #
    # The dist/ entry covers the production build path (Electron-wrapped
    # desktop dashboard served from dashboard/dist/). Without it, dist/
    # carries whatever token was bundled at `npm run build` time, which
    # never matches the live agent's per-process token — every dispatch
    # request (Research panes, etc.) replies auth_required while
    # broadcasts (LIVE tab) keep working because they bypass auth.
    # _write_token_files() is gated on a sentinel-file check (e.g.
    # dist/index.html) so dev-only checkouts that never built dist/
    # don't get a stray dashboard/dist/ directory.
    #
    # These class values are the default port's legacy names. Each instance
    # replaces them with its own port's list (`_token_paths`).
    TOKEN_FILES = (
        Path("hydra_ws_token.json"),
        Path("dashboard/public/hydra_ws_token.json"),
        Path("dashboard/dist/hydra_ws_token.json"),
    )

    # Token file paths that should only be written if a sentinel exists.
    # Maps the token path to the sentinel that proves the surrounding
    # build artifact is present. Skipped silently when the sentinel is
    # absent — keeps dev-only checkouts clean.
    TOKEN_FILE_SENTINELS = {
        Path("dashboard/dist/hydra_ws_token.json"): Path("dashboard/dist/index.html"),
    }

    # Loopback by default, and both directions now require the per-process
    # token — see the `pending`/`clients` split in __init__ for the outbound
    # half. The dashboard and Electron wrapper are local, so loopback costs
    # nothing. Set HYDRA_WS_HOST=0.0.0.0 to deliberately expose it (e.g.
    # behind a reverse proxy); the auth handshake, not the bind address, is
    # what keeps account state private.
    DEFAULT_HOST = os.environ.get("HYDRA_WS_HOST", "127.0.0.1")

    def __init__(
        self,
        host: str = None,
        port: int = 8765,
        host_mode: Optional[str] = None,
        owner: Optional[str] = None,
    ):
        if host is None:
            host = self.DEFAULT_HOST
        self.host = host
        self.port = port
        # "live", "paper" or "demo" when this broadcaster belongs to an
        # agent; None for the standalone manager. Asking for this process's
        # own mode attaches to it. Any other mode still refuses a second
        # writer on a directory this process, a child, or another PID holds.
        self.host_mode = host_mode if host_mode in AGENT_MODES else None
        # The account this engine runs for (`hydra_agent.py --user`). None:
        # the operator's engine, which admins may view (H4).
        self.owner = owner if hydra_auth.username_ok(owner) else None
        # `clients` receives broadcasts and the state snapshot; a socket only
        # graduates into it after a successful auth handshake. `pending` holds
        # freshly accepted sockets that have not proved anything yet.
        #
        # Binding to loopback (v2.32.1) narrowed WHO could reach the port, but
        # the outbound path still had no credential at all: _handler used to
        # add every socket to `clients` and immediately push `latest_state`,
        # which carries balance, per-asset holdings, portfolio drawdown, open
        # positions and the last 20 order-journal entries. The token gated
        # inbound commands only. Any local process — and under
        # HYDRA_WS_HOST=0.0.0.0 any host — could read the whole account by
        # opening a socket and never sending a byte.
        self.clients = set()
        self.pending = set()
        self.latest_state = {}
        self._loop = None
        self._thread = None
        self._handlers: Dict[str, Any] = {}
        self.active_agents: Dict[str, Dict[str, Any]] = {}
        self.production_mode = os.environ.get("HYDRA_PRODUCTION", "0") == "1"
        # Freshly generated per-process token. Inbound command messages
        # must include this exact value in their `auth` field — defends
        # the dispatch channel against dashboard-XSS-chain attacks even
        # though the socket is bound to 127.0.0.1.
        self.auth_token = secrets.token_hex(32)
        # Two credentials (security review, v2.36.0). `auth_token` is the
        # LOCAL token: written only to the repo-root token files (0600), so
        # holding it proves the owner's file access (CLI tools, hydra_mcp,
        # tests). `browser_token` is the one the dashboard fetches over HTTP
        # from dashboard/public and dist, which anyone who can load the page
        # can read, so it never exempts a socket from the account check.
        self.browser_token = secrets.token_hex(32)
        # Seconds a socket may sit unauthenticated before it is closed.
        self.auth_grace_s = float(os.environ.get("HYDRA_WS_AUTH_GRACE_S", "10"))
        self.TOKEN_FILES, self.TOKEN_FILE_SENTINELS = self._token_paths(port)
        self._write_token_files()

        # Register core auth handlers
        self.register_handler("login", self._handle_login)
        self.register_handler("setup_status", self._handle_setup_status)
        self.register_handler("confirm_setup", self._handle_confirm_setup)
        self.register_handler("reset_password", self._handle_reset_password)
        self.register_handler("default_login", self._handle_default_login)
        self.register_handler("local_profiles", self._handle_local_profiles)
        self.register_handler("create_local_user", self._handle_create_local_user)
        self.register_handler("resume_session", self._handle_resume_session)
        self.register_handler("save_keys", self._handle_save_keys)
        self.register_handler("change_password", self._handle_change_password)
        self.register_handler("add_user", self._handle_add_user)
        self.register_handler("start_agent", self._handle_start_agent)
        self.register_handler("stop_agent", self._handle_stop_agent)

    def _login_ok(self, user: dict) -> dict:
        token = hydra_auth.create_access_token({"sub": user["username"], "role": user["role"]})
        return {
            "success": True,
            "token": token,
            "user": user,
            # Missing or unreadable keys do not fail sign-in.
            "keys_status": hydra_auth.kraken_key_status(user["username"]),
            "coinbase_status": hydra_auth.kraken_key_status(user["username"], "coinbase"),
            # M6 (v2.36.0): a demo engine never uses keys, so the dashboard
            # skips the missing-key banner and the Settings first screen.
            "engine_mode": getattr(self, "host_mode", None),
        }

    def _account_required(self) -> dict:
        """The signed-in account is gone. Does not offer to create one."""
        return {
            "success": False,
            "error": "No account for this sign-in.",
            "code": "account_required",
        }

    def _other_account(self, payload: dict, username: str, error: str):
        named = payload.get("username")
        if not isinstance(named, str):
            return None
        named = named.strip()
        if named and named.lower() != (username or "").lower():
            return {"success": False, "error": error}
        return None

    def _failure_log(self) -> Dict[str, deque]:
        # Lazily, so a broadcaster built with __new__ (tests) still throttles.
        log = self.__dict__.get("_login_failures")
        if log is None:
            log = self.__dict__["_login_failures"] = {}
        return log

    def _login_throttled(self, key: str) -> Optional[float]:
        """Seconds left on this name's lockout, or None when it may try."""
        failures = self._failure_log()
        recent = failures.get(key)
        if not recent:
            return None
        now = time.monotonic()
        while recent and now - recent[0] > LOGIN_FAILURE_WINDOW_S:
            recent.popleft()
        if not recent:
            failures.pop(key, None)
            return None
        if len(recent) < LOGIN_FAILURE_LIMIT:
            return None
        return max(1.0, LOGIN_FAILURE_WINDOW_S - (now - recent[0]))

    def _note_login_failure(self, key: str) -> None:
        failures = self._failure_log()
        if key not in failures and len(failures) >= _LOGIN_FAILURE_KEYS_MAX:
            now = time.monotonic()
            for stale in [
                k for k, q in failures.items() if not q or now - q[-1] > LOGIN_FAILURE_WINDOW_S
            ]:
                failures.pop(stale, None)
            if len(failures) >= _LOGIN_FAILURE_KEYS_MAX:
                failures.pop(next(iter(failures)))
        failures.setdefault(key, deque(maxlen=LOGIN_FAILURE_LIMIT)).append(time.monotonic())

    def _handle_login(self, payload: dict) -> dict:
        raw_name = payload.get("username")
        username = raw_name.strip() if isinstance(raw_name, str) else ""
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        if not username or not password:
            return {"success": False, "error": "Missing credentials"}

        if hydra_auth.setup_pending():
            return {
                "success": False,
                "error": "Confirm setup on this machine before signing in.",
                "code": "setup_pending",
            }
        # L16: one answer for an unknown name and a wrong password, and a
        # per-name limit. The lockout is checked before the password so it
        # is not an oracle, and it applies to names that do not exist too.
        key = username.lower()
        wait = self._login_throttled(key)
        if wait is not None:
            return {
                "success": False,
                "error": f"Too many failed sign-ins. Wait {int(wait + 0.999)}s and try again.",
                "code": "login_throttled",
                "retry_after_s": int(wait + 0.999),
            }
        user = hydra_auth.authenticate_user(username, password)
        if user:
            self._failure_log().pop(key, None)
            return self._login_ok(user)
        self._note_login_failure(key)
        return {"success": False, "error": LOGIN_FAILED_ERROR}

    def _handle_setup_status(self, _payload: dict) -> dict:
        """Local setup flag plus the engine already bound here.

        The request body is ignored. `engine_mode` is the process the
        login screen is talking to, so the mode toggle can default to it.
        A remote peer never reaches this handler.
        """
        mode = getattr(self, "host_mode", None)
        if mode not in ("live", "paper", "demo"):
            mode = None
        return {
            "success": True,
            "setup_pending": bool(hydra_auth.setup_pending()),
            "engine_mode": mode,
        }

    def _handle_confirm_setup(self, payload: dict) -> dict:
        """Replace the unconfirmed local account. The caller chose the name."""
        if not hydra_auth.setup_pending():
            return {
                "success": False,
                "error": "Setup is already confirmed on this machine.",
            }
        raw_name = payload.get("username")
        username = raw_name.strip() if isinstance(raw_name, str) else ""
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        if not username or not password:
            return {
                "success": False,
                "error": "Missing credentials",
                "setup_pending": True,
            }
        problem = hydra_auth.password_problem(password)
        if problem:
            return {
                "success": False,
                "error": problem,
                "setup_pending": True,
            }
        if not _username_ok(username):
            return {
                "success": False,
                "error": hydra_auth.USERNAME_RULE,
                "setup_pending": True,
            }
        user = hydra_auth.confirm_local_setup(username, password, role="admin")
        if not user:
            if hydra_auth.setup_pending():
                return {
                    "success": False,
                    "error": "Could not save this account",
                    "setup_pending": True,
                }
            return {
                "success": False,
                "error": "Setup is already confirmed on this machine.",
            }
        return self._login_ok(user)

    def _reset_attempt_key(self, username: str) -> str:
        # Separate from sign-in failures so a locked login can still reset.
        return "reset:" + username.lower()

    def _handle_reset_password(self, payload: dict) -> dict:
        """Replace one existing password. Local peers only.

        Dispatch rejects every other socket first with a fixed reply.
        This does not create an account, does not finish setup, and
        does not sign in. The old password is not read or returned.
        """
        if hydra_auth.setup_pending():
            return {
                "success": False,
                "error": "Confirm setup on this machine before signing in.",
                "code": "setup_pending",
            }
        raw_name = payload.get("username")
        username = raw_name.strip() if isinstance(raw_name, str) else ""
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        confirm = payload.get("confirm_password")
        confirm = confirm if isinstance(confirm, str) else ""
        if not username or not password or not confirm:
            return {"success": False, "error": "Missing credentials"}
        key = self._reset_attempt_key(username)
        wait = self._login_throttled(key)
        if wait is not None:
            return {
                "success": False,
                "error": (f"Too many reset attempts. Wait {int(wait + 0.999)}s and try again."),
                "code": "reset_throttled",
                "retry_after_s": int(wait + 0.999),
            }

        def fail(error: str) -> dict:
            self._note_login_failure(key)
            return {"success": False, "error": error}

        if not _username_ok(username):
            return fail(hydra_auth.USERNAME_RULE)
        if password != confirm:
            return fail(RESET_MISMATCH_ERROR)
        problem = hydra_auth.password_problem(password)
        if problem:
            return fail(problem)
        user = hydra_auth.get_user(username)
        if not user:
            try:
                hydra_auth.pwd_context.dummy_verify()
            except Exception:
                pass
            return fail(RESET_UNKNOWN_USER_ERROR)
        try:
            saved = hydra_auth.set_password_by_id(user["id"], password)
        except Exception:
            saved = False
        if not saved:
            return fail("Could not save the new password.")
        self._failure_log().pop(key, None)
        return {"success": True, "message": RESET_SAVED_MESSAGE}

    def _handle_default_login(self, _payload: dict) -> dict:
        """Enter the one unconfirmed account. Local peers only.

        There is no shared password. The body is ignored, so a caller
        cannot name a different account. A confirmed profile is refused.
        """
        user = hydra_auth.pending_setup_user()
        if not user:
            return {"success": False, "error": DEFAULT_LOGIN_CONFIRMED_ERROR}
        return self._login_ok(user)

    def _handle_local_profiles(self, _payload: dict) -> dict:
        """Confirmed usernames for the local sign-in list. No secrets."""
        names = hydra_auth.profile_usernames()
        return {"success": True, "profiles": names}

    def _handle_create_local_user(self, payload: dict) -> dict:
        """Add a role=user account. Local peers only. Not a second admin.

        Refuses while setup is pending so the first account stays on
        confirm_setup. Ignores any requested role. Does not sign in.
        """
        if hydra_auth.setup_pending():
            return {
                "success": False,
                "error": "Confirm setup on this machine before adding an account.",
                "code": "setup_pending",
            }
        raw_name = payload.get("username")
        username = raw_name.strip() if isinstance(raw_name, str) else ""
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        confirm = payload.get("confirm_password")
        confirm = confirm if isinstance(confirm, str) else ""
        if not username or not password or not confirm:
            return {"success": False, "error": "Missing credentials"}
        if not _username_ok(username):
            return {"success": False, "error": hydra_auth.USERNAME_RULE}
        if password != confirm:
            return {"success": False, "error": RESET_MISMATCH_ERROR}
        problem = hydra_auth.password_problem(password)
        if problem:
            return {"success": False, "error": problem}
        if hydra_auth.get_user(username) is not None:
            return {
                "success": False,
                "error": "That username already exists (names ignore case)",
            }
        try:
            saved = hydra_auth.create_user(username, password, role="user")
        except Exception:
            saved = False
        if not saved:
            if hydra_auth.get_user(username) is not None:
                return {
                    "success": False,
                    "error": "That username already exists (names ignore case)",
                }
            return {"success": False, "error": "Could not save this account."}
        created = hydra_auth.get_user(username)
        if not created or created.get("role") != "user":
            return {"success": False, "error": "Could not save this account."}
        return {"success": True, "message": CREATE_SAVED_MESSAGE, "role": "user"}

    def _handle_resume_session(self, payload: dict) -> dict:
        """Keep a JWT the operator already holds, when it still names an account.

        Does not issue a new secret and does not return a password.
        When a username is sent, the token must belong to that account.
        """
        token = payload.get("jwt")
        if not isinstance(token, str) or not token:
            return {"success": False, "error": "Sign in first."}
        info = hydra_auth.verify_token(token)
        if not isinstance(info, dict):
            return {"success": False, "error": "Sign in first."}
        user = hydra_auth.get_user(str(info.get("sub") or ""))
        if not user:
            return self._account_required()
        raw_name = payload.get("username")
        if isinstance(raw_name, str) and raw_name.strip():
            named = hydra_auth.get_user(raw_name.strip())
            if not named or named["id"] != user["id"]:
                return {"success": False, "error": "That session is for a different account."}
        mode = getattr(self, "host_mode", None)
        if mode not in ("live", "paper", "demo"):
            mode = None
        return {
            "success": True,
            "user": {"username": user["username"], "role": user["role"]},
            "keys_status": hydra_auth.kraken_key_status(user["username"]),
            "engine_mode": mode,
        }

    def _handle_change_password(self, payload: dict) -> dict:
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}
        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}
        caller = hydra_auth.get_user(user_info.get("sub") or "")
        if not caller:
            return self._account_required()
        username = caller["username"]
        blocked = self._other_account(
            payload,
            username,
            "You can only change your own password",
        )
        if blocked:
            return blocked
        current = payload.get("current_password")
        new_password = payload.get("new_password")
        if not isinstance(current, str) or not isinstance(new_password, str):
            return {"success": False, "error": "Missing password"}
        if not current or not new_password:
            return {"success": False, "error": "Missing password"}
        problem = hydra_auth.password_problem(new_password)
        if problem:
            return {"success": False, "error": problem}
        verified = hydra_auth.authenticate_user(username, current)
        if not verified or verified["id"] != caller["id"]:
            return {"success": False, "error": "Current password is wrong"}
        if not hydra_auth.set_password_by_id(caller["id"], new_password):
            return {"success": False, "error": "Could not save the new password"}
        return {"success": True}

    def _handle_add_user(self, payload: dict) -> dict:
        """Signed-in admin adds a role=user account. Not a public signup."""
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}
        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}
        caller = hydra_auth.get_user(user_info.get("sub") or "")
        if not caller:
            return self._account_required()
        if caller.get("role") != "admin":
            return {"success": False, "error": "Only an admin can add an account"}
        raw_name = payload.get("username")
        username = raw_name.strip() if isinstance(raw_name, str) else ""
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        if not username or not password:
            return {"success": False, "error": "Missing credentials"}
        if not _username_ok(username):
            return {"success": False, "error": hydra_auth.USERNAME_RULE}
        problem = hydra_auth.password_problem(password)
        if problem:
            return {"success": False, "error": problem}
        if hydra_auth.get_user(username) is not None:
            return {"success": False, "error": "That username already exists (names ignore case)"}
        if not hydra_auth.create_user(username, password, role="user"):
            return {"success": False, "error": "That username already exists (names ignore case)"}
        return {"success": True, "username": username, "role": "user"}

    def _handle_save_keys(self, payload: dict) -> dict:
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}

        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}

        username = user_info.get("sub")
        blocked = self._other_account(
            payload,
            username or "",
            "You can only save keys for your own account",
        )
        if blocked:
            return blocked
        caller = hydra_auth.get_user(username or "")
        if not caller:
            return {"success": False, "error": "User not found"}

        user_id = caller["id"]
        api_key = payload.get("api_key")
        api_secret = payload.get("api_secret")
        raw_exchange = payload.get("exchange") or "kraken"
        exchange = raw_exchange.strip().lower() if isinstance(raw_exchange, str) else ""
        if exchange not in _PROFILE_EXCHANGES:
            return {
                "success": False,
                "error": "Hydra saves Kraken, Coinbase, Anthropic and xAI keys only",
            }
        if exchange in _AI_PROVIDERS:
            return self._save_ai_key(user_id, exchange, api_secret)
        if not api_key or not api_secret:
            return {
                "success": False,
                "error": "Missing API key or secret",
                "exchange": exchange,
            }

        # Coinbase is a view profile. This handler never places an order.
        try:
            if exchange == "coinbase":
                stored_secret = normalize_coinbase_secret(api_secret)
                stored_key = api_key.strip() if isinstance(api_key, str) else api_key
                _env_line_ok("COINBASE_API_KEY", stored_key)
                _env_line_ok(
                    "COINBASE_API_SECRET",
                    stored_secret.strip().replace("\n", "\\n"),
                )
            else:
                stored_key = api_key.strip() if isinstance(api_key, str) else api_key
                stored_secret = api_secret.strip() if isinstance(api_secret, str) else api_secret
                _env_line_ok("KRAKEN_API_KEY", stored_key)
                _env_line_ok("KRAKEN_API_SECRET", stored_secret)
        except ValueError:
            if exchange == "coinbase":
                message = (
                    "Paste the Coinbase key name and the EC private key from the downloaded JSON."
                )
            else:
                message = "That key uses a character this profile cannot store."
            return {"success": False, "error": message, "exchange": exchange}

        if not hydra_auth.encryption_ready() or not hydra_auth.save_api_keys(
            user_id, exchange, stored_key, stored_secret
        ):
            return {
                "success": False,
                "error": "Encryption key is unusable. Sign-in works; the keys were not saved.",
                "exchange": exchange,
            }
        return {
            "success": True,
            "exchange": exchange,
            "env_saved": False,
            "account_saved": True,
            "restart_required": True,
        }

    def _reap_children(self) -> None:
        """Forget child agents that have exited, so their slot frees up."""
        for name, info in list(self.active_agents.items()):
            proc = info.get("process")
            try:
                done = proc is None or proc.poll() is not None
            except Exception:
                done = True
            if done:
                self.active_agents.pop(name, None)

    def _child_state_dir(self, username: str, mode: str) -> Optional[Path]:
        """Where a child agent for `username` in `mode` keeps its state.

        With HYDRA_HOME set, that account's own profile directory; without
        it, the legacy repo layout, which every account shares. None for
        demo, which persists nothing.
        """
        if mode not in ("live", "paper"):
            return None
        home = hydra_platform.hydra_home()
        if home is not None:
            return hydra_platform.profile_dir(username, mode, home)
        return hydra_platform.legacy_state_dir(mode)

    def _dirs_match(self, left: Optional[Path], right: Optional[Path]) -> bool:
        if left is None or right is None:
            return False
        try:
            return Path(left).resolve() == Path(right).resolve()
        except OSError:
            return False

    def _caller_may_view(self, caller: Optional[dict]) -> bool:
        """True when `caller` is allowed to view this host engine's state."""
        if not isinstance(caller, dict):
            return False
        owner = getattr(self, "owner", None)
        if caller.get("role") == "admin" or (owner and caller.get("username") == owner):
            return True
        return owner is None and not hydra_auth.has_confirmed_admin()

    def _already_attached(
        self, mode: str, target_dir: Optional[Path], caller: Optional[dict] = None
    ) -> bool:
        """This process is already the writer for `mode` AND visible to `caller`.

        Demo persists nothing, so a demo host is the demo engine only when
        `caller` can actually view it (otherwise a non-admin needs their own
        `--user` demo child). Live and paper match only when both state
        directories are the same path and `caller` can view this host.
        """
        if self.host_mode != mode:
            return False
        if caller is not None and not self._caller_may_view(caller):
            return False
        if mode == "demo":
            return True
        if mode not in ("live", "paper"):
            return False
        return self._dirs_match(hydra_platform.agent_state_dir(self.host_mode), target_dir)

    def _mode_conflict(self, mode: str, target_dir: Optional[Path] = None) -> Optional[str]:
        """Why a new `mode` agent would share a state directory, or None.

        Two agents on one directory overwrite each other's snapshot and
        journal. Compares the target with this process's own directory,
        the children it started, and the advisory lock any agent writes at
        boot (`hydra_platform`). Demo persists nothing.
        """
        if mode not in ("live", "paper"):
            return None
        if target_dir is None:
            target_dir = hydra_platform.legacy_state_dir(mode)
        target = Path(target_dir).resolve()
        if self.host_mode in ("live", "paper"):
            host_dir = hydra_platform.agent_state_dir(self.host_mode)
            if self._dirs_match(host_dir, target):
                return (
                    f"This dashboard is attached to a {self.host_mode} agent that "
                    f"already uses {target}. A second agent there would share its "
                    "snapshot and journal."
                )
        for info in self.active_agents.values():
            child_dir = info.get("state_dir")
            if child_dir and self._dirs_match(child_dir, target):
                return (
                    f"A {info.get('mode')} agent started from Settings already uses "
                    f"{target} (port {info.get('port')}). Stop it first."
                )
        holder = hydra_platform.agent_lock_holder(mode, state_dir=target)
        if holder:
            where = hydra_platform.agent_lock_path(mode, state_dir=target)
            return (
                f"A {mode} agent (PID {holder.get('pid')}, port {holder.get('ws_port')}) "
                f"already holds {where}. Stop it first. If no agent is running, "
                "delete that file."
            )
        return None

    def _free_agent_port(self) -> Optional[int]:
        """First port in AGENT_PORT_RANGE nothing is listening on."""
        taken = {info.get("port") for info in self.active_agents.values()}
        taken.add(self.port)
        for port in AGENT_PORT_RANGE:
            if port in taken:
                continue
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            finally:
                probe.close()
            return port
        return None

    def _save_ai_key(self, user_id: int, provider: str, key) -> dict:
        """Store an AI provider key encrypted; api_key keeps a masked hint only."""
        key = key.strip() if isinstance(key, str) else ""
        if not _AI_KEY_VALUE.fullmatch(key):
            return {
                "success": False,
                "error": "That does not look like an API key (letters, digits, - and _ only).",
                "exchange": provider,
            }
        hint = f"{key[:7]}...{key[-4:]}"
        if not hydra_auth.encryption_ready() or not hydra_auth.save_api_keys(
            user_id, provider, hint, key
        ):
            return {
                "success": False,
                "error": "Encryption key is unusable. Sign-in works; the key was not saved.",
                "exchange": provider,
            }
        return {
            "success": True,
            "exchange": provider,
            "hint": hint,
            "env_saved": False,
            "account_saved": True,
            "restart_required": True,
        }

    def _handle_start_agent(self, payload: dict) -> dict:
        """Start an agent for the signed-in account (H1, v2.36.0).

        Mode is `demo`, `paper` (the default when the request names none)
        or `live`. Live needs the admin role from the users DB, the
        phrase LIVE_CONFIRM_PHRASE in `confirm`, and a free live state
        directory. When this process is already that mode on the target
        directory, the reply is `already_attached` with this port and no
        child is started. Every other mode refuses a state directory
        another agent holds. The child is this interpreter running this
        checkout's `hydra_agent.py` with `--user`. A non-admin's child
        inherits no exchange or AI credential and no .env, so it runs only
        on that account's own saved keys.
        """
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}
        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}
        caller = hydra_auth.get_user(user_info.get("sub") or "")
        if not caller:
            return self._account_required()
        username = caller["username"]
        blocked = self._other_account(
            payload,
            username,
            "You can only start an agent for your own account",
        )
        if blocked:
            return blocked

        raw_mode = payload.get("mode")
        if raw_mode is None:
            mode = "paper"  # a request that names no mode never trades real money
        elif isinstance(raw_mode, str):
            mode = raw_mode.strip().lower()
        else:
            mode = ""
        if mode not in AGENT_MODES:
            return {"success": False, "error": "Choose demo, paper or live", "code": "bad_mode"}
        if mode == "live":
            if caller.get("role") != "admin":
                return {
                    "success": False,
                    "error": "Only an admin can start a live engine. Demo and paper are open to you.",
                    "code": "live_admin_only",
                }
            if payload.get("confirm") != LIVE_CONFIRM_PHRASE:
                return {
                    "success": False,
                    "error": "Confirm the switch to live before real trades.",
                    "code": "live_confirm_required",
                }

        self._reap_children()
        existing = self.active_agents.get(username)
        if existing:
            if existing.get("mode") == mode:
                return {
                    "success": True,
                    "port": existing["port"],
                    "mode": mode,
                    "already_running": True,
                }
            return {
                "success": False,
                "error": (
                    f"Your {existing.get('mode')} engine is running on port "
                    f"{existing.get('port')}. Stop it before starting a {mode} one."
                ),
                "code": "agent_running",
            }
        target_dir = self._child_state_dir(username, mode)
        if self._already_attached(mode, target_dir, caller=caller):
            return {
                "success": True,
                "port": self.port,
                "mode": mode,
                "already_attached": True,
            }
        if mode == "live" and target_dir is not None and hydra_platform.hydra_home() is not None:
            stranded = hydra_platform.stranded_live_state(target_dir)
            if stranded:
                return {
                    "success": False,
                    "error": (
                        "Live state is still in the repo root ("
                        + ", ".join(stranded)
                        + "). A new live profile would start flat on an account that may "
                        "hold coins. Move that state into the profile first, or use start_hydra."
                    ),
                    "code": "live_state_in_repo",
                }
        conflict = self._mode_conflict(mode, target_dir)
        if conflict:
            return {"success": False, "error": conflict, "code": "state_in_use"}
        if mode != "demo" and getattr(self, "host_mode", None) == "demo":
            # A demo never looked for kraken-cli. Without it the child exits
            # at once and the dashboard waits on a dead port, unexplained.
            from hydra_kraken_cli import KrakenCLI

            began = time.monotonic()
            cli = KrakenCLI.preflight(attempts=1, timeout=5.0)  # the page waits 8 s
            # A timeout is a cold WSL start, not a missing CLI; the child retries.
            if not cli["ok"] and time.monotonic() - began < 5.0:
                return {"success": False, "error": cli["message"], "code": "no_kraken_cli"}
        port = self._free_agent_port()
        if port is None:
            return {"success": False, "error": "No free port for another engine"}

        cmd = [sys.executable, str(AGENT_SCRIPT), "--user", username, "--ws-port", str(port)]
        if mode == "paper":
            cmd.append("--paper")
        elif mode == "demo":
            cmd.append("--demo")
        if payload.get("resume") is True and mode != "demo":
            cmd.append("--resume")
        # The child never inherits this process's profile; with HYDRA_HOME it
        # gets its own account's profile (H4: per-account state).
        child_env = {
            k: v for k, v in os.environ.items() if k not in ("HYDRA_STATE_DIR", "HYDRA_STATE_MODE")
        }
        # Drop inherited exchange and AI keys for every Settings-started
        # engine, including an admin. The parent often holds the key it
        # loaded from `.env` at its own start. Leaving that name set makes
        # the child treat it as a shell override and ignore the key just
        # saved in Settings. The child loads `.env`, then the saved account
        # profile replaces those credentials. A non-admin also skips the
        # operator's `.env` and loads only its own saved keys.
        for name in hydra_auth.CREDENTIAL_ENV:
            child_env.pop(name, None)
        if caller.get("role") != "admin":
            child_env["HYDRA_ENV_PATH"] = str(AGENT_SCRIPT.parent / ".hydra-no-env")
        if target_dir is not None and hydra_platform.hydra_home() is not None:
            child_env["HYDRA_STATE_DIR"] = str(target_dir)
            child_env["HYDRA_STATE_MODE"] = mode
        popen_kwargs: Dict[str, Any] = {"cwd": str(AGENT_SCRIPT.parent), "env": child_env}
        if os.name == "nt":
            # Own process group, so stop can send CTRL_BREAK_EVENT.
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as e:
            return {"success": False, "error": f"Could not start the engine: {type(e).__name__}"}
        self.active_agents[username] = {
            "process": proc,
            "port": port,
            "mode": mode,
            "state_dir": str(target_dir) if target_dir is not None else None,
        }
        print(f"  [WS] Started a {mode} engine for '{username}' on port {port} (PID {proc.pid})")
        return {"success": True, "port": port, "mode": mode}

    def _handle_stop_agent(self, payload: dict) -> dict:
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}
        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}
        caller = hydra_auth.get_user(user_info.get("sub") or "")
        if not caller:
            return self._account_required()
        username = caller["username"]
        blocked = self._other_account(
            payload,
            username,
            "You can only stop an agent for your own account",
        )
        if blocked:
            return blocked
        self._reap_children()
        if username not in self.active_agents:
            return {"success": False, "error": "Agent not running"}

        proc_info = self.active_agents.pop(username)
        try:
            _signal_stop(proc_info["process"])
            return {"success": True, "port": proc_info.get("port"), "mode": proc_info.get("mode")}
        except Exception as e:
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    def _token_paths(self, port: int):
        """(token paths, sentinel map) for this port under `_token_root()`.

        Also records which paths the dashboard serves over HTTP: those get
        the browser token, the repo-root files the local token.
        """
        root = _token_root()
        paths = []
        sentinels = {}
        served = set()
        for name in token_file_names(port):
            paths.append(root / name)
            public = root / "dashboard" / "public" / name
            dist = root / "dashboard" / "dist" / name
            paths.extend((public, dist))
            served.update((public, dist))
            sentinels[dist] = root / "dashboard" / "dist" / "index.html"
        self._served_token_paths = frozenset(served)
        return tuple(paths), sentinels

    def _token_for_path(self, path) -> str:
        served = getattr(self, "_served_token_paths", frozenset())
        if path in served:
            return getattr(self, "browser_token", self.auth_token)
        return self.auth_token

    def _write_token_files(self) -> None:
        for path in self.TOKEN_FILES:
            payload = json.dumps({"token": self._token_for_path(path)})
            sentinel = self.TOKEN_FILE_SENTINELS.get(path)
            if sentinel is not None and not sentinel.exists():
                # Dev-only checkout (no production build); skip silently
                # so we don't materialize an otherwise-empty dist/ dir.
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(payload, encoding="utf-8")
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    # Windows semantics differ; best-effort only.
                    pass
            except OSError as e:
                print(f"  [WS] Failed to write token file {path}: {e}")

    def start(self):
        """Start WebSocket server in a background thread.

        A second call while the thread is alive does nothing. `main`
        binds this socket before any Kraken call, and `run` calls
        `start` again once the agent exists.
        """
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        finally:
            self._loop.close()

    async def _serve(self):
        try:
            import websockets

            async with websockets.serve(self._handler, self.host, self.port):
                print(f"  [WS] Dashboard server running on ws://{self.host}:{self.port}")
                self._serve_future = asyncio.Future()
                await self._serve_future  # run until stop() is called
        except ImportError:
            print("  [WS] websockets package not installed — dashboard feed disabled")
            print("  [WS] Install with: pip install websockets")
        except OSError as e:
            print(f"  [WS] Dashboard server failed to bind ws://{self.host}:{self.port}: {e}")

    def stop(self):
        """Stop the server and gracefully terminate all managed agent processes."""
        if self.active_agents:
            print("\n[WS] Stopping the agents started from Settings...")
        for username, info in list(self.active_agents.items()):
            try:
                proc = info["process"]
                print(f"  [WS] Stopping agent for user: {username} (PID: {proc.pid})")
                _signal_stop(proc)
            except Exception as e:
                print(f"  [WS] Error stopping agent for {username}: {e}")

        self.active_agents.clear()
        # A per-port token names this process only; the default port keeps
        # its legacy file, as before.
        if self.port != DEFAULT_WS_PORT:
            for path in self.TOKEN_FILES:
                try:
                    if path.is_file() and self._token_for_path(path) in path.read_text(
                        encoding="utf-8"
                    ):
                        path.unlink()
                except OSError:
                    pass

        if hasattr(self, "_loop") and self._loop and hasattr(self, "_serve_future"):
            try:
                self._loop.call_soon_threadsafe(self._serve_future.set_result, None)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _origin_allowed(self, origin: str) -> bool:
        """Browser-CSRF defence only — NOT the authentication boundary.

        Deliberately fails open for a missing Origin so non-browser clients
        (tests, CLI, the Electron wrapper) still connect. That is safe only
        because the auth handshake in `_handler` now gates every byte of
        account state; before it did not, and this fail-open was the whole
        front door. Do not restore state-on-connect behind this check.
        """
        if not origin:
            return True  # non-browser client (tests, CLI)
        return any(origin.startswith(p) for p in self.ALLOWED_ORIGIN_PREFIXES)

    def _holds_local_token(self, msg: dict) -> bool:
        """True when `msg` carries the repo-root (file-access) token."""
        provided = msg.get("auth", "")
        return isinstance(provided, str) and secrets.compare_digest(provided, self.auth_token)

    def _client_authenticated(self, msg: dict) -> bool:
        """True when `msg` carries a valid credential for this process.

        The local token always counts. Production mode otherwise needs a
        valid JWT; token mode accepts the browser token too. Which engine
        state the socket may then see is `_view_denied`'s decision.
        """
        if self._holds_local_token(msg):
            return True
        if self.production_mode:
            jwt_token = msg.get("jwt")
            return bool(jwt_token and hydra_auth.verify_token(jwt_token))
        provided = msg.get("auth", "")
        browser = getattr(self, "browser_token", None)
        return (
            isinstance(provided, str)
            and isinstance(browser, str)
            and secrets.compare_digest(provided, browser)
        )

    def _view_denied(self, websocket, msg: dict) -> Optional[dict]:
        """None when this socket may receive this engine's state (H4).

        Only the LOCAL token (repo-root file, owner file access) passes
        without an account. Every other credential, the browser token the
        dashboard serves over HTTP or a bare JWT in production mode, must
        come with a JWT for an account that may view the engine: an admin,
        the engine's `owner`, or, on an operator engine (no owner) in a
        database with no confirmed admin, any account (a legacy install
        whose only account was made with `create-user` and no --admin).
        The Origin header plays no part: a client chooses whether to send
        one (security review, v2.36.0).
        """
        if self._holds_local_token(msg):
            return None
        jwt_token = msg.get("jwt")
        info = (
            hydra_auth.verify_token(jwt_token) if isinstance(jwt_token, str) and jwt_token else None
        )
        if not isinstance(info, dict):
            return {"error": "Sign in first.", "code": "sign_in_required"}
        user = hydra_auth.get_user(str(info.get("sub") or ""))
        if not user:
            return {
                "error": "No account for this sign-in. A new account is required.",
                "code": "account_required",
            }
        owner = getattr(self, "owner", None)
        if user.get("role") == "admin" or (owner and user["username"] == owner):
            return None
        if owner is None and not hydra_auth.has_confirmed_admin():
            return None
        return {"error": ENGINE_NOT_YOURS, "code": "engine_not_yours"}

    def _hold_signed_in(self, websocket, denied: dict) -> None:
        """Keep a signed-in non-viewer's socket open, with no state (H4).

        It proved the token and a real account, so the grace reaper (which
        closes sockets that proved nothing) leaves it alone and Settings can
        still start that account's own engine. It is never in `clients`.
        """
        if denied.get("code") == "engine_not_yours":
            self.pending.discard(websocket)

    def _request_origin(self, websocket) -> str:
        # Version-compat shim: `websockets` 10.x exposes `request_headers`,
        # 11.x+ exposes `request.headers`. Non-Mapping types also exist.
        headers = getattr(websocket, "request_headers", None)
        if headers is None:
            req = getattr(websocket, "request", None)
            headers = getattr(req, "headers", None) if req else None
        if headers is None:
            return ""
        try:
            return headers.get("Origin", "") or headers.get("origin", "")
        except Exception:
            return ""

    async def _handler(self, websocket):
        origin = self._request_origin(websocket)
        if not self._origin_allowed(origin):
            print(f"  [WS] Rejected connection from origin: {origin!r}")
            try:
                await websocket.close(code=1008, reason="origin not allowed")
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")
            return
        # Accepted but unproven. No state is sent and no broadcast reaches it
        # until it authenticates.
        self.pending.add(websocket)
        reaper = asyncio.create_task(self._reap_unauthenticated(websocket))
        try:
            async for raw in websocket:
                try:
                    await self._dispatch_inbound(raw, websocket)
                except Exception as e:
                    # Never let a malformed message break the connection.
                    print(f"  [WS] inbound dispatch error: {type(e).__name__}: {e}")
        except Exception as e:
            if not isinstance(e, (ConnectionError, OSError)):
                print(f"  [WS] Client handler error: {type(e).__name__}: {e}")
        finally:
            reaper.cancel()
            self.pending.discard(websocket)
            was_client = websocket in self.clients
            self.clients.discard(websocket)
            if was_client:
                print(f"  [WS] Dashboard client disconnected ({len(self.clients)} total)")

    async def _reap_unauthenticated(self, websocket):
        """Close a socket that never authenticates within the grace window."""
        try:
            await asyncio.sleep(self.auth_grace_s)
        except asyncio.CancelledError:
            return
        if websocket in self.pending:
            self.pending.discard(websocket)
            print(f"  [WS] Closing unauthenticated client after {self.auth_grace_s:.0f}s")
            try:
                await websocket.close(code=1008, reason="auth required")
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")

    async def _promote_client(self, websocket):
        """Move an authenticated socket into `clients` and send it state."""
        if websocket in self.clients:
            return
        self.pending.discard(websocket)
        self.clients.add(websocket)
        print(f"  [WS] Dashboard client authenticated ({len(self.clients)} total)")
        if self.latest_state:
            # Legacy raw + wrapped, matching the pre-auth-gate contract.
            await websocket.send(json.dumps(self.latest_state))
            await websocket.send(
                json.dumps(
                    {
                        "type": "state",
                        "data": self.latest_state,
                    }
                )
            )

    async def _dispatch_inbound(self, raw, websocket):
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            return  # silently ignore non-JSON
        if not isinstance(msg, dict):
            return
        msg_type = msg.get("type")

        # Explicit handshake: promotes the socket into `clients` so it starts
        # receiving state and broadcasts. Handled before the handler lookup
        # because it needs the websocket itself, which handlers never see.
        if msg_type == "auth":
            ok = self._client_authenticated(msg)
            # A browser can still hold a JWT after the users DB was reset.
            # The process token is valid, but that sign-in no longer names
            # an account. Say so, and do not hand it account state.
            user_missing = False
            jwt_token = msg.get("jwt") or ""
            if ok and isinstance(jwt_token, str) and jwt_token:
                info = hydra_auth.verify_token(jwt_token)
                sub = info.get("sub") if isinstance(info, dict) else None
                if not sub or not hydra_auth.user_exists(str(sub)):
                    user_missing = True
                    ok = False
            denied = self._view_denied(websocket, msg) if ok else None
            if denied:
                ok = False
                self._hold_signed_in(websocket, denied)
            try:
                body = {"type": "auth_ack", "success": ok}
                if user_missing:
                    body["code"] = "account_required"
                    body["error"] = "No account for this sign-in. A new account is required."
                elif denied:
                    body.update(denied)
                elif not ok:
                    body["error"] = "auth_required"
                await websocket.send(json.dumps(body))
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")
            # After the ack: the dashboard ignores state that arrives before it.
            if ok:
                await self._promote_client(websocket)
            return

        handler = self._handlers.get(msg_type) if msg_type else None
        if handler is None:
            return
        # These stay on this machine. A remote peer gets a fixed reply and
        # never reaches the handler, so the body cannot change a password,
        # create an account, or reveal who exists.
        if msg_type in _LOCAL_ONLY_MESSAGES and not peer_is_local(websocket):
            remote_reply = _remote_local_reply(msg_type)
            try:
                await websocket.send(json.dumps({"type": f"{msg_type}_ack", **remote_reply}))
            except Exception:
                pass
            return
        # Authentication logic
        # Sign-in and local setup stay public. They must not wait on the
        # per-process token or on Kraken.
        if msg_type in _PUBLIC_MESSAGES:
            is_authenticated = True
        else:
            is_authenticated = self._client_authenticated(msg)
            # A command carrying a valid credential also promotes the socket,
            # so a client that goes straight to commands still gets state,
            # but only when it may view this engine (H4). Account commands
            # still run for a signed-in non-viewer, without promotion.
            if is_authenticated:
                denied = self._view_denied(websocket, msg)
                if denied is None:
                    await self._promote_client(websocket)
                else:
                    self._hold_signed_in(websocket, denied)
                if denied is not None and msg_type not in ACCOUNT_COMMANDS:
                    try:
                        await websocket.send(
                            json.dumps({"type": f"{msg_type}_ack", "success": False, **denied})
                        )
                    except Exception:
                        pass
                    return

        if not is_authenticated:
            try:
                await websocket.send(
                    json.dumps(
                        {
                            "type": f"{msg_type}_ack",
                            "success": False,
                            "error": "auth_required",
                        }
                    )
                )
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")
            return
        payload = {k: v for k, v in msg.items() if k not in ("type", "auth")}
        try:
            reply = handler(payload)
        except Exception as e:
            reply = {"success": False, "error": f"{type(e).__name__}: {e}"}
        if reply is None:
            return
        if (
            msg_type == "login"
            and not peer_is_local(websocket)
            and isinstance(reply, dict)
            and reply.get("code") == "setup_pending"
        ):
            reply = {"success": False, "error": "Invalid credentials."}
        try:
            ack_type = f"{msg_type}_ack"
            await websocket.send(json.dumps({"type": ack_type, **reply}))
        except Exception:
            # Client likely dropped mid-send — next broadcast will reap it
            pass

    def register_handler(self, msg_type: str, fn) -> None:
        """Route inbound messages with matching `type` to `fn(payload)`."""
        self._handlers[msg_type] = fn

    def broadcast(self, state: dict):
        """Broadcast live tick state to all connected dashboard clients.

        Emits BOTH the legacy raw state and the wrapped `{type: "state",
        data}` form so older and current dashboard readers both work.
        """
        self.latest_state = state
        if not (self._loop and self.clients):
            return
        wrapped = json.dumps({"type": "state", "data": state})
        raw = json.dumps(state)
        for client in list(self.clients):
            asyncio.run_coroutine_threadsafe(self._safe_send(client, raw), self._loop)
            asyncio.run_coroutine_threadsafe(self._safe_send(client, wrapped), self._loop)

    def broadcast_message(self, msg_type: str, payload: dict):
        """Emit a typed message (never wrapped as `state`). Always uses
        the `{type, ...payload}` format.  Safe to call from any thread.
        """
        if not (self._loop and self.clients):
            return
        msg = json.dumps({"type": msg_type, **payload})
        for client in list(self.clients):
            asyncio.run_coroutine_threadsafe(self._safe_send(client, msg), self._loop)

    async def _safe_send(self, client, msg):
        try:
            await client.send(msg)
        except Exception:
            self.clients.discard(client)


if __name__ == "__main__":
    print("========================================")
    print(" HYDRA WebSocket Manager (Multi-Tenant)")
    print("========================================")
    print()
    import logging

    logging.basicConfig(level=logging.INFO)

    # Initialize the database to ensure tables exist
    hydra_auth.init_db()

    port = int(os.environ.get("HYDRA_WS_PORT", 8765))
    # Honour DEFAULT_HOST (loopback unless HYDRA_WS_HOST says otherwise)
    # rather than hardcoding a public bind here.
    server = DashboardBroadcaster(port=port)
    server.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[WS] Shutting down manager...")
        server.stop()
