"""Tests for hydra_auth v2.17.1 hardening.

Covers:
- A fresh database gets one unconfirmed local account and no known password.
- Admin seeded only when HYDRA_ADMIN_PASSWORD is set and users table is empty.
- SECRET_KEY / ENCRYPTION_KEY persist across "restarts" via
  hydra_auth_state.json fallback; tokens survive, encrypted payloads survive.
- Env var HYDRA_JWT_SECRET / HYDRA_ENCRYPTION_KEY still win.
- create-user CLI happy path + duplicate rejection.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _fresh_auth_env(tmp: Path, env_overrides: dict = None):
    """Return an env dict scoped to a clean tmp workspace for hydra_auth."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "HYDRA_ADMIN_PASSWORD",
            "HYDRA_JWT_SECRET",
            "HYDRA_ENCRYPTION_KEY",
            "HYDRA_NEW_USER_PASSWORD",
        }
    }
    env["HYDRA_AUTH_DB_PATH"] = str(tmp / "users.db")
    env["HYDRA_AUTH_STATE_PATH"] = str(tmp / "auth_state.json")
    env["PYTHONPATH"] = str(ROOT)
    if env_overrides:
        env.update(env_overrides)
    return env


def _run_in_subprocess(env, script):
    """Run a Python snippet in a fresh subprocess so hydra_auth re-imports cleanly."""
    return subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )


