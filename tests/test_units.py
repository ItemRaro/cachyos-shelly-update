"""Unit tests for the shellyupdate package (standard library only).

    PYTHONPATH=src python -m unittest discover -s tests -p "test_*.py"
"""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

# core reads the XDG paths at import time: point them at a temporary home first
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="shellyupdate-tests."))
os.environ.update({
    "HOME": str(TEMP_ROOT / "home"),
    "XDG_STATE_HOME": str(TEMP_ROOT / "state"),
    "XDG_CONFIG_HOME": str(TEMP_ROOT / "config"),
    "XDG_RUNTIME_DIR": str(TEMP_ROOT / "run"),
})
for directory in ("home", "state", "config", "run"):
    (TEMP_ROOT / directory).mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from shellyupdate import cli, core, sources, terminal  # noqa: E402


def tearDownModule():
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)


class CoreTests(unittest.TestCase):
    def setUp(self):
        core.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.archUpdateConfig = core.ARCH_UPDATE_CONFIG_FILE
        self.archUpdateConfig.parent.mkdir(parents=True, exist_ok=True)
        self.archUpdateConfig.unlink(missing_ok=True)

    def testFormatDurationLikeCachyUpdate(self):
        cases = {30: "30s", 600: "10m", 3600: "1h", 5403: "1h 30m 3s", 2 * 86400: "2d",
                 90060: "1d 1h 1m", 0: None, -5: None}
        for seconds, expected in cases.items():
            self.assertEqual(core.formatDuration(seconds), expected)

    def testShowTrayWhenRelevant(self):
        self.assertFalse(core.showTrayWhenRelevant())
        self.archUpdateConfig.write_text("TrayIconStyle=blue\n  ShowTrayWhenRelevant\n")
        self.assertTrue(core.showTrayWhenRelevant())
        self.archUpdateConfig.write_text("#ShowTrayWhenRelevant\n")
        self.assertFalse(core.showTrayWhenRelevant())

    def testRepositoriesAreCalledPackagesLikeCachyUpdate(self):
        self.assertEqual(dict(core.SOURCES)["repo"], "Packages")

    def testUpdatesAvailableText(self):
        self.assertEqual(core.updatesAvailableText(1), "1 update available")
        self.assertEqual(core.updatesAvailableText(3), "3 updates available")

    def testStateFilesAndCounts(self):
        core.writeStateFile("updates_repo", "a 1 -> 2\n\nb 1 -> 2\n")
        core.writeStateFile("updates_aur", "c 1 -> 2\n")
        self.assertEqual(core.readLines("updates_repo"), ["a 1 -> 2", "b 1 -> 2"])
        self.assertEqual(core.countUpdates(["repo", "aur", "missing"]), 3)
        self.assertFalse(list(core.STATE_DIR.glob("*.tmp")), "temporary files left behind")

    def testTrayIconDefaults(self):
        self.assertEqual(core.currentTrayIcon(False), "cachy-update-blue")
        self.assertEqual(core.currentTrayIcon(True), "cachy-update_updates-available-blue")

    def testTrayIconFollowsArchUpdateConfig(self):
        self.archUpdateConfig.write_text("TrayIconStyle = light\nColorblindMode\nTrayIconStyle=dark\n")
        self.assertEqual(core.currentTrayIcon(True), "cachy-update_updates-available-dark-cb")
        self.assertEqual(core.currentTrayIcon(False), "cachy-update-dark")

    def testUnknownTrayIconStyleFallsBack(self):
        self.archUpdateConfig.write_text("TrayIconStyle=purple\n")
        self.assertEqual(core.currentTrayIcon(False), "cachy-update-blue")


