"""Host platform and per-user secret paths. Stdlib only. No secret values.

Windows reaches ``kraken`` through WSL. Linux and macOS call ``kraken``
on PATH. An existing repo ``.env``, ``hydra_users.db``, or
``hydra_auth_state.json`` stays in the repo. A new install (that file
absent) uses the per-user runtime directory:

- Windows: ``%APPDATA%\\Hydra``
- Linux and macOS: ``$XDG_CONFIG_HOME/hydra`` or ``~/.config/hydra``

This module never reads secret file contents, never moves them, and
never prints key material. ``active_secret_path`` is what the launchers,
``hydra setup``, and agent start use: an override that already names a
file wins, and an override that names nothing does not hide a profile
that exists in the repo or the runtime directory. It does not create or
copy the file.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from typing import Mapping, MutableMapping, Optional


def _map_host(token: str) -> Optional[str]:
    name = (token or "").strip().lower()
    if name in ("win32", "windows", "cygwin"):
        return "windows"
    if name in ("darwin", "macos"):
        return "darwin"
    if name == "linux" or name.startswith("linux"):
        return "linux"
    return None


def host_name(sys_platform: Optional[str] = None) -> str:
    """``windows``, ``linux``, or ``darwin``.

    ``sys_platform`` is a ``sys.platform`` or ``platform.system()`` value.
    ``None`` reads this interpreter. No network and no operator guess.
    """
    if sys_platform is None:
        mapped = _map_host(sys.platform)
        if mapped:
            return mapped
        mapped = _map_host(platform.system())
        return mapped or "linux"
    return _map_host(sys_platform) or "linux"


def uses_wsl(host: Optional[str] = None) -> bool:
    """True only on Windows, where ``kraken`` is invoked through WSL."""
    return (host or host_name()) == "windows"


def launcher_name(host: Optional[str] = None) -> str:
    host = host or host_name()
    if host == "windows":
        return "start_hydra.bat"
    return "start_hydra.sh"


# The desktop program launches start_all (the LIVE watchdog: dashboard + agent).
DESKTOP_PROGRAM_DESCRIPTION = "HYDRA Trading Agent and Dashboard"
DESKTOP_SHORTCUT_DESCRIPTION = DESKTOP_PROGRAM_DESCRIPTION
WINDOWS_LAUNCHERS = (
    "start_all.bat",
    "start_hydra.bat",
    "start_demo.bat",
    "start_hydra_companion.bat",
    "start_dashboard.bat",
    "start_heartbeat.bat",
)
POSIX_LAUNCHERS = (
    "start_all.sh",
    "start_hydra.sh",
    "start_demo.sh",
    "start_hydra_companion.sh",
    "start_dashboard.sh",
    "start_heartbeat.sh",
)
# build_installer.bat used to emit this name. A shortcut to it is an old install.
_OLD_PACKAGED_NAMES = ("hydraagent.exe", "hydra.exe")
_EXACT_PROGRAM_NAMES = {"hydra trader", "hydra-trader"}
_MAC_BUNDLE_ID = "local.hydra.trader"
_MAC_EXECUTABLE = "Hydra Trader"
_MAC_INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Hydra Trader</string>
  <key>CFBundleDisplayName</key><string>Hydra Trader</string>
  <key>CFBundleIdentifier</key><string>local.hydra.trader</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>1</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Hydra Trader</string>
  <key>CFBundleIconFile</key><string>{{ICON}}</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""


def venv_python(repo: Path, host: Optional[str] = None) -> Path:
    """Interpreter `install.ps1` / `install.sh` creates. Launchers prefer it."""
    repo = Path(repo)
    if (host or host_name()) == "windows":
        return repo / ".venv" / "Scripts" / "python.exe"
    return repo / ".venv" / "bin" / "python"


def favicon_path(repo: Path, host: Optional[str] = None) -> Path:
    """Windows shortcuts use the .ico. Freedesktop and the Mac bundle use the PNG."""
    name = "favicon.ico" if (host or host_name()) == "windows" else "favicon.png"
    return Path(repo) / "dashboard" / "public" / name


def launchers_for(host: Optional[str] = None) -> tuple:
    if (host or host_name()) == "windows":
        return WINDOWS_LAUNCHERS
    return POSIX_LAUNCHERS


def desktop_program_name(host: Optional[str] = None) -> str:
    host = host or host_name()
    if host == "windows":
        return "Hydra Trader.lnk"
    if host == "darwin":
        return "Hydra Trader.app"
    return "Hydra Trader.desktop"


def program_kind(path) -> str:
    name = Path(str(path)).name.lower()
    if name.endswith(".lnk"):
        return "lnk"
    if name.endswith(".desktop"):
        return "desktop"
    if name.endswith(".app"):
        return "app"
    if name.endswith(".command"):
        return "command"
    return ""


def menu_program_path(
    host: Optional[str] = None,
    home: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Path:
    """Per-user application entry: Start Menu, XDG applications, or ~/Applications."""
    host = host or host_name()
    env = os.environ if environ is None else environ
    home_path = Path(home) if home is not None else Path.home()
    if host == "windows":
        base = (env.get("APPDATA") or "").strip() or str(home_path / "AppData" / "Roaming")
        return (
            Path(base)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / desktop_program_name(host)
        )
    if host == "darwin":
        return home_path / "Applications" / desktop_program_name(host)
    data = (env.get("XDG_DATA_HOME") or "").strip()
    root = Path(data) if data else home_path / ".local" / "share"
    return root / "applications" / "hydra-trader.desktop"


def desktop_dir(
    host: Optional[str] = None,
    home: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[Path]:
    """The desktop folder when it exists. A headless machine has none, and that is not an error."""
    host = host or host_name()
    env = os.environ if environ is None else environ
    home_path = Path(home) if home is not None else Path.home()
    if host != "windows":
        override = (env.get("XDG_DESKTOP_DIR") or "").strip()
        if override:
            candidate = Path(os.path.expandvars(override))
        else:
            candidate = _xdg_desktop_dir(home_path)
        return candidate if candidate.is_dir() else None
    return None


def _xdg_desktop_dir(home: Path) -> Path:
    config = home / ".config" / "user-dirs.dirs"
    if config.is_file():
        try:
            lines = config.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        for line in lines:
            if not line.startswith("XDG_DESKTOP_DIR="):
                continue
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            value = value.replace("${HOME}", str(home)).replace("$HOME", str(home))
            return Path(value)
    return home / "Desktop"


def canonical_desktop_shortcut(repo: Path, host: Optional[str] = None) -> dict:
    """The desktop program an install writes. The target is this checkout's start_all."""
    host = host or host_name()
    repo = Path(repo).resolve()
    launcher = "start_all.bat" if host == "windows" else "start_all.sh"
    icon = str(favicon_path(repo, host).resolve())
    if host == "windows":
        icon += ",0"
    return {
        "name": desktop_program_name(host),
        "target": str((repo / launcher).resolve()),
        "workdir": str(repo),
        "icon": icon,
        "description": DESKTOP_PROGRAM_DESCRIPTION,
    }


