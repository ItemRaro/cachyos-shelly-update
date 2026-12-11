"""The command line updater. Standard library only: the launcher runs it on
the project's virtualenv Python, or on the system python3 when the venv is
broken, so it must not need anything installed in the venv."""

import contextlib
import fcntl
import io
import os
import shutil
import subprocess
import sys
import time

from . import core, sources

USAGE = """\
cachyos-shelly-update - an arch-update/cachy-update style updater that uses
Shelly as the backend (repositories, AUR, Flatpak and AppImage) and also
updates the apps installed with AppMan.

Usage:
  cachyos-shelly-update             list the updates, ask, then apply them
  cachyos-shelly-update -c          background check (used by the timer):
                                    save the state, refresh the tray, notify
  cachyos-shelly-update -c --skip-recent
                                    the same, unless the last check is less
                                    than 10 minutes old (the timer: the tray
                                    already checks when it starts)
  cachyos-shelly-update -l          only list what can be updated
  cachyos-shelly-update -y          update without asking (uses Shelly's -n)
  cachyos-shelly-update --tray      start the tray icon
  cachyos-shelly-update --interval [1|3|6|12|24]
                                    show or set how many hours apart the
                                    automatic checks run (default 1)
  cachyos-shelly-update --no-cleanup
                                    don't offer the cleanup after the update
                                    (orphans, old cached packages, AppMan leftovers)
  cachyos-shelly-update --no-repo --no-aur --no-flatpak --no-appimage
                        --no-appman --no-devel
                                    skip specific sources
  cachyos-shelly-update -V          show the version
  cachyos-shelly-update -h          show this help

Optional config: ~/.config/cachyos-shelly-update/cachyos-shelly-update.conf
  (the same options as above, one per line, e.g. --no-devel)

Only the sources picked in the installer are used; change them with:
  /opt/cachyos-shelly-update/install.sh sources

Update/remove: /opt/cachyos-shelly-update/install.sh {update|uninstall}"""

if sys.stdout.isatty():
    BOLD, GREEN, YELLOW, RED, CYAN, RESET = "\033[1m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m"
else:
    BOLD = GREEN = YELLOW = RED = CYAN = RESET = ""


def printInfo(message: str) -> None:
    print(f"{GREEN}==>{RESET} {BOLD}{message}{RESET}")


def printWarning(message: str) -> None:
    print(f"{YELLOW}==> WARNING:{RESET} {message}")


def printError(message: str) -> None:
    print(f"{RED}==> ERROR:{RESET} {message}", file=sys.stderr)


def printTitle(message: str) -> None:
    print(f"\n{CYAN}{BOLD}:: {message}{RESET}")


class Options:
    def __init__(self) -> None:
        self.mode = "update"            # update | check | list | tray
        self.assumeYes = False
        self.skipDevel = False
        self.skipCleanup = False        # --no-cleanup: no cleanup questions after the update
        self.waitAtExit = False         # --wait: keep the terminal open at the end (used by the tray)
        self.skipRecent = False         # --skip-recent: no check if the last one is recent (the timer)
        self.enabledSources = set(core.SOURCE_KEYS)

    def apply(self, option: str, version: str) -> None:
        if option in ("-c", "--check"):
            self.mode = "check"
        elif option in ("-l", "--list"):
            self.mode = "list"
        elif option == "--tray":
            self.mode = "tray"
        elif option in ("-y", "--yes"):
            self.assumeYes = True
        elif option == "--no-devel":
            self.skipDevel = True
        elif option == "--no-cleanup":
            self.skipCleanup = True
        elif option == "--wait":
            self.waitAtExit = True
        elif option == "--skip-recent":
            self.skipRecent = True
        elif option == "--appman":
            self.enabledSources.add("appman")   # 1.0 compatibility: now the default
        elif option.startswith("--no-") and option[5:] in core.SOURCE_KEYS:
            self.enabledSources.discard(option[5:])
        elif option in ("-V", "--version"):
            print(f"{core.APP_NAME} {version}")
            sys.exit(0)
        elif option in ("-h", "--help"):
            print(USAGE)
            sys.exit(0)
        else:
            printError(f"Unknown option: {option}")
            sys.exit(1)


