"""Shared by the CLI and the tray: paths, update sources, state files and texts.

Standard library only, and cheap to import: the timer runs the CLI often.
"""

import contextlib
import os
import re
from collections.abc import Iterable
from pathlib import Path

APP_NAME = "cachyos-shelly-update"
DISPLAY_NAME = "CachyOS-Shelly-Update"

HOME_DIR = Path.home()
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME_DIR / ".local/state") / APP_NAME
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or HOME_DIR / ".config")
RUN_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
CONFIG_FILE = CONFIG_HOME / APP_NAME / f"{APP_NAME}.conf"
ARCH_UPDATE_CONFIG_FILE = CONFIG_HOME / "arch-update" / "arch-update.conf"
LOCK_FILE = RUN_DIR / f"{APP_NAME}.lock"

# (key, title) of every update source, in display order. The key names the
# state file (updates_<key>) and the --no-<key> option.
SOURCES = (
    ("repo", "Packages"),
    ("aur", "AUR"),
    ("flatpak", "Flatpak"),
    ("appimage", "AppImage"),
    ("appman", "AppMan"),
)
SOURCE_KEYS = tuple(key for key, _ in SOURCES)
SHELLY_SOURCE_KEYS = ("repo", "aur", "flatpak", "appimage")
# The sources picked in the installer (one key per line), in the install
# prefix. Missing (e.g. running from the repository) means all of them.
PICKED_SOURCES_FILE_NAME = "sources"

# --skip-recent (the timer): skip the check when the last complete one is
# younger than this. The tray checks as soon as it starts, and the timer's
# first run after login (OnStartupSec plus RandomizedDelaySec, up to 7 min)
# would otherwise repeat that check minutes later.
RECENT_CHECK_SECONDS = 10 * 60

# Cleanup after the update, through Shelly ("shelly purify"): pacman's cache
# keeps this many versions of each package. Shelly 3.2.0 added --aur-cache
# and --disable-cache-clean, which the cleanup needs.
CACHE_VERSIONS_KEPT = 1
SHELLY_CLEANUP_VERSION = (3, 2, 0)
SHELLY_VERSION_PATTERN = re.compile(r"(\d+)\.(\d+)\.(\d+)")

ICON_STYLES = ("blue", "light", "dark")
DEFAULT_ICON_STYLE = "blue"
TRAY_ICON_STYLE_PATTERN = re.compile(r"^\s*TrayIconStyle\s*=\s*(\S*)\s*$")
COLORBLIND_MODE_PATTERN = re.compile(r"^\s*ColorblindMode\s*$")
SHOW_TRAY_WHEN_RELEVANT_PATTERN = re.compile(r"^\s*ShowTrayWhenRelevant\s*$")


def stateFile(name: str) -> Path:
    return STATE_DIR / name


def readPickedSources(prefix: str) -> set[str] | None:
    """The sources picked in the installer, or None when there is no choice
    saved (all sources). Unknown keys are ignored."""
    try:
        lines = (Path(prefix) / PICKED_SOURCES_FILE_NAME).read_text().split()
    except OSError:
        return None
    return {key for key in lines if key in SOURCE_KEYS}


def parseShellyVersion(text: str) -> tuple[int, int, int] | None:
    """(3, 4, 1) from "shelly --version" output such as "3.4.1"."""
    versionMatch = SHELLY_VERSION_PATTERN.search(text)
    if versionMatch is None:
        return None
    major, minor, patch = (int(part) for part in versionMatch.groups())
    return major, minor, patch


def readLines(name: str) -> list[str]:
    """Non-empty lines of a state file ([] if it doesn't exist)."""
    try:
        return [line for line in stateFile(name).read_text().splitlines() if line.strip()]
    except OSError:
        return []


def writeStateFile(name: str, content: str) -> None:
    """Replace a state file atomically, so the tray never reads half of one."""
    target = stateFile(name)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(content)
    temporary.replace(target)


def openLockFile(path: Path) -> int:
    """A descriptor for an flock()-based lock file. Only the descriptor is
    needed (nothing is ever written), and it isn't inherited by children."""
    return os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)


def countUpdates(keys: Iterable[str]) -> int:
    return sum(len(readLines(f"updates_{key}")) for key in keys)


def updatesAvailableText(count: int) -> str:
    return "1 update available" if count == 1 else f"{count} updates available"


