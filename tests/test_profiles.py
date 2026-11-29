"""Profiles, `hydra doctor` and `hydra run` (audit section 9, v2.36.0).

- A profile override (HYDRA_STATE_DIR) applies only to the mode named in
  HYDRA_STATE_MODE, so an inherited environment cannot redirect another mode.
- Unset, every state path is the legacy repo layout (the production
  launchers do not change).
- `hydra run` builds the agent command without starting anything until the
  checks pass: live needs the typed word, refuses a held profile, and
  refuses an empty live profile while live state is still in the repo root.
- With HYDRA_HOME set, Settings gives each account its own profile, so two
  accounts' paper engines no longer collide.
- `hydra doctor` creates nothing.
- pyproject.toml lists every root module and mirrors requirements.txt.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hydra_cli  # noqa: E402
import hydra_platform  # noqa: E402


@pytest.fixture
def clean_env(monkeypatch):
    for k in ("HYDRA_STATE_DIR", "HYDRA_STATE_MODE", "HYDRA_HOME"):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


class TestStateOverride:
    def test_override_applies_to_its_own_mode_only(self, clean_env, tmp_path):
        clean_env.setenv("HYDRA_STATE_DIR", str(tmp_path / "p"))
        clean_env.setenv("HYDRA_STATE_MODE", "paper")
        assert hydra_platform.state_dir_override("paper") == tmp_path / "p"
        assert hydra_platform.state_dir_override("live") is None
        assert hydra_platform.agent_state_dir("live") == hydra_platform.repo_root()
        assert hydra_platform.agent_state_dir("paper") == tmp_path / "p"
        assert hydra_platform.legacy_state_dir("paper") == (
            hydra_platform.repo_root() / hydra_platform.PAPER_STATE_DIR_NAME
        )

    def test_agent_state_dir_follows_the_profile(self, clean_env, tmp_path):
        import hydra_agent

        root = os.path.dirname(os.path.abspath(hydra_agent.__file__))
        assert hydra_agent.state_dir_for_mode(False) == root
        clean_env.setenv("HYDRA_STATE_DIR", str(tmp_path / "live"))
        clean_env.setenv("HYDRA_STATE_MODE", "live")
        assert hydra_agent.state_dir_for_mode(False) == str(tmp_path / "live")
        # A paper agent that inherited a live profile keeps its own layout.
        assert hydra_agent.state_dir_for_mode(True) == os.path.join(
            root, hydra_agent.PAPER_STATE_DIR
        )
        clean_env.setenv("HYDRA_STATE_MODE", "demo")
        assert hydra_agent.state_dir_for_mode(True) == str(tmp_path / "live")

    def test_lock_follows_the_profile(self, clean_env, tmp_path):
        target = tmp_path / "prof"
        path = hydra_platform.agent_lock_path("live", state_dir=target)
        assert path == target / hydra_platform.AGENT_LOCK_NAME


class TestHydraRun:
    def test_paper_profile_command_and_env(self, clean_env, tmp_path):
        argv, env, state_dir = hydra_cli.plan_run("jon/paper", home=str(tmp_path), resume=True)
        assert argv[0] == sys.executable
        assert argv[1].endswith("hydra_agent.py") and os.path.isabs(argv[1])
        assert argv[2:] == ["--user", "jon", "--paper", "--resume"]
        assert state_dir == tmp_path / "profiles" / "jon" / "paper"
        assert env["HYDRA_STATE_DIR"] == str(state_dir)
        assert env["HYDRA_STATE_MODE"] == "paper"

    def test_demo_needs_no_home_and_never_resumes(self, clean_env):
        argv, env, state_dir = hydra_cli.plan_run("jon/demo", resume=True)
        assert "--demo" in argv and "--resume" not in argv
        assert state_dir is None and "HYDRA_STATE_DIR" not in env

    @pytest.mark.parametrize("bad", ["jon", "jon/margin", "a b/paper", "/paper", "jon/"])
    def test_bad_profiles_are_refused(self, clean_env, tmp_path, bad):
        with pytest.raises(hydra_cli.RunError):
            hydra_cli.plan_run(bad, home=str(tmp_path))

    def test_paper_needs_a_home(self, clean_env):
        with pytest.raises(hydra_cli.RunError, match="HYDRA_HOME"):
            hydra_cli.plan_run("jon/paper")

    def test_empty_live_profile_refused_while_repo_holds_live_state(self, clean_env, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "hydra_session_snapshot.json").write_text("{}")
        with pytest.raises(hydra_cli.RunError, match="repo root"):
            hydra_cli.plan_run("jon/live", home=str(tmp_path / "home"), repo=repo)
        prof = tmp_path / "home" / "profiles" / "jon" / "live"
        prof.mkdir(parents=True)
        (prof / "hydra_session_snapshot.json").write_text("{}")
        argv, _env, _dir = hydra_cli.plan_run("jon/live", home=str(tmp_path / "home"), repo=repo)
        assert "--paper" not in argv and "--demo" not in argv

    def test_held_profile_is_refused(self, clean_env, tmp_path):
        prof = tmp_path / "profiles" / "jon" / "paper"
        prof.mkdir(parents=True)
        (prof / hydra_platform.AGENT_LOCK_NAME).write_text(
            json.dumps({"pid": os.getppid(), "host": __import__("socket").gethostname()})
        )
        with pytest.raises(hydra_cli.RunError, match="already running"):
            hydra_cli.plan_run("jon/paper", home=str(tmp_path))

    def test_live_needs_the_typed_word(self, clean_env, tmp_path, monkeypatch):
        # The operator's real checkout holds a live snapshot; use an empty repo.
        fake_repo = tmp_path / "repo"
        fake_repo.mkdir()
        monkeypatch.setattr(hydra_cli.hydra_platform, "repo_root", lambda: fake_repo)
        started = []
        monkeypatch.setattr(hydra_cli.subprocess, "call", lambda *a, **k: started.append(a) or 0)
        monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
        code = hydra_cli.main(["run", "--profile", "jon/live", "--home", str(tmp_path / "h")])
        assert code == 2 and started == []
        monkeypatch.setattr("builtins.input", lambda prompt="": "LIVE")
        assert hydra_cli.main(["run", "--profile", "jon/live", "--home", str(tmp_path / "h")]) == 0
        assert len(started) == 1
        assert hydra_cli.main(["run", "--profile", "jon/demo", "--", "--duration", "5"]) == 0
        assert started[-1][0][-2:] == ["--duration", "5"]


def test_settings_gives_each_account_its_own_profile(tmp_path):
    """With HYDRA_HOME, two accounts' paper engines use separate profiles."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"HYDRA_ADMIN_PASSWORD", "HYDRA_STATE_DIR", "HYDRA_STATE_MODE"}
    }
    env.update(
        HYDRA_AUTH_DB_PATH=str(tmp_path / "users.db"),
        HYDRA_AUTH_STATE_PATH=str(tmp_path / "state.json"),
        HYDRA_WS_TOKEN_DIR=str(tmp_path / "tok"),
        HYDRA_HOME=str(tmp_path / "home"),
        PYTHONPATH=str(ROOT),
    )
    script = (
        "import hydra_auth, hydra_ws_server\n"
        "assert hydra_auth.confirm_local_setup('jon', 'jon-pass-01', role='admin')\n"
        "assert hydra_auth.create_user('bob', 'bob-pass-01', 'user')\n"
        "calls = []\n"
        "class P:\n"
        "    pid = 1\n"
        "    def __init__(self, cmd, **kw):\n"
        "        calls.append(kw['env'])\n"
        "    def poll(self):\n"
        "        return None\n"
        "hydra_ws_server.subprocess.Popen = P\n"
        "H = hydra_ws_server.DashboardBroadcaster\n"
        "b = H.__new__(H); b.active_agents = {}; b.host_mode = None; b.port = 8765\n"
        "tj = hydra_auth.create_access_token({'sub': 'jon'})\n"
        "tb = hydra_auth.create_access_token({'sub': 'bob'})\n"
        "a = H._handle_start_agent(b, {'jwt': tj, 'mode': 'paper'})\n"
        "c = H._handle_start_agent(b, {'jwt': tb, 'mode': 'paper'})\n"
        "assert a['success'] and c['success'], (a, c)\n"
        "import pathlib\n"
        "assert pathlib.Path(calls[0]['HYDRA_STATE_DIR']).parts[-3:] == ('profiles', 'jon', 'paper'), calls[0].get('HYDRA_STATE_DIR')\n"
        "assert pathlib.Path(calls[1]['HYDRA_STATE_DIR']).parts[-3:] == ('profiles', 'bob', 'paper'), calls[1].get('HYDRA_STATE_DIR')\n"
        "assert calls[1]['HYDRA_STATE_MODE'] == 'paper'\n"
        "print('OK')\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert r.returncode == 0, r.stderr + r.stdout


def test_doctor_creates_nothing(tmp_path):
    env = dict(
        os.environ,
        HYDRA_AUTH_DB_PATH=str(tmp_path / "rt" / "users.db"),
        HYDRA_AUTH_STATE_PATH=str(tmp_path / "rt" / "state.json"),
        HYDRA_ENV_PATH=str(tmp_path / "rt" / ".env"),
        PYTHONPATH=str(ROOT),
    )
    r = subprocess.run(
        [sys.executable, str(ROOT / "hydra_cli.py"), "doctor", "--json"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = json.loads(r.stdout)
    assert out["mode"] == "demo" and isinstance(out["checks"], list)
    assert r.returncode == (0 if out["ok"] else 1)
    assert os.listdir(tmp_path) == []


def test_pyproject_lists_every_root_module_and_requirement():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    listed = set(
        re.findall(r'^\s+"([a-z0-9_]+)",$', text.split("py-modules")[1].split("]")[0], re.M)
    )
    on_disk = {
        p.stem
        for p in ROOT.glob("*.py")
        if p.stem.startswith("hydra_") or p.stem == "journal_maintenance"
    }
    assert listed == on_disk
    reqs = [
        line.strip()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#") and not line.strip().startswith("pytest")
    ]
    for req in reqs:
        assert f'"{req}"' in text, req
    assert 'hydra = "hydra_cli:main"' in text


def test_run_help_works_without_side_effects():
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(
            [sys.executable, str(ROOT / "hydra_cli.py"), "run", "--help"],
            cwd=tmp,
            env=dict(os.environ, PYTHONPATH=str(ROOT)),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert r.returncode == 0 and "--profile" in r.stdout
        assert os.listdir(tmp) == []


def test_settings_refuses_an_empty_live_profile_beside_repo_live_state(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in {"HYDRA_STATE_DIR", "HYDRA_STATE_MODE"}}
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hydra_session_snapshot.json").write_text("{}")
    env.update(
        HYDRA_AUTH_DB_PATH=str(tmp_path / "users.db"),
        HYDRA_AUTH_STATE_PATH=str(tmp_path / "state.json"),
        HYDRA_WS_TOKEN_DIR=str(tmp_path / "tok"),
        HYDRA_HOME=str(tmp_path / "home"),
        PYTHONPATH=str(ROOT),
    )
    script = (
        "import pathlib, hydra_auth, hydra_platform, hydra_ws_server\n"
        f"hydra_platform.repo_root = lambda: pathlib.Path({str(repo)!r})\n"
        "assert hydra_auth.confirm_local_setup('jon', 'jon-pass-01', role='admin')\n"
        "hydra_ws_server.subprocess.Popen = lambda *a, **k: (_ for _ in ()).throw(AssertionError('spawned'))\n"
        "H = hydra_ws_server.DashboardBroadcaster\n"
        "b = H.__new__(H); b.active_agents = {}; b.host_mode = None; b.port = 8765\n"
        "t = hydra_auth.create_access_token({'sub': 'jon'})\n"
        "ack = H._handle_start_agent(b, {'jwt': t, 'mode': 'live', 'confirm': 'LIVE'})\n"
        "assert ack['success'] is False and ack['code'] == 'live_state_in_repo', ack\n"
        "print('OK')\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert r.returncode == 0, r.stderr + r.stdout


class TestMigrate:
    @pytest.fixture
    def repo(self, clean_env, tmp_path, monkeypatch):
        monkeypatch.delenv("HYDRA_IGNORE_STATE_MARKER", raising=False)
        monkeypatch.setattr(hydra_cli, "_port_in_use", lambda port: False)
        repo = tmp_path / "repo"
        (repo / ".hydra-paper").mkdir(parents=True)
        (repo / "hydra_session_snapshot.json").write_text(json.dumps({"paper": False, "v": 1}))
        (repo / "hydra_order_journal.json").write_text("[]")
        (repo / "hydra_params_BTC_USD.json").write_text("{}")
        (repo / "hydra_history.sqlite").write_text("shared")
        (repo / ".hydra-paper" / "hydra_session_snapshot.json").write_text(
            json.dumps({"paper": True})
        )
        (repo / ".hydra-paper" / "hydra_order_journal.json").write_text("[]")
        return repo

    def test_dry_run_moves_nothing(self, repo, tmp_path):
        plan = hydra_cli.plan_migrate("jon", home=str(tmp_path / "home"), repo=repo)
        names = {p.name for p, _ in plan["live"]["files"]}
        assert names == {
            "hydra_session_snapshot.json",
            "hydra_order_journal.json",
            "hydra_params_BTC_USD.json",
        }
        assert len(plan["paper"]["files"]) == 2
        assert (repo / "hydra_session_snapshot.json").exists()
        assert not (tmp_path / "home").exists()

    def test_apply_moves_verifies_and_leaves_a_marker(self, repo, tmp_path):
        home = tmp_path / "home"
        plan = hydra_cli.plan_migrate("jon", home=str(home), repo=repo)
        hydra_cli.apply_migrate(plan, "jon", home, repo=repo)
        live = home / "profiles" / "jon" / "live"
        assert json.loads((live / "hydra_session_snapshot.json").read_text())["v"] == 1
        assert not (repo / "hydra_session_snapshot.json").exists()
        assert (repo / "hydra_history.sqlite").exists()  # shared store stays
        assert list((home / "backup").glob("*/live/hydra_session_snapshot.json"))
        assert hydra_platform.legacy_state_dir("live", repo=repo) == live.resolve()
        assert (
            hydra_platform.legacy_state_dir("paper", repo=repo)
            == (home / "profiles" / "jon" / "paper").resolve()
        )
        assert hydra_platform.stranded_live_state(tmp_path / "other", repo=repo) == []
        again = hydra_cli.plan_migrate("jon", home=str(home), repo=repo)
        assert again["live"]["files"] == [] and "already moved" in again["live"]["note"]

    def test_marker_is_ignored_under_tests(self, repo, tmp_path, monkeypatch):
        home = tmp_path / "home"
        hydra_cli.apply_migrate(
            hydra_cli.plan_migrate("jon", home=str(home), repo=repo), "jon", home, repo=repo
        )
        monkeypatch.setenv("HYDRA_IGNORE_STATE_MARKER", "1")
        assert hydra_platform.legacy_state_dir("live", repo=repo) == repo

    def test_refuses_a_snapshot_in_the_wrong_mode(self, repo, tmp_path):
        (repo / "hydra_session_snapshot.json").write_text(json.dumps({"paper": True}))
        with pytest.raises(hydra_cli.RunError, match="paper=True"):
            hydra_cli.plan_migrate("jon", home=str(tmp_path / "home"), repo=repo)

    def test_refuses_while_an_agent_runs(self, repo, tmp_path, monkeypatch):
        (repo / hydra_platform.AGENT_LOCK_NAME).write_text(
            json.dumps({"pid": os.getppid(), "host": __import__("socket").gethostname()})
        )
        with pytest.raises(hydra_cli.RunError, match="Stop it first"):
            hydra_cli.plan_migrate("jon", home=str(tmp_path / "home"), repo=repo)
        (repo / hydra_platform.AGENT_LOCK_NAME).unlink()
        monkeypatch.setattr(hydra_cli, "_port_in_use", lambda port: True)
        with pytest.raises(hydra_cli.RunError, match="8765"):
            hydra_cli.plan_migrate("jon", home=str(tmp_path / "home"), repo=repo)

    def test_refuses_to_overwrite_a_profile_snapshot(self, repo, tmp_path):
        target = tmp_path / "home" / "profiles" / "jon" / "live"
        target.mkdir(parents=True)
        (target / "hydra_session_snapshot.json").write_text("{}")
        with pytest.raises(hydra_cli.RunError, match="overwrite"):
            hydra_cli.plan_migrate("jon", home=str(tmp_path / "home"), repo=repo)

    def test_agent_follows_the_marker(self, repo, tmp_path, monkeypatch):
        import hydra_agent

        home = tmp_path / "home"
        hydra_cli.apply_migrate(
            hydra_cli.plan_migrate("jon", home=str(home), repo=repo), "jon", home, repo=repo
        )
        monkeypatch.setattr(hydra_agent.hydra_platform, "repo_root", lambda: repo)
        assert hydra_agent.state_dir_for_mode(False) == str(
            (home / "profiles" / "jon" / "live").resolve()
        )


def test_installers_are_well_formed():
    sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    # Feed the script on stdin. A Windows path argument is rewritten or
    # rejected by Git Bash and by WSL bash, so the file never gets checked.
    script = (ROOT / "install.sh").read_bytes()
    assert subprocess.run(["bash", "-n"], input=script).returncode == 0
    for text in (sh, ps):
        assert "hydra_cli setup" in text
        assert '-e ".[dev]" -e heartbeat' in text
        assert "kraken-cli" in text
        assert "shortcuts --apply" in text
        assert text.isascii()
    assert "sys.version_info >= (3, 11)" in sh and "sys.version_info >= (3, 11)" in ps


def test_setup_without_npm_ends_with_doctor(capsys, monkeypatch):
    monkeypatch.delenv("HYDRA_HOME", raising=False)
    code = hydra_cli.main(["setup", "--no-npm"])
    out = capsys.readouterr().out
    assert "hydra doctor - readiness for demo" in out
    assert code in (0, 1)
    assert out.isascii()


def test_migrate_includes_trading_preferences(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hydra_preferences.json").write_text(
        '{"cancel_orders_on_exit": true, "drawdown_limit_pct": 20.0}\n',
        encoding="utf-8",
    )
    home = tmp_path / "home"
    plan = hydra_cli.plan_migrate("jon", home=str(home), repo=repo)
    assert any(src.name == "hydra_preferences.json" for src, _ in plan["live"]["files"])
    hydra_cli.apply_migrate(plan, "jon", home, repo=repo)
    dest = home / "profiles" / "jon" / "live" / "hydra_preferences.json"
    assert dest.is_file()
    assert not (repo / "hydra_preferences.json").exists()


def test_remove_program_only_removes_verified_hydra_shortcuts(tmp_path):
    # Unrelated macOS bundle named Hydra.app is refused and NOT deleted.
    unrelated_app = tmp_path / "Hydra.app"
    (unrelated_app / "Contents").mkdir(parents=True)
    (unrelated_app / "Contents" / "Info.plist").write_text(
        "<plist><string>com.example.hydra</string></plist>",
        encoding="utf-8",
    )
    bad_entry = {
        "path": str(unrelated_app),
        "target": str(unrelated_app / "Contents" / "MacOS" / "Hydra"),
    }
    allowed = {hydra_platform.shortcut_identity(unrelated_app): bad_entry}
    with pytest.raises(RuntimeError, match="non-Hydra"):
        hydra_cli._remove_program(unrelated_app, allowed, "darwin")
    assert unrelated_app.exists()

    # Verified Hydra Trader.app IS deleted cleanly.
    real_app = tmp_path / "Hydra Trader.app"
    (real_app / "Contents" / "MacOS").mkdir(parents=True)
    (real_app / "Contents" / "Info.plist").write_text(
        "<plist><string>local.hydra.trader</string></plist>",
        encoding="utf-8",
    )
    good_entry = {
        "path": str(real_app),
        "target": str(tmp_path / "start_all.sh"),
        "workdir": str(tmp_path),
    }
    allowed2 = {hydra_platform.shortcut_identity(real_app): good_entry}
    hydra_cli._remove_program(real_app, allowed2, "darwin")
    assert not real_app.exists()

    # A renamed Windows .lnk that still points to start_all.bat IS verified & deleted.
    renamed = tmp_path / "Old Launcher.lnk"
    renamed.write_text("stub", encoding="utf-8")
    renamed_entry = {"path": str(renamed), "target": r"C:\old\Hydra\start_all.bat"}
    allowed3 = {hydra_platform.shortcut_identity(renamed): renamed_entry}
    hydra_cli._remove_program(renamed, allowed3, "windows")
    assert not renamed.exists()