class ShellyOutputTests(unittest.TestCase):
    """Shelly's --json output (its plain output is a table, never parsed)."""

    def shellyPrints(self, output):
        return mock.patch.object(sources, "runChecked", return_value=output)

    def testAurJson(self):
        output = '[{"Name":"foo-bin","Version":"1.0-1","NewVersion":"1.1-1","Url":"x"},{"Version":"9"}]'
        with self.shellyPrints(output) as runChecked:
            self.assertEqual(sources.checkAur(skipDevel=True), ["foo-bin 1.0-1 -> 1.1-1"])
        command = runChecked.call_args.args[0]
        self.assertEqual(command, ["shelly", "list-updates", "aur", "--no-devel", "--json"])

    def testAppimageJsonOnlyCountsAvailableUpdates(self):
        output = ('[{"Name":"Tool","Version":"2.0","IsUpdateAvailable":true},'
                  '{"Name":"Other","Version":"1.0","IsUpdateAvailable":false}]')
        with self.shellyPrints(output):
            self.assertEqual(sources.checkAppimage(), ["Tool -> 2.0"])

    def testNothingToDo(self):
        with self.shellyPrints("[]"):
            self.assertEqual(sources.checkAur(skipDevel=False), [])

    def testPlainTextOrGarbageIsNeverCounted(self):
        """Regression: Shelly's table and messages were counted as updates.
        Output that isn't a JSON list is a failed check, never "no updates"."""
        for output in ("No appimage updates available\n", "│ Name │ Installed │\n", "", "{}"):
            with self.shellyPrints(output):
                with self.assertRaises(sources.CheckFailedError, msg=output):
                    sources.checkAppimage()
                with self.assertRaises(sources.CheckFailedError, msg=output):
                    sources.checkAur(skipDevel=False)
        with self.shellyPrints("[1, 2]"):
            self.assertEqual(sources.checkAppimage(), [])
            self.assertEqual(sources.checkAur(skipDevel=False), [])

    def testFailedCommandsAreFailedChecks(self):
        """Regression: with no network yet (right after login) a failed
        check was saved as "no updates"."""
        self.assertEqual(sources.runChecked(["sh", "-c", "echo ok"]), "ok\n")
        self.assertEqual(sources.runChecked(["sh", "-c", "exit 2"], successCodes=(0, 2)), "")
        with self.assertRaises(sources.CheckFailedError):
            sources.runChecked(["sh", "-c", "echo partial; exit 1"])
        with self.assertRaises(sources.CheckFailedError):
            sources.runChecked(["/nonexistent/command"])
        self.assertEqual(sources.runQuiet(["sh", "-c", "echo partial; exit 1"]), "")

    def testCheckupdatesExitCodes(self):
        """checkupdates: 0 = updates, 2 = none, 1 = the databases couldn't be synced."""
        with tempfile.TemporaryDirectory() as binDir:
            fake = Path(binDir) / "checkupdates"
            path = f"{binDir}:{os.environ['PATH']}"
            with mock.patch.dict(os.environ, {"PATH": path}):
                fake.write_text("#!/bin/sh\necho 'foo 1 -> 2'\n")
                fake.chmod(0o755)
                self.assertEqual(sources.checkRepo(), ["foo 1 -> 2"])
                fake.write_text("#!/bin/sh\nexit 2\n")
                self.assertEqual(sources.checkRepo(), [])
                fake.write_text("#!/bin/sh\necho '==> ERROR: Cannot fetch updates' >&2\nexit 1\n")
                with self.assertRaises(sources.CheckFailedError):
                    sources.checkRepo()

    def testRepositoriesNeverUseShelly(self):
        """Shelly's standard check syncs the real databases (pacman's lock)."""
        with mock.patch("shellyupdate.sources.shutil.which", return_value=None), self.shellyPrints("x") as runQuiet:
            self.assertEqual(sources.checkRepo(), [])
        runQuiet.assert_not_called()

    def testShortVersion(self):
        cases = {
            "https://example.com/v1.2.0/App-1.2.0-x86_64.AppImage": "1.2.0",
            "https://example.com/App.AppImage?raw=1": "App.AppImage",
            "26.08.3": "26.08.3",
            "": "?",
        }
        for version, expected in cases.items():
            self.assertEqual(sources.shortVersion(version), expected)


class AppmanProbeTests(unittest.TestCase):
    TEMPLATE = (
        '#!/bin/sh\nset -u\nAPP=app\nSITE="x/y"\n'
        'version0=$(cat "/opt/$APP/version")\n'
        'version=$(curl -Ls https://api.github.com/repos/x/y/releases | head -1)\n'
        '[ -n "$version" ] || { echo "Error getting link"; exit 1; }\n'
        'if [ "$version" != "$version0" ]; then\n\twget "$version"\nfi\n'
    )

    def testProbeStopsBeforeTheDownload(self):
        probe = sources.buildAppmanProbe(self.TEMPLATE)
        if probe is None:
            self.fail("the template wasn't recognized")
        self.assertNotIn("wget", probe)
        self.assertNotIn('[ -n "$version" ]', probe)
        self.assertTrue(probe.rstrip().endswith('"$version0" "$version"'))

    def testOneLineCaseTemplate(self):
        script = ('version0=$(cat v)\ncase "$SITE" in\n\t"a/b") version=$(echo 1);;\n'
                  '\t*) version=$(echo 2);;\nesac\n[ -n "$version" ] || exit 1\n')
        self.assertIsNotNone(sources.buildAppmanProbe(script))

    def testIndentedCaseTemplate(self):
        script = 'version0=$(cat v)\ncase "$SITE" in\n\t*)\n\tversion=$(echo 2)\n\t;;\nesac\nif true; then :; fi\n'
        self.assertIsNotNone(sources.buildAppmanProbe(script))

    def testScriptsOffTheTemplateAreSkipped(self):
        self.assertIsNone(sources.buildAppmanProbe("#!/bin/sh\ntouch downloaded\n"))
        self.assertIsNone(sources.buildAppmanProbe("version0=$(cat v)\nif x; then version=1; fi\n"))

    def testProbeReturnsBothVersions(self):
        with tempfile.TemporaryDirectory() as appDir:
            versions = sources.runAppmanProbe('version0=old\nversion=new\nprintf "%s\\n%s\\n" "$version0" "$version"\n',
                                              Path(appDir))
        self.assertEqual(versions, ("old", "new"))

    def testTimeoutKillsTheWholeProcessGroup(self):
        """A stuck child (a hanging curl) must not outlive the probe."""
        with tempfile.TemporaryDirectory() as appDir:
            lateMarker = Path(appDir) / "late"
            probe = f'(sleep 2; touch "{lateMarker}") &\nsleep 30\n'
            with mock.patch.object(sources, "APPMAN_PROBE_TIMEOUT", 0.5):
                startTime = time.monotonic()
                self.assertIsNone(sources.runAppmanProbe(probe, Path(appDir)))
                self.assertLess(time.monotonic() - startTime, 5)
            time.sleep(2.5)
            self.assertFalse(lateMarker.exists(), "a child of the timed-out probe kept running")