def _norm_path(text: str) -> str:
    raw = (text or "").strip().strip('"')
    if not raw:
        return ""
    return os.path.normcase(os.path.normpath(raw))


def shortcut_identity(path) -> str:
    """Identity of a shortcut path. Does not follow a symlink, so a desktop alias stays itself."""
    return os.path.normcase(os.path.abspath(str(path)))


def _icon_file(icon: str) -> str:
    raw = (icon or "").strip().strip('"')
    file_part, sep, index = raw.rpartition(",")
    if sep and index.strip().isdigit():
        raw = file_part.strip()
    return _norm_path(raw)


def _under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except ValueError:
        return False
    return True


def is_hydra_mac_app(path) -> bool:
    """True only when a `.app` bundle carries Hydra's bundle ID or launcher header."""
    bundle = Path(path)
    if bundle.suffix.lower() != ".app" or not bundle.is_dir():
        return False
    plist = bundle / "Contents" / "Info.plist"
    try:
        if plist.is_file() and _MAC_BUNDLE_ID in plist.read_text(encoding="utf-8", errors="ignore"):
            return True
    except OSError:
        pass
    script = bundle / "Contents" / "MacOS" / _MAC_EXECUTABLE
    try:
        if script.is_file() and "# hydra-target:" in script.read_text(
            encoding="utf-8", errors="ignore"
        ):
            return True
    except OSError:
        pass
    return False


def is_hydra_launcher_shortcut(entry: Mapping, host: Optional[str] = None) -> bool:
    """True for a Hydra program shortcut, not an unrelated app or document named Hydra."""
    host = host or host_name()
    path_cls = PureWindowsPath if host == "windows" else Path
    raw_path = str(entry.get("path") or "")
    name = path_cls(str(entry.get("name") or path_cls(raw_path).name)).stem.lower()
    target = str(entry.get("target") or "").strip()
    workdir = str(entry.get("workdir") or "").strip()
    target_name = path_cls(target).name.lower() if target else ""
    known = {item.lower() for item in launchers_for(host)}
    packaged = set(_OLD_PACKAGED_NAMES)
    blob = f"{target} {workdir}".lower()
    if raw_path.lower().endswith(".app") and Path(raw_path).is_dir():
        if not is_hydra_mac_app(raw_path):
            return False
    if target_name in known and ("hydra" in blob or "hydra" in name):
        return True
    if target_name in packaged and "hydra" in name:
        return True
    if name in _EXACT_PROGRAM_NAMES and (
        not target or target_name in known or target_name in packaged or "hydra" in blob
    ):
        return True
    return False


