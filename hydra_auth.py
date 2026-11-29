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
  never inserts a user.
  For manual provisioning use the CLI:
      python hydra_auth.py create-user <username> [--admin]
      python hydra_auth.py reset-password <username>

  A new install keeps the users database, the auth state, and `.env`
  in the per-user runtime directory. An existing file in the repo stays
  there. `python hydra_auth.py` points the path variables at those files.
  Importing this module does not.
"""

import base64
import getpass
import json
import os
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

import jwt
from cryptography.fernet import Fernet
from passlib.context import CryptContext

import hydra_platform

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days

# `python hydra_auth.py` on a new install uses the runtime directory.
# Importing this module (tests, the agent) does not redirect: the agent
# and the launchers set HYDRA_AUTH_* before this import when they are
# the process entry. An existing repo file is left where it is.
if __name__ == "__main__":
    hydra_platform.apply_runtime_secret_env()

DB_PATH = os.environ.get("HYDRA_AUTH_DB_PATH", "hydra_users.db")
AUTH_STATE_PATH = Path(os.environ.get("HYDRA_AUTH_STATE_PATH", "hydra_auth_state.json"))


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


SECRET_KEY, ENCRYPTION_KEY = _resolve_secrets()
fernet = _build_fernet(ENCRYPTION_KEY)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _ensure_setup_column(conn: sqlite3.Connection) -> None:
    """Existing accounts are confirmed. A new install sets the flag itself."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "setup_confirmed" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN setup_confirmed INTEGER NOT NULL DEFAULT 1")


def init_db():
    """Initialize the SQLite database for user credentials.

    An empty table with `HYDRA_ADMIN_PASSWORD` set seeds a confirmed
    admin. Otherwise it seeds one unconfirmed local admin whose password
    is random and is not printed. A table that already has rows is left
    in place and marked confirmed.
    """
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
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


def create_user(username: str, password: str, role: str = "user") -> bool:
    """Create a new user. Returns True if successful, False if exists.

    Refuses while local setup is still pending so a second row cannot
    hide the unconfirmed account. Claim that row with confirm_local_setup.
    """
    username = (username or "").strip()
    if not username or not password or setup_pending():
        return False
    password_hash = pwd_context.hash(password)
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
            (username, password_hash, role, time.time()),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def set_password(username: str, password: str) -> bool:
    """Replace the stored hash for an existing user. False if not found."""
    username = (username or "").strip()
    if not username or not password:
        return False
    password_hash = pwd_context.hash(password)
    conn = sqlite3.connect(DB_PATH)
    try:
        c = conn.cursor()
        c.execute(
            "UPDATE users SET password_hash = ? WHERE username = ? COLLATE NOCASE",
            (password_hash, username),
        )
        conn.commit()
        return c.rowcount > 0
    finally:
        conn.close()


def authenticate_user(username: str, password: str) -> Optional[Dict]:
    """Verify credentials and return user info if valid."""
    username = (username or "").strip()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT id, username, password_hash, role FROM users WHERE username = ? COLLATE NOCASE",
        (username,),
    )
    user = c.fetchone()
    conn.close()

    if not user:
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
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=JWT_ALGORITHM)
    return encoded_jwt


def verify_token(token: str) -> Optional[Dict]:
    """Verify a JWT token and return payload."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.PyJWTError:
        return None


def save_api_keys(user_id: int, exchange: str, api_key: str, api_secret: str) -> bool:
    """Securely encrypt and save API keys for a user/exchange."""
    if fernet is None:
        import logging

        logging.error("Refusing to save API keys: encryption key is unusable")
        return False
    encrypted_secret = fernet.encrypt(api_secret.encode()).decode()
    try:
        conn = sqlite3.connect(DB_PATH)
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
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT api_key, api_secret_encrypted FROM api_keys WHERE user_id = ? AND exchange = ?",
        (user_id, exchange),
    )
    row = c.fetchone()
    conn.close()

    if not row:
        return None

    api_key, encrypted_secret = row
    try:
        decrypted_secret = fernet.decrypt(encrypted_secret.encode()).decode()
        return {"api_key": api_key, "api_secret": decrypted_secret}
    except Exception as e:
        import logging

        logging.error(f"Failed to decrypt API secret for user {user_id}: {e}")
        return None


def get_api_keys_by_username(username: str, exchange: str) -> Optional[Dict[str, str]]:
    """Retrieve API keys using username instead of user_id."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
        ((username or "").strip(),),
    )
    row = c.fetchone()
    conn.close()
    if not row:
        return None
    return get_api_keys(row[0], exchange)


