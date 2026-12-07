"""Headless smoke test for the tray (QT_QPA_PLATFORM=offscreen).

Writes fake state files, builds the real tray and menu, checks what shows
up, and clicks "Run" to see which terminal it opens. Runs in CI and locally:
    pip install -r requirements.txt
    PYTHONPATH=src QT_QPA_PLATFORM=offscreen python tests/tray_smoke.py
"""

import os
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
tempDir = Path(tempfile.mkdtemp())
fakeBinDir = tempDir / "bin"
terminalLog = tempDir / "terminal.log"
os.environ.update({
    "XDG_STATE_HOME": str(tempDir / "state"),
    "XDG_RUNTIME_DIR": str(tempDir / "run"),
    "XDG_CONFIG_HOME": str(tempDir / "config"),
    "XDG_CURRENT_DESKTOP": "KDE",
    "PATH": f"{fakeBinDir}:{os.environ['PATH']}",
    "CACHYOS_SHELLY_UPDATE_BIN": "/opt/cachyos-shelly-update/bin/cachyos-shelly-update",
})
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
for directory in ("run", "config", "config/arch-update", "bin"):
    (tempDir / directory).mkdir()
(tempDir / "config" / "kdeglobals").write_text(
    "[General]\nTerminalApplication=ghostty\n\n[Icons]\nTheme=Papirus-Dark\n")
archUpdateConfig = tempDir / "config" / "arch-update" / "arch-update.conf"
# The KDE default terminal, plus another one that must not be picked
for terminalName in ("ghostty", "alacritty"):
    fakeTerminal = fakeBinDir / terminalName
    fakeTerminal.write_text(f'#!/bin/sh\necho "{terminalName} $*" >> "{terminalLog}"\n')
    fakeTerminal.chmod(0o755)
# systemctl list-timers -o json, as cachy-update reads it: the next run is
# 59 min 5 s after the moment it is asked (not after this script started)
(fakeBinDir / "systemctl").write_text(
    '#!/bin/sh\necho "[{\\"next\\": $(( ($(date +%s) + 3545) * 1000000 ))}]"\n')
(fakeBinDir / "systemctl").chmod(0o755)

stateDir = tempDir / "state" / "cachyos-shelly-update"
stateDir.mkdir(parents=True)


def writeState(updatesBySource: dict[str, list[str]]):
    """What the updater writes after a check."""
    allLines = []
    for key in ("repo", "aur", "flatpak", "appimage", "appman"):
        lines = updatesBySource.get(key, [])
        (stateDir / f"updates_{key}").write_text("".join(f"{line}\n" for line in lines))
        allLines += lines
    (stateDir / "updates_all").write_text("".join(f"{line}\n" for line in allLines))
    (stateDir / "last_check").write_text(f"{int(time.time()) - 600}\n")
    (stateDir / "tray_icon").write_text(
        "cachy-update_updates-available-blue\n" if allLines else "cachy-update-blue\n")


writeState({"repo": ["bar 2.0-1 -> 2.1-1"], "aur": ["foo-bin 1.0 -> 1.1", "baz-git r1 -> r2"],
            "appman": ["someapp 1.2.0 -> 1.3.0"]})

sys.path.insert(0, str(REPO_ROOT / "src"))
from PyQt6.QtGui import QIcon  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from shellyupdate import tray  # noqa: E402

failures: list[str] = []


def check(description, condition):
    print(("ok    " if condition else "FAIL  ") + description)
    if not condition:
        failures.append(description)


def menuTexts(trayApp):
    return [action.text() for action in trayApp.menu.actions()]


check("kdeIconTheme reads kdeglobals", tray.kdeIconTheme() == "Papirus-Dark")

app = QApplication(sys.argv)
tray.applyIconTheme()
check("applyIconTheme uses KDE's theme when Qt has none", QIcon.themeName() == "Papirus-Dark")

# The tray checks for updates as soon as it starts, and retries a check that
# failed (no network right after login). The fake updater fails once.
fakeUpdater = fakeBinDir / "fake-updater"
checkLog = tempDir / "check.log"
fakeUpdater.write_text(f'#!/bin/sh\necho "$*" >> "{checkLog}"\n'
                       f'[ "$(wc -l < "{checkLog}")" -ge 2 ]\n')
fakeUpdater.chmod(0o755)
os.environ["CACHYOS_SHELLY_UPDATE_BIN"] = str(fakeUpdater)
tray.STARTUP_CHECK_RETRY_MS = 200


def startupChecks() -> list[str]:
    return checkLog.read_text().splitlines() if checkLog.exists() else []


def waitFor(condition, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)


# A 2.4.0 drop-in (no OnStartupSec) is written again when the tray starts
oldDropIn = tempDir / "config/systemd/user/cachyos-shelly-update.timer.d/interval.conf"
oldDropIn.parent.mkdir(parents=True, exist_ok=True)
oldDropIn.write_text("[Timer]\nOnUnitActiveSec=\nOnUnitActiveSec=12h\n")
trayApp = tray.TrayApp(app)
check("startup: a 2.4.0 interval drop-in is repaired with the same interval",
      startupChecks()[:1] == ["--interval 12"])