def _program_entry(path: str, canon: Mapping) -> dict:
    return {
        "path": path,
        "target": canon["target"],
        "workdir": canon["workdir"],
        "icon": canon["icon"],
        "description": canon["description"],
    }


def plan_shortcut_refresh(
    found: list,
    repo: Path,
    desktop: Optional[Path],
    host: Optional[str] = None,
    also: Optional[list] = None,
) -> dict:
    """Programs to write and old ones to remove. Does not touch the disk.

    The desktop program is written over when a desktop folder exists. ``also``
    holds the menu entry (Start Menu, XDG applications, or ~/Applications),
    which is written the same way. Any other Hydra shortcut on the desktop is
    removed. A menu, Startup, or autostart shortcut whose launcher still
    exists in this repo is pointed here and given this favicon. Anything else
    that launches Hydra is removed. Source trees are not.
    """
    host = host or host_name()
    repo = Path(repo).resolve()
    canon = canonical_desktop_shortcut(repo, host)
    known = {item.lower() for item in launchers_for(host)}
    writes: list[dict] = []
    planned: set[str] = set()
    desktop_dir = Path(desktop).resolve() if desktop is not None else None
    if desktop_dir is not None:
        desktop_path = str((desktop_dir / canon["name"]))
        writes.append(_program_entry(desktop_path, canon))
        planned.add(shortcut_identity(desktop_path))
    for extra in also or []:
        extra_path = str(extra)
        ident = shortcut_identity(extra_path)
        if ident in planned:
            continue
        writes.append(_program_entry(extra_path, canon))
        planned.add(ident)
    removes: list[str] = []
    for entry in found:
        if not is_hydra_launcher_shortcut(entry, host):
            continue
        path = str(entry.get("path") or "")
        if shortcut_identity(path) in planned:
            continue
        launcher = Path(str(entry.get("target") or "")).name
        on_desktop = desktop_dir is not None and shortcut_identity(
            Path(path).parent
        ) == shortcut_identity(desktop_dir)
        if on_desktop or launcher.lower() not in known or not (repo / launcher).is_file():
            removes.append(str(Path(path)))
            continue
        writes.append(
            {
                "path": str(Path(path)),
                "target": str((repo / launcher).resolve()),
                "workdir": str(repo),
                "icon": canon["icon"],
                "description": canon["description"],
            }
        )
    return {"write": writes, "remove": removes}


def shortcut_problems(
    found: list,
    repo: Path,
    desktop: Optional[Path],
    host: Optional[str] = None,
    required: Optional[list] = None,
) -> list[str]:
    """Empty when every Hydra shortcut belongs to this install and the required ones match."""
    host = host or host_name()
    repo = Path(repo).resolve()
    canon = canonical_desktop_shortcut(repo, host)
    problems: list[str] = []
    icon_path = Path(_icon_file(canon["icon"]))
    if not icon_path.is_file():
        problems.append(f"favicon missing: {icon_path}")
    desktop_dir = Path(desktop).resolve() if desktop is not None else None
    canon_ident = shortcut_identity(desktop_dir / canon["name"]) if desktop_dir is not None else ""
    match = None
    for entry in found:
        if not is_hydra_launcher_shortcut(entry, host):
            continue
        path = Path(str(entry.get("path") or ""))
        if canon_ident and shortcut_identity(path) == canon_ident:
            match = entry
            continue
        raw_target = str(entry.get("target") or "").strip()
        target = Path(raw_target) if raw_target else None
        if target is None or not _under(target, repo):
            problems.append(
                f"old shortcut still points outside this install: {path} -> {raw_target}"
            )
        elif not _same_file(_icon_file(str(entry.get("icon") or "")), _icon_file(canon["icon"])):
            problems.append(f"shortcut icon is not this install's favicon: {path}")
        if desktop_dir is not None and shortcut_identity(path.parent) == shortcut_identity(
            desktop_dir
        ):
            problems.append(f"extra desktop shortcut: {path.name}")
    if desktop_dir is not None and match is None:
        problems.append(f"desktop shortcut missing: {desktop_dir / canon['name']}")
    elif match is not None and not _shortcut_matches(match, canon):
        problems.append(
            "desktop shortcut does not match this install "
            f"(target {match.get('target')}, icon {match.get('icon')})"
        )
    by_ident = {shortcut_identity(entry.get("path")): entry for entry in found}
    for extra in required or []:
        entry = by_ident.get(shortcut_identity(extra))
        label = Path(str(extra)).name
        if entry is None:
            problems.append(f"program shortcut missing: {extra}")
        elif not _shortcut_matches(entry, canon):
            problems.append(
                f"program shortcut does not match this install: {label} "
                f"(target {entry.get('target')})"
            )
    return problems