class CheckAllTests(unittest.TestCase):
    def testChecksRunInParallelAndShellyCallsDont(self):
        activeShellyCalls, overlaps = [0], []
        guard = threading.Lock()

        def slowShellyCheck(*_):
            with guard:
                activeShellyCalls[0] += 1
                overlaps.append(activeShellyCalls[0])
            time.sleep(0.4)
            with guard:
                activeShellyCalls[0] -= 1
            return ["x"]

        def slowCheck(*_):
            time.sleep(0.4)
            return ["y"]

        with mock.patch.multiple(sources, checkRepo=slowCheck, checkAur=slowShellyCheck,
                                 checkAppimage=slowShellyCheck, checkFlatpak=slowCheck,
                                 checkAppman=slowCheck):
            startTime = time.monotonic()
            results = sources.checkAll(set(core.SOURCE_KEYS), skipDevel=False)
            elapsed = time.monotonic() - startTime

        self.assertEqual(results, {"repo": ["y"], "aur": ["x"], "appimage": ["x"],
                                   "flatpak": ["y"], "appman": ["y"]})
        self.assertEqual(max(overlaps), 1, "two Shelly calls ran at the same time")
        # 2 Shelly calls in sequence (0.8 s) while the others run alongside
        self.assertLess(elapsed, 1.3)

    def testDisabledSourcesAreNotChecked(self):
        calls: list[str] = []

        def recordCall(key: str):
            def check(*_: object) -> list[str]:
                calls.append(key)
                return []
            return check

        with mock.patch.multiple(sources, checkRepo=recordCall("repo"), checkAur=recordCall("aur"),
                                 checkAppimage=recordCall("appimage"), checkFlatpak=recordCall("flatpak"),
                                 checkAppman=recordCall("appman")):
            sources.checkAll({"aur", "flatpak"}, skipDevel=True)
        self.assertEqual(sorted(calls), ["aur", "flatpak"])

    def testFailedCheckIsNoneAndTheOthersStillRun(self):
        def failing(*_: object) -> list[str]:
            raise sources.CheckFailedError("no network")

        with mock.patch.multiple(sources, checkRepo=failing, checkAur=failing,
                                 checkAppimage=lambda: ["app -> 2"], checkFlatpak=list,
                                 checkAppman=lambda: ["x 1 -> 2"]):
            results = sources.checkAll(set(core.SOURCE_KEYS), skipDevel=False)
        self.assertEqual(results, {"repo": None, "aur": None, "appimage": ["app -> 2"],
                                   "flatpak": [], "appman": ["x 1 -> 2"]})


