"""The update checks, one per source. Each returns the update lines to show.

Checks run in parallel (see checkAll): they mostly wait on the network.
Shelly calls stay in one sequence, since parallel runs of it are untested.

None of the checks takes pacman's database lock, so a check can never get in
the way of pacman, Shelly or an AUR helper:
  - repositories: checkupdates syncs a temporary copy of the databases
    (Shelly's own "list-updates standard" syncs the real ones, which needs
    the lock, so it is never used)
  - AUR and AppImage: Shelly only reads the local package database

A check that can't get an answer (no network yet, a mirror or the AUR
down) raises CheckFailedError instead of reporting "no updates", so the
caller keeps the last known state instead of showing the system as up to date.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .core import CONFIG_HOME, HOME_DIR

VERSION_NUMBER_PATTERN = re.compile(r"[0-9]+(\.[0-9]+)+")

APPMAN_CONFIG_FILE = CONFIG_HOME / "appman" / "appman-config"
# Seconds allowed for checking a single AppMan app (it queries upstream)
APPMAN_PROBE_TIMEOUT = float(os.environ.get("CACHYOS_SHELLY_UPDATE_PROBE_TIMEOUT") or 30)
APPMAN_PROBE_WORKERS = 8
# AM-updater lines that start the decision/download part: the probe stops there
APPMAN_PROBE_STOP_PATTERN = re.compile(r'^(\[ -n "\$version" \]|if )')
APPMAN_INSTALLED_VERSION_PATTERN = re.compile(r"^version0=")
# Also indented, or after ")" when set inside a "case $SITE" block
APPMAN_LATEST_VERSION_PATTERN = re.compile(r"(^|[ \t)])version=")

# One item of a "shelly ... --json" listing
JsonItem = dict[str, Any]


class CheckFailedError(Exception):
    """A check got no answer: its result is unknown, not "no updates"."""


def runQuiet(command: list[str], extraEnvironment: dict[str, str] | None = None) -> str:
    """stdout of a command, with stderr dropped and failures read as no output."""
    try:
        return runChecked(command, extraEnvironment)
    except CheckFailedError:
        return ""


def pacmanOrphans() -> list[str] | None:
    """Orphan packages (`pacman -Qdtq`: exit 1 with no output = none), or
    None when pacman can't tell (missing, or another error)."""
    try:
        return runChecked(["pacman", "-Qdtq"], successCodes=(0, 1)).split()
    except CheckFailedError:
        return None


def runChecked(command: list[str], extraEnvironment: dict[str, str] | None = None,
               successCodes: tuple[int, ...] = (0,)) -> str:
    """stdout of a command (stderr dropped); CheckFailedError when it can't
    run or exits with a code outside successCodes."""
    environment = {**os.environ, **extraEnvironment} if extraEnvironment else None
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, text=True, env=environment)
    except OSError as error:
        raise CheckFailedError(f"{command[0]}: {error}") from error
    if result.returncode not in successCodes:
        raise CheckFailedError(f"{' '.join(command)} exited with {result.returncode}")
    return result.stdout


def shellyJson(*arguments: str) -> list[JsonItem]:
    """The items of a "shelly ... --json" listing. Shelly's plain output is a
    formatted table with headers, borders and "nothing to do" messages, so
    it is never parsed: anything but a JSON list is a failed check."""
    command = ["shelly", *arguments, "--json"]
    try:
        items = json.loads(runChecked(command, {"LC_ALL": "C"}))
    except ValueError as error:
        raise CheckFailedError(f"{' '.join(command)}: no JSON list in the output") from error
    if not isinstance(items, list):
        raise CheckFailedError(f"{' '.join(command)}: no JSON list in the output")
    return [item for item in items if isinstance(item, dict)]


def aurUpdateLines(items: list[JsonItem]) -> list[str]:
    return [f"{item.get('Name', '?')} {item.get('Version', '?')} -> {item.get('NewVersion', '?')}"
            for item in items if item.get("Name")]


def appimageUpdateLines(items: list[JsonItem]) -> list[str]:
    """Shelly lists AppImages with IsUpdateAvailable; Version is the new one."""
    return [f"{item['Name']} -> {item.get('Version') or '?'}"
            for item in items if item.get("Name") and item.get("IsUpdateAvailable", True)]


def checkRepo() -> list[str]:
    """Like arch-update: checkupdates with a temporary database, no root and
    no lock. pacman-contrib (checkupdates) is a dependency. It exits with 0
    (updates), 2 (none) or 1 (the databases couldn't be synced)."""
    if not shutil.which("checkupdates"):
        return []
    with tempfile.TemporaryDirectory(prefix="cachyos-shelly-update-db.") as tempDb:
        output = runChecked(["checkupdates"], {"CHECKUPDATES_DB": tempDb}, successCodes=(0, 2))
    return [line for line in output.splitlines() if line.strip()]


def checkAur(skipDevel: bool) -> list[str]:
    return aurUpdateLines(shellyJson("list-updates", "aur", *(["--no-devel"] if skipDevel else [])))


def checkAppimage() -> list[str]:
    return appimageUpdateLines(shellyJson("list-updates", "appimage"))


def checkFlatpak() -> list[str]:
    if not shutil.which("flatpak"):
        return []
    runQuiet(["flatpak", "update", "--appstream"])
    output = runChecked(["flatpak", "remote-ls", "--updates", "--columns=name,version"])
    return [re.sub(r"\t+", " ", line) for line in output.splitlines() if line.strip()]