class TestAdminBootstrap(unittest.TestCase):
    def test_fresh_install_waits_without_a_known_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth, sqlite3\n"
                    "assert hydra_auth.count_users() == 1\n"
                    "assert hydra_auth.setup_pending() is True\n"
                    "assert hydra_auth.authenticate_user('admin', 'admin') is None\n"
                    "conn = sqlite3.connect(hydra_auth.DB_PATH)\n"
                    "row = conn.execute(\n"
                    "    'SELECT username, role, setup_confirmed FROM users').fetchone()\n"
                    "keys = conn.execute('SELECT COUNT(*) FROM api_keys').fetchone()[0]\n"
                    "conn.close()\n"
                    "assert row[1] == 'admin' and row[2] == 0, row[1:]\n"
                    "assert keys == 0\n"
                    "assert hydra_auth.authenticate_user(row[0], 'admin') is None\n"
                    "assert hydra_auth.authenticate_user(row[0], row[0]) is None\n"
                    "assert hydra_auth.get_user('someone-else') is None\n"
                    "hydra_auth.init_db()\n"
                    "assert hydra_auth.count_users() == 1\n"
                    "assert hydra_auth.setup_pending() is True\n"
                    "print('OK')\n"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("OK", r.stdout)
            self.assertIn("waiting for local setup", r.stderr)
            self.assertNotIn("First-account", r.stderr)
            self.assertNotIn("$2", r.stderr)

    def test_existing_account_stays_confirmed_and_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import os, sqlite3, time\n"
                    "path = os.environ['HYDRA_AUTH_DB_PATH']\n"
                    "conn = sqlite3.connect(path)\n"
                    "conn.execute(\n"
                    "    'CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE "
                    "NOT NULL, password_hash TEXT NOT NULL, role TEXT, created_at REAL)')\n"
                    "conn.execute(\n"
                    "    'INSERT INTO users VALUES (1, ?, ?, ?, ?)',\n"
                    "    ('kept', 'not-a-real-hash', 'admin', time.time()))\n"
                    "conn.commit()\n"
                    "conn.close()\n"
                    "import hydra_auth\n"
                    "assert hydra_auth.count_users() == 1\n"
                    "assert hydra_auth.setup_pending() is False\n"
                    "assert hydra_auth.get_user('kept')['role'] == 'admin'\n"
                    "assert hydra_auth.get_user('someone-else') is None\n"
                    "conn = sqlite3.connect(hydra_auth.DB_PATH)\n"
                    "row = conn.execute(\n"
                    "    'SELECT username, setup_confirmed FROM users').fetchone()\n"
                    "keys = conn.execute('SELECT COUNT(*) FROM api_keys').fetchone()[0]\n"
                    "conn.close()\n"
                    "assert row == ('kept', 1), row\n"
                    "assert keys == 0\n"
                    "print('OK')\n"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)
            self.assertNotIn("waiting for local setup", r.stderr)

    def test_admin_seeded_only_when_env_var_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_ADMIN_PASSWORD": "rotate-me-please"})
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "u = hydra_auth.authenticate_user('admin', 'rotate-me-please');"
                    "assert u and u['role'] == 'admin', u;"
                    "bad = hydra_auth.authenticate_user('admin', 'admin');"
                    "assert bad is None, 'default admin/admin must NOT auth';"
                    "assert hydra_auth.count_users() == 1;"
                    "assert hydra_auth.setup_pending() is False;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("OK", r.stdout)

    def test_default_admin_password_never_works(self):
        """Regression: the removed v2.17.0 default 'admin'/'admin' must not auth."""
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "assert hydra_auth.authenticate_user('admin', 'admin') is None;"
                    "assert hydra_auth.setup_pending() is True;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_legacy_admin_admin_db_triggers_warning(self):
        """Operators with a pre-v2.17.1 DB containing admin/admin must be warned every startup."""
        with tempfile.TemporaryDirectory() as tmp:
            # Build a "legacy" DB by importing hydra_auth with the old default password set,
            # then re-import without the env var — _audit_legacy_default_admin should fire.
            env_setup = _fresh_auth_env(Path(tmp), {"HYDRA_ADMIN_PASSWORD": "admin"})
            # v2.36.0: the database opens on first use, not at import.
            r0 = _run_in_subprocess(
                env_setup, "import hydra_auth; hydra_auth.count_users(); print('seeded')"
            )
            self.assertEqual(r0.returncode, 0, r0.stderr)
            env_probe = _fresh_auth_env(Path(tmp))
            r1 = _run_in_subprocess(
                env_probe, "import hydra_auth; hydra_auth.count_users(); print('ok')"
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("'admin'/'admin' still authenticates", r1.stderr)


class TestSecretPersistence(unittest.TestCase):
    def test_secrets_persist_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            # First "run": mint a token and encrypt a payload.
            r1 = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "tok = hydra_auth.create_access_token({'sub': 'alice'});"
                    "enc = hydra_auth.fernet.encrypt(b'sekret').decode();"
                    "print('TOK=' + tok);"
                    "print('ENC=' + enc)"
                ),
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            tok = [l for l in r1.stdout.splitlines() if l.startswith("TOK=")][0][4:]
            enc = [l for l in r1.stdout.splitlines() if l.startswith("ENC=")][0][4:]
            # State file must exist and contain both fields.
            state_path = Path(tmp) / "auth_state.json"
            self.assertTrue(state_path.exists(), "state file not persisted")
            state = json.loads(state_path.read_text())
            self.assertIn("jwt_secret", state)
            self.assertIn("encryption_key", state)
            # Second "run": same file, must decrypt + verify successfully.
            r2 = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    f"assert hydra_auth.verify_token({tok!r}) is not None, 'token lost';"
                    f"assert hydra_auth.fernet.decrypt({enc!r}.encode()).decode() == 'sekret';"
                    "print('OK')"
                ),
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("OK", r2.stdout)

    def test_env_var_overrides_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env1 = _fresh_auth_env(Path(tmp))
            # Seed a state file.
            _run_in_subprocess(env1, "import hydra_auth; print(hydra_auth.SECRET_KEY)")
            state = json.loads((Path(tmp) / "auth_state.json").read_text())
            # Now override with an env var.
            env2 = _fresh_auth_env(Path(tmp), {"HYDRA_JWT_SECRET": "envvar-wins-xyz"})
            r = _run_in_subprocess(
                env2,
                (
                    "import hydra_auth;"
                    "assert hydra_auth.SECRET_KEY == 'envvar-wins-xyz', hydra_auth.SECRET_KEY;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            # State file must NOT have been clobbered by the env-var run.
            state_after = json.loads((Path(tmp) / "auth_state.json").read_text())
            self.assertEqual(state["jwt_secret"], state_after["jwt_secret"])

    def test_corrupt_state_file_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "auth_state.json").write_text("not-json{{{")
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "tok = hydra_auth.create_access_token({'sub': 'x'});"
                    "assert hydra_auth.verify_token(tok) is not None;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)


class TestCreateUserCli(unittest.TestCase):
    def test_cli_create_user_happy_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "alice"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Created user 'alice'", r.stdout)
            # Follow-up auth in a child process must succeed.
            r2 = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "u = hydra_auth.authenticate_user('alice', 's3cretpw');"
                    "assert u and u['role'] == 'user';"
                    "print('OK')"
                ),
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)

    def test_cli_create_user_duplicate_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "bob"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "bob"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 1)
            self.assertIn("already exists", r.stderr)

    def test_cli_create_admin_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "root", "--admin"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Created admin user 'root'", r.stdout)

    def test_cli_duplicate_points_at_reset_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "bob"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "bob"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 1)
            self.assertIn("reset-password", r.stderr)

    def test_cli_reset_password_rotates_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "old-pass"})
            subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "alice"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            env["HYDRA_NEW_USER_PASSWORD"] = "new-pass"
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "reset-password", "alice"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Reset password for 'alice'", r.stdout)
            r2 = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "assert hydra_auth.authenticate_user('alice', 'new-pass');"
                    "assert hydra_auth.authenticate_user('alice', 'old-pass') is None;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("OK", r2.stdout)

    def test_cli_reset_password_unknown_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "x"})
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "reset-password", "nobody"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            self.assertEqual(r.returncode, 1)
            self.assertIn("not found", r.stderr)

    def test_authenticate_strips_and_ignores_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "eternal-roman"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth;"
                    "u = hydra_auth.authenticate_user(' Eternal-Roman ', 's3cretpw');"
                    "assert u and u['username'] == 'eternal-roman', u;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_login_jwt_sub_is_canonical_username(self):
        """Typed case/whitespace must not leak into JWT sub or key lookup."""
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp), {"HYDRA_NEW_USER_PASSWORD": "s3cretpw"})
            subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "eternal-roman"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth, hydra_ws_server;"
                    "b = hydra_ws_server.DashboardBroadcaster.__new__("
                    "    hydra_ws_server.DashboardBroadcaster);"
                    "ack = hydra_ws_server.DashboardBroadcaster._handle_login("
                    "    b, {'username': ' Eternal-Roman ', 'password': 's3cretpw'});"
                    "assert ack.get('success'), ack;"
                    "payload = hydra_auth.verify_token(ack['token']);"
                    "assert payload and payload.get('sub') == 'eternal-roman', payload;"
                    "keys = hydra_auth.get_api_keys_by_username('ETERNAL-ROMAN', 'kraken');"
                    "assert keys is None;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)


