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


def test_missing_override_does_not_hide_an_existing_profile(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    db = repo / "hydra_users.db"
    db.write_bytes(b"repo-db")
    state = repo / "hydra_auth_state.json"
    state.write_bytes(b"{}")
    env_file = repo / ".env"
    env_file.write_bytes(b"EXAMPLE=1\n")
    app = tmp_path / "app"
    stale = {
        "APPDATA": str(app),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "HYDRA_AUTH_DB_PATH": str(tmp_path / "gone" / "hydra_users.db"),
        "HYDRA_AUTH_STATE_PATH": str(tmp_path / "gone" / "hydra_auth_state.json"),
        "HYDRA_ENV_PATH": str(tmp_path / "gone" / ".env"),
    }
    assert hydra_platform.active_secret_path("db", repo=repo, environ=stale, host="windows") == db
    assert (
        hydra_platform.active_secret_path("state", repo=repo, environ=stale, host="linux") == state
    )
    assert (
        hydra_platform.active_secret_path("env", repo=repo, environ=stale, host="darwin")
        == env_file
    )
    text = hydra_platform.export_lines("sh", repo=repo, environ=stale, host="linux")
    assert str(db) in text
    assert "gone" not in text
    assert db.read_bytes() == b"repo-db"
    assert not (app / "Hydra").exists()
    assert not (tmp_path / "gone").exists()


def test_runtime_profile_wins_when_the_repo_file_is_absent(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    runtime = tmp_path / "xdg" / "hydra"
    runtime.mkdir(parents=True)
    db = runtime / "hydra_users.db"
    db.write_bytes(b"runtime-db")
    env = {
        "APPDATA": str(tmp_path / "app"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "HYDRA_AUTH_DB_PATH": str(repo / "hydra_users.db"),
    }
    got = hydra_platform.active_secret_path("db", repo=repo, environ=env, host="linux")
    assert got == db
    assert not (repo / "hydra_users.db").exists()
    assert db.read_bytes() == b"runtime-db"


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


def _entry(path, target, workdir="", icon="", description=""):
    return {
        "path": str(path),
        "name": Path(path).name,
        "target": str(target),
        "workdir": str(workdir),
        "icon": icon,
        "description": description,
    }


def _after_plan(found, plan, host):
    """What a re-read would see after the writes and removes, without touching disk."""
    removed = {hydra_platform.shortcut_identity(path) for path in plan["remove"]}
    kept = []
    for entry in found:
        if hydra_platform.shortcut_identity(entry["path"]) in removed:
            continue
        if hydra_platform.is_hydra_launcher_shortcut(entry, host):
            continue
        kept.append(entry)
    for entry in plan["write"]:
        kept.append(
            {
                "path": entry["path"],
                "name": Path(entry["path"]).name,
                "target": entry["target"],
                "workdir": entry["workdir"],
                "icon": entry["icon"],
                "description": entry["description"],
            }
        )
    return kept


def test_shortcut_plan_replaces_an_old_install(tmp_path):
    repo = tmp_path / "Hydra"
    desktop = tmp_path / "Desktop"
    startup = tmp_path / "Startup"
    old = tmp_path / "old" / "Hydra"
    for path in (repo, desktop, startup, old):
        path.mkdir(parents=True)
    (repo / "start_all.bat").write_text("@echo off\r\n", encoding="utf-8")
    icon_dir = repo / "dashboard" / "public"
    icon_dir.mkdir(parents=True)
    (icon_dir / "favicon.ico").write_bytes(b"ico")
    notes = desktop / "Hydra notes.lnk"
    found = [
        _entry(
            desktop / "Hydra Trader.lnk",
            old / "start_all.bat",
            old,
            str(old / "old.ico") + ",0",
        ),
        _entry(desktop / "HYDRA old.lnk", old / "start_all.bat", old, str(old / "old.ico")),
        _entry(startup / "HYDRA.lnk", old / "start_all.bat", old, str(old / "app.ico")),
        _entry(desktop / "HydraAgent.lnk", old / "HydraAgent.exe", old),
        _entry(notes, desktop / "notes.docx", desktop),
    ]
    before = hydra_platform.shortcut_problems(found, repo, desktop, host="windows")
    assert any("outside this install" in item or "does not match" in item for item in before)
    plan = hydra_platform.plan_shortcut_refresh(found, repo, desktop, host="windows")
    removed = {Path(path).name for path in plan["remove"]}
    assert removed == {"HYDRA old.lnk", "HydraAgent.lnk"}
    written = {Path(entry["path"]).name: entry for entry in plan["write"]}
    assert set(written) == {"Hydra Trader.lnk", "HYDRA.lnk"}
    canon = hydra_platform.canonical_desktop_shortcut(repo, "windows")
    assert written["Hydra Trader.lnk"]["target"] == canon["target"]
    assert written["Hydra Trader.lnk"]["icon"] == canon["icon"]
    assert written["HYDRA.lnk"]["target"] == canon["target"]
    assert written["HYDRA.lnk"]["workdir"] == canon["workdir"]
    after = _after_plan(found, plan, "windows")
    assert hydra_platform.shortcut_problems(after, repo, desktop, host="windows") == []
    assert any(entry["path"].endswith("Hydra notes.lnk") for entry in after)


def _posix_repo(tmp_path, icon_name):
    repo = tmp_path / "Hydra"
    icon_dir = repo / "dashboard" / "public"
    icon_dir.mkdir(parents=True)
    (repo / "start_all.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (icon_dir / icon_name).write_bytes(b"png")
    return repo


def test_linux_desktop_entry_replaces_an_old_install(tmp_path):
    repo = _posix_repo(tmp_path, "favicon.png")
    desktop = tmp_path / "Desktop"
    menu = tmp_path / "applications" / "hydra-trader.desktop"
    autostart = tmp_path / "autostart"
    old = tmp_path / "old" / "Hydra"
    for path in (desktop, menu.parent, autostart, old):
        path.mkdir(parents=True)
    found = [
        _entry(
            desktop / "Hydra Trader.desktop",
            old / "start_all.sh",
            old,
            str(old / "favicon.png"),
        ),
        _entry(desktop / "HYDRA old.desktop", old / "start_all.sh", old, str(old / "old.png")),
        _entry(autostart / "hydra.desktop", old / "start_all.sh", old, ""),
        _entry(desktop / "notes.desktop", desktop / "notes.txt", desktop, ""),
    ]
    plan = hydra_platform.plan_shortcut_refresh(found, repo, desktop, host="linux", also=[menu])
    removed = {Path(path).name for path in plan["remove"]}
    assert removed == {"HYDRA old.desktop"}
    written = {hydra_platform.shortcut_identity(entry["path"]): entry for entry in plan["write"]}
    canon = hydra_platform.canonical_desktop_shortcut(repo, "linux")
    desktop_entry = written[hydra_platform.shortcut_identity(desktop / "Hydra Trader.desktop")]
    assert desktop_entry["target"] == canon["target"]
    assert desktop_entry["icon"] == canon["icon"]
    assert written[hydra_platform.shortcut_identity(menu)]["target"] == canon["target"]
    autostart_entry = written[hydra_platform.shortcut_identity(autostart / "hydra.desktop")]
    assert autostart_entry["workdir"] == str(repo.resolve())
    text = hydra_platform.render_desktop_entry(desktop_entry)
    assert "Terminal=true" in text
    assert "Type=Application" in text
    parsed = hydra_platform.parse_desktop_entry(text)
    assert parsed["target"] == canon["target"]
    assert parsed["icon"] == hydra_platform._icon_file(canon["icon"])
    after = _after_plan(found, plan, "linux")
    assert (
        hydra_platform.shortcut_problems(after, repo, desktop, host="linux", required=[menu]) == []
    )
    assert any(entry["name"] == "notes.desktop" for entry in after)


def test_linux_without_a_desktop_folder_still_writes_the_menu_entry(tmp_path):
    repo = _posix_repo(tmp_path, "favicon.png")
    menu = tmp_path / "applications" / "hydra-trader.desktop"
    plan = hydra_platform.plan_shortcut_refresh([], repo, None, host="linux", also=[menu])
    assert [Path(entry["path"]).name for entry in plan["write"]] == ["hydra-trader.desktop"]
    assert plan["remove"] == []
    assert hydra_platform.shortcut_problems([], repo, None, host="linux", required=[menu]) == [
        f"program shortcut missing: {menu}"
    ]


def test_macos_app_replaces_an_old_install(tmp_path):
    repo = _posix_repo(tmp_path, "favicon.png")
    desktop = tmp_path / "Desktop"
    applications = tmp_path / "Applications"
    old = tmp_path / "old" / "Hydra"
    for path in (desktop, applications, old):
        path.mkdir(parents=True)
    app = applications / "Hydra Trader.app"
    found = [
        _entry(desktop / "Hydra Trader.app", old / "start_all.sh", old, str(old / "favicon.png")),
        _entry(desktop / "HydraAgent.app", old / "HydraAgent.exe", old, ""),
    ]
    plan = hydra_platform.plan_shortcut_refresh(found, repo, desktop, host="darwin", also=[app])
    assert {Path(path).name for path in plan["remove"]} == {"HydraAgent.app"}
    canon = hydra_platform.canonical_desktop_shortcut(repo, "darwin")
    written = {Path(entry["path"]).name: entry for entry in plan["write"]}
    assert written["Hydra Trader.app"]["target"] == canon["target"]
    script = hydra_platform.render_mac_launcher(written["Hydra Trader.app"])
    parsed = hydra_platform.parse_mac_launcher(script)
    assert parsed["target"] == canon["target"]
    assert parsed["workdir"] == canon["workdir"]
    assert "osascript" in script
    after = _after_plan(found, plan, "darwin")
    assert (
        hydra_platform.shortcut_problems(after, repo, desktop, host="darwin", required=[app]) == []
    )


def test_posix_program_files_round_trip(tmp_path):
    repo = _posix_repo(tmp_path, "favicon.png")
    canon = hydra_platform.canonical_desktop_shortcut(repo, "linux")
    desktop = tmp_path / "Desktop" / "Hydra Trader.desktop"
    entry = {
        "path": str(desktop),
        "target": canon["target"],
        "workdir": canon["workdir"],
        "icon": canon["icon"],
        "description": canon["description"],
    }
    hydra_platform.save_program(entry)
    loaded = hydra_platform.load_program(desktop)
    assert loaded["target"] == canon["target"]
    assert loaded["workdir"] == canon["workdir"]
    if os.name != "nt":
        assert desktop.stat().st_mode & 0o755 == 0o755
    app = tmp_path / "Applications" / "Hydra Trader.app"
    hydra_platform.save_program({**entry, "path": str(app)})
    bundle = hydra_platform.load_program(app)
    assert bundle["target"] == canon["target"]
    assert (app / "Contents" / "MacOS" / "Hydra Trader").is_file()
    assert (app / "Contents" / "Resources" / "favicon.png").read_bytes() == b"png"
    assert "local.hydra.trader" in (app / "Contents" / "Info.plist").read_text(encoding="utf-8")


def test_desktop_exec_round_trips_a_path_with_spaces():
    raw = "/home/a b/Hydra/start_all.sh"
    text = hydra_platform.render_desktop_entry(
        {
            "target": raw,
            "workdir": "/home/a b/Hydra",
            "icon": "/home/a b/Hydra/dashboard/public/favicon.png",
            "description": hydra_platform.DESKTOP_PROGRAM_DESCRIPTION,
        }
    )
    parsed = hydra_platform.parse_desktop_entry(text)
    assert parsed["target"] == raw
    assert parsed["workdir"] == "/home/a b/Hydra"
    assert "Terminal=true" in text
    assert text.endswith("\n")
    assert "\r" not in text


def test_menu_paths_follow_each_platform(tmp_path):
    home = tmp_path / "home"
    assert hydra_platform.menu_program_path("linux", home, {}).name == "hydra-trader.desktop"
    assert hydra_platform.menu_program_path("darwin", home, {}).name == "Hydra Trader.app"
    windows = hydra_platform.menu_program_path("windows", home, {"APPDATA": str(tmp_path / "roam")})
    assert windows.name == "Hydra Trader.lnk"
    assert "Start Menu" in str(windows)
    config = home / ".config"
    config.mkdir(parents=True)
    (config / "user-dirs.dirs").write_text(
        'XDG_DESKTOP_DIR="$HOME/Desk"\n',
        encoding="utf-8",
    )
    assert hydra_platform._xdg_desktop_dir(home) == home / "Desk"


def test_launchers_prefer_the_installed_venv():
    root = Path(__file__).resolve().parents[1]
    windows = (
        "start_hydra.bat",
        "start_demo.bat",
        "start_hydra_companion.bat",
        "start_heartbeat.bat",
    )
    for name in windows:
        text = (root / name).read_text(encoding="utf-8")
        assert r".venv\Scripts\python.exe" in text, name
    assert "start_hydra.bat" in (root / "start_all.bat").read_text(encoding="utf-8")
    shells = (
        "start_hydra.sh",
        "start_demo.sh",
        "start_hydra_companion.sh",
        "start_heartbeat.sh",
    )
    for name in shells:
        text = (root / name).read_text(encoding="utf-8")
        assert ".venv/bin/python" in text, name
    assert "start_hydra.sh" in (root / "start_all.sh").read_text(encoding="utf-8")


def test_shortcut_safety_escaping_and_empty_target_checks(tmp_path):
    # Unrelated "Hydra.lnk" pointing at another app or folder is not a Hydra launcher.
    assert (
        hydra_platform.is_hydra_launcher_shortcut(
            {"path": str(tmp_path / "Hydra.lnk"), "target": r"C:\Apps\HydraBrowser\browser.exe"},
            "windows",
        )
        is False
    )
    assert (
        hydra_platform.is_hydra_launcher_shortcut(
            {"path": str(tmp_path / "Hydra.lnk"), "target": r"C:\Users\me\Documents\Hydra"},
            "windows",
        )
        is False
    )

    # Desktop entry keeps TryExec unquoted and escapes $, `, and % in Exec.
    target = "/home/a$b`c%1/Hydra/start_all.sh"
    text = hydra_platform.render_desktop_entry(
        {"target": target, "workdir": "/home/a$b`c%1/Hydra", "icon": "/home/icon.png"}
    )
    assert f"TryExec={target}\n" in text
    assert r"\$" in text and r"\`" in text and "%%" in text
    parsed = hydra_platform.parse_desktop_entry(text)
    assert parsed["target"] == target

    # Newlines in desktop/mac launcher paths raise ValueError.
    with pytest.raises(ValueError):
        hydra_platform.render_desktop_entry({"target": "/tmp/a\nb/start_all.sh", "workdir": "/tmp"})
    with pytest.raises(ValueError):
        hydra_platform.render_mac_launcher({"target": "/tmp/a\nb/start_all.sh", "workdir": "/tmp"})

    # Empty target is flagged as outside this checkout rather than passing as cwd.
    repo = tmp_path / "repo"
    repo.mkdir()
    launcher = repo / "start_all.sh"
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    p = tmp_path / "hydra-trader.desktop"
    p.write_text("[Desktop Entry]\nName=Hydra Trader\n", encoding="utf-8")
    problems = hydra_platform.shortcut_problems(
        [{"path": str(p), "target": ""}],
        repo=repo,
        desktop=tmp_path,
        host="linux",
        required=[p],
    )
    assert any(
        "points at" in msg or "outside" in msg or "empty" in msg or "target" in msg
        for msg in problems
    ), problems


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