# ---------- AppMan ----------
def findAppman() -> str | None:
    """AppMan installs itself in ~/.local/bin, which may not be in PATH."""
    candidate = shutil.which("appman")
    if candidate:
        return candidate
    binDir = Path(os.environ.get("XDG_BIN_HOME") or HOME_DIR / ".local/bin")
    appmanPath = binDir / "appman"
    return str(appmanPath) if os.access(appmanPath, os.X_OK) else None


def appmanAppsDir() -> Path | None:
    """Where AppMan keeps its apps (relative paths are relative to $HOME).
    No config file means AppMan was never set up: nothing to update."""
    try:
        appsDir = APPMAN_CONFIG_FILE.read_text().splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not appsDir:
        return None
    appsPath = Path(appsDir) if appsDir.startswith("/") else HOME_DIR / appsDir
    return appsPath if appsPath.is_dir() else None


def buildAppmanProbe(updaterScript: str) -> str | None:
    """AppMan has no "check only" command: "appman -u" runs each app's
    AM-updater, which downloads right away. AM-updater scripts come from
    AppMan's templates and all start the same way: they set version0
    (installed) and version (upstream), and only then decide whether to
    download. The probe keeps just that first part and prints both values,
    so nothing is downloaded. None when the script doesn't follow the template."""
    probeLines, hasInstalled, hasLatest = [], False, False
    for line in updaterScript.splitlines():
        if APPMAN_PROBE_STOP_PATTERN.match(line):
            break
        hasInstalled = hasInstalled or bool(APPMAN_INSTALLED_VERSION_PATTERN.match(line))
        hasLatest = hasLatest or bool(APPMAN_LATEST_VERSION_PATTERN.search(line))
        probeLines.append(line)
    if not (hasInstalled and hasLatest):
        return None
    probeLines.append('printf "%s\\n%s\\n" "$version0" "$version"')
    return "\n".join(probeLines) + "\n"


def runAppmanProbe(probeScript: str, appDir: Path) -> tuple[str, str] | None:
    """(installed, latest) from a probe, or None if it failed or timed out.
    The probe gets its own process group so a timeout also kills whatever it
    was waiting on (a stuck curl), instead of leaving it running."""
    try:
        process = subprocess.Popen(["sh", "-c", probeScript], cwd=appDir, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   text=True, start_new_session=True)
    except OSError:
        return None
    try:
        output, _ = process.communicate(timeout=APPMAN_PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return None
    if process.returncode != 0:
        return None
    lines = output.splitlines()
    return (lines[0], lines[1]) if len(lines) >= 2 else None


def shortVersion(version: str) -> str:
    """A version is often a download URL: show the number in its file name."""
    fileName = version.rsplit("/", 1)[-1].split("?", 1)[0]
    match = VERSION_NUMBER_PATTERN.search(fileName)
    return match.group(0) if match else (fileName or "?")


def checkAppmanApp(updaterFile: Path) -> str | None:
    try:
        probeScript = buildAppmanProbe(updaterFile.read_text(errors="replace"))
    except OSError:
        return None
    if probeScript is None:
        return None
    versions = runAppmanProbe(probeScript, updaterFile.parent)
    if versions is None:
        return None
    installedVersion, latestVersion = versions
    if not latestVersion or latestVersion == installedVersion:
        return None
    return f"{updaterFile.parent.name} {shortVersion(installedVersion)} -> {shortVersion(latestVersion)}"


def checkAppman() -> list[str]:
    appsDir = appmanAppsDir()
    if appsDir is None:
        return []
    updaterFiles = sorted(path for path in appsDir.glob("*/AM-updater") if path.is_file())
    if not updaterFiles:
        return []
    with ThreadPoolExecutor(max_workers=min(APPMAN_PROBE_WORKERS, len(updaterFiles))) as pool:
        results = pool.map(checkAppmanApp, updaterFiles)
    return [line for line in results if line]


# ---------- all sources ----------
def checkAll(enabledKeys: set[str], skipDevel: bool) -> dict[str, list[str] | None]:
    """Run every enabled check in parallel and return {source key: update
    lines}, None for a check that failed (see CheckFailedError).
    Shelly is called from a single thread, one call after another."""
    results: dict[str, list[str] | None] = {key: [] for key in ("repo", "aur", "flatpak", "appimage", "appman")}

    def runCheck(key: str, check: Callable[[], list[str]]) -> None:
        try:
            results[key] = check()
        except CheckFailedError:
            results[key] = None

    def runShellyChecks() -> None:
        if "aur" in enabledKeys:
            runCheck("aur", lambda: checkAur(skipDevel))
        if "appimage" in enabledKeys:
            runCheck("appimage", checkAppimage)

    def runIndependentCheck(key: str, check: Callable[[], list[str]]) -> None:
        if key in enabledKeys:
            runCheck(key, check)

    threads = [
        threading.Thread(target=runShellyChecks),
        threading.Thread(target=runIndependentCheck, args=("flatpak", checkFlatpak)),
        threading.Thread(target=runIndependentCheck, args=("appman", checkAppman)),
        threading.Thread(target=runIndependentCheck, args=("repo", checkRepo)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results
