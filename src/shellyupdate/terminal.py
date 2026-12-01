"""Find the user's default terminal emulator and build the command line that
runs a program in it. Standard library only, so it can be tested without Qt.

Linux has no single "default terminal" setting, so this follows the desktop
and then the distribution:
  1. CACHYOS_SHELLY_UPDATE_TERMINAL, an explicit override for this app
  2. KDE Plasma: System Settings > Default Applications > Terminal emulator
     (TerminalService / TerminalApplication in kdeglobals: the user's file,
     then the distribution's defaults in $XDG_CONFIG_DIRS, /etc/xdg)
  3. xdg-terminal-exec, the freedesktop default terminal launcher
     (GNOME 46+, Hyprland and others)
  4. the freedesktop xdg-terminals.list preference files, read directly when
     xdg-terminal-exec itself isn't installed
  5. $TERMINAL, the usual convention on tiling window managers
  6. x-terminal-emulator (Debian alternatives)
  7. the desktop's own terminal (Konsole on KDE, Ptyxis/Console/GNOME
     Terminal on GNOME, ...)
  8. the terminal the distribution installed: the installed applications in
     the TerminalEmulator category, the same lookup Plasma does when nothing
     is configured (e.g. CachyOS KDE without Konsole: its Alacritty)
  9. the first installed terminal from a known list
"""

import configparser
import os
import re
import shlex
import shutil
from pathlib import Path

OVERRIDE_VARIABLE = "CACHYOS_SHELLY_UPDATE_TERMINAL"

# How each terminal is told to run a command; anything else gets "-e"
EXECUTE_ARGUMENTS = {
    "kitty": [],
    "foot": [],
    "xdg-terminal-exec": [],
    "wezterm": ["start", "--"],
    "gnome-terminal": ["--"],
    "kgx": ["--"],
    "ptyxis": ["--"],
    "xfce4-terminal": ["-x"],
}
DEFAULT_EXECUTE_ARGUMENTS = ["-e"]

# The terminal each desktop ships, tried before any other installed one
DESKTOP_TERMINALS = {
    "KDE": ("konsole",),
    "GNOME": ("ptyxis", "kgx", "gnome-terminal"),
    "XFCE": ("xfce4-terminal",),
    "LXQT": ("qterminal",),
    "MATE": ("mate-terminal",),
    "X-CINNAMON": ("gnome-terminal",),
    "COSMIC": ("cosmic-term",),
}

# Used only when nothing else says which terminal is the default
FALLBACK_TERMINALS = (
    "konsole", "ghostty", "kitty", "alacritty", "foot", "wezterm",
    "ptyxis", "kgx", "gnome-terminal", "xfce4-terminal", "xterm",
)

# Exec field codes (%f, %U, ...) that don't apply when we add our own command
FIELD_CODE_PATTERN = re.compile(r"^%[fFuUdDnNickvm]$")


def currentDesktops() -> list[str]:
    return [name.upper() for name in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if name]


def configDirectories(configHome: Path) -> list[Path]:
    """The user's config dir, then the system ones ($XDG_CONFIG_DIRS)."""
    systemDirectories = os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg"
    return [configHome] + [Path(path) for path in systemDirectories.split(":") if path]


def applicationDirectories() -> list[Path]:
    """Where .desktop files live, the user's first."""
    dataHome = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    dataDirectories = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(path) / "applications" for path in [dataHome, *dataDirectories.split(":")] if path]


def readDesktopEntry(path: Path) -> configparser.SectionProxy | None:
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.optionxform = str  # type: ignore[assignment,method-assign]  # keys are case-sensitive
    try:
        config.read(path, encoding="utf-8")
        return config["Desktop Entry"]
    except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
        return None


def desktopEntryCommand(entry: configparser.SectionProxy) -> list[str] | None:
    """The program and fixed arguments of a desktop entry's Exec line."""
    if entry.get("Hidden", "").strip().lower() == "true":
        return None
    try:
        arguments = shlex.split(entry.get("Exec", ""))
    except ValueError:
        return None
    arguments = [argument for argument in arguments if not FIELD_CODE_PATTERN.match(argument)]
    return arguments or None


