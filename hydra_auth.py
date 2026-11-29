"""Hydra Authentication and Session Management.

v2.17.1 hardening:
- `SECRET_KEY` and `ENCRYPTION_KEY` persist across restarts via
  `hydra_auth_state.json` (gitignored, 0600 on POSIX). Env vars
  `HYDRA_JWT_SECRET` / `HYDRA_ENCRYPTION_KEY` still take precedence;
  the state file is a fallback so that a forgotten env var does not
  invalidate all sessions or make previously-encrypted API secrets
  undecryptable on the next process start.
- No hardcoded `admin/admin` default. An empty users table gets one
  local admin with a random password that is never printed and never
  sent to the dashboard. That row stays unconfirmed until this machine
  sets a username and password. `HYDRA_ADMIN_PASSWORD`, when set on an
  empty table, seeds `admin` already confirmed. A table that already
  has accounts is marked confirmed and is not replaced. A typed login
  never inserts a user. The sign-in screen on this machine may enter
  that unconfirmed account without the random password. A remote
  socket cannot. `confirm_local_setup` replaces the row; after that,
  only the chosen password works.
  Stored passwords are bcrypt hashes. Nothing in this module returns
  a password, and a hash cannot be turned back into one.
  For manual provisioning use the CLI:
      python hydra_auth.py create-user <username> [--admin]
      python hydra_auth.py reset-password <username>

  A new install keeps the users database, the auth state, and `.env`
  in the per-user runtime directory. An existing file in the repo stays
  there. `python hydra_auth.py` points the path variables at those files.
  Importing this module does not.

v2.36.0 hardening:
- Importing this module touches no disk. The users database and the
  auth state file are created on first use (`_connect`, `_secrets`), so
  a bare `import hydra_auth` (pytest, a tool) no longer plants
  `hydra_users.db` and `hydra_auth_state.json` in the working directory.
  The database is chmod 0600 on POSIX, like the state file.
- Usernames are unique case-insensitively (`COLLATE NOCASE` column plus
  a unique NOCASE index on older databases). A lookup resolves to one
  row: an exact-case match wins, and a name that matches several rows
  only by case resolves to none, so "Auditor" can never sign in as
  "auditor". Writes go by row id. A legacy database that already holds
  case-only duplicates keeps working; it logs the colliding names once
  and cannot gain the index until the operator renames one of them.
- One credential rule for every path (setup, add-account, CLI, password
  change): `username_ok` (letters, digits, `.`, `_`, `-`; starts with a
  letter or digit; at most 64) and `password_problem` (8 or more
  characters, at most 72 UTF-8 bytes, the bcrypt limit).
  `HYDRA_ADMIN_PASSWORD` is an operator seed and is not length-checked.
"""

import base64
import getpass
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Collection, Dict, Optional, Tuple

import jwt
from cryptography.fernet import Fernet
from passlib.context import CryptContext

import hydra_platform

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days

# `python hydra_auth.py` points the path variables at the existing profile
# before they are bound. Importing this module does not create those files.
# An explicit HYDRA_AUTH_* value is kept, including one whose file does not
# exist yet (tests). Unset, the path is the repo file when it exists and
# otherwise the runtime file, never a working-directory name, which would
# plant an empty database beside the process and hide the operator profile.
if __name__ == "__main__":
    # Fill only paths the caller left unset. An explicit path is kept even
    # when that file does not exist yet. apply_runtime_secret_env would
    # replace a missing path with the repo profile, and this CLI would
    # then write the operator database.
    for _key, _kind in (
        ("HYDRA_ENV_PATH", "env"),
        ("HYDRA_AUTH_DB_PATH", "db"),
        ("HYDRA_AUTH_STATE_PATH", "state"),
    ):
        if (os.environ.get(_key) or "").strip():
            continue
        os.environ[_key] = str(hydra_platform.active_secret_path(_kind))


