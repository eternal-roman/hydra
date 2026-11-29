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

    def test_case_variant_cannot_be_created_or_sign_in_as_admin(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP
                + "assert hydra_auth.create_user('Auditor', 'other-pass-1', 'user') is False\n"
                "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
                "assert hydra_auth.create_user('BOB', 'bob-pass-02', 'user') is False\n"
                "assert hydra_auth.count_users() == 2\n"
                "u = hydra_auth.authenticate_user('Auditor', 'admin-pass-1')\n"
                "assert u and u['username'] == 'auditor', u\n"
                "assert hydra_auth.authenticate_user('BOB', 'bob-pass-01')['username'] == 'bob'\n"
                "ack = hydra_ws_server.DashboardBroadcaster._handle_add_user(b, {\n"
                "    'jwt': adm, 'username': 'AUDITOR', 'password': 'x-pass-123'})\n"
                "assert ack['success'] is False and 'already exists' in ack['error'], ack\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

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

    def test_every_path_applies_the_same_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP + "H = hydra_ws_server.DashboardBroadcaster\n"
                "for bad in ('eve<script>', 'zed user', '-dash', '', 'x' * 65):\n"
                "    ack = H._handle_add_user(b, {'jwt': adm, 'username': bad, 'password': 'long-enough'})\n"
                "    assert ack['success'] is False, (bad, ack)\n"
                "    assert hydra_auth.create_user(bad, 'long-enough', 'user') is False, bad\n"
                "ack = H._handle_add_user(b, {'jwt': adm, 'username': 'zed', 'password': 'short'})\n"
                "assert ack['success'] is False and '8' in ack['error'], ack\n"
                "assert hydra_auth.create_user('zed', 'short', 'user') is False\n"
                "ack = H._handle_change_password(b, {'jwt': adm, 'current_password': 'admin-pass-1', 'new_password': 'x'})\n"
                "assert ack['success'] is False and '8' in ack['error'], ack\n"
                "assert hydra_auth.set_password('auditor', 'abc') is False\n"
                "assert hydra_auth.authenticate_user('auditor', 'admin-pass-1')\n"
                "assert hydra_auth.set_password('auditor', 'y' * 73) is False\n"
                "ack = H._handle_change_password(b, {'jwt': adm, 'current_password': 'admin-pass-1', 'new_password': 'admin-pass-2'})\n"
                "assert ack['success'], ack\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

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

    def test_stop_signals_the_child(self):
        self._go(
            "ack = H._handle_start_agent(b, {'jwt': adm})\n"
            "assert ack['success'], ack\n"
            "stop = H._handle_stop_agent(b, {'jwt': adm})\n"
            "assert stop['success'], stop\n"
            "assert calls[-1][0] in ('terminate', 'signal'), calls\n"
            "assert b.active_agents == {}\n"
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

    def test_paper_dir_matches_the_agent(self):
        import hydra_agent
        import hydra_platform

        self.assertEqual(hydra_agent.PAPER_STATE_DIR, hydra_platform.PAPER_STATE_DIR_NAME)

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

    def test_admin_browser_is_promoted(self):
        self._go(
            "ws = WS()\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok', 'jwt': adm})\n"
            "assert ack['success'] is True, ack\n"
            "assert ws in b.clients\n"
            "assert any(m.get('type') == 'state' for m in ws.sent)\n"
        )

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

    def test_local_token_passes_without_an_account(self):
        """The repo-root token proves the owner's file access (CLI, MCP)."""
        self._go(
            "ws = WS(origin=None)\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'tok'})\n"
            "assert ack['success'] is True and ws in b.clients, ack\n"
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
            "ack = run(ws, {'type': 'auth', 'jwt': adm})\n"
            "assert ack['success'] is True and ws in b.clients, ack\n"
        )

    def test_owner_sees_their_own_engine(self):
        self._go(
            "b.owner = 'bob'\n"
            "ws = WS()\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is True and ws in b.clients, ack\n"
        )

    def test_legacy_install_without_an_admin_still_sees_its_engine(self):
        self._go(
            "import sqlite3\n"
            "c = sqlite3.connect(hydra_auth.DB_PATH)\n"
            "c.execute(\"UPDATE users SET role = 'user' WHERE username = 'auditor'\")\n"
            "c.commit(); c.close()\n"
            "ws = WS()\n"
            "ack = run(ws, {'type': 'auth', 'auth': 'btok', 'jwt': bobt})\n"
            "assert ack['success'] is True, ack\n"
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


class TestAiProviderKeys(unittest.TestCase):
    """v2.36.0: AI keys saved from Settings, encrypted, loaded at start."""

    def test_save_encrypted_hint_only_and_env_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP + "import os, sqlite3\n"
                "H = hydra_ws_server.DashboardBroadcaster\n"
                "key = 'sk-ant-api03-' + 'A' * 40 + 'wxyz'\n"
                "ack = H._handle_save_keys(b, {'jwt': adm, 'exchange': 'anthropic', 'api_secret': key})\n"
                "assert ack['success'] and ack['hint'] == 'sk-ant-...wxyz', ack\n"
                "assert key not in json.dumps(ack)\n"
                "row = sqlite3.connect(hydra_auth.DB_PATH).execute(\n"
                "    \"SELECT api_key, api_secret_encrypted FROM api_keys WHERE exchange='anthropic'\").fetchone()\n"
                "assert row[0] == 'sk-ant-...wxyz' and key not in row[1], row\n"
                "os.environ.pop('ANTHROPIC_API_KEY', None)\n"
                "os.environ['XAI_API_KEY'] = 'already-set'\n"
                "hydra_auth.apply_saved_profile_to_environ()\n"
                "assert os.environ['ANTHROPIC_API_KEY'] == key\n"
                "assert os.environ['XAI_API_KEY'] == 'already-set'\n"
                "os.environ['ANTHROPIC_API_KEY'] = 'from-env'\n"
                "assert hydra_auth.apply_ai_keys_for_username('auditor') == []\n"
                "assert os.environ['ANTHROPIC_API_KEY'] == 'from-env'\n"
                "bad = H._handle_save_keys(b, {'jwt': adm, 'exchange': 'xai', 'api_secret': 'short'})\n"
                "assert bad['success'] is False, bad\n"
                "bad = H._handle_save_keys(b, {'jwt': adm, 'exchange': 'xai', 'api_secret': 'x' * 30 + ';rm'})\n"
                "assert bad['success'] is False, bad\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertNotIn("AAAAAAAAAA", r.stdout)

    def test_a_users_own_ai_key_loads_for_their_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(Path(tmp)),
                _SETUP + "import os\n"
                "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
                "bob = hydra_auth.get_user('bob')\n"
                "assert hydra_auth.save_api_keys(bob['id'], 'xai', 'xai-...abcd', 'xai-' + 'B' * 30)\n"
                "os.environ.pop('XAI_API_KEY', None)\n"
                "assert hydra_auth.apply_ai_keys_for_username('bob') == ['xai']\n"
                "assert os.environ['XAI_API_KEY'].startswith('xai-B')\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


def test_cli_rule_text_matches_the_limits():
    """CLI_LENGTH_RULE is a literal (CodeQL); it must state the real limits."""
    import hydra_auth

    assert f"at least {hydra_auth.MIN_PASSWORD_LEN} characters" in hydra_auth.CLI_LENGTH_RULE
    assert f"at most {hydra_auth.MAX_PASSWORD_BYTES} bytes" in hydra_auth.CLI_LENGTH_RULE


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

    def test_user_credentials_injected_before_discover_portfolio_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run(
                _env(
                    Path(tmp),
                    KRAKEN_API_KEY="stale-operator-key",
                    KRAKEN_API_SECRET="stale-operator-secret",
                    HYDRA_NO_DOTENV="1",
                ),
                _SETUP + "import os, sys, types\n"
                "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
                "bob = hydra_auth.get_user('bob')\n"
                "assert hydra_auth.save_api_keys(bob['id'], 'kraken', 'bob-key-123', 'bob-sec-456')\n"
                "import hydra_agent\n"
                "seen = {}\n"
                "hydra_agent.KrakenCLI.preflight = staticmethod(lambda: {'ok': True, 'matches_pin': True, 'message': 'ok'})\n"
                "class _StubWS:\n"
                "    def __init__(self, port=8765, host_mode=None, owner=None):\n"
                "        self.host, self.port = '127.0.0.1', port\n"
                "    def start(self): pass\n"
                "    def stop(self): pass\n"
                "hydra_agent.DashboardBroadcaster = _StubWS\n"
                "def _fake_discover(**_kw):\n"
                "    seen['key'] = os.environ.get('KRAKEN_API_KEY')\n"
                "    seen['secret'] = os.environ.get('KRAKEN_API_SECRET')\n"
                "    raise SystemExit(42)\n"
                "hydra_agent.discover_portfolio_pairs = _fake_discover\n"
                "sys.argv = ['hydra_agent.py', '--paper', '--pairs', 'auto', '--user', 'bob', '--ws-port', '18799']\n"
                "try:\n"
                "    hydra_agent.main()\n"
                "except SystemExit as e:\n"
                "    assert e.code == 42, e\n"
                "assert seen == {'key': 'bob-key-123', 'secret': 'bob-sec-456'}, seen\n"
                "print('OK')\n",
            )
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


if __name__ == "__main__":
    unittest.main()