def parseOptions(arguments: list[str], version: str) -> Options:
    """The config file first, then the command line (so it can override it)."""
    options = Options()
    try:
        configLines = core.CONFIG_FILE.read_text().splitlines()
    except OSError:
        configLines = []
    for line in configLines:
        option = "".join(line.split("#", 1)[0].split())
        if option:
            options.apply(option, version)
    for argument in arguments:
        options.apply(argument, version)
    return options


def readVersion(prefix: str) -> str:
    try:
        with open(os.path.join(prefix, "VERSION")) as versionFile:
            return versionFile.read().strip() or "dev"
    except OSError:
        return "dev"


# How long an interactive run waits for a background check to finish
LOCK_WAIT_SECONDS = float(os.environ.get("CACHYOS_SHELLY_UPDATE_LOCK_TIMEOUT") or 300)
LOCK_RETRY_SECONDS = 0.5


def acquireLock(waitSeconds: float = 0) -> int | None:
    """The single-instance lock (our own, not pacman's): a descriptor that
    holds it until it is closed or we exit, or None if another run still
    holds it after waitSeconds. Python file descriptors aren't inherited by
    child processes, so a leftover child can never keep the lock after we exit."""
    lockDescriptor = core.openLockFile(core.LOCK_FILE)
    deadline = time.monotonic() + waitSeconds
    announced = False
    while True:
        try:
            fcntl.flock(lockDescriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lockDescriptor
        except OSError:
            if time.monotonic() >= deadline:
                os.close(lockDescriptor)
                return None
        if not announced:
            printInfo("Waiting for the background check to finish...")
            announced = True
        time.sleep(LOCK_RETRY_SECONDS)


def updateState(options: Options) -> list[str]:
    """Check every enabled source and save the state files the tray reads.
    A source whose check failed keeps its last known updates, and the time
    of the last check only moves when every check got an answer. Returns
    the titles of the sources that couldn't be checked."""
    results = sources.checkAll(options.enabledSources, options.skipDevel)
    allLines, failedTitles = [], []
    for key, title in core.SOURCES:
        lines = results.get(key) if key in options.enabledSources else []
        if lines is None:
            failedTitles.append(title)
            lines = core.readLines(f"updates_{key}")
        core.writeStateFile(f"updates_{key}", "".join(f"{line}\n" for line in lines))
        allLines.extend(lines)
    core.writeStateFile("updates_all", "".join(f"{line}\n" for line in allLines))
    if not failedTitles:
        core.writeStateFile("last_check", f"{int(time.time())}\n")
    core.writeStateFile("tray_icon", core.currentTrayIcon(bool(allLines)) + "\n")
    return failedTitles


def failedCheckText(failedTitles: list[str]) -> str:
    return (f"Could not check {', '.join(failedTitles)} (no network?); "
            "showing the last known updates for them.")


def checkedRecently() -> bool:
    """Whether the last complete check is younger than RECENT_CHECK_SECONDS."""
    lastCheck = core.readLines("last_check")
    try:
        return bool(lastCheck) and 0 <= time.time() - int(lastCheck[0]) < core.RECENT_CHECK_SECONDS
    except ValueError:
        return False


def markNotified() -> None:
    shutil.copyfile(core.stateFile("updates_all"), core.stateFile("notified"))


def notifyIfChanged() -> None:
    updateCount = core.countUpdates(["all"])
    allFile, notifiedFile = core.stateFile("updates_all"), core.stateFile("notified")
    try:
        alreadyNotified = notifiedFile.read_bytes() == allFile.read_bytes()
    except OSError:
        alreadyNotified = False
    if updateCount > 0 and not alreadyNotified and shutil.which("notify-send"):
        sources.runQuiet(["notify-send", "-a", core.DISPLAY_NAME, "-i", core.currentTrayIcon(True),
                          core.DISPLAY_NAME, core.updatesAvailableText(updateCount)])
    markNotified()


def showUpdateList(options: Options) -> None:
    for key, title in core.SOURCES:
        if key not in options.enabledSources:
            continue
        printTitle(title)
        lines = core.readLines(f"updates_{key}")
        print("\n".join(f"   {line}" for line in lines) if lines else "   no updates")
    print()


def ask(question: str, default: bool) -> bool:
    """A [Y/n] or [y/N] question. No terminal to answer (EOF) is always no."""
    choices = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{CYAN}{BOLD}::{RESET} {question} {choices} ").strip().lower()
    except EOFError:
        print()
        return False
    return default if not answer else answer in ("y", "yes")


def shellyVersion() -> tuple[int, int, int] | None:
    return core.parseShellyVersion(sources.runQuiet(["shelly", "--version"]))


def shellyCanClean(version: tuple[int, int, int] | None) -> bool:
    return version is not None and version >= core.SHELLY_CLEANUP_VERSION


def purifyStandardCommand(clearAurCache: bool, orphans: list[str] | None) -> list[str]:
    """Shelly 3.4.x's purify fails when asked for orphans and there are none
    (it hands libalpm an empty removal and stops with NoPackageFound, after
    the cache step and before the stale download dirs), so --orphans only
    goes in when pacman lists some, or when pacman can't tell (None)."""
    command = ["shelly", "purify", "standard"]
    if orphans is None or orphans:
        command.append("--orphans")
    command.append(f"--cache={core.CACHE_VERSIONS_KEPT}")
    return [*command, "--aur-cache"] if clearAurCache else command


def cleanupCommands(options: Options, appmanBin: str | None) -> list[list[str]]:
    """Every cleanup command for the picked sources (shown when it can't ask)."""
    commands = []
    if {"repo", "aur"} & options.enabledSources:
        commands.append(purifyStandardCommand("aur" in options.enabledSources, sources.pacmanOrphans()))
    if "flatpak" in options.enabledSources:
        commands.append(["shelly", "purify", "flatpak"])
    if "appman" in options.enabledSources and appmanBin:
        commands.append([appmanBin, "-c"])
    return commands


def runCleanupStep(command: list[str], failure: str) -> bool:
    if subprocess.run(command).returncode != 0:
        printWarning(failure)
        return False
    return True


def offerPacmanCleanup() -> None:
    """The fallback when Shelly's purify fails: pacman itself, which asks
    before removing anything (-Rns lists the orphans, -Scc asks about the
    whole package cache and the unused sync dbs)."""
    if not shutil.which("pacman") or not ask(
            "Clean up with pacman instead (orphans: pacman -Rns, package cache: pacman -Scc)?", True):
        return
    orphans = sources.pacmanOrphans()   # read again: purify may have removed some
    if orphans:
        runCleanupStep(["sudo", "pacman", "-Rns", *orphans], "pacman -Rns failed.")
    runCleanupStep(["sudo", "pacman", "-Scc"], "pacman -Scc failed.")


def offerCleanup(options: Options, appmanBin: str | None) -> None:
    """Like cachy-update after an update, but through each source's own tool,
    for the picked sources only: Shelly's purify (orphans, pacman's cache,
    optionally the AUR build cache; unused Flatpak runtimes), then AppMan's
    clean. Shelly lists what it would remove and asks before removing it.
    With -y nothing is removed: the commands are printed instead."""
    if options.skipCleanup:
        return
    commands = cleanupCommands(options, appmanBin)
    if not commands:
        return
    printTitle("Cleanup")
    if options.assumeYes:
        print("   Skipped with -y. To clean up, run:")
        print("\n".join(f"     {' '.join(command)}" for command in commands))
        return
    shellySources = {"repo", "aur", "flatpak"} & options.enabledSources
    version = shellyVersion() if shellySources else None
    if shellySources and not shellyCanClean(version):
        found = ".".join(map(str, version)) if version else "unknown"
        required = ".".join(map(str, core.SHELLY_CLEANUP_VERSION))
        printWarning(f"Shelly {found} can't do the cleanup (needs {required} or newer): update Shelly.")
        shellySources = set()
    if {"repo", "aur"} & shellySources:
        clearAurCache = "aur" in shellySources and ask(
            "Also clear Shelly's AUR build cache (sources and builds; the next AUR update downloads them again)?",
            False)
        print("   Orphan packages and old cached packages "
              f"(keeping {core.CACHE_VERSIONS_KEPT} version of each):")
        if not runCleanupStep(purifyStandardCommand(clearAurCache, sources.pacmanOrphans()),
                              "shelly purify standard failed."):
            offerPacmanCleanup()
    if "flatpak" in shellySources:
        print("   Unused Flatpak runtimes and extensions:")
        runCleanupStep(["shelly", "purify", "flatpak"], "shelly purify flatpak failed.")
    if "appman" in options.enabledSources and appmanBin and ask(
            "Clean AppMan leftovers (its cache, apps' cached files, launchers of removed apps, "
            "broken links in ~/.local/bin, old modules)?", True):
        runCleanupStep([appmanBin, "-c"], "appman -c failed.")


def showPostUpdateChecks() -> None:
    """Like arch-update: pending .pacnew files, replaced kernel."""
    if shutil.which("pacdiff"):
        pacnewFiles = sources.runQuiet(["pacdiff", "-o"]).strip()
        if pacnewFiles:
            printTitle("Pending .pacnew/.pacsave files")
            print("\n".join(f"   {line}" for line in pacnewFiles.splitlines()))
            print("   Review them with: sudo pacdiff -s")
    kernelRelease = os.uname().release
    if not os.path.isdir(f"/usr/lib/modules/{kernelRelease}"):
        printTitle("Reboot recommended")
        print(f"   The running kernel ({kernelRelease}) has been replaced.")


def startTray(selfPath: str, prefix: str, libDir: str) -> None:
    """Replace this process with the tray. The installer puts PyQt6 in a
    private virtualenv; fall back to this Python when running from the repository."""
    trayPython = os.path.join(prefix, ".venv", "bin", "python")
    if not os.access(trayPython, os.X_OK):
        trayPython = sys.executable
    environment = {**os.environ, "CACHYOS_SHELLY_UPDATE_BIN": selfPath, "PYTHONPATH": libDir}
    os.execve(trayPython, [trayPython, "-m", "shellyupdate.tray"], environment)


def systemctlUser(*arguments: str) -> bool:
    try:
        return subprocess.run(["systemctl", "--user", *arguments], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def intervalCommand(arguments: list[str]) -> int:
    """--interval: show the check interval, or save a new one and restart
    the timer so it applies now."""
    choices = "|".join(map(str, core.TIMER_INTERVAL_CHOICES))
    if not arguments:
        print(f"{core.timerIntervalHours()}h")
        return 0
    value = arguments[0].strip().lower().removesuffix("h")
    if len(arguments) > 1 or not value.isdigit() or int(value) not in core.TIMER_INTERVAL_CHOICES:
        printError(f"Usage: {core.APP_NAME} --interval [{choices}]")
        return 1
    hours = int(value)
    try:
        core.writeTimerInterval(hours)
    except OSError as error:
        printError(f"Could not save the interval: {error}")
        return 1
    if not (systemctlUser("daemon-reload") and systemctlUser("restart", core.TIMER_UNIT)):
        printWarning("Saved, but the timer could not be restarted; it applies at the next login.")
        return 0
    printInfo(f"Checking for updates every {hours}h")
    return 0


def main(selfPath: str, prefix: str, libDir: str, arguments: list[str]) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)   # keep our lines in order with child output
    if arguments[:1] == ["--interval"]:
        return intervalCommand(arguments[1:])
    core.STATE_DIR.mkdir(parents=True, exist_ok=True)
    options = parseOptions(arguments, readVersion(prefix))
    pickedSources = core.readPickedSources(prefix)
    if pickedSources is not None:
        options.enabledSources &= pickedSources     # the installer's choice is the limit

    def finish(exitCode: int) -> int:
        if options.waitAtExit:
            print()
            with contextlib.suppress(EOFError):
                input("Press Enter to close...")
        return exitCode

    if options.mode == "tray":
        startTray(selfPath, prefix, libDir)

    if not shutil.which("shelly"):
        printError("shelly not found (sudo pacman -S shelly)")
        return finish(1)

    if not shutil.which("flatpak"):
        options.enabledSources.discard("flatpak")    # also passes --no-flatpak to Shelly
    appmanBin = sources.findAppman()
    if "appman" in options.enabledSources and (appmanBin is None or sources.appmanAppsDir() is None):
        options.enabledSources.discard("appman")

    # The timer's run right after the tray's own check has nothing to add
    if options.mode == "check" and options.skipRecent and checkedRecently():
        return 0

    # The timer skips a round if another run is busy; an interactive run waits
    lock = acquireLock(0 if options.mode == "check" else LOCK_WAIT_SECONDS)
    if lock is None:
        if options.mode == "check":
            return 0
        printError(f"Another {core.APP_NAME} instance is already running.")
        return finish(1)

    # ---------- check mode (timer) ----------
    if options.mode == "check":
        failedTitles = updateState(options)
        notifyIfChanged()
        if failedTitles:
            printError(failedCheckText(failedTitles))
            return 1
        return 0

    # ---------- list / update modes ----------
    printInfo("Checking for updates...")
    failedTitles = updateState(options)
    markNotified()
    if failedTitles:
        printWarning(failedCheckText(failedTitles))
    showUpdateList(options)

    shellyUpdateCount = core.countUpdates(core.SHELLY_SOURCE_KEYS)
    appmanUpdateCount = core.countUpdates(["appman"])
    totalUpdateCount = shellyUpdateCount + appmanUpdateCount
    if totalUpdateCount == 0:
        printInfo("System is up to date. Nothing to do.")
        if options.mode == "update":
            offerCleanup(options, appmanBin)   # cachy-update offers it here too
        return finish(0)
    printInfo(f"Available updates: {totalUpdateCount}")
    if options.mode == "list":
        return finish(0)

    # No terminal to answer (EOF): don't update
    if not options.assumeYes and not ask("Proceed with the update?", True):
        printInfo("Cancelled.")
        return finish(0)

    # ---------- update ----------
    upgradeArgs = ["-n", "upgrade", "all"]    # -n: we already asked above
    upgradeArgs += [f"--no-{key}" for key in core.SHELLY_SOURCE_KEYS if key not in options.enabledSources]
    if options.skipDevel:
        upgradeArgs.append("--no-devel")
    if shellyUpdateCount > 0 and shellyCanClean(shellyVersion()):
        # The cache is cleaned once, by the cleanup below (with -n, the upgrade
        # would clean it on its own, keeping 3 versions)
        upgradeArgs.append("--disable-cache-clean")

    exitStatus = 0
    if shellyUpdateCount > 0:
        printTitle("Updating with Shelly")
        if subprocess.run(["shelly", *upgradeArgs]).returncode != 0:
            exitStatus = 1
            printError("Shelly reported a failure in at least one backend.")
    if appmanUpdateCount > 0 and appmanBin:
        printTitle("Updating AppMan apps")
        if subprocess.run([appmanBin, "-u"]).returncode != 0:
            exitStatus = 1
            printError("appman -u failed.")

    offerCleanup(options, appmanBin)
    if {"repo", "aur"} & options.enabledSources:
        showPostUpdateChecks()

    # Check again so the tray goes back to the "up to date" icon
    print()
    printInfo("Refreshing the tray state...")
    updateState(options)
    markNotified()

    print()
    if exitStatus == 0:
        printInfo("Update finished.")
    else:
        printWarning("Finished with errors. See the messages above.")
    return finish(exitStatus)