def apply_saved_profile_to_environ() -> None:
    """Load the one confirmed admin's keys into this process.

    Existing variables win. Nothing is written to disk and nothing is
    logged. Zero or many confirmed admins leave the environment as it is.
    """
    if fernet is None:
        return
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        rows = conn.execute(
            "SELECT username FROM users WHERE role = 'admin' AND setup_confirmed = 1"
        ).fetchall()
    finally:
        conn.close()
    if len(rows) != 1:
        return
    username = rows[0][0]
    for exchange, key_name, secret_name in (
        ("kraken", "KRAKEN_API_KEY", "KRAKEN_API_SECRET"),
        ("coinbase", "COINBASE_API_KEY", "COINBASE_API_SECRET"),
    ):
        saved = get_api_keys_by_username(username, exchange)
        if not saved:
            continue
        if not os.environ.get(key_name):
            os.environ[key_name] = saved["api_key"]
        if not os.environ.get(secret_name):
            os.environ[secret_name] = saved["api_secret"]


def setup_pending() -> bool:
    """True only when the single account has not been confirmed."""
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        rows = conn.execute("SELECT setup_confirmed FROM users").fetchall()
    finally:
        conn.close()
    return len(rows) == 1 and int(rows[0][0] or 0) == 0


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
    if not username or not password:
        return None
    if role is not None and role not in ("admin", "user"):
        return None
    try:
        password_hash = pwd_context.hash(password)
    except Exception:
        return None
    conn = sqlite3.connect(DB_PATH, timeout=5)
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


def count_users() -> int:
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        return int(row[0] if row else 0)
    finally:
        conn.close()


def user_exists(username: str) -> bool:
    return get_user(username) is not None


def get_user(username: str) -> Optional[Dict]:
    """id, username, and role from the database. No password."""
    username = (username or "").strip()
    if not username:
        return None
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT id, username, role FROM users WHERE username = ? COLLATE NOCASE",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {"id": row[0], "username": row[1], "role": row[2]}


def kraken_key_status(username: str, exchange: str = "kraken") -> str:
    """`ready`, `missing`, or `unreadable`. Never raises or returns secrets."""
    if fernet is None:
        return "unreadable"
    username = (username or "").strip()
    if not username:
        return "missing"
    conn = sqlite3.connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT k.api_secret_encrypted FROM api_keys k "
            "JOIN users u ON u.id = k.user_id "
            "WHERE u.username = ? COLLATE NOCASE AND k.exchange = ?",
            (username, exchange),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return "missing"
    try:
        fernet.decrypt(str(row[0]).encode())
    except Exception:
        return "unreadable"
    return "ready"


def _read_cli_password(username: str) -> Optional[str]:
    password = os.environ.get("HYDRA_NEW_USER_PASSWORD") or getpass.getpass(
        f"Password for {username}: "
    )
    if not password:
        print("[AUTH] Empty password rejected.", file=sys.stderr)
        return None
    return password


def _cli_create_user(argv):
    if len(argv) < 1:
        print("usage: python hydra_auth.py create-user <username> [--admin]", file=sys.stderr)
        return 2
    username = argv[0].strip()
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
    print(
        f"[AUTH] User '{username}' already exists. "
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
    password = _read_cli_password(username)
    if password is None:
        return 2
    if set_password(username, password):
        print(f"[AUTH] Reset password for '{username}'.")
        return 0
    print(f"[AUTH] User '{username}' not found.", file=sys.stderr)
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


# Initialize db on module load
init_db()
_audit_legacy_default_admin()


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
