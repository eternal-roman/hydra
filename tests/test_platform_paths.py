"""Host detection and secret-path resolution. No network. No real .env."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hydra_platform
from hydra_kraken_cli import KrakenCLI


def test_host_name_maps_sys_platform_without_network():
    assert hydra_platform.host_name("win32") == "windows"
    assert hydra_platform.host_name("windows") == "windows"
    assert hydra_platform.host_name("Windows") == "windows"
    assert hydra_platform.host_name("linux") == "linux"
    assert hydra_platform.host_name("linux2") == "linux"
    assert hydra_platform.host_name("Linux") == "linux"
    assert hydra_platform.host_name("darwin") == "darwin"
    assert hydra_platform.host_name("Darwin") == "darwin"
    assert hydra_platform.launcher_name("windows") == "start_hydra.bat"
    assert hydra_platform.launcher_name("linux") == "start_hydra.sh"
    assert hydra_platform.launcher_name("darwin") == "start_hydra.sh"
    line = hydra_platform.platform_boot_line("darwin")
    assert line == "  [PLATFORM] darwin — launcher start_hydra.sh"


def test_absent_repo_env_resolves_under_runtime_dir(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    app = tmp_path / "app"
    xdg = tmp_path / "xdg"
    home = tmp_path / "home"
    environ = {"APPDATA": str(app), "XDG_CONFIG_HOME": str(xdg)}
    assert (
        hydra_platform.resolve_env_file(
            repo=repo,
            environ=environ,
            host="windows",
        )
        == app / "Hydra" / ".env"
    )
    assert (
        hydra_platform.resolve_env_file(
            repo=repo,
            environ=environ,
            host="linux",
        )
        == xdg / "hydra" / ".env"
    )
    assert (
        hydra_platform.resolve_env_file(
            repo=repo,
            environ=environ,
            host="darwin",
        )
        == xdg / "hydra" / ".env"
    )
    assert (
        hydra_platform.resolve_env_file(
            repo=repo,
            environ={},
            host="linux",
            home=home,
        )
        == home / ".config" / "hydra" / ".env"
    )
    assert (
        hydra_platform.resolve_auth_db(
            repo=repo,
            environ=environ,
            host="linux",
        )
        == xdg / "hydra" / "hydra_users.db"
    )
    assert (
        hydra_platform.resolve_auth_state(
            repo=repo,
            environ=environ,
            host="darwin",
        )
        == xdg / "hydra" / "hydra_auth_state.json"
    )
    assert not (repo / ".env").exists()


def test_existing_repo_env_stays_the_repo_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env_file = repo / ".env"
    env_file.write_text("EXAMPLE=1\n", encoding="utf-8")
    db = repo / "hydra_users.db"
    db.write_bytes(b"")
    environ = {
        "APPDATA": str(tmp_path / "app"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
    }
    got = hydra_platform.resolve_env_file(repo=repo, environ=environ, host="linux")
    assert got == env_file
    assert (
        hydra_platform.resolve_auth_db(
            repo=repo,
            environ=environ,
            host="windows",
        )
        == db
    )
    # A missing auth-state file still uses the runtime dir. The env file
    # that exists is not relocated with it.
    state = hydra_platform.resolve_auth_state(
        repo=repo,
        environ=environ,
        host="linux",
    )
    assert state == tmp_path / "xdg" / "hydra" / "hydra_auth_state.json"
    assert got.parent == repo


def test_linux_kraken_argv_is_not_wsl(monkeypatch):
    monkeypatch.setattr(hydra_platform, "uses_wsl", lambda host=None: False)
    monkeypatch.setenv("HYDRA_CLI_LEGACY_SECRET_EXPORT", "0")
    monkeypatch.setenv("KRAKEN_API_SECRET", "sentinel-secret-value")
    argv, _env = KrakenCLI._build_invocation(["ticker", "XBTUSD"])
    head_ok = argv[:3] == ["kraken", "ticker", "XBTUSD"] and "wsl" not in argv
    clean = not any("KRAKEN_API" in part for part in argv)
    assert head_ok and clean

    monkeypatch.setattr(hydra_platform, "uses_wsl", lambda host=None: True)
    argv, _env = KrakenCLI._build_invocation(["ticker", "XBTUSD"])
    windows_ok = argv[0] == "wsl" and "bash" in argv
    clean = not any("KRAKEN_API" in part for part in argv)
    assert windows_ok and clean


def test_coinbase_profile_has_no_order_client():
    root = Path(__file__).resolve().parent.parent
    for name in ("hydra_agent.py", "hydra_ws_server.py", "hydra_kraken_cli.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "api.coinbase.com" not in text
        assert "brokerage/orders" not in text
        assert "write_profile_env" not in text
        assert "write_kraken_env" not in text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