class UpdateStateTests(unittest.TestCase):
    """A failed check keeps the last known state; --skip-recent (the timer)."""

    def setUp(self):
        core.STATE_DIR.mkdir(parents=True, exist_ok=True)
        for path in core.STATE_DIR.iterdir():
            path.unlink()
        self.options = cli.Options()

    def checkAllReturns(self, results):
        full: dict[str, list[str] | None] = {key: [] for key in core.SOURCE_KEYS}
        return mock.patch("shellyupdate.sources.checkAll", return_value={**full, **results})

    def runMain(self, *arguments: str) -> int:
        """cli.main in check mode, without the real lock (main keeps it until
        the process exits, which would block the later tests)."""
        with mock.patch("shellyupdate.cli.shutil.which", return_value="/usr/bin/x"), \
                mock.patch("shellyupdate.sources.findAppman", return_value=None), \
                mock.patch("shellyupdate.cli.acquireLock", return_value=os.open(os.devnull, os.O_RDONLY)) as lock:
            exitCode = cli.main("/bin/x", str(TEMP_ROOT), str(TEMP_ROOT), list(arguments))
        os.close(lock.return_value)
        return exitCode

    def testCompleteCheckWritesEverything(self):
        with self.checkAllReturns({"repo": ["a 1 -> 2"], "aur": ["b 1 -> 2"]}):
            self.assertEqual(cli.updateState(self.options), [])
        self.assertEqual(core.readLines("updates_all"), ["a 1 -> 2", "b 1 -> 2"])
        self.assertTrue(core.readLines("last_check"))
        self.assertTrue(cli.checkedRecently())

    def testFailedSourceKeepsItsLastKnownUpdates(self):
        core.writeStateFile("updates_repo", "old 1 -> 2\n")
        core.writeStateFile("updates_aur", "gone 1 -> 2\n")
        core.writeStateFile("last_check", "1000\n")
        with self.checkAllReturns({"repo": None, "aur": [], "flatpak": ["App 2.0"]}):
            self.assertEqual(cli.updateState(self.options), ["Packages"])
        self.assertEqual(core.readLines("updates_repo"), ["old 1 -> 2"])
        self.assertEqual(core.readLines("updates_aur"), [])
        self.assertEqual(core.readLines("updates_all"), ["old 1 -> 2", "App 2.0"])
        self.assertEqual(core.readLines("last_check"), ["1000"], "an incomplete check moved the last check")
        self.assertEqual(core.readLines("tray_icon"), [core.currentTrayIcon(True)])

    def testCheckModeReportsTheFailure(self):
        with self.checkAllReturns({"aur": None}), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            exitCode = self.runMain("--check", "--no-appman")
        self.assertEqual(exitCode, 1)
        self.assertIn("Could not check AUR", stderr.getvalue())

    def testCheckedRecently(self):
        self.assertFalse(cli.checkedRecently())
        for age, expected in ((60, True), (core.RECENT_CHECK_SECONDS + 60, False), (-3600, False)):
            core.writeStateFile("last_check", f"{int(time.time()) - age}\n")
            self.assertEqual(cli.checkedRecently(), expected, age)
        core.writeStateFile("last_check", "garbage\n")
        self.assertFalse(cli.checkedRecently())

    def testSkipRecentSkipsOnlyARecentCheck(self):
        with self.checkAllReturns({}) as checkAll:
            core.writeStateFile("last_check", f"{int(time.time()) - 60}\n")
            self.assertEqual(self.runMain("-c", "--skip-recent"), 0)
            checkAll.assert_not_called()
            self.assertEqual(self.runMain("-c"), 0)
            self.assertEqual(checkAll.call_count, 1, "a plain --check must always check")
            core.writeStateFile("last_check", f"{int(time.time()) - core.RECENT_CHECK_SECONDS - 60}\n")
            self.assertEqual(self.runMain("-c", "--skip-recent"), 0)
            self.assertEqual(checkAll.call_count, 2)