def _bound_secret_path(env_key: str, resolver) -> str:
    override = (os.environ.get(env_key) or "").strip()
    if override:
        return override
    return str(resolver())


DB_PATH = _bound_secret_path("HYDRA_AUTH_DB_PATH", hydra_platform.resolve_auth_db)
AUTH_STATE_PATH = Path(
    _bound_secret_path("HYDRA_AUTH_STATE_PATH", hydra_platform.resolve_auth_state)
)


def _load_state_file() -> dict:
    if not AUTH_STATE_PATH.exists():
        return {}
    try:
        with open(AUTH_STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _persist_state_file(state: dict) -> None:
    try:
        hydra_platform.ensure_secret_parent(AUTH_STATE_PATH)
        tmp = AUTH_STATE_PATH.with_suffix(AUTH_STATE_PATH.suffix + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, AUTH_STATE_PATH)
        try:
            os.chmod(AUTH_STATE_PATH, 0o600)
        except (OSError, NotImplementedError):
            # Windows ACLs differ; best-effort only.
            pass
    except OSError as e:
        print(f"[AUTH] WARNING: could not persist {AUTH_STATE_PATH}: {e}", file=sys.stderr)


def _resolve_secrets() -> Tuple[str, str]:
    """Resolve JWT secret + Fernet encryption key.

    Priority: env var → state file → generate + persist.
    Generation-path emits a single stderr warning telling the operator
    to pin via env var for production.
    """
    state = _load_state_file()
    changed = False

    jwt_secret = os.environ.get("HYDRA_JWT_SECRET") or state.get("jwt_secret")
    if not jwt_secret:
        jwt_secret = os.urandom(32).hex()
        state["jwt_secret"] = jwt_secret
        changed = True
        print(
            f"[AUTH] No HYDRA_JWT_SECRET; generated and persisted to "
            f"{AUTH_STATE_PATH}. Pin HYDRA_JWT_SECRET for production.",
            file=sys.stderr,
        )

    enc_key = os.environ.get("HYDRA_ENCRYPTION_KEY") or state.get("encryption_key")
    if not enc_key:
        enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        state["encryption_key"] = enc_key
        changed = True
        print(
            f"[AUTH] No HYDRA_ENCRYPTION_KEY; generated and persisted to "
            f"{AUTH_STATE_PATH}. Pin HYDRA_ENCRYPTION_KEY for production.",
            file=sys.stderr,
        )

    if changed:
        _persist_state_file(state)

    return jwt_secret, enc_key


def _build_fernet(key: str):
    """None when the key cannot encrypt. Sign-in must still work."""
    try:
        return Fernet(key.encode() if isinstance(key, str) else key)
    except Exception as e:
        print(
            "[AUTH] WARNING: encryption key is unusable "
            f"({type(e).__name__}). Sign-in still works. Stored API secrets "
            "cannot be read until HYDRA_ENCRYPTION_KEY or "
            f"{AUTH_STATE_PATH} holds a valid Fernet key.",
            file=sys.stderr,
        )
        return None


_SECRETS_LOCK = threading.Lock()
_SECRETS: Optional[Tuple[str, str, object]] = None


def _secrets() -> Tuple[str, str, object]:
    """(jwt secret, encryption key, fernet), resolved on first use.

    Resolving at import wrote `hydra_auth_state.json` into whatever
    directory imported this module (M1, v2.36.0).
    """
    global _SECRETS
    if _SECRETS is None:
        with _SECRETS_LOCK:
            if _SECRETS is None:
                jwt_secret, enc_key = _resolve_secrets()
                _SECRETS = (jwt_secret, enc_key, _build_fernet(enc_key))
    return _SECRETS


def _fernet():
    """The module's Fernet, honouring an explicit `hydra_auth.fernet = ...`."""
    if "fernet" in globals():
        return globals()["fernet"]
    return _secrets()[2]


def encryption_ready() -> bool:
    """True when saved API secrets can be encrypted and read."""
    return _fernet() is not None


def _jwt_secret() -> str:
    if "SECRET_KEY" in globals():
        return globals()["SECRET_KEY"]
    return _secrets()[0]


def __getattr__(name):
    # PEP 562: `hydra_auth.SECRET_KEY` / `.ENCRYPTION_KEY` / `.fernet` keep
    # working for callers and tests without resolving them at import.
    if name == "SECRET_KEY":
        return _secrets()[0]
    if name == "ENCRYPTION_KEY":
        return _secrets()[1]
    if name == "fernet":
        return _secrets()[2]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

MIN_PASSWORD_LEN = 8
MAX_PASSWORD_BYTES = 72  # bcrypt ignores everything after byte 72
MAX_USERNAME_LEN = 64


def username_ok(name) -> bool:
    """Letters, digits, `.`, `_`, `-`; starts with a letter or digit; 1–64."""
    if not isinstance(name, str) or not name or len(name) > MAX_USERNAME_LEN:
        return False
    first = name[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        return False
    for ch in name[1:]:
        if not (("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._-"):
            return False
    return True


USERNAME_RULE = "Use a username of letters, numbers, and . _ -"
# The CLI's rejection text, a literal on purpose (see _read_cli_password).
# tests/test_account_hardening.py keeps it equal to the two limits above.
CLI_LENGTH_RULE = "at least 8 characters and at most 72 bytes"


def password_problem(password) -> Optional[str]:
    """None when `password` is acceptable, else the message to show."""
    if not isinstance(password, str) or not password:
        return "Missing password"
    if len(password) < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters"
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return f"Password must be at most {MAX_PASSWORD_BYTES} bytes"
    return None


_DB_LOCK = threading.Lock()
_DB_READY: set = set()


def _connect(timeout: float = 5) -> sqlite3.Connection:
    """Open DB_PATH, creating and migrating it once per process and path."""
    path = DB_PATH
    if path not in _DB_READY:
        with _DB_LOCK:
            if path not in _DB_READY:
                init_db()
    return sqlite3.connect(path, timeout=timeout)


def _ensure_setup_column(conn: sqlite3.Connection) -> None:
    """Existing accounts are confirmed. A new install sets the flag itself."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "setup_confirmed" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN setup_confirmed INTEGER NOT NULL DEFAULT 1")


def case_duplicate_usernames(conn: Optional[sqlite3.Connection] = None) -> list:
    """Groups of stored usernames that differ only by case. Never passwords."""
    own = conn is None
    if own:
        conn = _connect()
    try:
        rows = conn.execute(
            "SELECT username FROM users WHERE lower(username) IN ("
            "SELECT lower(username) FROM users GROUP BY lower(username) "
            "HAVING COUNT(*) > 1) ORDER BY lower(username), username"
        ).fetchall()
    finally:
        if own:
            conn.close()
    groups: Dict[str, list] = {}
    for (name,) in rows:
        groups.setdefault(name.lower(), []).append(name)
    return list(groups.values())


def _ensure_nocase_index(conn: sqlite3.Connection) -> bool:
    """Case-insensitive uniqueness for a database created before v2.36.0.

    Refuses (returns False, logs the names) when case-only duplicates
    already exist: the operator picks which account keeps the name.
    """
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS users_username_nocase "
            "ON users(username COLLATE NOCASE)"
        )
        return True
    except sqlite3.IntegrityError:
        groups = case_duplicate_usernames(conn)
        print(
            "[AUTH] WARNING: these usernames differ only by case: "
            + "; ".join(", ".join(g) for g in groups)
            + ". Each signs in only with its exact spelling until one is renamed "
            f"(sqlite3 {DB_PATH} \"UPDATE users SET username='<new>' WHERE "
            "username='<old>'\").",
            file=sys.stderr,
        )
        return False


def _restrict_db_file(path: str) -> None:
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        # Windows ACLs differ; best-effort only.
        pass


def init_db():
    """Initialize the SQLite database for user credentials.

    An empty table with `HYDRA_ADMIN_PASSWORD` set seeds a confirmed
    admin. Otherwise it seeds one unconfirmed local admin whose password
    is random and is not printed. A table that already has rows is left
    in place and marked confirmed.
    """
    path = DB_PATH
    hydra_platform.ensure_secret_parent(path)
    conn = sqlite3.connect(path, timeout=5)
    try:
        _restrict_db_file(path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT DEFAULT 'user',
                created_at REAL,
                setup_confirmed INTEGER NOT NULL DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS api_keys (
                user_id INTEGER NOT NULL,
                exchange TEXT NOT NULL,
                api_key TEXT NOT NULL,
                api_secret_encrypted TEXT NOT NULL,
                created_at REAL,
                PRIMARY KEY (user_id, exchange),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        _ensure_setup_column(conn)
        _ensure_nocase_index(conn)
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count == 0:
            admin_password = os.environ.get("HYDRA_ADMIN_PASSWORD")
            if admin_password:
                admin_hash = pwd_context.hash(admin_password)
                conn.execute(
                    "INSERT INTO users "
                    "(username, password_hash, role, created_at, setup_confirmed) "
                    "VALUES (?, ?, ?, ?, 1)",
                    ("admin", admin_hash, "admin", time.time()),
                )
                print("[AUTH] Seeded admin user from HYDRA_ADMIN_PASSWORD.", file=sys.stderr)
            else:
                # Random name and password. Neither is printed or returned.
                conn.execute(
                    "INSERT INTO users "
                    "(username, password_hash, role, created_at, setup_confirmed) "
                    "VALUES (?, ?, ?, ?, 0)",
                    (
                        secrets.token_hex(8),
                        pwd_context.hash(secrets.token_urlsafe(32)),
                        "admin",
                        time.time(),
                    ),
                )
                print("[AUTH] This machine is waiting for local setup.", file=sys.stderr)
        conn.commit()
    finally:
        conn.close()
    first = path not in _DB_READY
    _DB_READY.add(path)
    if first:
        _audit_legacy_default_admin()


def _resolve_rows(rows: list, username: str) -> Optional[tuple]:
    """One row for `username`: the exact-case match, or the only match.

    Several case-insensitive matches with no exact one resolve to None
    so a sign-in can never land on a different account (H3, v2.36.0).
    """
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    exact = [r for r in rows if r[1] == username]
    return exact[0] if len(exact) == 1 else None


def _lookup(conn: sqlite3.Connection, username: str, columns: str = "id, username, role"):
    username = (username or "").strip()
    if not username:
        return None
    rows = conn.execute(
        f"SELECT {columns} FROM users WHERE username = ? COLLATE NOCASE",
        (username,),
    ).fetchall()
    return _resolve_rows(rows, username)


def create_user(username: str, password: str, role: str = "user") -> bool:
    """Create a new user. Returns True if successful, False if exists.

    Refuses while local setup is still pending so a second row cannot
    hide the unconfirmed account. Claim that row with confirm_local_setup.
    """
    username = (username or "").strip()
    if not username_ok(username) or password_problem(password) or setup_pending():
        return False
    if role not in ("admin", "user"):
        return False
    password_hash = pwd_context.hash(password)
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        taken = conn.execute(
            "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (username,)
        ).fetchone()
        if taken:
            conn.rollback()
            return False
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
            (username, password_hash, role, time.time()),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    finally:
        conn.close()


def set_password(username: str, password: str) -> bool:
    """Replace the stored hash for one existing user. False if not found.

    Updates by row id after resolving the name, so `bob` never rewrites
    `BOB` as well. Applies `password_problem`, the same rule as setup.
    """
    if password_problem(password):
        return False
    user = get_user(username)
    if not user:
        return False
    return set_password_by_id(user["id"], password)


def set_password_by_id(user_id: int, password: str) -> bool:
    if password_problem(password):
        return False
    password_hash = pwd_context.hash(password)
    conn = _connect()
    try:
        c = conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, int(user_id)),
        )
        conn.commit()
        return c.rowcount == 1
    finally:
        conn.close()


def authenticate_user(username: str, password: str) -> Optional[Dict]:
    """Verify credentials and return user info if valid."""
    username = (username or "").strip()
    if not isinstance(password, str):
        password = ""
    conn = _connect()
    try:
        user = _lookup(conn, username, "id, username, password_hash, role")
    finally:
        conn.close()

    if not user:
        # Same bcrypt cost as a real check, so response time does not tell
        # an unknown name from a wrong password (L16).
        try:
            pwd_context.dummy_verify()
        except Exception:
            pass
        return None

    user_id, u_name, p_hash, role = user
    try:
        verified = pwd_context.verify(password, p_hash)
    except Exception as e:
        import logging

        # A reset that left a non-bcrypt hash must not take the login
        # server down. The caller reports it as a failed sign-in.
        logging.error(
            "password verify failed for %s: %s",
            u_name,
            type(e).__name__,
        )
        return None
    if verified:
        return {"id": user_id, "username": u_name, "role": role}
    return None


def create_access_token(data: dict) -> str:
    """Generate a JWT token for the session."""
    to_encode = data.copy()
    expire = time.time() + (ACCESS_TOKEN_EXPIRE_MINUTES * 60)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, _jwt_secret(), algorithm=JWT_ALGORITHM)
    return encoded_jwt


def verify_token(token: str) -> Optional[Dict]:
    """Verify a JWT token and return payload."""
    try:
        payload = jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.PyJWTError:
        return None


def save_api_keys(user_id: int, exchange: str, api_key: str, api_secret: str) -> bool:
    """Securely encrypt and save API keys for a user/exchange."""
    f = _fernet()
    if f is None:
        import logging

        logging.error("Refusing to save API keys: encryption key is unusable")
        return False
    encrypted_secret = f.encrypt(api_secret.encode()).decode()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO api_keys (user_id, exchange, api_key, api_secret_encrypted, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, exchange) DO UPDATE SET
            api_key = excluded.api_key,
            api_secret_encrypted = excluded.api_secret_encrypted,
            created_at = excluded.created_at
        """,
            (user_id, exchange, api_key, encrypted_secret, time.time()),
        )
        conn.commit()
        return True
    except Exception as e:
        import logging

        logging.error(f"Failed to save API keys: {e}")
        return False
    finally:
        conn.close()


def get_api_keys(user_id: int, exchange: str) -> Optional[Dict[str, str]]:
    """Retrieve and decrypt API keys for a user/exchange."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT api_key, api_secret_encrypted FROM api_keys WHERE user_id = ? AND exchange = ?",
            (user_id, exchange),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return None

    api_key, encrypted_secret = row
    f = _fernet()
    if f is None:
        return None
    try:
        decrypted_secret = f.decrypt(encrypted_secret.encode()).decode()
        return {"api_key": api_key, "api_secret": decrypted_secret}
    except Exception as e:
        import logging

        logging.error(f"Failed to decrypt API secret for user {user_id}: {e}")
        return None


def get_api_keys_by_username(username: str, exchange: str) -> Optional[Dict[str, str]]:
    """Retrieve API keys using username instead of user_id."""
    user = get_user(username)
    if not user:
        return None
    return get_api_keys(user["id"], exchange)


def _assign_saved(name: str, value: str, written: list, *, overwrite: bool) -> None:
    """Set one credential. `overwrite` replaces a value that is already set.

    An empty value is ignored. `written` gets `name` only when the process
    value changes. The value itself is never logged.
    """
    if not value:
        return
    current = os.environ.get(name)
    if current and not overwrite:
        return
    if current != value:
        written.append(name)
    os.environ[name] = value


def apply_saved_profile_to_environ(protected: Optional[Collection[str]] = None) -> list:
    """Load the one confirmed admin's keys into this process.

    Returns the environment names whose values changed. Nothing is written
    to disk and nothing is logged. Zero or many confirmed admins leave the
    environment as it is.

    `protected is None` keeps the historical rule: a variable that is
    already set stays. Pass the names that were set before `.env` was read
    and a saved key replaces every other credential, which is how a key
    rotated in Settings wins over a stale `.env`. A saved exchange pair is
    applied together: if either name is protected, the pair is left as it
    is, so a shell key is never signed with a different secret.
    """
    written: list = []
    if _fernet() is None:
        return written
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' AND setup_confirmed = 1"
        ).fetchall()
    finally:
        conn.close()
    if len(rows) != 1:
        return written
    user_id = rows[0][0]
    for exchange, key_name, secret_name in (
        ("kraken", "KRAKEN_API_KEY", "KRAKEN_API_SECRET"),
        ("coinbase", "COINBASE_API_KEY", "COINBASE_API_SECRET"),
    ):
        saved = get_api_keys(user_id, exchange)
        if not saved:
            continue
        # None: fill each empty side. A protected name locks the whole pair.
        overwrite = (
            protected is not None and key_name not in protected and secret_name not in protected
        )
        if protected is not None and not overwrite:
            continue
        _assign_saved(key_name, saved.get("api_key") or "", written, overwrite=overwrite)
        _assign_saved(secret_name, saved.get("api_secret") or "", written, overwrite=overwrite)
    apply_ai_keys_to_environ(user_id, protected, written)
    return written


# Every environment variable that carries an exchange or AI credential.
# An engine run for a non-admin account starts with none of them
# (prepare_account_environ, and the Settings launcher's child env).
# The tuple lives on hydra_platform so the agent can snapshot it before
# this module is imported (import binds DB_PATH).
CREDENTIAL_ENV = hydra_platform.CREDENTIAL_ENV


def runs_for_operator(username: Optional[str]) -> bool:
    """True when an engine for `username` may use the operator's credentials.

    No --user (the operator's own engine) or an admin account: yes. Any other
    account, including one the DB does not know: no (fail closed).
    """
    if not username:
        return True
    user = get_user(username)
    return bool(user) and user.get("role") == "admin"


def prepare_account_environ(username: Optional[str]) -> bool:
    """Load the credentials an engine for `username` may use. Returns operator?

    The operator (or an admin): the saved admin profile, as before; a
    variable already set wins. Any other account: every inherited
    credential is removed first, then only that account's own saved AI keys
    load (its Kraken key is injected by the caller). Never reads or prints a
    secret value.
    """
    if runs_for_operator(username):
        apply_saved_profile_to_environ()
        return True
    for name in CREDENTIAL_ENV:
        os.environ.pop(name, None)
    apply_ai_keys_for_username(username or "")
    return False


# AI provider keys saved from Settings (v2.36.0). Stored like exchange
# keys: the key itself encrypted in api_secret_encrypted, a masked hint in
# api_key. Loaded into the process at start. A name passed in `protected`
# (already set before `.env`) wins; otherwise the saved key does.
AI_PROVIDER_ENV = {"anthropic": "ANTHROPIC_API_KEY", "xai": "XAI_API_KEY"}


def apply_ai_keys_to_environ(
    user_id: int,
    protected: Optional[Collection[str]] = None,
    written: Optional[list] = None,
) -> list:
    """Load one account's saved AI keys. Returns the providers loaded.

    `protected is None`: a variable that is already set stays. A set of
    names that were in the environment before `.env` was read lets the
    saved key replace any other value. `written`, when passed, records
    names whose values changed.
    """
    loaded = []
    for provider, env_name in AI_PROVIDER_ENV.items():
        overwrite = protected is not None and env_name not in protected
        current = os.environ.get(env_name)
        if current and not overwrite:
            continue
        saved = get_api_keys(user_id, provider)
        secret = saved.get("api_secret") if saved else ""
        if not secret:
            continue
        if current != secret:
            os.environ[env_name] = secret
            if written is not None:
                written.append(env_name)
        loaded.append(provider)
    return loaded


def apply_ai_keys_for_username(username: str) -> list:
    user = get_user(username)
    return apply_ai_keys_to_environ(user["id"]) if user else []


def setup_pending() -> bool:
    """True only when the single account has not been confirmed."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT setup_confirmed FROM users").fetchall()
    finally:
        conn.close()
    return len(rows) == 1 and int(rows[0][0] or 0) == 0


def pending_setup_user() -> Optional[Dict]:
    """The one unconfirmed account, or None. No password and no hash.

    A confirmed profile returns None. This does not insert a row.
    """
    conn = _connect()
    try:
        rows = conn.execute("SELECT id, username, role, setup_confirmed FROM users").fetchall()
    finally:
        conn.close()
    if len(rows) != 1 or int(rows[0][3] or 0) != 0:
        return None
    return {"id": rows[0][0], "username": rows[0][1], "role": rows[0][2] or "admin"}


def profile_usernames() -> list:
    """Confirmed sign-in names. The first-run row is not listed.

    The caller may show these to a local operator. The list has no
    password, no hash, and no other column.
    """
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT username FROM users WHERE setup_confirmed = 1 ORDER BY username COLLATE NOCASE"
        ).fetchall()
    finally:
        conn.close()
    return [row[0] for row in rows if row and isinstance(row[0], str) and row[0]]


def confirm_local_setup(
    username: str,
    password: str,
    role: Optional[str] = None,
) -> Optional[Dict]:
    """Replace the one unconfirmed account. None when setup is not pending.

    Does not reveal the previous username. `role`, when passed, is
    `admin` or `user`; otherwise the seeded role is kept.
    """
    username = (username or "").strip()
    if not username_ok(username) or password_problem(password):
        return None
    if role is not None and role not in ("admin", "user"):
        return None
    try:
        password_hash = pwd_context.hash(password)
    except Exception:
        return None
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT id, setup_confirmed FROM users").fetchall()
        if len(rows) != 1 or int(rows[0][1] or 0) != 0:
            conn.rollback()
            return None
        user_id = rows[0][0]
        if role is None:
            conn.execute(
                "UPDATE users SET username = ?, password_hash = ?, "
                "setup_confirmed = 1 WHERE id = ?",
                (username, password_hash, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET username = ?, password_hash = ?, role = ?, "
                "setup_confirmed = 1 WHERE id = ?",
                (username, password_hash, role, user_id),
            )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return None
    finally:
        conn.close()
    return get_user(username)


def has_confirmed_admin() -> bool:
    """True when at least one confirmed account has the admin role."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM users WHERE role = 'admin' AND setup_confirmed = 1 LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def count_users() -> int:
    conn = _connect()
    try:
        row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        return int(row[0] if row else 0)
    finally:
        conn.close()


def user_exists(username: str) -> bool:
    return get_user(username) is not None


def get_user(username: str) -> Optional[Dict]:
    """id, username, and role from the database. No password.

    Resolves as sign-in does: exact case first, never an ambiguous row.
    """
    username = (username or "").strip()
    if not username:
        return None
    conn = _connect()
    try:
        row = _lookup(conn, username)
    finally:
        conn.close()
    if not row:
        return None
    return {"id": row[0], "username": row[1], "role": row[2]}


def kraken_key_status(username: str, exchange: str = "kraken") -> str:
    """`ready`, `missing`, or `unreadable`. Never raises or returns secrets."""
    f = _fernet()
    if f is None:
        return "unreadable"
    user = get_user(username)
    if not user:
        return "missing"
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT api_secret_encrypted FROM api_keys WHERE user_id = ? AND exchange = ?",
            (user["id"], exchange),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return "missing"
    try:
        f.decrypt(str(row[0]).encode())
    except Exception:
        return "unreadable"
    return "ready"


def _read_cli_password(username: str) -> Optional[str]:
    password = os.environ.get("HYDRA_NEW_USER_PASSWORD") or getpass.getpass(
        f"Password for {username}: "
    )
    # Print a fixed literal, never password_problem()'s return: CodeQL treats
    # anything derived from the password as sensitive (py/clear-text-logging).
    if password_problem(password):
        print(f"[AUTH] Password rejected: use {CLI_LENGTH_RULE}.", file=sys.stderr)
        return None
    return password


def _cli_create_user(argv):
    if len(argv) < 1:
        print("usage: python hydra_auth.py create-user <username> [--admin]", file=sys.stderr)
        return 2
    username = argv[0].strip()
    if not username_ok(username):
        print(f"[AUTH] {USERNAME_RULE}.", file=sys.stderr)
        return 2
    role = "admin" if "--admin" in argv[1:] else "user"
    password = _read_cli_password(username)
    if password is None:
        return 2
    if setup_pending():
        if confirm_local_setup(username, password, role=role):
            label = "admin user" if role == "admin" else "user"
            print(f"[AUTH] Created {label} '{username}'.")
            return 0
        print("[AUTH] Could not save this account.", file=sys.stderr)
        return 1
    if create_user(username, password, role=role):
        label = "admin user" if role == "admin" else "user"
        print(f"[AUTH] Created {label} '{username}'.")
        return 0
    existing = get_user(username)
    shown = existing["username"] if existing else username
    print(
        f"[AUTH] User '{shown}' already exists (names ignore case). "
        f"Password was NOT changed. Reset with: "
        f"python hydra_auth.py reset-password {username}",
        file=sys.stderr,
    )
    return 1


def _cli_reset_password(argv):
    if len(argv) < 1:
        print("usage: python hydra_auth.py reset-password <username>", file=sys.stderr)
        return 2
    username = argv[0].strip()
    user = get_user(username)
    if not user:
        print(
            f"[AUTH] User '{username}' not found (or the name matches several "
            "accounts by case; give the exact spelling).",
            file=sys.stderr,
        )
        return 1
    password = _read_cli_password(user["username"])
    if password is None:
        return 2
    if set_password_by_id(user["id"], password):
        print(f"[AUTH] Reset password for '{user['username']}'.")
        return 0
    print(f"[AUTH] Could not save the password for '{user['username']}'.", file=sys.stderr)
    return 1


def _audit_legacy_default_admin():
    """Warn operators whose DB was seeded by the pre-v2.17.1 default.

    Pre-v2.17.1, init_db() silently seeded an `admin`/`admin` row whenever
    the users table was empty. An install that ran any earlier release now
    has a known, published admin credential. Detect and warn on every
    startup until rotated.
    """
    try:
        if authenticate_user("admin", "admin") is not None:
            print(
                "[AUTH] WARNING: 'admin'/'admin' still authenticates against "
                f"{DB_PATH}. This is the insecure default removed in v2.17.1. "
                "Rotate now: delete the admin row (e.g. "
                "`sqlite3 hydra_users.db \"DELETE FROM users WHERE username='admin'\"`) "
                "and recreate via `python hydra_auth.py create-user admin --admin`.",
                file=sys.stderr,
            )
    except Exception:
        # DB not yet ready or locked — don't block module import.
        pass


# No module-load init: the database is created on first use (`_connect`).


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "create-user":
        sys.exit(_cli_create_user(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "reset-password":
        sys.exit(_cli_reset_password(sys.argv[2:]))
    print(
        "usage: python hydra_auth.py create-user <username> [--admin]\n"
        "       python hydra_auth.py reset-password <username>",
        file=sys.stderr,
    )
    sys.exit(2)