class TestEmptyDbAndBrokenKeys(unittest.TestCase):
    """A wiped users DB or a bad encryption key must not make sign-in impossible."""

    def _broadcaster(self):
        return (
            "b = hydra_ws_server.DashboardBroadcaster.__new__("
            "hydra_ws_server.DashboardBroadcaster);"
            "b.production_mode = False;"
            "b.auth_token = 'tok';"
            "b.clients = set();"
            "b.pending = set();"
            "b.latest_state = {};"
            "b.active_agents = {};"
            "b.next_agent_port = 8766;"
            "b._handlers = {"
            "'login': lambda p: hydra_ws_server.DashboardBroadcaster._handle_login(b, p),"
            "'setup_status': lambda p: hydra_ws_server.DashboardBroadcaster._handle_setup_status(b, p),"
            "'confirm_setup': lambda p: hydra_ws_server.DashboardBroadcaster._handle_confirm_setup(b, p),"
            "'change_password': lambda p: hydra_ws_server.DashboardBroadcaster._handle_change_password(b, p),"
            "'add_user': lambda p: hydra_ws_server.DashboardBroadcaster._handle_add_user(b, p),"
            "'save_keys': lambda p: hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, p),"
            "'start_agent': lambda p: hydra_ws_server.DashboardBroadcaster._handle_start_agent(b, p),"
            "};"
        )

    def test_pending_login_does_not_insert_or_reveal_the_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import json, sqlite3, hydra_auth, hydra_ws_server;"
                    "from pathlib import Path;" + self._broadcaster() + "hydra_auth.init_db();"
                    "stored = sqlite3.connect(hydra_auth.DB_PATH).execute("
                    "'SELECT username FROM users').fetchone()[0];"
                    "status = hydra_ws_server.DashboardBroadcaster._handle_setup_status("
                    "b, {'username': stored, 'password': 'not-the-password'});"
                    "assert set(status) == {'success', 'setup_pending', 'engine_mode'}, status;"
                    "assert status['setup_pending'] is True;"
                    "assert stored not in json.dumps(status);"
                    "ack = hydra_ws_server.DashboardBroadcaster._handle_login("
                    "b, {'username': 'new-operator', 'password': 'first-pw!!'});"
                    "assert ack.get('code') == 'setup_pending', ack;"
                    "assert ack.get('success') is False;"
                    "assert 'new-operator' not in json.dumps(ack);"
                    "assert stored not in json.dumps(ack);"
                    "assert hydra_auth.get_user('new-operator') is None;"
                    "assert hydra_auth.count_users() == 1;"
                    "tok = Path(hydra_auth.DB_PATH).parent / 'ws_token.json';"
                    "b.TOKEN_FILES = [tok];"
                    "b.TOKEN_FILE_SENTINELS = {};"
                    "b._write_token_files();"
                    "body = tok.read_text();"
                    "assert stored not in body and 'bootstrap' not in body, body;"
                    "assert 'not-the-password' not in body;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("OK", r.stdout)

    def test_confirm_then_unknown_name_and_bad_password_read_the_same(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            script = (
                "import asyncio, json, hydra_auth, hydra_ws_server\n"
                + self._broadcaster().replace(";", "\n")
                + "\n"
                "class WS:\n"
                "    def __init__(self, remote=None):\n"
                "        self.sent = []\n"
                "        if remote is not None:\n"
                "            self.remote_address = remote\n"
                "    async def send(self, raw):\n"
                "        self.sent.append(raw)\n"
                "class Loop:\n"
                "    remote_address = ('::ffff:127.0.0.1', 4)\n"
                "class Far:\n"
                "    remote_address = ('203.0.113.5', 4)\n"
                "assert hydra_ws_server.peer_is_local(Loop())\n"
                "assert not hydra_ws_server.peer_is_local(Far())\n"
                "assert hydra_ws_server.peer_is_local(WS())\n"
                "async def go():\n"
                "    import sqlite3\n"
                "    hydra_auth.init_db()\n"
                "    stored = sqlite3.connect(hydra_auth.DB_PATH).execute('SELECT username FROM users').fetchone()[0]\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'setup_status', 'username': stored}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert set(ack) == {'type', 'success', 'setup_pending', 'engine_mode'}, ack\n"
                "    assert ack['setup_pending'] is True\n"
                "    assert stored not in ws.sent[-1]\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'login', 'username': 'new-operator', 'password': 'first-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['code'] == 'setup_pending', ack\n"
                "    assert hydra_auth.get_user('new-operator') is None\n"
                "    assert hydra_auth.count_users() == 1\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'confirm_setup', 'username': 'new-operator', 'password': 'short'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False and '8' in ack['error'], ack\n"
                "    assert hydra_auth.setup_pending() is True\n"
                "    assert 'short' not in ws.sent[-1]\n"
                "    ws = WS(('203.0.113.5', 9))\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'setup_status'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['setup_pending'] is False, ack\n"
                "    assert hydra_auth.setup_pending() is True\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'confirm_setup', 'username': 'new-operator', 'password': 'first-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'Setup stays on this machine.', ack\n"
                "    assert stored not in ws.sent[-1]\n"
                "    assert hydra_auth.setup_pending() is True\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'login', 'username': stored, 'password': 'first-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'Invalid credentials.', ack\n"
                "    assert 'code' not in ack\n"
                "    assert stored not in ws.sent[-1]\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'confirm_setup', 'username': 'new-operator', 'password': 'first-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] and ack['keys_status'] == 'missing', ack\n"
                "    assert ack['user']['role'] == 'admin', ack\n"
                "    assert stored not in ws.sent[-1]\n"
                "    assert 'first-pw' not in ws.sent[-1]\n"
                "    assert 'api_secret' not in ws.sent[-1]\n"
                "    assert ws not in b.clients\n"
                "    assert hydra_auth.authenticate_user('new-operator', 'first-pw')\n"
                "    assert hydra_auth.get_user(stored) is None\n"
                "    assert hydra_auth.setup_pending() is False\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'confirm_setup', 'username': 'other', 'password': 'first-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False, ack\n"
                "    assert 'new-operator' not in ack['error']\n"
                "    assert hydra_auth.count_users() == 1\n"
                "    assert hydra_auth.get_user('other') is None\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'login', 'username': 'new-operator', 'password': 'nope'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'].startswith('Invalid credentials'), ack\n"
                "    assert 'reset-password' in ack['error']\n"
                "    assert 'code' not in ack\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'login', 'username': 'nobody', 'password': 'nope'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == hydra_ws_server.LOGIN_FAILED_ERROR, ack\n"
                "    assert 'code' not in ack\n"
                "    assert hydra_auth.get_user('nobody') is None\n"
                "    assert hydra_auth.count_users() == 1\n"
                "    tok = hydra_auth.create_access_token({'sub': 'new-operator', 'role': 'admin'})\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'change_password', 'jwt': tok, 'current_password': 'first-pw', 'new_password': 'second-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False and ack['error'] == 'auth_required', ack\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'change_password', 'auth': 'tok', 'jwt': tok, 'current_password': 'first-pw', 'new_password': 'second-pw'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is True, ack\n"
                "    assert hydra_auth.authenticate_user('new-operator', 'second-pw')\n"
                "    assert hydra_auth.authenticate_user('new-operator', 'first-pw') is None\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'add_user', 'username': 'extra', 'password': 'third-pw!'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False and ack['error'] == 'auth_required', ack\n"
                "    assert hydra_auth.create_user('limited', 'limitedpw', role='user')\n"
                "    lim = hydra_auth.create_access_token({'sub': 'limited', 'role': 'admin'})\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'add_user', 'auth': 'tok', 'jwt': lim, 'username': 'extra', 'password': 'third-pw!'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'Only an admin can add an account', ack\n"
                "    assert hydra_auth.get_user('extra') is None\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'add_user', 'auth': 'tok', 'jwt': tok, 'username': 'extra', 'password': 'third-pw!'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is True and ack['role'] == 'user', ack\n"
                "    assert 'token' not in ack\n"
                "    assert hydra_auth.get_user('extra')['role'] == 'user'\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'add_user', 'auth': 'tok', 'jwt': tok, 'username': 'extra', 'password': 'third-pw!'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False and 'already exists' in ack['error'], ack\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'change_password', 'auth': 'tok', 'jwt': tok, 'username': 'extra', 'current_password': 'third-pw!', 'new_password': 'other-pw!!'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'You can only change your own password', ack\n"
                "    assert hydra_auth.authenticate_user('extra', 'third-pw!')\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'save_keys', 'auth': 'tok', 'jwt': tok, 'username': 'extra', 'api_key': 'k', 'api_secret': 's'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'You can only save keys for your own account', ack\n"
                "    assert hydra_auth.get_api_keys_by_username('extra', 'kraken') is None\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'save_keys', 'auth': 'tok', 'jwt': tok, 'exchange': 'binance', 'api_key': 'k', 'api_secret': 's'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['success'] is False and 'Coinbase' in ack['error'], ack\n"
                "    assert 'api_key' not in ack and 'api_secret' not in ack, ack\n"
                "    ws = WS()\n"
                "    await b._dispatch_inbound(json.dumps({'type': 'start_agent', 'auth': 'tok', 'jwt': tok, 'username': 'extra'}), ws)\n"
                "    ack = json.loads(ws.sent[-1])\n"
                "    assert ack['error'] == 'You can only start an agent for your own account', ack\n"
                "    assert b.active_agents == {}\n"
                "    print('OK')\n"
                "asyncio.run(go())\n"
            )
            r = _run_in_subprocess(env, script)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)

    def test_coinbase_profile_saves_without_echoing_the_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            env["HYDRA_ENV_PATH"] = str(Path(tmp) / "profile.env")
            script = (
                "import json, os\n"
                "from pathlib import Path\n"
                "import hydra_auth, hydra_ws_server\n"
                "assert hydra_auth.confirm_local_setup('op', 'op-password', role='admin')\n"
                "b = hydra_ws_server.DashboardBroadcaster.__new__("
                "hydra_ws_server.DashboardBroadcaster)\n"
                "b.env_path = Path(os.environ['HYDRA_ENV_PATH'])\n"
                "tok = hydra_auth.create_access_token({'sub': 'op', 'role': 'admin'})\n"
                "pem = (\n"
                "    '-----BEGIN EC PRIVATE KEY-----\\n'\n"
                "    'AAAA\\n'\n"
                "    '-----END EC PRIVATE KEY-----'\n"
                ")\n"
                "ack = hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, {\n"
                "    'jwt': tok, 'exchange': 'coinbase',\n"
                "    'api_key': 'organizations/org/apiKeys/key',\n"
                "    'api_secret': pem,\n"
                "})\n"
                "assert ack.get('success') is True, ack\n"
                "assert ack.get('exchange') == 'coinbase'\n"
                "assert ack.get('env_saved') is False and ack.get('account_saved') is True\n"
                "blob = json.dumps(ack)\n"
                "assert 'AAAA' not in blob and 'BEGIN' not in blob\n"
                "assert b.env_path.exists() is False\n"
                "saved = hydra_auth.get_api_keys_by_username('op', 'coinbase')\n"
                "assert saved['api_key'] == 'organizations/org/apiKeys/key'\n"
                "assert saved['api_secret'].startswith('-----BEGIN EC PRIVATE KEY-----')\n"
                "assert 'AAAA' in saved['api_secret']\n"
                "assert chr(10) in saved['api_secret']\n"
                "assert hydra_auth.create_user('bob', 'bob-pass-1', role='user')\n"
                "tokb = hydra_auth.create_access_token({'sub': 'bob', 'role': 'user'})\n"
                "ackb = hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, {\n"
                "    'jwt': tokb, 'exchange': 'coinbase',\n"
                "    'api_key': 'organizations/org/apiKeys/bobkey',\n"
                "    'api_secret': pem,\n"
                "})\n"
                "assert ackb.get('success') is True and ackb.get('env_saved') is False, ackb\n"
                "assert ackb.get('account_saved') is True\n"
                "assert b.env_path.exists() is False\n"
                "bad = hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, {\n"
                "    'jwt': tok, 'exchange': 'binance', 'api_key': 'k', 'api_secret': 's',\n"
                "})\n"
                "assert bad.get('success') is False and 'Coinbase' in bad['error']\n"
                "print('OK')\n"
            )
            r = _run_in_subprocess(env, script)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)
            self.assertNotIn("AAAA", r.stdout)
            self.assertNotIn("BEGIN", r.stdout)

    def test_saved_profile_loads_into_the_process_and_not_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            env["HYDRA_ENV_PATH"] = str(Path(tmp) / "profile.env")
            script = (
                "import os\n"
                "from pathlib import Path\n"
                "import hydra_auth\n"
                "assert hydra_auth.confirm_local_setup('op', 'op-password', role='admin')\n"
                "user = hydra_auth.get_user('op')\n"
                "assert hydra_auth.save_api_keys(user['id'], 'kraken', 'abcKEY', 'defSEC')\n"
                "os.environ.pop('KRAKEN_API_KEY', None)\n"
                "os.environ.pop('KRAKEN_API_SECRET', None)\n"
                "hydra_auth.apply_saved_profile_to_environ()\n"
                "assert os.environ.get('KRAKEN_API_KEY') == 'abcKEY'\n"
                "assert os.environ.get('KRAKEN_API_SECRET') == 'defSEC'\n"
                "assert Path(os.environ['HYDRA_ENV_PATH']).exists() is False\n"
                "os.environ['KRAKEN_API_KEY'] = 'keep-me'\n"
                "os.environ['KRAKEN_API_SECRET'] = 'keep-sec'\n"
                "hydra_auth.apply_saved_profile_to_environ()\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'keep-me'\n"
                "assert os.environ['KRAKEN_API_SECRET'] == 'keep-sec'\n"
                "print('OK')\n"
            )
            r = _run_in_subprocess(env, script)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)
            self.assertNotIn("abcKEY", r.stdout)
            self.assertNotIn("defSEC", r.stdout)

    def test_saved_profile_replaces_dotenv_key_not_a_shell_key(self):
        """A key rotated in Settings must beat a stale `.env` value.

        A name that was already in the process environment is an explicit
        override and stays. `protected=None` (the historical call) still
        refuses to overwrite anything already set.
        """
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            for name in (
                "KRAKEN_API_KEY",
                "KRAKEN_API_SECRET",
                "COINBASE_API_KEY",
                "COINBASE_API_SECRET",
            ):
                env.pop(name, None)
            script = (
                "import os\n"
                "from pathlib import Path\n"
                "import hydra_auth\n"
                "import hydra_platform\n"
                "assert hydra_auth.confirm_local_setup('op', 'op-password', role='admin')\n"
                "user = hydra_auth.get_user('op')\n"
                "assert hydra_auth.save_api_keys(user['id'], 'kraken', 'freshKEY', 'freshSEC')\n"
                "assert hydra_auth.save_api_keys(user['id'], 'xai', 'xai-...hint', 'fresh-xai')\n"
                "for name in ('KRAKEN_API_KEY', 'KRAKEN_API_SECRET',"
                " 'COINBASE_API_KEY', 'COINBASE_API_SECRET', 'XAI_API_KEY'):\n"
                "    os.environ.pop(name, None)\n"
                "preset = frozenset(n for n in hydra_auth.CREDENTIAL_ENV if os.environ.get(n))\n"
                "envfile = Path(os.environ['HYDRA_AUTH_DB_PATH']).parent / 'profile.env'\n"
                "envfile.write_text(\n"
                "    'KRAKEN_API_KEY=staleKEY\\nKRAKEN_API_SECRET=staleSEC\\n'\n"
                "    'COINBASE_API_KEY=cbKEY\\nCOINBASE_API_SECRET=cbSEC\\n'\n"
                "    'XAI_API_KEY=stale-xai\\n',\n"
                "    encoding='utf-8',\n"
                ")\n"
                "hydra_platform.load_dotenv_file(envfile)\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'staleKEY'\n"
                "hydra_auth.apply_saved_profile_to_environ(protected=preset)\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'freshKEY'\n"
                "assert os.environ['KRAKEN_API_SECRET'] == 'freshSEC'\n"
                "assert os.environ['COINBASE_API_KEY'] == 'cbKEY'\n"
                "assert os.environ['COINBASE_API_SECRET'] == 'cbSEC'\n"
                "assert os.environ['XAI_API_KEY'] == 'fresh-xai'\n"
                "os.environ['KRAKEN_API_KEY'] = 'shellKEY'\n"
                "os.environ['KRAKEN_API_SECRET'] = 'shellSEC'\n"
                "hydra_auth.apply_saved_profile_to_environ(\n"
                "    protected=frozenset({'KRAKEN_API_KEY', 'KRAKEN_API_SECRET'})\n"
                ")\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'shellKEY'\n"
                "assert os.environ['KRAKEN_API_SECRET'] == 'shellSEC'\n"
                "os.environ['KRAKEN_API_SECRET'] = 'staleSEC'\n"
                "hydra_auth.apply_saved_profile_to_environ(\n"
                "    protected=frozenset({'KRAKEN_API_KEY'})\n"
                ")\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'shellKEY'\n"
                "assert os.environ['KRAKEN_API_SECRET'] == 'staleSEC'\n"
                "os.environ['KRAKEN_API_KEY'] = 'keep-me'\n"
                "os.environ['KRAKEN_API_SECRET'] = 'keep-sec'\n"
                "hydra_auth.apply_saved_profile_to_environ()\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'keep-me'\n"
                "assert os.environ['KRAKEN_API_SECRET'] == 'keep-sec'\n"
                "print('OK')\n"
            )
            r = _run_in_subprocess(env, script)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)
            for secret in (
                "freshKEY",
                "freshSEC",
                "staleKEY",
                "staleSEC",
                "shellKEY",
                "shellSEC",
                "fresh-xai",
                "stale-xai",
            ):
                self.assertNotIn(secret, r.stdout)

    def test_bad_encryption_key_still_allows_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(
                Path(tmp),
                {
                    "HYDRA_ENCRYPTION_KEY": "not-a-valid-fernet-key",
                },
            )
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_auth, hydra_ws_server;"
                    "assert hydra_auth.fernet is None;"
                    "assert hydra_auth.confirm_local_setup('op', 'op-password', role='admin');"
                    "b = hydra_ws_server.DashboardBroadcaster.__new__("
                    "hydra_ws_server.DashboardBroadcaster);"
                    "ack = hydra_ws_server.DashboardBroadcaster._handle_login("
                    "b, {'username': 'op', 'password': 'op-password'});"
                    "assert ack.get('success') and ack.get('keys_status') == 'unreadable', ack;"
                    "saved = hydra_auth.save_api_keys(ack['user']['id'], 'kraken', 'k', 's');"
                    "assert saved is False;"
                    "print('OK')"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("unusable", r.stderr)
            self.assertIn("OK", r.stdout)

    def test_login_server_start_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _fresh_auth_env(Path(tmp))
            r = _run_in_subprocess(
                env,
                (
                    "import hydra_ws_server\n"
                    "class T:\n"
                    "    def is_alive(self):\n"
                    "        return True\n"
                    "b = hydra_ws_server.DashboardBroadcaster.__new__("
                    "hydra_ws_server.DashboardBroadcaster)\n"
                    "t = T()\n"
                    "b._thread = t\n"
                    "b.start()\n"
                    "assert b._thread is t\n"
                    "print('OK')\n"
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