def formatDuration(seconds: float) -> str | None:
    """cachy-update's format: "1d 2h 5m 3s", leaving out zero parts.
    None for zero (or negative) durations, which cachy-update doesn't show."""
    totalSeconds = int(seconds)
    if totalSeconds <= 0:
        return None
    parts = (("d", totalSeconds // 86400), ("h", totalSeconds % 86400 // 3600),
             ("m", totalSeconds % 3600 // 60), ("s", totalSeconds % 60))
    return " ".join(f"{value}{unit}" for unit, value in parts if value)


def readArchUpdateConfig() -> list[str]:
    """Lines of cachy-update's arch-update.conf: icon style and tray options
    are shared with it, so both look and behave the same."""
    try:
        return ARCH_UPDATE_CONFIG_FILE.read_text().splitlines()
    except OSError:
        return []


def showTrayWhenRelevant() -> bool:
    """cachy-update's ShowTrayWhenRelevant: hide the tray icon when up to date."""
    return any(SHOW_TRAY_WHEN_RELEVANT_PATTERN.match(line) for line in readArchUpdateConfig())


def currentTrayIcon(hasUpdates: bool) -> str:
    """cachy-update's icon names, honoring TrayIconStyle and ColorblindMode
    from arch-update.conf (the last TrayIconStyle line wins)."""
    iconStyle, colorblindSuffix = DEFAULT_ICON_STYLE, ""
    for line in readArchUpdateConfig():
        styleMatch = TRAY_ICON_STYLE_PATTERN.match(line)
        if styleMatch:
            iconStyle = styleMatch.group(1)
        elif COLORBLIND_MODE_PATTERN.match(line):
            colorblindSuffix = "-cb"
    if iconStyle not in ICON_STYLES:
        iconStyle = DEFAULT_ICON_STYLE
    if hasUpdates:
        return f"cachy-update_updates-available-{iconStyle}{colorblindSuffix}"
    return f"cachy-update-{iconStyle}"


# ---------- check interval ----------
# The timer unit (installed for all users) checks every hour. A user picks
# another interval from the tray menu or with --interval; it is stored as a
# systemd drop-in in the user's own config, so it survives updates and needs
# no root.
TIMER_INTERVAL_CHOICES = (1, 3, 6, 12, 24)
DEFAULT_TIMER_INTERVAL = 1
TIMER_UNIT = f"{APP_NAME}.timer"
TIMER_DROP_IN_FILE = CONFIG_HOME / "systemd" / "user" / f"{TIMER_UNIT}.d" / "interval.conf"
TIMER_INTERVAL_PATTERN = re.compile(r"^\s*OnUnitActiveSec\s*=\s*(\d+)h\s*$")
# Must match OnStartupSec= in data/cachyos-shelly-update.timer. The drop-in
# repeats it: an empty On*Sec= resets EVERY timer of the unit, not only
# that setting, so without it the timer lost its run after login and, with
# OnUnitActiveSec relative to a service that never ran, never fired again.
TIMER_STARTUP_DELAY = "2min"
TIMER_STARTUP_PATTERN = re.compile(r"^\s*OnStartupSec\s*=\s*\S")


def timerIntervalHours() -> int:
    """The check interval in hours (the drop-in's last value, else 1)."""
    try:
        lines = TIMER_DROP_IN_FILE.read_text().splitlines()
    except OSError:
        return DEFAULT_TIMER_INTERVAL
    hours = DEFAULT_TIMER_INTERVAL
    for line in lines:
        match = TIMER_INTERVAL_PATTERN.match(line)
        if match:
            hours = int(match.group(1))
    return hours


def timerDropInNeedsRepair() -> bool:
    """A drop-in written by 2.4.0: it resets the timer's times without
    setting OnStartupSec again, so the timer never fires after login."""
    try:
        lines = TIMER_DROP_IN_FILE.read_text().splitlines()
    except OSError:
        return False
    return not any(TIMER_STARTUP_PATTERN.match(line) for line in lines)


def writeTimerInterval(hours: int) -> None:
    """Save the interval as a drop-in (none for the default)."""
    if hours not in TIMER_INTERVAL_CHOICES:
        raise ValueError(f"interval must be one of {', '.join(map(str, TIMER_INTERVAL_CHOICES))} hours")
    if hours == DEFAULT_TIMER_INTERVAL:
        TIMER_DROP_IN_FILE.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            TIMER_DROP_IN_FILE.parent.rmdir()       # only when empty
        return
    TIMER_DROP_IN_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporaryFile = TIMER_DROP_IN_FILE.with_suffix(".tmp")
    temporaryFile.write_text(
        f"# Written by {APP_NAME} (tray menu \"Check interval\" or --interval).\n"
        f"# Delete this file to go back to checking every {DEFAULT_TIMER_INTERVAL}h.\n"
        "[Timer]\n"
        "# The empty line resets all of the timer's times, so the run after\n"
        "# login is set again.\n"
        "OnUnitActiveSec=\n"
        f"OnStartupSec={TIMER_STARTUP_DELAY}\n"
        f"OnUnitActiveSec={hours}h\n")
    temporaryFile.replace(TIMER_DROP_IN_FILE)
