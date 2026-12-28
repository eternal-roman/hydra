"""Regression tests for the v2.36.0 account and launch fixes.

One test class per audit finding (2026-11-28 end-to-end audit):

- H1  Settings "Start Hydra Agent" is gated: paper by default, live only
      for an admin who confirms, never a second writer on a state directory
      another agent holds. The mode this process already runs attaches
      instead of spawning. The child is this interpreter + this repo.
- H3  Usernames that differ only by case cannot be created, and a lookup
      never resolves to a different account, even on a legacy database
      that already holds case-only duplicates.
- M1  Importing hydra_auth writes nothing; the database is 0600.
- M2  One password rule for setup, add-account, change-password and CLI.
- M3  One username rule for every path that creates an account.
- L16 Unknown name and wrong password read the same; repeated failures
      are throttled.

Each test runs hydra_auth in a fresh subprocess against a temp database,
because the module binds its paths at import.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(tmp: Path, **extra):
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "HYDRA_ADMIN_PASSWORD",
            "HYDRA_JWT_SECRET",
            "HYDRA_ENCRYPTION_KEY",
            "HYDRA_NEW_USER_PASSWORD",
            "HYDRA_PRODUCTION",
            "HYDRA_HOME",
            "HYDRA_STATE_DIR",
            "HYDRA_STATE_MODE",
        }
    }
    env["HYDRA_AUTH_DB_PATH"] = str(tmp / "users.db")
    env["HYDRA_AUTH_STATE_PATH"] = str(tmp / "auth_state.json")
    env["HYDRA_WS_TOKEN_DIR"] = str(tmp / "tokens")
    env["PYTHONPATH"] = str(ROOT)
    env.update(extra)
    return env


def _run(env, script, cwd=None):
    return subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
        timeout=120,
    )


_SETUP = (
    "import hydra_auth, hydra_ws_server, json\n"
    "assert hydra_auth.confirm_local_setup('auditor', 'admin-pass-1', role='admin')\n"
    "b = hydra_ws_server.DashboardBroadcaster.__new__(hydra_ws_server.DashboardBroadcaster)\n"
    "b.active_agents = {}\n"
    "b.host_mode = None\n"
    "b.port = 8765\n"
    "adm = hydra_auth.create_access_token({'sub': 'auditor', 'role': 'admin'})\n"
)


class TestImportWritesNothing(unittest.TestCase):
    """M1."""

    def test_bare_import_creates_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            work = tmp / "cwd"
            work.mkdir()
            env = _env(tmp)
            # Unset the overrides. Import must not plant a database in the
            # working directory; that file would hide a runtime profile.
            env.pop("HYDRA_AUTH_DB_PATH")
            env.pop("HYDRA_AUTH_STATE_PATH")
            r = _run(env, "import hydra_auth, hydra_ws_server; print('OK')", cwd=work)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sorted(os.listdir(work)), [])

    def test_database_is_owner_only(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            r = _run(_env(tmp), "import hydra_auth; hydra_auth.count_users(); print('OK')")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((tmp / "users.db").stat().st_mode & 0o777, 0o600)


class TestCaseInsensitiveIdentity(unittest.TestCase):
    """H3."""

    def test_legacy_duplicates_resolve_exact_or_not_at_all(self):
        """A database from before v2.36.0 may hold `bob` and `BOB`."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            db = tmp / "users.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, "
                "role TEXT DEFAULT 'user', created_at REAL, "
                "setup_confirmed INTEGER NOT NULL DEFAULT 1)"
            )
            conn.commit()
            conn.close()
            r = _run(
                _env(tmp),
                "import sqlite3, hydra_auth\n"
                "h = hydra_auth.pwd_context.hash\n"
                "c = sqlite3.connect(hydra_auth.DB_PATH)\n"
                "c.execute(\"INSERT INTO users (username, password_hash, role) VALUES ('auditor', ?, 'admin')\", (h('admin-pass-1'),))\n"
                "c.execute(\"INSERT INTO users (username, password_hash, role) VALUES ('Auditor', ?, 'user')\", (h('user-pass-01'),))\n"
                "c.execute(\"INSERT INTO users (username, password_hash, role) VALUES ('bob', ?, 'user')\", (h('bob-pass-01'),))\n"
                "c.execute(\"INSERT INTO users (username, password_hash, role) VALUES ('BOB', ?, 'user')\", (h('bob-pass-02'),))\n"
                "c.commit(); c.close()\n"
                "assert hydra_auth.case_duplicate_usernames() == [['Auditor', 'auditor'], ['BOB', 'bob']]\n"
                "assert hydra_auth.authenticate_user('Auditor', 'admin-pass-1') is None\n"
                "u = hydra_auth.authenticate_user('Auditor', 'user-pass-01')\n"
                "assert u and u['username'] == 'Auditor' and u['role'] == 'user', u\n"
                "assert hydra_auth.authenticate_user('Bob', 'bob-pass-01') is None\n"
                "assert hydra_auth.get_user('Bob') is None\n"
                "assert hydra_auth.set_password('bob', 'new-bob-pass')\n"
                "assert hydra_auth.authenticate_user('bob', 'new-bob-pass')\n"
                "assert hydra_auth.authenticate_user('BOB', 'bob-pass-02')\n"
                "assert hydra_auth.set_password('Bob', 'never-saved') is False\n"
                "assert hydra_auth.create_user('carol', 'carol-pass-1', 'user')\n"
                "assert hydra_auth.create_user('CAROL', 'carol-pass-2', 'user') is False\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertIn("differ only by case", r.stderr)

    def test_save_keys_binds_to_the_signed_in_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP + "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
                "tok = hydra_auth.create_access_token({'sub': 'bob', 'role': 'user'})\n"
                "ack = hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, {\n"
                "    'jwt': tok, 'exchange': 'kraken', 'api_key': 'bobKEY', 'api_secret': 'bobSEC'})\n"
                "assert ack['success'], ack\n"
                "assert hydra_auth.get_api_keys_by_username('bob', 'kraken')['api_key'] == 'bobKEY'\n"
                "assert hydra_auth.get_api_keys_by_username('auditor', 'kraken') is None\n"
                "ack2 = hydra_ws_server.DashboardBroadcaster._handle_save_keys(b, {\n"
                "    'jwt': tok, 'exchange': 'kraken',\n"
                "    'api_key': 'bobKEY2\\n', 'api_secret': 'bobSEC2  '})\n"
                "assert ack2['success'] and ack2.get('env_saved') is False, ack2\n"
                "saved = hydra_auth.get_api_keys_by_username('bob', 'kraken')\n"
                "assert saved['api_key'] == 'bobKEY2' and saved['api_secret'] == 'bobSEC2'\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


class TestOneCredentialRule(unittest.TestCase):
    """M2 and M3."""

    def test_cli_refuses_short_password_and_bad_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            env = _env(tmp, HYDRA_NEW_USER_PASSWORD="abc")
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "bob"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
                timeout=60,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("at least 8", r.stderr)
            env["HYDRA_NEW_USER_PASSWORD"] = "long-enough"
            r = subprocess.run(
                [sys.executable, "hydra_auth.py", "create-user", "zed user"],
                env=env,
                capture_output=True,
                text=True,
                cwd=str(ROOT),
                timeout=60,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("letters, numbers", r.stderr)


class TestLoginAnswers(unittest.TestCase):
    """L16."""

    def test_same_error_and_throttle(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP + "H = hydra_ws_server.DashboardBroadcaster\n"
                "a = H._handle_login(b, {'username': 'nobody', 'password': 'whatever-1'})\n"
                "w = H._handle_login(b, {'username': 'auditor', 'password': 'wrong-pass'})\n"
                "assert a == w, (a, w)\n"
                "assert a['error'] == hydra_ws_server.LOGIN_FAILED_ERROR\n"
                "for _ in range(hydra_ws_server.LOGIN_FAILURE_LIMIT):\n"
                "    H._handle_login(b, {'username': 'Auditor', 'password': 'wrong-pass'})\n"
                "t = H._handle_login(b, {'username': 'auditor', 'password': 'admin-pass-1'})\n"
                "assert t['success'] is False and t['code'] == 'login_throttled', t\n"
                "assert t['retry_after_s'] >= 1\n"
                "ok = H._handle_login(b, {'username': 'bob', 'password': 'nope'})\n"
                "assert ok.get('code') != 'login_throttled', ok\n"
                "b._login_failures.clear()\n"
                "assert H._handle_login(b, {'username': 'auditor', 'password': 'admin-pass-1'})['success']\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


class TestStartAgentGate(unittest.TestCase):
    """H1. Popen is replaced; no agent is ever started."""

    _FAKE_POPEN = (
        "import subprocess\n"
        "calls = []\n"
        "class P:\n"
        "    pid = 4242\n"
        "    def __init__(self, cmd, **kw):\n"
        "        calls.append((cmd, kw))\n"
        "    def poll(self):\n"
        "        return None\n"
        "    def terminate(self):\n"
        "        calls.append(('terminate',))\n"
        "    def send_signal(self, s):\n"
        "        calls.append(('signal', s))\n"
        "hydra_ws_server.subprocess.Popen = P\n"
        "H = hydra_ws_server.DashboardBroadcaster\n"
        "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
        "usr = hydra_auth.create_access_token({'sub': 'bob', 'role': 'admin'})\n"
    )

    def _go(self, body, **env_extra):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".hydra-paper").mkdir(parents=True)
            script = (
                _SETUP
                + "import hydra_platform\n"
                + f"hydra_platform.repo_root = lambda: __import__('pathlib').Path({str(repo)!r})\n"
                + self._FAKE_POPEN
                + body
                + "print('OK')\n"
            )
            r = _run(_env(Path(tmp), **env_extra), script)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            return r

    def test_default_is_paper_with_this_interpreter_and_script(self):
        self._go(
            "ack = H._handle_start_agent(b, {'jwt': adm})\n"
            "assert ack['success'] and ack['mode'] == 'paper', ack\n"
            "cmd, kw = calls[0]\n"
            "import sys, os\n"
            "assert cmd[0] == sys.executable, cmd\n"
            "assert os.path.isabs(cmd[1]) and cmd[1].endswith('hydra_agent.py'), cmd\n"
            "assert '--paper' in cmd and '--user' in cmd and cmd[cmd.index('--user') + 1] == 'auditor'\n"
            "assert kw['cwd'] == os.path.dirname(cmd[1])\n"
            "assert 8766 <= ack['port'] < 8800\n"
            "again = H._handle_start_agent(b, {'jwt': adm, 'mode': 'paper'})\n"
            "assert again['success'] and again.get('already_running'), again\n"
            "assert len(calls) == 1\n"
            "other = H._handle_start_agent(b, {'jwt': adm, 'mode': 'demo'})\n"
            "assert other['success'] is False and other['code'] == 'agent_running', other\n"
        )

    def test_live_needs_admin_role_from_the_db_and_typed_confirmation(self):
        self._go(
            "ack = H._handle_start_agent(b, {'jwt': usr, 'mode': 'live', 'confirm': 'LIVE'})\n"
            "assert ack['success'] is False and ack['code'] == 'live_admin_only', ack\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live'})\n"
            "assert ack['success'] is False and ack['code'] == 'live_confirm_required', ack\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live', 'confirm': 'live'})\n"
            "assert ack['code'] == 'live_confirm_required', ack\n"
            "assert calls == []\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live', 'confirm': 'LIVE'})\n"
            "assert ack['success'] and ack['mode'] == 'live', ack\n"
            "cmd = calls[0][0]\n"
            "assert '--paper' not in cmd and '--demo' not in cmd, cmd\n"
            "ack = H._handle_start_agent(b, {'jwt': usr, 'mode': 'demo'})\n"
            "assert ack['success'] and '--demo' in calls[-1][0], ack\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'margin'})\n"
            "assert ack['code'] == 'bad_mode', ack\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 123})\n"
            "assert ack['code'] == 'bad_mode', ack\n"
        )

    def test_refuses_the_host_agents_state_directory(self):
        self._go(
            "b.host_mode = 'live'\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live'})\n"
            "assert ack['code'] == 'live_confirm_required', ack\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live', 'confirm': 'LIVE'})\n"
            "assert ack['success'] and ack.get('already_attached') and ack['port'] == b.port, ack\n"
            "assert calls == []\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'paper'})\n"
            "assert ack['success'] and not ack.get('already_attached'), ack\n"
            "ack = H._handle_start_agent(b, {'jwt': usr, 'mode': 'paper'})\n"
            "assert ack['success'] is False and ack['code'] == 'state_in_use', ack\n"
            "assert len(calls) == 1 and '--paper' in calls[0][0]\n"
            "b2 = H.__new__(H)\n"
            "b2.active_agents = {}\n"
            "b2.host_mode = 'paper'\n"
            "b2.port = 8765\n"
            "ack = H._handle_start_agent(b2, {'jwt': adm, 'mode': 'paper'})\n"
            "assert ack['success'] and ack.get('already_attached') and ack['port'] == 8765, ack\n"
            "b2.host_mode = 'demo'\n"
            "ack = H._handle_start_agent(b2, {'jwt': adm, 'mode': 'demo'})\n"
            "assert ack['success'] and ack.get('already_attached'), ack\n"
            "import hydra_kraken_cli\n"
            "hydra_kraken_cli.KrakenCLI._version_output = staticmethod(lambda timeout=5: (False, ''))\n"
            "ack = H._handle_start_agent(b2, {'jwt': adm, 'mode': 'paper'})\n"
            "assert ack['success'] is False and 'kraken-cli was not found' in ack['error'], ack\n"
            "assert len(calls) == 1\n"
            "# A non-admin who cannot view the host demo engine spawns their own child.\n"
            "ack = H._handle_start_agent(b2, {'jwt': usr, 'mode': 'demo'})\n"
            "assert ack['success'] and not ack.get('already_attached'), ack\n"
            "assert len(calls) == 2 and '--demo' in calls[-1][0] and '--user' in calls[-1][0]\n"
        )

    def test_refuses_a_directory_another_process_locked(self):
        self._go(
            "import os, json, socket\n"
            "lock = hydra_platform.agent_lock_path('live')\n"
            "lock.write_text(json.dumps({'pid': os.getppid(), 'host': socket.gethostname(), 'mode': 'live', 'ws_port': 8765}))\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live', 'confirm': 'LIVE'})\n"
            "assert ack['success'] is False and ack['code'] == 'state_in_use', ack\n"
            "assert str(lock) in ack['error']\n"
            "lock.write_text(json.dumps({'pid': 2 ** 22 + 12345, 'host': socket.gethostname(), 'mode': 'live'}))\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'live', 'confirm': 'LIVE'})\n"
            "assert ack['success'], ack\n"
        )

    def test_non_admin_child_gets_no_operator_credentials(self):
        """A Settings-started engine does not inherit the parent process key.

        Non-admins also skip the operator `.env`. An admin child still
        reads that file, then the saved account profile replaces the
        credentials `.env` loaded. Inheriting the parent's key made a
        stale `.env` look like a shell override.
        """
        self._go(
            "ack = H._handle_start_agent(b, {'jwt': usr, 'mode': 'paper'})\n"
            "assert ack['success'], ack\n"
            "env = calls[-1][1]['env']\n"
            "for name in hydra_auth.CREDENTIAL_ENV:\n"
            "    assert name not in env, name\n"
            "assert env['HYDRA_ENV_PATH'].endswith('.hydra-no-env')\n"
            "assert env['HYDRA_AUTH_DB_PATH'] == hydra_auth.DB_PATH\n"
            "ack = H._handle_start_agent(b, {'jwt': adm, 'mode': 'demo'})\n"
            "assert ack['success'], ack\n"
            "admin_env = calls[-1][1]['env']\n"
            "assert 'KRAKEN_API_KEY' not in admin_env\n"
            "assert 'KRAKEN_API_SECRET' not in admin_env\n"
            "assert 'ANTHROPIC_API_KEY' not in admin_env\n"
            "assert not str(admin_env.get('HYDRA_ENV_PATH', '')).endswith('.hydra-no-env')\n",
            KRAKEN_API_KEY="operator-key",
            KRAKEN_API_SECRET="operator-secret",
            ANTHROPIC_API_KEY="operator-ai",
        )


class TestAgentLock(unittest.TestCase):
    def test_write_read_release(self):
        import hydra_platform

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertIsNone(hydra_platform.agent_lock_path("demo", repo=repo))
            path = hydra_platform.write_agent_lock("paper", {"ws_port": 9}, repo=repo)
            self.assertEqual(path, repo / ".hydra-paper" / "hydra_agent.lock")
            body = json.loads(path.read_text())
            self.assertEqual(body["pid"], os.getpid())
            self.assertEqual(body["ws_port"], 9)
            # This process holds it, so it is not "another" holder.
            self.assertIsNone(hydra_platform.agent_lock_holder("paper", repo=repo))
            hydra_platform.release_agent_lock("paper", repo=repo)
            self.assertFalse(path.exists())

    def test_pid_alive(self):
        import hydra_platform

        self.assertTrue(hydra_platform.pid_alive(os.getpid()))
        self.assertFalse(hydra_platform.pid_alive(0))
        self.assertFalse(hydra_platform.pid_alive(True))
        self.assertFalse(hydra_platform.pid_alive("12"))


class TestEngineScope(unittest.TestCase):
    """H4 (interim): a browser sees an engine's state only as an admin,
    the engine's owner, or on a legacy install with no admin at all."""

    _WS = (
        "import asyncio\n"
        "class WS:\n"
        "    def __init__(self, origin='http://localhost:3000'):\n"
        "        self.sent = []\n"
        "        self.request_headers = {'Origin': origin} if origin else {}\n"
        "    async def send(self, raw):\n"
        "        self.sent.append(json.loads(raw))\n"
        "b.auth_token = 'tok'\n"
        "b.browser_token = 'btok'\n"
        "b.production_mode = False\n"
        "b.clients = set()\n"
        "b.pending = set()\n"
        "b.latest_state = {'pairs': {'BTC/USD': {}}, 'balance_usd': {'total_usd': 999.99}}\n"
        "b._handlers = {'research_dataset_coverage': lambda p: {'success': True, 'data': []},\n"
        "               'change_password': lambda p: H._handle_change_password(b, p)}\n"
        "H = hydra_ws_server.DashboardBroadcaster\n"
        "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
        "bobt = hydra_auth.create_access_token({'sub': 'bob', 'role': 'admin'})\n"
        "def run(ws, msg):\n"
        "    b.pending.add(ws)\n"
        "    asyncio.run(b._dispatch_inbound(json.dumps(msg), ws))\n"
        "    return ws.sent[-1]\n"
    )

    def _go(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(_env(Path(tmp)), _SETUP + self._WS + body + "print('OK')\n")
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_non_admin_browser_gets_no_state_but_keeps_settings(self):
        self._go(
            "ws = WS()\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is False and ack['code'] == 'engine_not_yours', ack\n"
            "assert ws not in b.clients and ws not in b.pending\n"
            "assert not any(m.get('type') == 'state' or 'pairs' in m for m in ws.sent), ws.sent\n"
            "ack = run(ws, {'type': 'research_dataset_coverage', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is False and ack['code'] == 'engine_not_yours', ack\n"
            "assert ws not in b.clients\n"
            "ack = run(ws, {'type': 'change_password', 'auth': 'btok', 'jwt': bobt,\n"
            "               'current_password': 'bob-pass-01', 'new_password': 'bob-pass-02'})\n"
            "assert ack['success'] is True, ack\n"
            "assert ws not in b.clients\n"
            "assert not any('pairs' in m for m in ws.sent)\n"
        )

    def test_browser_without_a_sign_in_is_refused(self):
        self._go(
            "ws = WS()\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok'})\n"
            "assert ack['success'] is False and ack['code'] == 'sign_in_required', ack\n"
            "assert ws not in b.clients and ws in b.pending\n"
        )

    def test_dropping_origin_does_not_bypass_the_check(self):
        """Security review: the served browser token without Origin is not a pass."""
        self._go(
            "ws = WS(origin=None)\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is False and ack['code'] == 'engine_not_yours', ack\n"
            "assert ws not in b.clients\n"
            "ack = run(ws, {'type': 'research_dataset_coverage', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is False and ack['code'] == 'engine_not_yours', ack\n"
            "ws = WS(origin=None)\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok'})\n"
            "assert ack['success'] is False and ack['code'] == 'sign_in_required', ack\n"
            "assert not any('pairs' in m for m in ws.sent)\n"
        )

    def test_production_mode_scopes_a_bare_jwt(self):
        """Security review: in production a non-admin's own JWT is not enough."""
        self._go(
            "b.production_mode = True\n"
            "ws = WS(origin=None)\n"
            "ack = run(ws, {'type': 'auth', 'jwt': bobt})\n"
            "assert ack['success'] is False and ack['code'] == 'engine_not_yours', ack\n"
            "assert ws not in b.clients\n"
            "ws = WS(origin=None)\n"
            "run(ws, {'type': 'auth', 'jwt': adm})\n"
            "assert ws.sent[0] == {'type': 'auth_ack', 'success': True}, ws.sent\n"
            "assert ws.sent[-1]['type'] == 'state' and ws in b.clients, ws.sent\n"
        )

    def test_companions_use_the_engine_owner_not_the_payload(self):
        from types import SimpleNamespace

        from hydra_companions.config import DEFAULT_USER_ID
        from hydra_companions.coordinator import _home_user

        def agent(owner):
            return SimpleNamespace(broadcaster=SimpleNamespace(owner=owner))

        self.assertEqual(_home_user(agent("bob")), "bob")
        self.assertEqual(_home_user(agent(None)), DEFAULT_USER_ID)
        self.assertEqual(_home_user(agent("../etc")), DEFAULT_USER_ID)
        self.assertEqual(_home_user(SimpleNamespace()), DEFAULT_USER_ID)


class TestAccountEnviron(unittest.TestCase):
    """Security review: an engine for a non-admin runs only on its own keys."""

    def test_non_admin_drops_inherited_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(
                    Path(tmp),
                    KRAKEN_API_KEY="operator-key",
                    KRAKEN_API_SECRET="operator-secret",
                    ANTHROPIC_API_KEY="operator-ai",
                    XAI_API_KEY="operator-xai",
                ),
                _SETUP + "import os\n"
                "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
                "bob = hydra_auth.get_user('bob')\n"
                "assert hydra_auth.save_api_keys(bob['id'], 'xai', 'xai-...abcd', 'xai-' + 'B' * 30)\n"
                "assert hydra_auth.runs_for_operator(None) is True\n"
                "assert hydra_auth.runs_for_operator('auditor') is True\n"
                "assert hydra_auth.runs_for_operator('ghost') is False\n"
                "assert hydra_auth.prepare_account_environ('bob') is False\n"
                "assert 'KRAKEN_API_KEY' not in os.environ\n"
                "assert 'KRAKEN_API_SECRET' not in os.environ\n"
                "assert 'ANTHROPIC_API_KEY' not in os.environ\n"
                "assert os.environ['XAI_API_KEY'].startswith('xai-B')\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def test_operator_keeps_its_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp), KRAKEN_API_KEY="operator-key"),
                _SETUP + "import os\n"
                "assert hydra_auth.prepare_account_environ('auditor') is True\n"
                "assert os.environ['KRAKEN_API_KEY'] == 'operator-key'\n"
                "assert hydra_auth.prepare_account_environ(None) is True\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