def _same_file(left: str, right: str) -> bool:
    if _norm_path(left) == _norm_path(right):
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _shortcut_matches(entry: Mapping, expected: Mapping) -> bool:
    return (
        _same_file(str(entry.get("target") or ""), str(expected["target"]))
        and _same_file(str(entry.get("workdir") or ""), str(expected["workdir"]))
        and _same_file(_icon_file(str(entry.get("icon") or "")), _icon_file(str(expected["icon"])))
    )


def _reject_newlines(value: str, label: str) -> str:
    if any(ch in value for ch in "\n\r"):
        raise ValueError(f"{label} contains a newline")
    return value


def _desktop_exec(path: str) -> str:
    _reject_newlines(path, "desktop entry path")
    escaped_pct = path.replace("%", "%%")
    if escaped_pct and all(ch not in escaped_pct for ch in ' \t"\\$`'):
        return escaped_pct
    quoted = (
        escaped_pct.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return '"' + quoted + '"'


def _unescape_exec(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = (
            text[1:-1]
            .replace("\\`", "`")
            .replace("\\$", "$")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )
    return text.replace("%%", "%")


def render_desktop_entry(entry: Mapping) -> str:
    """Freedesktop desktop entry. Terminal=true because start_all is a console watchdog."""
    target = _reject_newlines(str(entry["target"]), "desktop entry target")
    workdir = _reject_newlines(str(entry["workdir"]), "desktop entry workdir")
    icon = _reject_newlines(_icon_file(str(entry.get("icon") or "")), "desktop entry icon")
    comment = (
        str(entry.get("description") or DESKTOP_PROGRAM_DESCRIPTION)
        .replace("\r", " ")
        .replace("\n", " ")
    )
    lines = [
        "[Desktop Entry]",
        "Version=1.0",
        "Type=Application",
        "Name=Hydra Trader",
        f"Comment={comment}",
        f"Exec={_desktop_exec(target)}",
        f"TryExec={target}",
        f"Path={workdir}",
        f"Icon={icon}",
        "Terminal=true",
        "Categories=Office;Finance;",
        "StartupNotify=false",
        "",
    ]
    return "\n".join(lines)


def parse_desktop_entry(text: str) -> dict:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or line.startswith("["):
            continue
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return {
        "name": fields.get("Name", ""),
        "target": _unescape_exec(fields.get("Exec", "")),
        "workdir": fields.get("Path", ""),
        "icon": fields.get("Icon", ""),
        "description": fields.get("Comment", ""),
    }


def render_mac_launcher(entry: Mapping) -> str:
    """Double-click opens Terminal. A shell that already has a tty execs start_all directly."""
    target = _reject_newlines(str(entry["target"]), "mac launcher target")
    workdir = _reject_newlines(str(entry["workdir"]), "mac launcher workdir")
    icon = _reject_newlines(_icon_file(str(entry.get("icon") or "")), "mac launcher icon")
    quoted_target = shlex.quote(target)
    quoted_workdir = shlex.quote(workdir)
    return (
        "#!/bin/bash\n"
        f"# hydra-target: {target}\n"
        f"# hydra-workdir: {workdir}\n"
        f"# hydra-icon: {icon}\n"
        "set -e\n"
        f"cd {quoted_workdir}\n"
        "if [ -t 1 ]; then\n"
        f"  exec {quoted_target}\n"
        "fi\n"
        "if command -v osascript >/dev/null 2>&1; then\n"
        f"  osascript - \"$PWD\" {quoted_target} <<'APPLESCRIPT'\n"
        "on run argv\n"
        "  set workdir to item 1 of argv\n"
        "  set target to item 2 of argv\n"
        '  tell application "Terminal"\n'
        '    do script "cd " & quoted form of workdir & " && exec " & quoted form of target\n'
        "    activate\n"
        "  end tell\n"
        "end run\n"
        "APPLESCRIPT\n"
        "  exit 0\n"
        "fi\n"
        f"exec {quoted_target}\n"
    )


def parse_mac_launcher(text: str) -> dict:
    fields = {"target": "", "workdir": "", "icon": "", "description": DESKTOP_PROGRAM_DESCRIPTION}
    for line in text.splitlines():
        if line.startswith("# hydra-target: "):
            fields["target"] = line.split(": ", 1)[1].strip()
        elif line.startswith("# hydra-workdir: "):
            fields["workdir"] = line.split(": ", 1)[1].strip()
        elif line.startswith("# hydra-icon: "):
            fields["icon"] = line.split(": ", 1)[1].strip()
    return fields


def _try_mac_icns(png: Path, dest: Path) -> None:
    """Best-effort icon on macOS. Other hosts keep the PNG copy."""
    if sys.platform != "darwin":
        return
    if shutil.which("sips") is None or shutil.which("iconutil") is None:
        return
    iconset = dest.with_suffix(".iconset")
    try:
        iconset.mkdir(parents=True, exist_ok=True)
        sizes = (16, 32, 64, 128, 256, 512)
        for size in sizes:
            out = iconset / f"icon_{size}x{size}.png"
            subprocess.run(
                ["sips", "-z", str(size), str(size), str(png), "--out", str(out)],
                check=True,
                capture_output=True,
                timeout=30,
            )
            if size <= 256:
                subprocess.run(
                    [
                        "sips",
                        "-z",
                        str(size * 2),
                        str(size * 2),
                        str(png),
                        "--out",
                        str(iconset / f"icon_{size}x{size}@2x.png"),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(dest)],
            check=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return
    finally:
        if iconset.is_dir():
            shutil.rmtree(iconset, ignore_errors=True)


def _is_linux_desktop_launcher(path: Path) -> bool:
    if path.parent.name.lower() == "desktop":
        return True
    desk = desktop_dir("linux")
    if desk is not None and shortcut_identity(path.parent) == shortcut_identity(desk):
        return True
    return False


def _trust_desktop_launcher(path: Path) -> None:
    """GNOME will not launch a new desktop file until this metadata bit is set.

    The applications-directory entry does not need it. ``gio`` is absent on
    macOS, Windows, and a headless install; a failure leaves the file in place.
    """
    if not _is_linux_desktop_launcher(path):
        return
    gio = shutil.which("gio")
    if not gio:
        return
    try:
        subprocess.run(
            [gio, "set", str(path), "metadata::trusted", "true"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return


def save_program(entry: Mapping) -> None:
    """Write a .desktop file or a macOS .app. Windows .lnk files are written elsewhere."""
    path = Path(str(entry["path"]))
    kind = program_kind(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "desktop":
        path.write_text(render_desktop_entry(entry), encoding="utf-8", newline="\n")
        path.chmod(0o755 if _is_linux_desktop_launcher(path) else 0o644)
        _trust_desktop_launcher(path)
        return
    if kind == "app":
        macos = path / "Contents" / "MacOS"
        resources = path / "Contents" / "Resources"
        macos.mkdir(parents=True, exist_ok=True)
        resources.mkdir(parents=True, exist_ok=True)
        script = macos / _MAC_EXECUTABLE
        script.write_text(render_mac_launcher(entry), encoding="utf-8", newline="\n")
        script.chmod(0o755)
        icon = Path(_icon_file(str(entry.get("icon") or "")))
        icon_key = "favicon.png"
        if icon.is_file():
            copied = resources / "favicon.png"
            shutil.copyfile(icon, copied)
            icns = resources / "favicon.icns"
            _try_mac_icns(copied, icns)
            if icns.is_file():
                icon_key = "favicon"
        (path / "Contents" / "Info.plist").write_text(
            _MAC_INFO_PLIST.replace("{{ICON}}", icon_key),
            encoding="utf-8",
            newline="\n",
        )
        return
    raise ValueError(f"cannot save program file {path}")


def load_program(path) -> dict:
    """Read a .desktop file, a .command script, or a Hydra .app back into a shortcut entry."""
    target = Path(path)
    kind = program_kind(target)
    if kind == "desktop":
        parsed = parse_desktop_entry(target.read_text(encoding="utf-8"))
    elif kind == "app":
        script = target / "Contents" / "MacOS" / _MAC_EXECUTABLE
        parsed = parse_mac_launcher(script.read_text(encoding="utf-8"))
    elif kind == "command":
        parsed = parse_mac_launcher(target.read_text(encoding="utf-8", errors="replace"))
        if not parsed.get("target"):
            parsed["target"] = str(target)
    else:
        raise ValueError(f"cannot load program file {target}")
    return {
        "path": str(target),
        "name": target.name,
        "target": parsed.get("target", ""),
        "workdir": parsed.get("workdir", ""),
        "icon": parsed.get("icon", ""),
        "description": parsed.get("description", ""),
    }


def platform_fact(host: Optional[str] = None) -> dict:
    """Boot fact for logs and the dashboard state. No secrets."""
    host = host or host_name()
    return {"host": host, "launcher": launcher_name(host)}


def platform_boot_line(host: Optional[str] = None) -> str:
    fact = platform_fact(host)
    return f"  [PLATFORM] {fact['host']} — launcher {fact['launcher']}"


def repo_root() -> Path:
    return Path(__file__).resolve().parent


def runtime_dir(
    host: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """Per-user config directory outside the repo. Does not create it."""
    env = os.environ if environ is None else environ
    host = host or host_name()
    home_path = Path(home) if home is not None else Path.home()
    if host == "windows":
        base = (env.get("APPDATA") or "").strip()
        if not base:
            base = str(home_path / "AppData" / "Roaming")
        return Path(base) / "Hydra"
    xdg = (env.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg) / "hydra"
    return home_path / ".config" / "hydra"


def _root(repo: Optional[Path]) -> Path:
    return Path(repo) if repo is not None else repo_root()


def _override(env: Mapping[str, str], key: str) -> str:
    return (env.get(key) or "").strip()


def resolve_env_file(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    """Active ``.env`` path. Repo file wins when it exists. Else runtime."""
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_ENV_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / ".env"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / ".env"


def resolve_auth_db(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_AUTH_DB_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / "hydra_users.db"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / "hydra_users.db"


def resolve_auth_state(
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    env = os.environ if environ is None else environ
    override = _override(env, "HYDRA_AUTH_STATE_PATH")
    if override:
        return Path(override)
    candidate = _root(repo) / "hydra_auth_state.json"
    if candidate.is_file():
        return candidate
    return runtime_dir(host=host, environ=env, home=home) / "hydra_auth_state.json"


def active_secret_path(
    kind: str,
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    """Profile path for a launcher, setup, or agent start. Creates nothing.

    ``kind`` is ``env``, ``db``, or ``state``. An override wins when that
    file already exists. An override that names a missing file does not
    hide a profile in the repo or, if the repo has none, the runtime
    directory. When no profile file exists yet, a set override is kept so
    the first use can create it there; otherwise the path is the repo file
    when present and the runtime file when it is not.
    """
    specs = {
        "env": ("HYDRA_ENV_PATH", resolve_env_file),
        "db": ("HYDRA_AUTH_DB_PATH", resolve_auth_db),
        "state": ("HYDRA_AUTH_STATE_PATH", resolve_auth_state),
    }
    try:
        key, resolver = specs[kind]
    except KeyError as exc:
        raise ValueError(f"unknown secret kind {kind!r}") from exc
    env = os.environ if environ is None else environ
    current = _override(env, key)
    stripped = {name: value for name, value in env.items() if name != key}
    natural = resolver(repo=repo, environ=stripped, host=host, home=home)
    if not current:
        return natural
    chosen = Path(current)
    if chosen.is_file() or not natural.is_file():
        return chosen
    return natural


def ensure_secret_parent(path: Path) -> None:
    """Create the parent of a profile file that is about to be written.

    Does not create or replace the file. An existing directory is left
    as it is.
    """
    parent = Path(path).expanduser().parent
    if not parent or parent == Path("."):
        return
    parent.mkdir(parents=True, exist_ok=True)


def apply_runtime_secret_env(
    environ: Optional[MutableMapping[str, str]] = None,
    repo: Optional[Path] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> None:
    """Point the three path vars at the active profile files.

    A variable that already names an existing file is kept. A variable
    that names a missing file is replaced when a profile exists, so a
    stale path cannot make the next start look like a new install. Does
    not read file contents and does not create directories or files.
    """
    env = os.environ if environ is None else environ
    for key, kind in (
        ("HYDRA_ENV_PATH", "env"),
        ("HYDRA_AUTH_DB_PATH", "db"),
        ("HYDRA_AUTH_STATE_PATH", "state"),
    ):
        path = active_secret_path(kind, repo=repo, environ=env, host=host, home=home)
        if _override(env, key) != str(path):
            env[key] = str(path)


# Exchange and AI credentials. A name already set in the process environment
# before `.env` is read is an explicit override. A value that arrived only
# from `.env` is not: the key saved from Settings is the one the operator
# rotated, and it has to be the one Kraken sees.
CREDENTIAL_ENV = (
    "KRAKEN_API_KEY",
    "KRAKEN_API_SECRET",
    "KRAKEN_SECRET",
    "COINBASE_API_KEY",
    "COINBASE_API_SECRET",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "OPENAI_API_KEY",
)


def load_dotenv_file(
    path: Optional[Path] = None,
    *,
    honor_no_dotenv: bool = False,
    environ: Optional[MutableMapping[str, str]] = None,
) -> None:
    """Load KEY=VALUE lines into the environment. Never logs values.

    Blank values and comments are skipped. A matching pair of quotes is
    stripped. An escaped newline in a quoted value becomes a real newline
    so a one-line PEM round-trips. Existing variables win. ``honor_no_dotenv`` is the
    companion gate (``HYDRA_NO_DOTENV=1``); the agent loader leaves it
    false so a test that only blocks the companion reload still sees the
    agent load.
    """
    env = os.environ if environ is None else environ
    if honor_no_dotenv and env.get("HYDRA_NO_DOTENV") == "1":
        return
    target = Path(path) if path is not None else resolve_env_file(environ=env)
    if not target.is_file():
        return
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if "\\n" in value:
            value = value.replace("\\n", "\n")
        key = key.strip()
        if value and key and key not in env:
            env[key] = value


# ─── Agent state-directory lock (advisory) ─────────────────────────────
#
# Live and paper agents in one checkout share a state directory: live
# writes the snapshot and journal in the repo root, paper (and demo, which
# persists nothing) under PAPER_STATE_DIR_NAME. Two writers on one
# directory break the one-resting-order-per-pair rule and the fill
# true-up. `hydra_agent.main` records itself in AGENT_LOCK_NAME there, and
# the dashboard's Settings launcher refuses to start a second agent on a
# held directory (H1, v2.36.0). The agent itself never refuses to boot on
# a lock: a wrong liveness answer must not keep the production watchdog
# down. v2.36's per-profile lock replaces this file.

AGENT_LOCK_NAME = "hydra_agent.lock"
PAPER_STATE_DIR_NAME = ".hydra-paper"
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_INVALID_PARAMETER = 87


# ─── Profiles (opt-in, v2.36.0) ───────────────────────────────────
#
# `hydra run --profile <account>/<mode>` points an agent at
# HYDRA_HOME/profiles/<account>/<mode>/ through HYDRA_STATE_DIR. The override
# applies only to the mode named in HYDRA_STATE_MODE, so a child process that
# inherits the environment in another mode never writes into it. Unset (the
# production launchers), every path is the legacy repo layout.

PROFILE_MODES = ("demo", "paper", "live")


def hydra_home(environ: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    env = os.environ if environ is None else environ
    value = _override(env, "HYDRA_HOME")
    return Path(value) if value else None


def profile_dir(account: str, mode: str, home: Path) -> Path:
    """HYDRA_HOME/profiles/<account>/<mode>. The caller validates both."""
    return Path(home) / "profiles" / account / mode


def state_dir_override(mode: str, environ: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """HYDRA_STATE_DIR when HYDRA_STATE_MODE names ``mode``, else None."""
    env = os.environ if environ is None else environ
    target = _override(env, "HYDRA_STATE_DIR")
    if target and _override(env, "HYDRA_STATE_MODE") == mode:
        return Path(target)
    return None


LEGACY_LIVE_FILES = ("hydra_session_snapshot.json", "hydra_order_journal.json")


def stranded_live_state(profile: Path, repo: Optional[Path] = None) -> list:
    """Legacy live files a NEW live profile would start without.

    Non-empty when ``profile`` has no snapshot yet and the repo root still
    holds live state: starting there would run flat on an account that may
    hold coins, with the breaker peak and the journal left behind.
    """
    if (Path(profile) / "hydra_session_snapshot.json").exists():
        return []
    if moved_state_target("live", repo=repo) is not None:
        return []
    root = _root(repo)
    return [name for name in LEGACY_LIVE_FILES if (root / name).exists()]


def agent_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """State directory a ``live`` or ``paper`` agent in THIS process writes.

    HYDRA_STATE_DIR when it names that mode, else the legacy layout. None
    for demo.
    """
    if mode in ("live", "paper"):
        override = state_dir_override(mode)
        if override is not None:
            return override
    return legacy_state_dir(mode, repo=repo)


STATE_MOVED_NAME = "hydra_state_moved.json"


def repo_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """Where ``mode``'s state sat in the repo layout (live: root, paper: .hydra-paper)."""
    root = _root(repo)
    if mode == "live":
        return root
    if mode == "paper":
        return root / PAPER_STATE_DIR_NAME
    return None


def moved_state_target(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """The profile `hydra migrate` moved ``mode``'s repo state to, or None.

    `hydra migrate` leaves STATE_MOVED_NAME where the state used to be, so a
    launcher still using the repo layout (start_hydra's watchdog) follows the
    state instead of starting flat beside an empty directory. A marker whose
    target is gone is ignored.
    """
    # Tests and the live harness build agents on the repo layout; following
    # an operator's marker would point them at real live state.
    if os.environ.get("HYDRA_IGNORE_STATE_MARKER") == "1":
        return None
    old = repo_state_dir(mode, repo=repo)
    if old is None:
        return None
    try:
        body = json.loads((old / STATE_MOVED_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or body.get("mode") != mode:
        return None
    target = body.get("to")
    if not isinstance(target, str) or not target:
        return None
    path = Path(target)
    return path if path.is_dir() else None


def legacy_state_dir(mode: str, repo: Optional[Path] = None) -> Optional[Path]:
    """The repo-layout state directory for ``mode``, ignoring HYDRA_STATE_DIR.

    Follows a `hydra migrate` marker when one is present.
    """
    moved = moved_state_target(mode, repo=repo)
    if moved is not None:
        return moved
    return repo_state_dir(mode, repo=repo)


def agent_lock_path(
    mode: str, repo: Optional[Path] = None, state_dir: Optional[Path] = None
) -> Optional[Path]:
    if state_dir is None:
        state_dir = agent_state_dir(mode, repo=repo)
    return None if state_dir is None else Path(state_dir) / AGENT_LOCK_NAME


def pid_alive(pid) -> bool:
    """True when ``pid`` names a running process. True when unsure.

    Never calls ``os.kill`` on Windows, where any signal other than the
    console events terminates the target.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if host_name() == "windows":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() != _WIN_ERROR_INVALID_PARAMETER
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == _WIN_STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # PermissionError: the process exists under another user.
        return True
    return True


def read_agent_lock(path: Optional[Path]) -> Optional[dict]:
    """The lock's JSON body, or None when absent or unreadable."""
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def agent_lock_holder(
    mode: str, repo: Optional[Path] = None, state_dir: Optional[Path] = None
) -> Optional[dict]:
    """The lock body when another live process holds ``mode``'s directory.

    A lock from this host whose PID is gone is stale and reads as free.
    A lock written on another host cannot be checked and reads as held.
    """
    body = read_agent_lock(agent_lock_path(mode, repo=repo, state_dir=state_dir))
    if not body:
        return None
    pid = body.get("pid")
    if pid == os.getpid():
        return None
    if body.get("host") == socket.gethostname() and not pid_alive(pid):
        return None
    return body


def write_agent_lock(
    mode: str,
    info: Optional[Mapping[str, object]] = None,
    repo: Optional[Path] = None,
) -> Optional[Path]:
    """Record this process in ``mode``'s lock. Returns the path, or None."""
    path = agent_lock_path(mode, repo=repo)
    if path is None:
        return None
    body = {"pid": os.getpid(), "host": socket.gethostname(), "mode": mode}
    body["started_at"] = time.time()
    if info:
        body.update({k: v for k, v in info.items() if k not in body})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return None
    return path


def release_agent_lock(mode: str, repo: Optional[Path] = None) -> None:
    """Remove ``mode``'s lock only when this process wrote it."""
    path = agent_lock_path(mode, repo=repo)
    body = read_agent_lock(path)
    if not body or body.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


def export_lines(
    style: str,
    repo: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    host: Optional[str] = None,
    home: Optional[Path] = None,
) -> str:
    """Shell assignments for the three paths. Paths only, never values."""
    env = os.environ if environ is None else environ
    specs = (
        ("HYDRA_ENV_PATH", active_secret_path("env", repo=repo, environ=env, host=host, home=home)),
        (
            "HYDRA_AUTH_DB_PATH",
            active_secret_path("db", repo=repo, environ=env, host=host, home=home),
        ),
        (
            "HYDRA_AUTH_STATE_PATH",
            active_secret_path("state", repo=repo, environ=env, host=host, home=home),
        ),
    )
    lines = []
    for key, path in specs:
        text = str(path)
        if "\n" in text or "\r" in text:
            continue
        if style == "sh":
            lines.append(f"export {key}={shlex.quote(text)}")
            continue
        if any(ch in text for ch in '%"&|<>^'):
            continue
        lines.append(f"{key}={text}")
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hydra_platform",
        description="Print Hydra secret-path assignments. Never prints values.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--export-sh", action="store_true", help="bash export lines for the three paths"
    )
    group.add_argument(
        "--export-cmd", action="store_true", help="cmd KEY=VALUE lines for the three paths"
    )
    args = parser.parse_args(argv)
    sys.stdout.write(export_lines("sh" if args.export_sh else "cmd"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