checkLog.unlink()
oldDropIn.unlink()
oldDropIn.parent.rmdir()
waitFor(lambda: len(startupChecks()) >= 2, 10)
check("startup: checks for updates right away", startupChecks()[:1] == ["--check"])
check("startup: a failed check is tried again", startupChecks() == ["--check", "--check"])
waitFor(lambda: False, 0.6)     # three retry intervals: a passed check isn't repeated
check("startup: no more checks once one succeeds", len(startupChecks()) == 2)
os.environ["CACHYOS_SHELLY_UPDATE_BIN"] = "/opt/cachyos-shelly-update/bin/cachyos-shelly-update"
check("tooltip shows the total", "4 updates available" in trayApp.tray.toolTip())
check("icon: updates available", trayApp.iconName(4) == "cachy-update_updates-available-blue")
check("the tray is shown", trayApp.tray.isVisible())

trayApp.buildMenu()
texts = menuTexts(trayApp)
print("      menu:", texts)
check("menu starts with the total", texts[0] == "4 updates available")
check("one entry per source with updates, count only, in order",
      [t for t in texts if t.endswith(")")] == ["Packages (1)", "AUR (2)", "AppMan (1)"])
check("no package lists: the only submenu is the check interval",
      [action.text() for action in trayApp.menu.actions() if action.menu()] == ["Check interval"])
check("no entry for sources without updates",
      not any(t.startswith(("Flatpak", "AppImage")) for t in texts))
# (Seconds may have passed since the state was written: PyQt6 takes a moment
# to load. The exact format is tested in test_units.py.)
check("last check in cachy-update's format",
      any(t.startswith("Last check 10m") and t.endswith(" ago") for t in texts))
check("next check from the systemd timer", any(t.startswith("Next check in 59m") for t in texts))
check("cachy-update's fixed actions, in order",
      texts[-4:] == ["Run CachyOS-Shelly-Update", "Check for updates", "Check interval", "Exit"])


def intervalActions(trayApp):
    submenu = next(action.menu() for action in trayApp.menu.actions() if action.text() == "Check interval")
    return submenu.actions()


actions = intervalActions(trayApp)
check("interval choices 1h/3h/6h/12h/24h",
      [action.text() for action in actions] == ["Every 1h", "Every 3h", "Every 6h", "Every 12h", "Every 24h"])
check("interval: 1h checked by default",
      [action.text() for action in actions if action.isChecked()] == ["Every 1h"])

# "Run" opens the updater in the desktop's default terminal (ghostty here,
# even though alacritty is installed too)
trayApp.runUpdater()
for _ in range(50):
    if terminalLog.exists():
        break
    time.sleep(0.1)
launched = terminalLog.read_text().strip() if terminalLog.exists() else ""
print("      launched:", launched)
check("Run opens the KDE default terminal with the updater",
      launched == "ghostty -e /opt/cachyos-shelly-update/bin/cachyos-shelly-update --wait")

# Picking an interval runs the real CLI (--interval), which writes the
# systemd drop-in and restarts the timer (fake systemctl here)
os.environ["CACHYOS_SHELLY_UPDATE_BIN"] = str(REPO_ROOT / "src" / "cachyos-shelly-update")
next(action for action in intervalActions(trayApp) if action.text() == "Every 6h").trigger()
dropIn = tempDir / "config/systemd/user/cachyos-shelly-update.timer.d/interval.conf"
check("interval: the drop-in says 6h",
      dropIn.exists() and "OnUnitActiveSec=6h" in dropIn.read_text())
trayApp.buildMenu()
check("interval: menu reopens with 6h checked",
      [action.text() for action in intervalActions(trayApp) if action.isChecked()] == ["Every 6h"])
next(action for action in intervalActions(trayApp) if action.text() == "Every 1h").trigger()
check("interval: back to 1h removes the drop-in", not dropIn.exists())
os.environ["CACHYOS_SHELLY_UPDATE_BIN"] = "/opt/cachyos-shelly-update/bin/cachyos-shelly-update"

# Up to date: the icon, tooltip and menu follow the new state
writeState({})
trayApp.refresh()
trayApp.buildMenu()
texts = menuTexts(trayApp)
check("up to date: icon changes back", trayApp.iconName(0) == "cachy-update-blue")
check("up to date: tooltip", "System is up to date" in trayApp.tray.toolTip())
check("up to date: menu", texts[0] == "System is up to date")
check("up to date: no source entries", not any(t.endswith(")") for t in texts))

# cachy-update's ShowTrayWhenRelevant: hidden while up to date
archUpdateConfig.write_text("ShowTrayWhenRelevant\n")
trayApp.refresh()
check("ShowTrayWhenRelevant hides the icon when up to date", not trayApp.tray.isVisible())
writeState({"flatpak": ["App 1.0"]})
trayApp.refresh()
check("ShowTrayWhenRelevant shows it again when there are updates", trayApp.tray.isVisible())

print()
if failures:
    print(f"{len(failures)} test(s) failed")
    sys.exit(1)
print("all tests passed")