class OptionTests(unittest.TestCase):
    def setUp(self):
        core.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        core.CONFIG_FILE.unlink(missing_ok=True)

    def testDefaults(self):
        options = cli.parseOptions([], "1.0")
        self.assertEqual(options.mode, "update")
        self.assertEqual(options.enabledSources, set(core.SOURCE_KEYS))

    def testConfigFileThenCommandLine(self):
        core.CONFIG_FILE.write_text("# comment\n--no-aur   # no AUR\n\n  --no-devel\n--list\n")
        options = cli.parseOptions(["--check", "--no-appman"], "1.0")
        self.assertEqual(options.mode, "check")
        self.assertTrue(options.skipDevel)
        self.assertEqual(options.enabledSources, set(core.SOURCE_KEYS) - {"aur", "appman"})

    def testAppmanCompatibilityOption(self):
        options = cli.parseOptions(["--no-appman", "--appman"], "1.0")
        self.assertIn("appman", options.enabledSources)

    def testUnknownOptionExitsWithOne(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as exitInfo:
            cli.parseOptions(["--bogus"], "1.0")
        self.assertEqual(exitInfo.exception.code, 1)

    def testNoDashForUnknownSource(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            cli.parseOptions(["--no-snap"], "1.0")



class SourceChoiceTests(unittest.TestCase):
    """The sources picked in the installer ($PREFIX/sources)."""

    def setUp(self):
        self.prefix = Path(tempfile.mkdtemp(prefix="shellyupdate-prefix.", dir=TEMP_ROOT))

    def testNoChoiceMeansEverySource(self):
        self.assertIsNone(core.readPickedSources(str(self.prefix)))

    def testChoiceIgnoresUnknownKeys(self):
        (self.prefix / "sources").write_text("repo\nappman\nsnap\n\n")
        self.assertEqual(core.readPickedSources(str(self.prefix)), {"repo", "appman"})

    def testShellyVersion(self):
        self.assertEqual(core.parseShellyVersion("3.4.1\n"), (3, 4, 1))
        self.assertEqual(core.parseShellyVersion("shelly 3.10.0-1"), (3, 10, 0))
        self.assertIsNone(core.parseShellyVersion(""))
        self.assertTrue(cli.shellyCanClean((3, 2, 0)))
        self.assertTrue(cli.shellyCanClean((3, 10, 0)))
        self.assertFalse(cli.shellyCanClean((3, 0, 3)))
        self.assertFalse(cli.shellyCanClean(None))


class CleanupTests(unittest.TestCase):
    """The cleanup after an update: Shelly's purify and AppMan's clean, for
    the picked sources only."""

    def setUp(self):
        core.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        core.CONFIG_FILE.unlink(missing_ok=True)
        self.version = "3.4.1"
        self.ranCommands: list[list[str]] = []
        self.answers: list[str] = []
        self.prompts: list[str] = []
        self.orphans: list[str] | None = None      # pacman can't tell
        self.failing: set[str] = set()             # commands (joined) that exit 1
        self.hasPacman = True
        patches = [
            mock.patch("shellyupdate.sources.runQuiet", side_effect=lambda command, *rest: self.version),
            mock.patch("shellyupdate.sources.pacmanOrphans", side_effect=lambda: self.orphans),
            mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if self.hasPacman else None),
            mock.patch("subprocess.run", side_effect=self.fakeRun),
            mock.patch("builtins.input", side_effect=self.fakeInput),
            mock.patch("sys.stdout"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def fakeRun(self, command, *arguments, **keywords):
        self.ranCommands.append(command)
        return mock.Mock(returncode=1 if " ".join(command) in self.failing else 0)

    def fakeInput(self, prompt):
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def cleanUp(self, *arguments, appman="/home/u/.local/bin/appman"):
        cli.offerCleanup(cli.parseOptions(list(arguments), "1.0"), appman)

    def testAskDefaultsAndNoTerminal(self):
        self.answers = ["", "", "y", "nope"]
        self.assertTrue(cli.ask("q", True))
        self.assertFalse(cli.ask("q", False))
        self.assertTrue(cli.ask("q", False))
        self.assertFalse(cli.ask("q", True))
        self.assertFalse(cli.ask("q", True), "no terminal (EOF) must be no")

    def testEverySourceCleansThroughItsTool(self):
        self.answers = ["y", ""]          # AUR cache: yes; AppMan clean: default (yes)
        self.cleanUp()
        self.assertEqual(self.ranCommands, [
            ["shelly", "purify", "standard", "--orphans", "--cache=1", "--aur-cache"],
            ["shelly", "purify", "flatpak"],
            ["/home/u/.local/bin/appman", "-c"],
        ])

    def testAurCacheIsKeptByDefault(self):
        self.answers = ["", "n"]
        self.cleanUp("--no-flatpak")
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--orphans", "--cache=1"]])

    def testNoTerminalAsksNothingDestructive(self):
        self.cleanUp("--no-flatpak")        # every input() raises EOFError
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--orphans", "--cache=1"]],
                         "only Shelly's purify, which asks (and cancels) on its own")

    def testOnlyPickedSources(self):
        self.cleanUp("--no-repo", "--no-aur", "--no-appman")
        self.assertEqual(self.ranCommands, [["shelly", "purify", "flatpak"]])
        self.assertEqual(self.prompts, [], "nothing to ask without AUR and AppMan")

    def testRepositoriesWithoutAurDontAskAboutTheAurCache(self):
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--orphans", "--cache=1"]])

    def testAppmanCleanOnlyWhenAppmanIsThere(self):
        self.cleanUp("--no-repo", "--no-aur", "--no-flatpak", appman=None)
        self.assertEqual(self.ranCommands, [])

    def testAssumeYesOnlyShowsTheCommands(self):
        self.cleanUp("-y")
        self.assertEqual(self.ranCommands, [])
        self.assertEqual(self.prompts, [])

    def testNoCleanup(self):
        self.cleanUp("--no-cleanup")
        self.assertEqual((self.ranCommands, self.prompts), ([], []))

    def testOldShellySkipsItsPartButNotAppman(self):
        self.version = "3.0.3"
        self.answers = ["y"]
        self.cleanUp()
        self.assertEqual(self.ranCommands, [["/home/u/.local/bin/appman", "-c"]])

    def testOrphansOnlyWhenPacmanListsSome(self):
        # Shelly 3.4.x's purify fails on --orphans with no orphans
        self.orphans = []
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--cache=1"]])
        self.ranCommands.clear()
        self.orphans = ["tlottie"]
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--orphans", "--cache=1"]])
        self.orphans = []
        self.assertEqual(cli.cleanupCommands(cli.parseOptions(["--no-flatpak"], "1.0"), None),
                         [["shelly", "purify", "standard", "--cache=1", "--aur-cache"]])

    def testPurifyFailureOffersPacman(self):
        self.orphans = ["tlottie", "ttf-fira-sans"]
        self.failing = {"shelly purify standard --orphans --cache=1"}
        self.answers = [""]                 # pacman fallback: default (yes)
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.ranCommands, [
            ["shelly", "purify", "standard", "--orphans", "--cache=1"],
            ["sudo", "pacman", "-Rns", "tlottie", "ttf-fira-sans"],
            ["sudo", "pacman", "-Scc"],
        ])
        self.assertIn("pacman -Scc", self.prompts[-1])

    def testPacmanFallbackDeclinedOrNoTerminal(self):
        self.orphans = []
        self.failing = {"shelly purify standard --cache=1"}
        self.answers = ["n"]
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")      # EOF = no
        self.assertEqual(self.ranCommands, [["shelly", "purify", "standard", "--cache=1"]] * 2)
        self.ranCommands.clear()
        self.answers = ["y"]
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.ranCommands[1:], [["sudo", "pacman", "-Scc"]], "no orphans: only the cache")

    def testNoPacmanFallbackWhenPurifyWorks(self):
        self.orphans = ["tlottie"]
        self.answers = ["y"]
        self.cleanUp("--no-aur", "--no-flatpak", "--no-appman")
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.ranCommands), 1)

    def testCleanupCommandsForTheHint(self):
        options = cli.parseOptions(["--no-flatpak"], "1.0")
        self.assertEqual(cli.cleanupCommands(options, None),
                         [["shelly", "purify", "standard", "--orphans", "--cache=1", "--aur-cache"]])