def desktopIdCommand(desktopId: str) -> list[str] | None:
    """The command of an application given by its desktop id (Foo.desktop)."""
    desktopId = desktopId.strip()
    if not desktopId:
        return None
    if not desktopId.endswith(".desktop"):
        desktopId += ".desktop"
    for directory in applicationDirectories():
        path = directory / desktopId
        if path.is_file():
            entry = readDesktopEntry(path)
            return desktopEntryCommand(entry) if entry is not None else None
    return None


def kdeTerminal(configHome: Path) -> list[str] | None:
    """The terminal picked in Plasma's settings, as an argument list. Plasma 6
    saves the application as TerminalService (a desktop id); older versions
    and hand edits use TerminalApplication (a command). The first kdeglobals
    that sets either one wins, as in KDE's own config cascade."""
    if "KDE" not in currentDesktops():
        return None
    for directory in configDirectories(configHome):
        config = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            config.read(directory / "kdeglobals", encoding="utf-8")
            service = config.get("General", "TerminalService", fallback="").strip()
            application = config.get("General", "TerminalApplication", fallback="").strip()
        except (configparser.Error, UnicodeDecodeError):
            continue
        if service:
            command = desktopIdCommand(service)
            if command:
                return command
        if application:
            try:
                return shlex.split(application) or None
            except ValueError:
                return None
    return None


def xdgTerminalsList(configHome: Path) -> list[list[str]]:
    """The preferred terminals from the xdg-terminal-exec spec's
    [<desktop>-]xdg-terminals.list files (one desktop id per line)."""
    fileNames = [f"{desktop.lower()}-xdg-terminals.list" for desktop in currentDesktops()]
    fileNames.append("xdg-terminals.list")
    commands = []
    for directory in configDirectories(configHome):
        for fileName in fileNames:
            try:
                lines = (directory / fileName).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for line in lines:
                line = line.strip()
                if not line or line.startswith(("#", "-", "/")):
                    continue
                command = desktopIdCommand(line.split(":")[0])
                if command:
                    commands.append(command)
    return commands


def installedTerminalApplications() -> list[list[str]]:
    """Installed applications in the TerminalEmulator category, highest
    InitialPreference first, then by desktop id (as Plasma's lookup does)."""
    found: dict[str, tuple[int, list[str]]] = {}
    for directory in applicationDirectories():
        try:
            paths = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in paths:
            if path.name in found:
                continue  # the user's entry shadows the system one
            entry = readDesktopEntry(path)
            if entry is None:
                continue
            found[path.name] = (0, [])
            categories = entry.get("Categories", "").split(";")
            command = desktopEntryCommand(entry)
            if "TerminalEmulator" not in categories or not command:
                continue
            try:
                preference = int(entry.get("InitialPreference", "0"))
            except ValueError:
                preference = 0
            found[path.name] = (preference, command)
    ranked = sorted(((-preference, desktopId, command)
                     for desktopId, (preference, command) in found.items() if command))
    return [command for _, _, command in ranked]


def withExecuteArguments(terminal: list[str], command: list[str]) -> list[str]:
    executableName = os.path.basename(terminal[0])
    return terminal + EXECUTE_ARGUMENTS.get(executableName, DEFAULT_EXECUTE_ARGUMENTS) + command


def defaultTerminal(configHome: Path) -> list[str] | None:
    """The user's default terminal as an argument list, or None if there is none."""
    candidates: list[list[str]] = []
    override = os.environ.get(OVERRIDE_VARIABLE, "").strip()
    if override:
        candidates.append(shlex.split(override))
    kdeChoice = kdeTerminal(configHome)
    if kdeChoice:
        candidates.append(kdeChoice)
    candidates.append(["xdg-terminal-exec"])
    candidates.extend(xdgTerminalsList(configHome))
    terminalVariable = os.environ.get("TERMINAL", "").strip()
    if terminalVariable:
        candidates.append(shlex.split(terminalVariable))
    candidates.append(["x-terminal-emulator"])
    for desktop in currentDesktops():
        candidates.extend([name] for name in DESKTOP_TERMINALS.get(desktop, ()))
    candidates.extend(installedTerminalApplications())
    candidates.extend([name] for name in FALLBACK_TERMINALS)

    for candidate in candidates:
        if candidate and shutil.which(candidate[0]):
            return candidate
    return None


def terminalCommand(command: list[str], configHome: Path) -> list[str] | None:
    """The command line that opens `command` in the default terminal."""
    terminal = defaultTerminal(configHome)
    return withExecuteArguments(terminal, command) if terminal else None
