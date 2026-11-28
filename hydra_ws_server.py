"""Hydra WebSocket Server."""

import asyncio
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import hydra_auth
import hydra_platform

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
_COINBASE_KEY_NAME = re.compile(r"^organizations/[A-Za-z0-9_-]{1,80}/apiKeys/[A-Za-z0-9_-]{1,80}$")
_PROFILE_EXCHANGES = frozenset({"kraken", "coinbase"})


def _username_ok(name: str) -> bool:
    if not name or len(name) > 64:
        return False
    first = name[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        return False
    for ch in name[1:]:
        if not (("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._-"):
            return False
    return True


def normalize_coinbase_secret(secret: str) -> str:
    """PEM text with real newlines. Rejects anything that is not a key block."""
    if not isinstance(secret, str):
        raise ValueError("invalid env value")
    text = secret.replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\\n" in text:
        text = text.replace("\\n", "\n").strip()
    if len(text) > 8000 or "\x00" in text:
        raise ValueError("invalid env value")
    lines = text.split("\n")
    begin = lines[0]
    if begin == "-----BEGIN EC PRIVATE KEY-----":
        end = "-----END EC PRIVATE KEY-----"
    elif begin == "-----BEGIN PRIVATE KEY-----":
        end = "-----END PRIVATE KEY-----"
    else:
        raise ValueError("invalid env value")
    if len(lines) < 3 or lines[-1] != end:
        raise ValueError("invalid env value")
    for line in lines[1:-1]:
        if not line or not re.fullmatch(r"[A-Za-z0-9+/=]+", line):
            raise ValueError("invalid env value")
    return "\n".join(lines) + "\n"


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


def write_profile_env(updates: dict, path: Optional[Path] = None) -> None:
    """Replace named lines in the env file. Other lines stay. Does not log values."""
    if not updates:
        raise ValueError("invalid env value")
    for name, value in updates.items():
        _env_line_ok(name, value)
    path = Path(path) if path is not None else hydra_platform.resolve_env_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen = set()
    out = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        for name, value in updates.items():
            prefix = name + "="
            if stripped.startswith(prefix) or stripped.startswith("export " + prefix):
                stored = '"' + value + '"' if name == "COINBASE_API_SECRET" else value
                out.append(f"{name}={stored}")
                seen.add(name)
                replaced = True
                break
        if not replaced:
            out.append(line)
    for name, value in updates.items():
        if name not in seen:
            stored = '"' + value + '"' if name == "COINBASE_API_SECRET" else value
            out.append(f"{name}={stored}")
    text = "\n".join(out)
    if not text.endswith("\n"):
        text += "\n"
    tmp = path.with_name(path.name + ".tmp")
    # Launcher profile. Mode 0600 and gitignored. The account copy is encrypted.
    # codeql[py/clear-text-storage-sensitive-data]
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        pass


def write_kraken_env(api_key: str, api_secret: str, path: Optional[Path] = None) -> None:
    """Replace the two Kraken lines in the env file."""
    write_profile_env(
        {"KRAKEN_API_KEY": api_key, "KRAKEN_API_SECRET": api_secret},
        path,
    )


def write_coinbase_env(api_key: str, api_secret: str, path: Optional[Path] = None) -> str:
    """Store a Coinbase view key. Returns the PEM. Does not place an order.

    The env line is one quoted value with escaped newlines. The caller
    keeps the real PEM for the encrypted account row.
    """
    pem = normalize_coinbase_secret(api_secret)
    key_name = api_key.strip() if isinstance(api_key, str) else api_key
    write_profile_env(
        {
            "COINBASE_API_KEY": key_name,
            "COINBASE_API_SECRET": pem.strip().replace("\n", "\\n"),
        },
        path,
    )
    return pem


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

    def __init__(self, host: str = None, port: int = 8765):
        if host is None:
            host = self.DEFAULT_HOST
        self.host = host
        self.port = port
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
        self.next_agent_port = 8766
        self.production_mode = os.environ.get("HYDRA_PRODUCTION", "0") == "1"
        # Freshly generated per-process token. Inbound command messages
        # must include this exact value in their `auth` field — defends
        # the dispatch channel against dashboard-XSS-chain attacks even
        # though the socket is bound to 127.0.0.1.
        self.auth_token = secrets.token_hex(32)
        # Admin key save writes this file. Repo .env when that file exists.
        self.env_path = hydra_platform.resolve_env_file()
        # Seconds a socket may sit unauthenticated before it is closed.
        self.auth_grace_s = float(os.environ.get("HYDRA_WS_AUTH_GRACE_S", "10"))
        self._write_token_files()

        # Register core auth handlers
        self.register_handler("login", self._handle_login)
        self.register_handler("setup_status", self._handle_setup_status)
        self.register_handler("confirm_setup", self._handle_confirm_setup)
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

    def _handle_login(self, payload: dict) -> dict:
        username = (payload.get("username") or "").strip()
        password = payload.get("password") or ""
        if not username or not password:
            return {"success": False, "error": "Missing credentials"}

        if hydra_auth.setup_pending():
            return {
                "success": False,
                "error": "Confirm setup on this machine before signing in.",
                "code": "setup_pending",
            }
        user = hydra_auth.authenticate_user(username, password)
        if user:
            return self._login_ok(user)
        if hydra_auth.user_exists(username):
            return {
                "success": False,
                "error": (
                    "Invalid credentials. Reset an existing account with: "
                    "python hydra_auth.py reset-password <username>"
                ),
            }
        return {"success": False, "error": "No account for this username."}

    def _handle_setup_status(self, _payload: dict) -> dict:
        """Boolean only. The request body is ignored."""
        return {"success": True, "setup_pending": bool(hydra_auth.setup_pending())}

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
        if len(password) < 8:
            return {
                "success": False,
                "error": "Password must be at least 8 characters",
                "setup_pending": True,
            }
        if not _username_ok(username):
            return {
                "success": False,
                "error": "Use a username of letters, numbers, and . _ -",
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

    def _handle_change_password(self, payload: dict) -> dict:
        jwt_token = payload.get("jwt")
        if not jwt_token:
            return {"success": False, "error": "Unauthorized"}
        user_info = hydra_auth.verify_token(jwt_token)
        if not user_info:
            return {"success": False, "error": "Invalid token"}
        username = user_info.get("sub") or ""
        if not hydra_auth.user_exists(username):
            return self._account_required()
        blocked = self._other_account(
            payload,
            username,
            "You can only change your own password",
        )
        if blocked:
            return blocked
        current = payload.get("current_password") or ""
        new_password = payload.get("new_password") or ""
        if not current or not new_password:
            return {"success": False, "error": "Missing password"}
        if not hydra_auth.authenticate_user(username, current):
            return {"success": False, "error": "Current password is wrong"}
        if not hydra_auth.set_password(username, new_password):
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
        username = (payload.get("username") or "").strip()
        password = payload.get("password") if isinstance(payload.get("password"), str) else ""
        if not username or not password:
            return {"success": False, "error": "Missing credentials"}
        if len(password) < 8:
            return {"success": False, "error": "Password must be at least 8 characters"}
        if not hydra_auth.create_user(username, password, role="user"):
            return {"success": False, "error": "That username already exists"}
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
        conn = sqlite3.connect(hydra_auth.DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
            (username,),
        )
        row = c.fetchone()
        conn.close()

        if not row:
            return {"success": False, "error": "User not found"}

        user_id = row[0]
        api_key = payload.get("api_key")
        api_secret = payload.get("api_secret")
        raw_exchange = payload.get("exchange") or "kraken"
        exchange = raw_exchange.strip().lower() if isinstance(raw_exchange, str) else ""
        if exchange not in _PROFILE_EXCHANGES:
            return {
                "success": False,
                "error": "Hydra saves Kraken and Coinbase profiles only",
            }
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
                stored_key = api_key
                stored_secret = api_secret
                _env_line_ok("KRAKEN_API_KEY", stored_key)
                _env_line_ok("KRAKEN_API_SECRET", stored_secret)
        except ValueError:
            if exchange == "coinbase":
                message = (
                    "Paste the Coinbase key name and the EC private key from the downloaded JSON."
                )
            else:
                message = "That key uses a character the environment file cannot store."
            return {"success": False, "error": message, "exchange": exchange}

        caller = hydra_auth.get_user(username or "")
        env_saved = False
        if caller and caller.get("role") == "admin":
            try:
                if exchange == "coinbase":
                    stored_secret = write_coinbase_env(
                        stored_key,
                        stored_secret,
                        getattr(self, "env_path", None),
                    )
                else:
                    write_kraken_env(
                        stored_key,
                        stored_secret,
                        getattr(self, "env_path", None),
                    )
                env_saved = True
            except ValueError:
                return {
                    "success": False,
                    "error": "That key uses a character the environment file cannot store.",
                    "exchange": exchange,
                }
            except OSError:
                return {
                    "success": False,
                    "error": "Could not write the environment file.",
                    "exchange": exchange,
                }
        account_saved = False
        if hydra_auth.fernet is not None:
            account_saved = bool(
                hydra_auth.save_api_keys(user_id, exchange, stored_key, stored_secret)
            )
        if not env_saved and not account_saved:
            if hydra_auth.fernet is None:
                message = "Encryption key is unusable. Sign-in works; the keys were not saved."
            else:
                message = "Could not save API keys"
            return {
                "success": False,
                "error": message,
                "exchange": exchange,
            }
        return {
            "success": True,
            "exchange": exchange,
            "env_saved": env_saved,
            "account_saved": account_saved,
            "restart_required": env_saved,
        }

    def _handle_start_agent(self, payload: dict) -> dict:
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
            "You can only start an agent for your own account",
        )
        if blocked:
            return blocked
        if username in self.active_agents:
            # Agent already running for this user
            return {"success": True, "port": self.active_agents[username]["port"]}

        port = self.next_agent_port
        self.next_agent_port += 1

        # Spawn the agent process
        try:
            # Pass --user to trigger API key injection, and --ws-port for its isolated UI feed
            cmd = ["python", "hydra_agent.py", "--user", username, "--ws-port", str(port)]
            if payload.get("paper"):
                cmd.append("--paper")
            if payload.get("resume"):
                cmd.append("--resume")

            proc = subprocess.Popen(cmd)
            self.active_agents[username] = {"process": proc, "port": port}
            return {"success": True, "port": port}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _handle_stop_agent(self, payload: dict) -> dict:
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
            "You can only stop an agent for your own account",
        )
        if blocked:
            return blocked
        if username not in self.active_agents:
            return {"success": False, "error": "Agent not running"}

        proc_info = self.active_agents.pop(username)
        try:
            proc_info["process"].terminate()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _write_token_files(self) -> None:
        payload = json.dumps({"token": self.auth_token})
        for path in self.TOKEN_FILES:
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
        print("\n[WS] Terminating all active agent sub-processes...")
        for username, info in list(self.active_agents.items()):
            try:
                proc = info["process"]
                print(f"  [WS] Terminating agent for user: {username} (PID: {proc.pid})")
                proc.terminate()
            except Exception as e:
                print(f"  [WS] Error terminating agent for {username}: {e}")

        self.active_agents.clear()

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

    def _client_authenticated(self, msg: dict) -> bool:
        """True when `msg` carries a valid credential for this process."""
        if self.production_mode:
            jwt_token = msg.get("jwt")
            return bool(jwt_token and hydra_auth.verify_token(jwt_token))
        provided = msg.get("auth", "")
        return isinstance(provided, str) and secrets.compare_digest(provided, self.auth_token)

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
            if ok:
                await self._promote_client(websocket)
            try:
                body = {"type": "auth_ack", "success": ok}
                if user_missing:
                    body["code"] = "account_required"
                    body["error"] = "No account for this sign-in. A new account is required."
                elif not ok:
                    body["error"] = "auth_required"
                await websocket.send(json.dumps(body))
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")
            return

        handler = self._handlers.get(msg_type) if msg_type else None
        if handler is None:
            return
        # Setup is public on this machine only. A remote peer learns nothing
        # and cannot replace the unconfirmed account.
        if msg_type in ("setup_status", "confirm_setup") and not peer_is_local(websocket):
            if msg_type == "setup_status":
                remote_reply = {"success": True, "setup_pending": False}
            else:
                remote_reply = {
                    "success": False,
                    "error": "Setup stays on this machine.",
                }
            try:
                await websocket.send(json.dumps({"type": f"{msg_type}_ack", **remote_reply}))
            except Exception:
                pass
            return
        # Authentication logic
        # Sign-in and local setup stay public. They must not wait on the
        # per-process token or on Kraken.
        if msg_type in ("login", "setup_status", "confirm_setup"):
            is_authenticated = True
        else:
            is_authenticated = self._client_authenticated(msg)
            # A command carrying a valid credential also promotes the socket,
            # so a client that goes straight to commands still gets state.
            if is_authenticated:
                await self._promote_client(websocket)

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