class TerminalTests(unittest.TestCase):
    """The default terminal lookup, with fake terminal executables on PATH."""

    def setUp(self):
        self.binDir = Path(tempfile.mkdtemp(prefix="terminals.", dir=TEMP_ROOT))
        self.configHome = Path(tempfile.mkdtemp(prefix="config.", dir=TEMP_ROOT))
        # The system's own applications and /etc/xdg must not leak in
        self.dataDir = Path(tempfile.mkdtemp(prefix="data.", dir=TEMP_ROOT))
        self.systemConfigDir = Path(tempfile.mkdtemp(prefix="xdg.", dir=TEMP_ROOT))
        (self.dataDir / "applications").mkdir()
        self.environment = mock.patch.dict(os.environ, {
            "PATH": str(self.binDir), "XDG_DATA_HOME": str(self.dataDir),
            "XDG_DATA_DIRS": str(self.dataDir), "XDG_CONFIG_DIRS": str(self.systemConfigDir),
        }, clear=False)
        self.environment.start()
        for variable in (terminal.OVERRIDE_VARIABLE, "TERMINAL", "XDG_CURRENT_DESKTOP"):
            os.environ.pop(variable, None)

    def tearDown(self):
        self.environment.stop()

    def install(self, *names):
        for name in names:
            executable = self.binDir / name
            executable.write_text("#!/bin/sh\n")
            executable.chmod(0o755)

    def setKdeTerminal(self, value):
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        (self.configHome / "kdeglobals").write_text(f"[General]\nTerminalApplication={value}\n")

    def command(self):
        return terminal.terminalCommand(["updater", "--wait"], self.configHome)

    def testKdeDefaultWinsOverEverythingButTheOverride(self):
        self.install("ghostty", "alacritty", "konsole", "xdg-terminal-exec")
        os.environ["TERMINAL"] = "alacritty"
        self.setKdeTerminal("ghostty")
        self.assertEqual(self.command(), ["ghostty", "-e", "updater", "--wait"])

    def testOverrideWins(self):
        self.install("ghostty", "kitty")
        self.setKdeTerminal("ghostty")
        os.environ[terminal.OVERRIDE_VARIABLE] = "kitty --single-instance"
        self.assertEqual(self.command(), ["kitty", "--single-instance", "updater", "--wait"])

    def testKdeSettingIsIgnoredOutsideKde(self):
        self.install("ghostty", "alacritty")
        (self.configHome / "kdeglobals").write_text("[General]\nTerminalApplication=ghostty\n")
        os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
        os.environ["TERMINAL"] = "alacritty"
        self.assertEqual(self.command()[0], "alacritty")

    def testXdgTerminalExecBeforeTerminalVariable(self):
        self.install("xdg-terminal-exec", "alacritty")
        os.environ["TERMINAL"] = "alacritty"
        self.assertEqual(self.command(), ["xdg-terminal-exec", "updater", "--wait"])

    def testTerminalVariable(self):
        self.install("foot", "alacritty")
        os.environ["TERMINAL"] = "foot"
        self.assertEqual(self.command(), ["foot", "updater", "--wait"])

    def testUninstalledChoiceFallsThrough(self):
        self.install("alacritty")
        self.setKdeTerminal("ghostty")
        self.assertEqual(self.command()[0], "alacritty")

    def testFallbackOrderStartsWithKonsole(self):
        self.install("xterm", "kitty", "konsole")
        self.assertEqual(self.command()[0], "konsole")

    def addApplication(self, desktopId, execLine, categories="System;TerminalEmulator;", extra=""):
        (self.dataDir / "applications" / desktopId).write_text(
            f"[Desktop Entry]\nType=Application\nName={desktopId}\nExec={execLine}\n"
            f"Categories={categories}\n{extra}")

    def testPlasma6TerminalService(self):
        """Plasma 6 saves the choice as a desktop id, not a command."""
        self.install("ghostty", "alacritty", "konsole")
        self.addApplication("com.mitchellh.ghostty.desktop", "ghostty --gtk-single-instance=true %U")
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        (self.configHome / "kdeglobals").write_text(
            "[General]\nTerminalService=com.mitchellh.ghostty.desktop\nTerminalApplication=alacritty\n")
        self.assertEqual(self.command(),
                         ["ghostty", "--gtk-single-instance=true", "-e", "updater", "--wait"])

    def testDistributionKdeglobals(self):
        """No user choice: the distribution's kdeglobals in /etc/xdg counts."""
        self.install("kitty", "konsole")
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        (self.systemConfigDir / "kdeglobals").write_text("[General]\nTerminalApplication=kitty\n")
        self.assertEqual(self.command()[0], "kitty")

    def testUserKdeglobalsBeatsDistribution(self):
        self.install("kitty", "foot")
        self.setKdeTerminal("foot")
        (self.systemConfigDir / "kdeglobals").write_text("[General]\nTerminalApplication=kitty\n")
        self.assertEqual(self.command()[0], "foot")

    def testXdgTerminalsListWithoutXdgTerminalExec(self):
        self.install("foot", "alacritty")
        self.addApplication("foot.desktop", "foot")
        os.environ["XDG_CURRENT_DESKTOP"] = "Hyprland"
        (self.configHome / "hyprland-xdg-terminals.list").write_text("# mine\nfoot.desktop\n")
        os.environ["TERMINAL"] = "alacritty"
        self.assertEqual(self.command()[0], "foot")

    def testDesktopsOwnTerminalFirst(self):
        self.install("ghostty", "konsole", "ptyxis")
        os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
        self.assertEqual(self.command()[0], "ptyxis")

    def testKdeWithoutKonsoleUsesTheInstalledTerminalApplication(self):
        """CachyOS KDE without Konsole: the distribution's installed terminal
        application, not the first name of our fixed list (ghostty)."""
        self.install("ghostty", "alacritty")
        self.addApplication("Alacritty.desktop", "alacritty")
        self.addApplication("com.mitchellh.ghostty.desktop", "ghostty")
        self.addApplication("org.kde.dolphin.desktop", "dolphin %u", categories="System;FileManager;")
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        self.assertEqual(self.command(), ["alacritty", "-e", "updater", "--wait"])

    def testInitialPreferenceRanksTerminalApplications(self):
        self.install("ghostty", "alacritty")
        self.addApplication("Alacritty.desktop", "alacritty")
        self.addApplication("com.mitchellh.ghostty.desktop", "ghostty", extra="InitialPreference=5\n")
        self.assertEqual(self.command()[0], "ghostty")

    def testHiddenOrBrokenEntriesAreSkipped(self):
        self.install("alacritty", "xterm")
        self.addApplication("Alacritty.desktop", "alacritty", extra="Hidden=true\n")
        self.addApplication("broken.desktop", "\"unterminated")
        self.addApplication("xterm.desktop", "xterm")
        self.assertEqual(self.command()[0], "xterm")    # alacritty is first in the fixed list

    def testExecuteArgumentsPerTerminal(self):
        cases = {"kitty": [], "foot": [], "wezterm": ["start", "--"], "gnome-terminal": ["--"],
                 "ptyxis": ["--"], "xfce4-terminal": ["-x"], "ghostty": ["-e"], "konsole": ["-e"]}
        for name, arguments in cases.items():
            self.assertEqual(terminal.withExecuteArguments([f"/usr/bin/{name}"], ["cmd"]),
                             [f"/usr/bin/{name}", *arguments, "cmd"])

    def testNoTerminalAtAll(self):
        self.assertIsNone(self.command())


class IntervalTests(unittest.TestCase):
    """The check interval: a systemd drop-in in the user's config."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="interval.", dir=TEMP_ROOT))
        self.dropIn = self.directory / "systemd/user/cachyos-shelly-update.timer.d/interval.conf"
        self.binDir = self.directory / "bin"
        self.binDir.mkdir()
        self.log = self.directory / "systemctl.log"
        fake = self.binDir / "systemctl"
        fake.write_text(f'#!/bin/sh\necho "$*" >> {self.log}\nexit ${{FAKE_SYSTEMCTL_EXIT:-0}}\n')
        fake.chmod(0o755)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch("shellyupdate.core.TIMER_DROP_IN_FILE", self.dropIn))
        self.stack.enter_context(
            mock.patch.dict(os.environ, {"PATH": f"{self.binDir}:{os.environ['PATH']}"}))

    def tearDown(self):
        self.stack.close()

    def run_(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            exitCode = cli.intervalCommand(list(arguments))
        return exitCode, output.getvalue()

    def testDefaultIsOneHourWithoutDropIn(self):
        self.assertEqual(core.timerIntervalHours(), 1)
        self.assertEqual(self.run_(), (0, "1h\n"))

    def testSetWritesDropInAndRestartsTheTimer(self):
        exitCode, _ = self.run_("6")
        self.assertEqual(exitCode, 0)
        text = self.dropIn.read_text()
        self.assertIn("OnUnitActiveSec=\nOnStartupSec=2min\nOnUnitActiveSec=6h\n", text)
        self.assertFalse(core.timerDropInNeedsRepair())
        self.assertEqual(core.timerIntervalHours(), 6)
        self.assertEqual(self.log.read_text().splitlines(),
                         ["--user daemon-reload", "--user restart cachyos-shelly-update.timer"])

    def testEveryChoiceRoundTrips(self):
        for hours in core.TIMER_INTERVAL_CHOICES:
            self.assertEqual(self.run_(f"{hours}h")[0], 0)
            self.assertEqual(core.timerIntervalHours(), hours)

    def testBackToDefaultRemovesTheDropIn(self):
        self.run_("12")
        self.run_("1")
        self.assertFalse(self.dropIn.exists())
        self.assertFalse(self.dropIn.parent.exists())

    def testInvalidValuesAreRefusedAndChangeNothing(self):
        self.run_("3")
        for bad in (["2"], ["0"], ["abc"], ["-1"], ["3", "6"], ["48"]):
            self.assertEqual(self.run_(*bad)[0], 1, bad)
        self.assertEqual(core.timerIntervalHours(), 3)

    def testTimerRestartFailureStillSaves(self):
        with mock.patch.dict(os.environ, {"FAKE_SYSTEMCTL_EXIT": "1"}):
            exitCode, output = self.run_("24")
        self.assertEqual(exitCode, 0)
        self.assertIn("next login", output)
        self.assertEqual(core.timerIntervalHours(), 24)

    def testStartupDelayMatchesTheTimerUnit(self):
        """The drop-in resets every time of the timer: the run after login
        must come back with the unit's own value."""
        unit = (Path(__file__).resolve().parent.parent / "data/cachyos-shelly-update.timer").read_text()
        self.assertIn(f"\nOnStartupSec={core.TIMER_STARTUP_DELAY}\n", unit)

    def testOldDropInNeedsRepair(self):
        self.assertFalse(core.timerDropInNeedsRepair())     # no drop-in
        self.dropIn.parent.mkdir(parents=True)
        self.dropIn.write_text("[Timer]\nOnUnitActiveSec=\nOnUnitActiveSec=3h\n")   # 2.4.0
        self.assertTrue(core.timerDropInNeedsRepair())
        self.assertEqual(self.run_("3")[0], 0)
        self.assertFalse(core.timerDropInNeedsRepair())
        self.assertEqual(core.timerIntervalHours(), 3)

    def testHandEditedDropInLastValueWins(self):
        self.dropIn.parent.mkdir(parents=True)
        self.dropIn.write_text("[Timer]\nOnUnitActiveSec=\nOnUnitActiveSec=3h\nOnUnitActiveSec=12h\n")
        self.assertEqual(core.timerIntervalHours(), 12)


class LockTests(unittest.TestCase):
    """Our single-instance lock: the timer skips, an interactive run waits."""

    def holdLock(self, seconds: float) -> None:
        import fcntl
        holder = core.openLockFile(core.LOCK_FILE)
        fcntl.flock(holder, fcntl.LOCK_EX)
        threading.Timer(seconds, os.close, args=(holder,)).start()

    def testCheckSkipsRightAway(self):
        self.holdLock(1)
        startTime = time.monotonic()
        self.assertIsNone(cli.acquireLock(0))
        self.assertLess(time.monotonic() - startTime, 0.5)
        time.sleep(1.2)

    def testInteractiveRunWaitsForTheCheck(self):
        self.holdLock(1)
        with mock.patch("sys.stdout"):
            lock = cli.acquireLock(10)
        if lock is None:
            self.fail("the lock was never acquired")
        os.close(lock)

    def testInteractiveRunGivesUp(self):
        self.holdLock(2)
        with mock.patch("sys.stdout"):
            self.assertIsNone(cli.acquireLock(0.6))
        time.sleep(1.6)


if __name__ == "__main__":
    unittest.main()
