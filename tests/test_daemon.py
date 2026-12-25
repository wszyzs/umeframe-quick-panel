import contextlib
import hashlib
import http.client
import io
import importlib.util
import json
import os
import signal
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "device"))

spec = importlib.util.spec_from_file_location("fht_qamd", ROOT / "device" / "fht_qamd.py")
fht_qamd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fht_qamd)


def write(p: Path, text, binary=False):
    p.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        p.write_bytes(text.encode() if isinstance(text, str) else text)
    else:
        p.write_text(text, encoding="utf-8")


class PanelTest(unittest.TestCase):
    def setUp(self):
        import uuid
        self.tmpdir = str(ROOT / '.tmp' / ('t-' + uuid.uuid4().hex))
        os.makedirs(self.tmpdir, exist_ok=True)
        self.home = Path(self.tmpdir)
        self.install = self.home / "install"
        write(self.install / "fht_qam.js", "// dummy\n")
        write(self.install / "VERSION", "0.2.0\n")
        write(self.install / "lang" / "zh" / "fht_settings", "ZHSETTINGS", True)
        write(self.install / "lang" / "zh" / "settings.rml", "ZH-RML")
        write(self.install / "lang" / "zh" / "simhei.ttf", "ZH-FONT", True)
        write(self.install / "driver_dummy.so", "hand_off_ controllers_with_hands_", True)

        cfg = self.home / ".config" / "frame-hand-tracking"
        write(cfg / "handtracking.conf",
              "# keep this comment\nenabled = 1\nbackend = meta\numetrack_backbone = cdsp_hmx\n")
        write(cfg / "driver.txt",
              "# driver\ncontrollers_with_hands = true\nhand_off_left = 0\n")
        write(cfg / "fast_hands", "60")
        share = self.home / ".local" / "share" / "frame-hand-tracking"
        write(share / "bin" / "fht-trackerd", "hand_off_left hand_force_left", True)
        write(share / "bin" / "fht_settings", "ENSETTINGS", True)
        write(share / "share" / "fht_settings" / "settings.rml", "EN-RML")
        write(share / "share" / "fht_settings" / "fonts" / "simhei.ttf", "EN-FONT", True)
        write(share / "VERSION", "UmeFrame 1.2.0\n")

        os.environ["FHT_QAM_NO_SYSTEMCTL"] = "1"
        os.environ["FHT_QAM_TEST_NO_UNINSTALL"] = "1"
        os.environ.pop("FRAMELY_PLUGIN_ID", None)
        os.environ.pop("FHT_QAM_UME_PATH", None)
        os.environ["FHT_QAM_UME_VERSION"] = "1.2.0"
        os.environ["FHT_QAM_DRIVER_PATH"] = str(self.install / "driver_dummy.so")
        os.environ["FHT_QAM_TRACKER_PATH"] = str(share / "bin" / "fht-trackerd")
        self.panel = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        self.panel.load_state()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---------- helpers
    def conf(self):
        return (self.home / ".config/frame-hand-tracking/handtracking.conf").read_text(encoding="utf-8")

    def driver(self):
        return (self.home / ".config/frame-hand-tracking/driver.txt").read_text(encoding="utf-8")

    def apply(self):
        r = self.panel.action({"action": "backup_apply"})
        self.assertTrue(r["ok"], r)
        return r

    def do(self, action, **kw):
        payload = {"action": action}
        payload.update(kw)
        return self.panel.action(payload)

    def wait_uninstall(self, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            progress = self.panel.uninstall_progress()
            if progress and (progress.get("done") or progress.get("error")) and not self.panel._uninstall_active:
                return progress
            time.sleep(0.02)
        self.fail("uninstall did not finish: %r" % (self.panel.uninstall_progress(),))

    def set_patch_versions(self, driver=None, tracker=None):
        driver_path = Path(os.environ["FHT_QAM_DRIVER_PATH"])
        driver_text = "hand_off_ controllers_with_hands_"
        if driver is not None:
            driver_text += " QP_PATCH_VERSION=%s" % driver
        write(driver_path, driver_text, True)
        tracker_path = Path(os.environ["FHT_QAM_TRACKER_PATH"])
        tracker_text = "hand_off_left hand_force_left"
        if tracker is not None:
            tracker_text += " QP_PATCH_VERSION=%s" % tracker
        write(tracker_path, tracker_text, True)
        self.panel._patch_version_cache = {}

    # ---------- tests
    def test_gate_and_backup(self):
        r = self.do("set_master", on=False)
        self.assertFalse(r["ok"])
        self.assertEqual(self.panel.read_enabled(), True)
        r = self.apply()
        self.assertFalse(r["hadBackup"])
        st = r["state"]
        self.assertTrue(st["backupExists"])
        self.assertTrue(st["modifiedApplied"])
        self.assertEqual(st["umeLang"], "en")
        self.assertTrue(st["perHand"])
        self.assertEqual(st["backend"], "CDSP HMX")
        self.assertEqual(st["model"], "Meta Quest 3")
        self.assertFalse(self.panel.marker_present())  # backup alone does not mark
        man = json.loads((self.panel.backup / "manifest.json").read_text())
        rels = {e["rel"] for e in man["files"] if e["existed"]}
        self.assertIn(".config/frame-hand-tracking/handtracking.conf", rels)
        self.assertIn(".local/share/frame-hand-tracking/bin/fht_settings", rels)
        self.assertIn(".local/share/frame-hand-tracking/share/fht_settings/settings.rml", rels)

    def test_master_writes_conf_and_marks(self):
        self.apply()
        r = self.do("set_master", on=False)
        self.assertTrue(r["ok"], r)
        self.assertFalse(self.panel.read_enabled())
        self.assertIn("# keep this comment", self.conf())
        self.assertIn("enabled = 0", self.conf())
        self.assertTrue(self.panel.marker_present())
        r = self.do("set_master", on=True)
        self.assertTrue(r["ok"])
        self.assertTrue(self.panel.read_enabled())

    def test_force_both_global_and_expiry(self):
        self.apply()
        self.panel.state()["cooldownMs"] = 300
        r = self.do("force", side="both")
        self.assertTrue(r["ok"], r)
        d = self.driver()
        self.assertIn("controllers_with_hands_left = false", d)
        self.assertIn("controllers_with_hands_right = false", d)
        self.assertEqual(r["state"]["force"]["mode"], "both")
        self.assertTrue(self.panel.marker_present())
        self.panel._end_force()
        d = self.driver()
        self.assertIn("controllers_with_hands_left = true", d)
        self.assertIn("controllers_with_hands_right = true", d)
        self.assertIsNone(self.panel.build_state()["force"])

    def test_force_requires_master_and_no_perm_off(self):
        self.apply()
        self.do("set_master", on=False)
        r = self.do("force", side="both")
        self.assertFalse(r["ok"])
        self.do("set_master", on=True)
        self.do("set_perm_off", side="right", on=True)
        r = self.do("force", side="both")
        self.assertFalse(r["ok"])

    def test_zero_cooldown_does_not_stick(self):
        self.apply()
        self.do("set_cooldown", sec=0)
        r = self.do("force", side="both")
        self.assertTrue(r["ok"])
        self.assertIsNone(r["state"]["force"])
        self.assertIn("controllers_with_hands_left = true", self.driver())

    def test_perhand_force_and_perms(self):
        self.apply()
        r = self.do("force", side="left")
        self.assertTrue(r["ok"], r)
        d = self.driver()
        self.assertIn("controllers_with_hands_left = false", d)
        self.assertIn("controllers_with_hands_right = true", d)
        self.panel._end_force()
        self.assertIn("controllers_with_hands_left = true", self.driver())

        r = self.do("set_perm_on", side="left", on=True)
        self.assertTrue(r["ok"], r)
        self.assertIn("controllers_with_hands_left = false", self.driver())
        r = self.do("set_perm_off", side="left", on=True)
        self.assertTrue(r["ok"])
        self.assertFalse(self.panel.state()["permanentEnableLeft"])
        self.assertIn("hand_off_left = 1", self.driver())
        self.assertIn("controllers_with_hands_left = true", self.driver())

    def test_both_perm_off_turns_master_off(self):
        self.apply()
        self.do("set_perm_off", side="left", on=True)
        r = self.do("set_perm_off", side="right", on=True)
        self.assertTrue(r["ok"], r)
        self.assertFalse(self.panel.read_enabled())
        st = self.panel.state()
        self.assertFalse(st["permanentOffLeft"])
        self.assertFalse(st["permanentOffRight"])
        self.assertTrue(self.panel.build_state()["popupBothOff"])

    def test_cooldown_clamped(self):
        self.apply()
        r = self.do("set_cooldown", sec=999)
        self.assertEqual(r["state"]["cooldownMs"], 60000)
        r = self.do("set_cooldown", sec=-3)
        self.assertEqual(r["state"]["cooldownMs"], 0)

    def test_restore_and_lang_preserved(self):
        driver_before = self.driver()
        self.apply()
        self.do("set_lang", lang="zh")
        self.do("set_master", on=False)
        self.do("set_perm_on", side="left", on=True)
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertNotIn("warning", r)
        self.assertTrue(self.panel.read_enabled())  # original enabled = 1
        self.assertEqual(self.driver(), driver_before)  # driver.txt byte-identical after restore
        self.assertFalse(self.panel.marker_present())
        self.assertFalse(self.panel.state()["modifiedApplied"])
        self.assertTrue(self.panel.state()["backupExists"])
        self.assertEqual(self.panel.state()["lang"], "zh")  # UI language untouched
        self.assertTrue(self.panel.build_state()["modifiedApplied"] is False)

    def test_restore_skips_language_assets_after_ume_upgrade(self):
        driver_before = self.driver()
        conf_before = self.conf()
        self.apply()
        self.do("set_master", on=False)
        self.do("set_perm_on", side="left", on=True)
        share = self.home / ".local/share/frame-hand-tracking"
        settings_bin = share / "bin/fht_settings"
        settings_rml = share / "share/fht_settings/settings.rml"
        write(settings_bin, b"UPGRADED-SETTINGS", True)
        write(settings_rml, "UPGRADED-RML")
        with self.assertLogs("fht-qam", level="WARNING") as logs:
            r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["warning"], fht_qamd.RESTORE_UPGRADE_WARNING)
        self.assertEqual(settings_bin.read_bytes(), b"UPGRADED-SETTINGS")
        self.assertEqual(settings_rml.read_text(encoding="utf-8"), "UPGRADED-RML")
        self.assertEqual(self.conf(), conf_before)
        self.assertEqual(self.driver(), driver_before)
        self.assertFalse(self.panel.state()["modifiedApplied"])
        self.assertTrue(any("language/settings" in line for line in logs.output))

    def test_restore_conf_failure_rolls_back_and_keeps_backup(self):
        self.apply()
        self.do("set_master", on=False)
        self.do("set_perm_on", side="left", on=True)
        conf_before = self.conf()
        driver_before = self.driver()
        fast_path = self.home / ".config/frame-hand-tracking/fast_hands"
        write(fast_path, "90")
        real_atomic_write = fht_qamd.atomic_write_bytes

        def fail_fast_hands(path, data, mode=None):
            if Path(path).name == "fast_hands":
                raise OSError("simulated restore failure")
            return real_atomic_write(path, data, mode)

        with mock.patch.object(fht_qamd, "atomic_write_bytes", side_effect=fail_fast_hands):
            r = self.do("restore")
        self.assertFalse(r["ok"])
        self.assertEqual(self.conf(), conf_before)
        self.assertEqual(self.driver(), driver_before)
        self.assertEqual(fast_path.read_text(encoding="utf-8"), "90")
        self.assertTrue(self.panel.state()["modifiedApplied"])
        self.assertTrue((self.panel.backup / "manifest.json").is_file())
        self.assertTrue(self.panel.marker_present())

    def test_uninstall_reports_staged_progress(self):
        self.apply()
        self.do("set_master", on=False)
        self.panel.uninstall_stage_delay = 0.02
        stop_event = threading.Event()
        self.panel.injector_stop_event = stop_event
        seen = []
        real_set_progress = self.panel._set_uninstall_progress

        def record_progress(phase, pct, detail, done=False, error=None, warning=None):
            result = real_set_progress(phase, pct, detail, done=done, error=error, warning=warning)
            seen.append((phase, pct, detail, done, error))
            return result

        with mock.patch.object(self.panel, "_set_uninstall_progress", side_effect=record_progress), \
                mock.patch.object(self.panel, "_spawn_self_removal") as spawn:
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            self.assertTrue(r["started"])
            progress = self.wait_uninstall()

        self.assertEqual(
            [(phase, pct) for phase, pct, _, _, _ in seen],
            [
                ("stopping_injector", 10),
                ("restoring_files", 40),
                ("cleaning_config", 60),
                ("removing_service", 80),
                ("done", 100),
            ],
        )
        self.assertTrue(stop_event.is_set())
        spawn.assert_called_once()
        self.assertEqual(progress["phase"], "done")
        self.assertEqual(progress["pct"], 100)
        self.assertTrue(progress["done"])
        self.assertIsNone(progress["error"])
        self.assertFalse(self.panel.state()["modifiedApplied"])
        self.assertFalse(self.panel.marker_present())
        self.assertTrue(self.panel.read_enabled())
        self.assertNotIn("hand_off_left", self.driver())
        self.assertNotIn("hand_off_left", self.conf())
        self.assertNotIn("controllers_with_hands", self.driver())
        self.assertIn("# keep this comment", self.conf())

        polled = self.do("uninstall_progress")
        self.assertTrue(polled["ok"], polled)
        self.assertEqual(polled["uninstallProgress"]["phase"], "done")
        self.assertEqual(polled["state"]["uninstallProgress"]["pct"], 100)

    def test_uninstall_restore_failure_aborts_before_backup_removal(self):
        self.apply()
        self.do("set_master", on=False)
        self.panel.uninstall_stage_delay = 0
        real_atomic_write = fht_qamd.atomic_write_bytes

        def fail_driver_txt(path, data, mode=None):
            if Path(path).name == "driver.txt":
                raise OSError("simulated uninstall restore failure")
            return real_atomic_write(path, data, mode)

        with mock.patch.object(fht_qamd, "atomic_write_bytes", side_effect=fail_driver_txt), \
                mock.patch.object(self.panel, "_spawn_self_removal") as spawn:
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            self.assertTrue(r["started"])
            progress = self.wait_uninstall()
        self.assertEqual(progress["phase"], "error")
        self.assertEqual(progress["pct"], 40)
        self.assertTrue(progress["done"])
        self.assertIn("restore failed; uninstall aborted", progress["error"])
        spawn.assert_not_called()
        self.assertTrue(self.panel.state()["modifiedApplied"])
        self.assertTrue((self.panel.backup / "manifest.json").is_file())
        self.assertTrue(self.panel.marker_present())

    def test_uninstall_without_backup_warns_and_cleans_up(self):
        unit = self.home / ".config/systemd/user/fht-qam.service"
        write(unit, "[Unit]\nDescription=test\n")
        self.panel.uninstall_stage_delay = 0
        with mock.patch.object(self.panel, "_spawn_self_removal") as spawn:
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            self.assertTrue(r["started"])
            progress = self.wait_uninstall()
        spawn.assert_called_once()
        self.assertEqual(progress["phase"], "done")
        self.assertEqual(progress["pct"], 100)
        self.assertTrue(progress["done"])
        self.assertIsNone(progress["error"])
        self.assertEqual(progress["warning"], fht_qamd.UNINSTALL_NO_BACKUP_WARNING)
        self.assertFalse(self.install.exists())
        self.assertFalse(self.panel.qp_cfg.exists())
        self.assertFalse(self.panel.backup.exists())
        self.assertTrue(unit.exists())  # helper stops the active unit before removing it

    def test_uninstall_without_backup_clears_global_controllers_with_hands(self):
        write(self.panel._driver_path(),
              "# keep driver comment\ncontrollers_with_hands = false\nhand_off_left = 0\nkeep_me = yes\n")
        self.panel.uninstall_stage_delay = 0
        with mock.patch.object(self.panel, "_spawn_self_removal") as spawn:
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            progress = self.wait_uninstall()
        spawn.assert_called_once()
        self.assertEqual(progress["phase"], "done")
        self.assertEqual(progress["warning"], fht_qamd.UNINSTALL_NO_BACKUP_WARNING)
        driver_text = self.driver()
        self.assertNotIn("controllers_with_hands", driver_text)
        self.assertNotIn("hand_off_left", driver_text)
        self.assertIn("keep_me = yes", driver_text)
        self.assertIn("# keep driver comment", driver_text)

    def test_uninstall_reports_done_after_resource_cleanup(self):
        self.apply()
        unit = self.home / ".config/systemd/user/fht-qam.service"
        write(unit, "[Unit]\nDescription=test\n")
        self.panel.uninstall_stage_delay = 0
        state = {"spawned": False, "done_checked": False}

        def spawn():
            state["spawned"] = True

        real_set_progress = self.panel._set_uninstall_progress

        def record_progress(phase, pct, detail, done=False, error=None, warning=None):
            if phase == "done":
                state["done_checked"] = True
                self.assertFalse(state["spawned"])
                self.assertFalse(self.install.exists())
                self.assertFalse(self.panel.qp_cfg.exists())
                self.assertFalse(self.panel.backup.exists())
                self.assertTrue(unit.exists())
            return real_set_progress(phase, pct, detail, done=done, error=error, warning=warning)

        with mock.patch.object(self.panel, "_spawn_self_removal", side_effect=spawn), \
                mock.patch.object(self.panel, "_set_uninstall_progress", side_effect=record_progress):
            self.assertTrue(self.do("uninstall")["ok"])
            progress = self.wait_uninstall()
        self.assertEqual(progress["phase"], "done")
        self.assertTrue(state["spawned"])
        self.assertTrue(state["done_checked"])

    def test_uninstall_stage_delay_default_and_env_clamp(self):
        self.assertEqual(fht_qamd.DEFAULT_UNINSTALL_STAGE_DELAY, 0.55)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FHT_QAM_UNINSTALL_STAGE_DELAY", None)
            fresh = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
            self.assertAlmostEqual(fresh.uninstall_stage_delay, 0.55)
            for raw, expected in (("0.12", 0.12), ("99", 5.0), ("-3", 0.0), ("bogus", 0.55), ("nan", 0.55)):
                os.environ["FHT_QAM_UNINSTALL_STAGE_DELAY"] = raw
                fresh = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
                self.assertAlmostEqual(fresh.uninstall_stage_delay, expected, msg=raw)

    def test_uninstall_done_hold_keeps_api_alive_before_teardown_and_spawn(self):
        self.apply()
        self.panel.uninstall_stage_delay = 0
        stop_event = threading.Event()
        self.panel.injector_stop_event = stop_event
        timeline = {}
        real_set_progress = self.panel._set_uninstall_progress
        real_stop_injector = self.panel._stop_injector_and_wait

        def record_progress(phase, pct, detail, done=False, error=None, warning=None):
            result = real_set_progress(phase, pct, detail, done=done, error=error, warning=warning)
            if phase == "done":
                timeline["done"] = time.monotonic()
            return result

        def stop_injector():
            timeline["stop_start"] = time.monotonic()
            real_stop_injector()
            timeline["stop_end"] = time.monotonic()

        def spawn():
            timeline["spawn"] = time.monotonic()

        with mock.patch.object(self.panel, "_set_uninstall_progress", side_effect=record_progress), \
                mock.patch.object(self.panel, "_stop_injector_and_wait", side_effect=stop_injector), \
                mock.patch.object(self.panel, "_spawn_self_removal", side_effect=spawn):
            self.assertTrue(self.do("uninstall")["ok"])
            polled = None
            deadline = time.time() + 3
            while time.time() < deadline:
                polled = self.do("uninstall_progress")
                if polled.get("uninstallProgress", {}).get("phase") == "done":
                    break
                time.sleep(0.02)
            self.assertEqual(polled["uninstallProgress"]["phase"], "done")
            self.assertTrue(polled["uninstallProgress"]["done"])
            self.assertEqual(polled["uninstallProgress"]["pct"], 100)
            time.sleep(0.25)
            mid = self.do("uninstall_progress")
            self.assertTrue(mid["ok"])
            self.assertEqual(mid["uninstallProgress"]["phase"], "done")
            self.assertNotIn("stop_start", timeline)
            self.assertNotIn("spawn", timeline)
            self.assertFalse(stop_event.is_set())
            progress = self.wait_uninstall(timeout=4)

        self.assertEqual(progress["phase"], "done")
        self.assertTrue(progress["done"])
        self.assertIn("stop_start", timeline)
        self.assertIn("spawn", timeline)
        self.assertGreaterEqual(timeline["stop_start"] - timeline["done"], 1.05)
        self.assertGreaterEqual(timeline["spawn"], timeline["stop_start"])
        self.assertTrue(stop_event.is_set())

    def test_sigterm_during_uninstall_done_hold_still_spawns_self_removal(self):
        self.apply()
        unit = self.home / ".config/systemd/user/fht-qam.service"
        write(unit, "[Unit]\nDescription=test\n")
        self.panel.uninstall_stage_delay = 0
        stop_event = threading.Event()
        cleanup_event = threading.Event()
        cleanup_event.set()
        self.panel.injector_stop_event = stop_event
        self.panel.injector_cleanup_event = cleanup_event
        server = mock.Mock()
        commands = []
        spawned = threading.Event()

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            for unit_file in self.panel._unit_files():
                if unit_file.exists():
                    unit_file.unlink()
            spawned.set()
            return mock.Mock(returncode=0)

        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_UNINSTALL": "0"}), \
                mock.patch.object(fht_qamd.subprocess, "run", side_effect=fake_run):
            self.assertTrue(self.do("uninstall")["ok"])
            deadline = time.time() + 2
            while time.time() < deadline:
                progress = self.panel.uninstall_progress()
                if progress and progress.get("phase") == "done":
                    break
                time.sleep(0.01)
            self.assertEqual(self.panel.uninstall_progress()["phase"], "done")
            self.assertTrue(self.panel._uninstall_active)
            handler = fht_qamd.make_stop_handler(stop_event, [server])
            started = time.monotonic()
            handler(signal.SIGTERM, None)
            self.assertTrue(stop_event.is_set())
            fht_qamd.shutdown_background(self.panel, None, cleanup_event, server)
            elapsed = time.monotonic() - started

        self.assertTrue(spawned.is_set(), "self-removal was not spawned after SIGTERM")
        self.assertFalse(unit.exists(), "self-removal unit cleanup did not complete")
        self.assertEqual(len(commands), 1, commands)
        script = commands[0][-1]
        self.assertLess(script.index("stop fht-qam.service"), script.index("rm -f"))
        self.assertLess(script.index("rm -f"), script.index("daemon-reload"))
        self.assertIn(str(unit), script)
        self.assertGreaterEqual(elapsed, 0.9)
        self.assertLess(elapsed, 4.0)
        self.assertEqual(self.panel.uninstall_progress()["phase"], "done")
        self.assertFalse(self.panel._uninstall_active)
        self.assertTrue(server.shutdown.called)

    def test_uninstall_cleanup_failure_keeps_backup_and_marker(self):
        self.apply()
        self.do("set_master", on=False)
        self.panel.uninstall_stage_delay = 0
        real_remove = self.panel._remove_owned_tree

        def fail_config(path):
            if Path(path).resolve() == self.panel.qp_cfg.resolve():
                raise OSError("simulated cleanup failure")
            return real_remove(path)

        with mock.patch.object(self.panel, "_remove_owned_tree", side_effect=fail_config), \
                mock.patch.object(self.panel, "_spawn_self_removal") as spawn:
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            progress = self.wait_uninstall()
        self.assertEqual(progress["phase"], "error")
        self.assertIn("cleanup failed", progress["error"])
        spawn.assert_not_called()
        self.assertTrue((self.panel.backup / "manifest.json").is_file())
        self.assertTrue(self.panel.marker_present())

    def test_self_removal_orders_stop_before_unit_removal(self):
        unit = self.home / ".config/systemd/user/fht-qam.service"
        write(unit, "[Unit]\nDescription=test\n")
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_UNINSTALL": "0"}), \
                mock.patch.object(fht_qamd.subprocess, "run") as runner:
            runner.return_value = mock.Mock(returncode=0)
            self.panel._spawn_self_removal()
        runner.assert_called_once()
        cmd = runner.call_args[0][0]
        self.assertEqual(cmd[0], "systemd-run")
        script = cmd[-1]
        self.assertLess(script.index("stop fht-qam.service"), script.index("rm -f"))
        self.assertLess(script.index("rm -f"), script.index("daemon-reload"))
        self.assertIn("fht-qam.service", script)
        self.assertNotIn("framely", script)

    def test_framely_plugin_marker_detection_and_env_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRAMELY_PLUGIN_ID", None)
            self.assertIsNone(self.panel.framely_plugin_id())
            marker = self.install / fht_qamd.FRAMELY_MARKER_FILE
            write(marker, "custom.framely-id\n")
            self.assertEqual(self.panel.framely_plugin_id(), "custom.framely-id")
            write(marker, '{"id": "json.framely-id"}\n')
            self.assertEqual(self.panel.framely_plugin_id(), "json.framely-id")
            write(marker, "../../not-a-plugin\n")
            self.assertIsNone(self.panel.framely_plugin_id())
            os.environ["FRAMELY_PLUGIN_ID"] = "env.framely-id"
            self.assertEqual(self.panel.framely_plugin_id(), "env.framely-id")
            os.environ["FRAMELY_PLUGIN_ID"] = "../bad"
            self.assertIsNone(self.panel.framely_plugin_id())

    def test_framely_self_removal_command_runs_after_cleanup_and_stop(self):
        unit = self.home / ".config/systemd/user/fht-qam.service"
        write(unit, "[Unit]\nDescription=test\n")
        env = {"FHT_QAM_TEST_NO_UNINSTALL": "0", "FRAMELY_PLUGIN_ID": "custom.framely"}
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(fht_qamd.subprocess, "run") as runner:
            runner.return_value = mock.Mock(returncode=0)
            self.panel._spawn_self_removal()
        runner.assert_called_once()
        cmd = runner.call_args[0][0]
        self.assertEqual(cmd[0], "systemd-run")
        script = cmd[-1]
        stop_index = script.index("stop fht-qam.service")
        remove_index = script.index("rm -f")
        reload_index = script.index("daemon-reload")
        framely_index = script.index("framely call plugin.uninstall")
        self.assertLess(stop_index, remove_index)
        self.assertLess(remove_index, reload_index)
        self.assertLess(reload_index, framely_index)
        self.assertIn(
            "/var/lib/framely/current/bin/framely call plugin.uninstall '{\"plugin\":\"custom.framely\",\"force\":true}'",
            script,
        )
        self.assertIn("timeout %d" % fht_qamd.FRAMELY_UNINSTALL_TIMEOUT, script)
        self.assertIn("[ -x /var/lib/framely/current/bin/framely ]", script)

    def test_framely_self_removal_fallback_includes_notification(self):
        env = {"FHT_QAM_TEST_NO_UNINSTALL": "0", "FRAMELY_PLUGIN_ID": "fallback.framely"}
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(fht_qamd.subprocess, "run", side_effect=OSError("no systemd-run")), \
                mock.patch.object(fht_qamd.subprocess, "Popen") as popen:
            self.panel._spawn_self_removal()
        popen.assert_called_once()
        args, kwargs = popen.call_args
        fallback = args[0][-1]
        self.assertLess(fallback.index("stop fht-qam.service"), fallback.index("rm -f"))
        self.assertLess(fallback.index("rm -f"), fallback.index("framely call plugin.uninstall"))
        self.assertIn("'{\"plugin\":\"fallback.framely\",\"force\":true}'", fallback)
        self.assertTrue(kwargs.get("start_new_session"))

    def test_non_framely_uninstall_self_removal_has_no_framely_call(self):
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_UNINSTALL": "0"}, clear=False), \
                mock.patch.object(fht_qamd.subprocess, "run") as runner:
            os.environ.pop("FRAMELY_PLUGIN_ID", None)
            runner.return_value = mock.Mock(returncode=0)
            self.panel._spawn_self_removal()
        script = runner.call_args[0][0][-1]
        self.assertNotIn("framely", script)
        self.assertNotIn("timeout 20", script)

    def test_framely_uninstall_shell_avoids_systemd_env_expansion(self):
        script = self.panel._framely_uninstall_shell("custom.framely")
        self.assertNotIn("_fht_fr", script)
        self.assertNotIn("${", script)
        self.assertRegex(
            script,
            r"timeout \d+ .*plugin\.uninstall.*; echo \"fht-qam: framely plugin\.uninstall rc=\$\?\";",
        )

    def test_uninstall_captures_framely_marker_before_cleanup(self):
        write(self.install / fht_qamd.FRAMELY_MARKER_FILE, "marker.framely\n")
        self.panel.uninstall_stage_delay = 0
        calls = []

        def spawn(*args):
            calls.append(args)
            self.assertFalse(self.install.exists())

        with mock.patch.object(self.panel, "_spawn_self_removal", side_effect=spawn):
            self.assertTrue(self.do("uninstall")["ok"])
            progress = self.wait_uninstall()
        self.assertEqual(progress["phase"], "done")
        self.assertEqual(calls, [("marker.framely",)])

    def test_root_installer_writes_framely_marker_only_in_framely_mode(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn(".framely-managed", text)
        self.assertIn("FRAMELY_PLUGIN_ID:-ume.umeframe-quick-panel", text)
        self.assertIn('rm -f "$INSTALL_DIR/.framely-managed"', text)

    def test_restore_rejects_tampered_backup(self):
        self.apply()
        self.do("set_master", on=False)
        bp = self.panel.backup / "files/.config/frame-hand-tracking/handtracking.conf"
        bp.write_text("tampered", encoding="utf-8")
        r = self.do("restore")
        self.assertFalse(r["ok"])
        self.assertFalse(self.panel.read_enabled())  # live file untouched
        self.assertTrue(self.panel.state()["modifiedApplied"])

    def test_restore_fresh_resets_settings_for_next_start(self):
        driver_before = self.driver()
        self.apply()
        self.do("set_cooldown", sec=30)
        self.do("set_protection", disabled=True)
        self.do("set_find_boost", on=True)
        self.do("set_lang", lang="zh")
        self.do("set_perm_off", side="left", on=True)
        self.assertTrue(self.panel.marker_present())

        r = self.do("restore_fresh")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["restored"])
        self.assertEqual(self.driver(), driver_before)
        self.assertIn("# keep this comment", self.conf())
        self.assertFalse(self.panel.marker_present())
        self.assertTrue(self.panel.backup_exists())

        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        st = restarted.build_state()
        self.assertEqual(st["cooldownMs"], fht_qamd.DEFAULT_COOLDOWN_MS)
        self.assertFalse(st["protectionDisabled"])
        self.assertFalse(st["findBoost"])
        self.assertFalse(st["permanentOffLeft"])
        self.assertFalse(st["modifiedApplied"])
        self.assertEqual(st["lang"], "en")
        restarted.on_start()
        self.assertEqual(self.driver(), driver_before)
        self.assertIn("# keep this comment", self.conf())

        repeat = restarted.action({"action": "restore_fresh"})
        self.assertTrue(repeat["ok"], repeat)
        self.assertFalse(repeat["restored"])

    def test_restore_fresh_persists_defaults_when_called_directly(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.do("set_protection", disabled=True)
        self.do("set_find_boost", on=True)
        self.do("set_lang", lang="zh")
        self.do("set_perm_off", side="left", on=True)
        self.panel.act_restore_fresh()
        raw = json.loads(self.panel.state_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["cooldownMs"], fht_qamd.DEFAULT_COOLDOWN_MS)
        self.assertFalse(raw["protectionDisabled"])
        self.assertFalse(raw["findBoost"])
        self.assertFalse(raw["permanentOffLeft"])
        self.assertFalse(raw["modifiedApplied"])
        self.assertEqual(raw["lang"], "en")
        self.assertIsNone(raw["force"])
        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        st = restarted.build_state()
        self.assertEqual(st["cooldownMs"], fht_qamd.DEFAULT_COOLDOWN_MS)
        self.assertFalse(st["protectionDisabled"])
        self.assertEqual(st["lang"], "en")

    def test_restore_only_cli_writes_default_state_file(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.do("set_protection", disabled=True)
        self.do("set_lang", lang="zh")
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fht_qamd.main(["--restore-only", "--home", str(self.home)])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertTrue(self.panel.state_file.is_file())
        raw = json.loads(self.panel.state_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["cooldownMs"], fht_qamd.DEFAULT_COOLDOWN_MS)
        self.assertFalse(raw["protectionDisabled"])
        self.assertEqual(raw["lang"], "en")
        self.assertFalse(raw["modifiedApplied"])

    def test_restore_fresh_handles_lost_state_and_residual_marker(self):
        driver_before = self.driver()
        self.apply()
        self.do("set_master", on=False)
        self.do("set_perm_off", side="left", on=True)
        self.panel.state_file.unlink()
        self.panel._state = None
        self.panel.load_state()
        self.assertTrue(self.panel.marker_present())
        self.assertTrue(self.panel.build_state()["residual"])

        r = self.do("restore_fresh")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["restored"])
        self.assertTrue(self.panel.read_enabled())
        self.assertEqual(self.driver(), driver_before)
        self.assertFalse(self.panel.marker_present())

    def test_restore_fresh_detects_live_drift_without_marker(self):
        self.apply()
        self.do("set_master", on=False)
        self.panel.marker.unlink()
        self.panel.state_file.unlink()
        self.panel._state = None
        self.panel.load_state()
        self.assertFalse(self.panel.marker_present())

        r = self.do("restore_fresh")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["restored"])
        self.assertTrue(self.panel.read_enabled())

    def test_restore_only_cli_restores_with_daemon_dead(self):
        driver_before = self.driver()
        self.apply()
        self.do("set_cooldown", sec=30)
        self.do("set_protection", disabled=True)
        self.do("set_lang", lang="zh")
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fht_qamd.main(["--restore-only", "--home", str(self.home)])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("restored", out.getvalue())
        self.assertIn("# keep this comment", self.conf())
        self.assertTrue(self.panel.read_enabled())
        self.assertEqual(self.driver(), driver_before)
        self.assertFalse(self.panel.marker_present())

        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        st = restarted.build_state()
        self.assertEqual(st["cooldownMs"], fht_qamd.DEFAULT_COOLDOWN_MS)
        self.assertFalse(st["protectionDisabled"])
        self.assertEqual(st["lang"], "en")
        self.assertFalse(st["modifiedApplied"])

    def test_lang_sync_zh_and_en(self):
        self.apply()
        self.do("set_lang", lang="zh")
        r = self.do("lang_sync")
        self.assertTrue(r["ok"], r)
        share = self.home / ".local/share/frame-hand-tracking"
        self.assertEqual((share / "bin/fht_settings").read_bytes(), b"ZHSETTINGS")
        self.assertEqual((share / "share/fht_settings/settings.rml").read_text(), "ZH-RML")
        self.assertEqual(r["state"]["umeLang"], "zh")
        self.assertTrue(self.panel.marker_present())
        self.do("set_lang", lang="en")
        r = self.do("lang_sync")
        self.assertTrue(r["ok"], r)
        self.assertEqual((share / "bin/fht_settings").read_bytes(), b"ENSETTINGS")
        self.assertEqual(r["state"]["umeLang"], "en")

    def test_restart_protection(self):
        self.apply()
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        write(self.home / ".config/frame-hand-tracking/fast_hands", "90")
        calls = []
        self.panel._set_fast_hands = lambda rate: calls.append(rate) or True
        self.panel.on_start()
        st = self.panel.build_state()
        self.assertFalse(st["permanentEnableLeft"])
        self.assertFalse(st["permanentEnableRight"])
        self.assertEqual(calls, [60])
        self.assertTrue(st["restartNotice"])
        self.assertIn("controllers_with_hands_left = true", self.driver())

    def test_restart_no_protection(self):
        self.apply()
        self.do("set_protection", disabled=True)
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        calls = []
        self.panel._set_fast_hands = lambda rate: calls.append(rate) or True
        self.panel.on_start()
        st = self.panel.build_state()
        self.assertTrue(st["permanentEnableLeft"])
        self.assertTrue(st["permanentEnableRight"])
        self.assertEqual(calls, [])


    def test_fast_hands_90_disables_mode_controls(self):
        self.apply()
        fh = self.home / ".config/frame-hand-tracking/fast_hands"
        write(fh, "90")
        st = self.panel.build_state()
        self.assertEqual(st["umeframeHz"], 90)
        for act, kw in (("set_master", {"on": False}), ("force", {"side": "both"}),
                        ("set_perm_on", {"side": "left", "on": True}),
                        ("set_perm_off", {"side": "left", "on": True}),
                        ("set_cooldown", {"sec": 5})):
            r = self.do(act, **kw)
            self.assertFalse(r["ok"], (act, r))
            self.assertIn("90Hz", r["error"])
        # non-mode actions stay available
        self.assertTrue(self.do("set_protection", disabled=True)["ok"])
        self.assertTrue(self.do("set_lang", lang="zh")["ok"])
        # switching back restores the controls automatically
        write(fh, "60")
        self.assertTrue(self.do("set_master", on=False)["ok"])
        self.assertTrue(self.do("set_cooldown", sec=5)["ok"])
        # 90 -> off / missing file must clear the gating state too (not stay 90)
        write(fh, "90")
        self.assertEqual(self.panel.build_state()["umeframeHz"], 90)
        write(fh, "off")
        self.assertEqual(self.panel.build_state()["umeframeHz"], 60)
        write(fh, "90")
        fh.unlink()
        st = self.panel.build_state()
        self.assertEqual(st["umeframeHz"], 60)
        self.assertTrue(self.do("set_master", on=True)["ok"])

    def test_steamvr_bus_signal_triggers_protection(self):
        """SteamVR start is detected from the systemd user bus signal (no polling)."""
        self.assertTrue(fht_qamd.is_bus_message_start("‣ Type=signal  Endian=l"))
        self.assertTrue(fht_qamd.is_bus_message_start("# Type=signal  Endian=l"))
        self.assertFalse(fht_qamd.is_bus_message_start("  Sender=:1.1  Path=/x"))
        blk = """‣ Type=signal  Endian=l  Flags=1  Version=1 Cookie=-1  Timestamp="x"
  Sender=:1.1  Path=/org/freedesktop/systemd1/unit/steamvr_2eservice  Interface=org.freedesktop.DBus.Properties  Member=PropertiesChanged
  MESSAGE "sa{sv}as" {
          STRING "org.freedesktop.systemd1.Unit";
          ARRAY "{sv}" {
                  DICT_ENTRY "sv" {
                          STRING "ActiveState";
                          VARIANT "s" {
                                  STRING "active";
                          };
                  };
          };
  };"""
        self.assertTrue(fht_qamd.steamvr_active_signal(blk))
        self.assertFalse(fht_qamd.steamvr_active_signal(blk.replace('"active"', '"inactive"')))
        self.assertFalse(fht_qamd.steamvr_active_signal(blk.replace("steamvr_2eservice", "other_2eservice")))
        self.assertFalse(fht_qamd.steamvr_active_signal(blk.replace("PropertiesChanged", "UnitNew")))

        self.apply()
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        write(self.home / ".config/frame-hand-tracking/fast_hands", "90")
        calls = []
        self.panel._set_fast_hands = lambda rate: calls.append(rate) or True
        w = fht_qamd.SteamVRWatcher(self.panel, threading.Event())
        w._block(blk.splitlines())
        time.sleep(0.2)
        st = self.panel.build_state()
        self.assertFalse(st["permanentEnableLeft"])
        self.assertFalse(st["permanentEnableRight"])
        self.assertEqual(calls, [60])
        self.assertTrue(st["restartNotice"])

        # protection disabled: SteamVR becoming active must leave everything alone
        write(self.home / ".config/frame-hand-tracking/fast_hands", "60")
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        write(self.home / ".config/frame-hand-tracking/fast_hands", "90")
        self.do("set_protection", disabled=True)
        calls.clear()
        w._last_trigger = 0.0
        w._block(blk.splitlines())
        time.sleep(0.2)
        st = self.panel.build_state()
        self.assertTrue(st["permanentEnableLeft"])
        self.assertTrue(st["permanentEnableRight"])
        self.assertEqual(calls, [])


    def test_perm_off_stops_tracker_side_via_handtracking_conf(self):
        hand_before = self.conf()
        self.apply()
        self.do("set_perm_off", side="left", on=True)
        c = self.panel._read_text(".config/frame-hand-tracking/handtracking.conf")
        self.assertIn("hand_off_left = 1", c)
        self.assertIn("hand_off_right = 0", c)
        self.assertIn("# keep this comment", c)   # comments/other keys preserved
        self.assertIn("enabled = 1", c)
        self.do("set_perm_off", side="left", on=False)
        c = self.panel._read_text(".config/frame-hand-tracking/handtracking.conf")
        self.assertIn("hand_off_left = 0", c)
        # both off -> master off, switches reset, tracker keys cleared
        self.do("set_perm_off", side="left", on=True)
        r = self.do("set_perm_off", side="right", on=True)
        self.assertTrue(r["ok"], r)
        c = self.panel._read_text(".config/frame-hand-tracking/handtracking.conf")
        self.assertIn("enabled = 0", c)
        self.assertIn("hand_off_left = 0", c)
        self.assertIn("hand_off_right = 0", c)
        self.do("set_master", on=True)
        # restore brings the original handtracking.conf back byte-for-byte
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.conf(), hand_before)

    def test_unpatched_tracker_patched_driver_falls_back_global(self):
        stock_tracker = self.home / ".local/share/frame-hand-tracking/bin/fht-trackerd"
        write(stock_tracker, "UME_TRACKERD_NO_PATCH", True)
        os.environ["FHT_QAM_TRACKER_PATH"] = str(stock_tracker)

        self.apply()
        self.assertFalse(self.panel.build_state()["perHand"])
        self.assertNotIn("hand_off_left", self.driver())
        self.assertNotIn("hand_off_left", self.conf())

        r = self.do("set_perm_on", side="left", on=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "Per-hand control needs the driver and tracker patches")

        r = self.do("force", side="both")
        self.assertTrue(r["ok"], r)
        d = self.driver()
        self.assertIn("controllers_with_hands = false", d)
        self.assertNotIn("controllers_with_hands_left", d)
        self.assertNotIn("hand_off_left", d)
        self.assertNotIn("hand_off_left", self.conf())

        driver_path = self.home / ".config/frame-hand-tracking/driver.txt"
        write(driver_path, "# residual comment\n" + d + "hand_off_left = 1\ncontrollers_with_hands_left = false\n")
        self.panel._end_force()
        d = self.driver()
        self.assertIn("# residual comment", d)
        self.assertIn("controllers_with_hands = true", d)
        self.assertNotIn("controllers_with_hands_left", d)
        self.assertNotIn("hand_off_left", d)
        before = d
        self.panel._apply_side_keys()
        self.assertEqual(self.driver(), before)

        hand_path = self.home / ".config/frame-hand-tracking/handtracking.conf"
        write(hand_path, self.conf() + "hand_off_left = 1\nhand_force_left = 1\n")
        self.panel._apply_tracker_keys()
        c = self.conf()
        self.assertIn("# keep this comment", c)
        for key in ("hand_off_left", "hand_off_right", "hand_force_left", "hand_force_right"):
            self.assertIn("%s = 0" % key, c)
        before = c
        self.panel._apply_tracker_keys()
        self.assertEqual(self.conf(), before)


    def test_stream_start_suspends_and_end_restores(self):
        self.apply()
        write(self.home / ".config/frame-hand-tracking/fast_hands", "60")
        self.do("set_cooldown", sec=30)
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        self.assertTrue(self.do("force", side="both")["ok"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.panel.on_stream_change(True)
        st = self.panel.build_state()
        self.assertTrue(st["streaming"])
        self.assertFalse(st["permanentEnableLeft"])
        self.assertFalse(st["permanentEnableRight"])
        self.assertIsNone(st["force"])
        self.assertEqual(st["streamSuspend"], {"permanentEnableLeft": True, "permanentEnableRight": True})
        self.assertIn("controllers_with_hands_left = true", self.driver())
        self.assertIn("controllers_with_hands_right = true", self.driver())
        # while streaming, hand-priority controls are rejected
        self.assertFalse(self.do("set_perm_on", side="left", on=True)["ok"])
        self.assertFalse(self.do("force", side="both")["ok"])
        # permanent disable (giving the side to the controller) is still allowed
        self.assertTrue(self.do("set_perm_off", side="left", on=True)["ok"])
        self.do("set_perm_off", side="left", on=False)
        # stream ends -> exactly what was on before comes back
        self.panel.on_stream_change(False)
        st = self.panel.build_state()
        self.assertFalse(st["streaming"])
        self.assertTrue(st["permanentEnableLeft"])
        self.assertTrue(st["permanentEnableRight"])
        self.assertIsNone(st["streamSuspend"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.assertIn("controllers_with_hands_right = false", self.driver())

    def test_stream_reconcile_after_daemon_restart(self):
        self.apply()
        self.do("set_perm_on", side="left", on=True)
        # daemon was down while the stream started: driver left stream.state = 1
        write(self.home / ".config" / "fht-qam" / "stream.state", "1\n")
        self.panel.load_state()
        self.panel.reconcile_stream_state()
        st = self.panel.build_state()
        self.assertTrue(st["streaming"])
        self.assertFalse(st["permanentEnableLeft"])
        # stream ended while the daemon was still down
        write(self.home / ".config" / "fht-qam" / "stream.state", "0\n")
        self.panel.reconcile_stream_state()
        st = self.panel.build_state()
        self.assertFalse(st["streaming"])
        self.assertTrue(st["permanentEnableLeft"])


    def test_force_signals_find_boost(self):
        self.apply()
        calls = []
        self.panel._signal_find_boost = lambda mask, ms=1500: calls.append((mask, ms))
        self.assertTrue(self.do("set_find_boost", on=True)["ok"])
        self.do("set_cooldown", sec=5)
        r = self.do("force", side="left")
        self.assertTrue(r["ok"], r)
        self.assertEqual(calls, [(1, 1500)])
        self.panel._end_force()
        r = self.do("force", side="right")
        self.assertTrue(r["ok"], r)
        self.assertEqual(calls[-1], (2, 1500))
        self.panel._end_force()
        r = self.do("force", side="both")
        self.assertTrue(r["ok"], r)
        self.assertEqual(calls[-1], (3, 1500))
        self.panel._end_force()
        # zero cooldown never signals
        self.do("set_cooldown", sec=0)
        n = len(calls)
        self.do("force", side="both")
        self.assertEqual(len(calls), n)


    def test_force_reapply_after_expired_race(self):
        self.apply()
        self.do("set_cooldown", sec=1)
        self.assertTrue(self.do("force", side="left")["ok"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.panel.state()["force"]["endsAt"] = 0
        r = self.do("force", side="right")
        self.assertTrue(r["ok"], r)
        self.assertIn("controllers_with_hands_left = true", self.driver())
        self.assertIn("hand_force_right = 1", self.conf())
        self.assertIsNotNone(self.panel.build_state()["force"])

    def test_stream_clears_and_restores_tracker_hand_force(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="both")["ok"])
        self.do("set_perm_on", side="left", on=True)
        self.panel.on_stream_change(True)
        self.assertIn("hand_force_left = 0", self.conf())
        self.assertIn("hand_force_right = 0", self.conf())
        self.panel.on_stream_change(False)
        self.assertIn("hand_force_left = 1", self.conf())
        self.assertIn("hand_force_right = 0", self.conf())

    def test_perm_off_priority_while_streaming(self):
        self.apply()
        self.do("set_perm_on", side="left", on=True)
        self.do("set_perm_on", side="right", on=True)
        self.panel.on_stream_change(True)
        self.assertTrue(self.do("set_perm_off", side="left", on=True)["ok"])
        self.assertIn("hand_off_left = 1", self.conf())
        self.panel.on_stream_change(False)
        st = self.panel.build_state()
        self.assertFalse(st["permanentEnableLeft"])
        self.assertTrue(st["permanentEnableRight"])
        self.assertIn("hand_off_left = 1", self.conf())
        self.assertIn("controllers_with_hands_left = true", self.driver())
        self.assertIn("controllers_with_hands_right = false", self.driver())

    def test_cancel_force_signals_zero_mask_with_boost(self):
        self.apply()
        calls = []
        self.panel._signal_find_boost = lambda mask, ms=1500: calls.append((mask, ms))
        self.assertTrue(self.do("set_find_boost", on=True)["ok"])
        self.do("set_cooldown", sec=5)
        self.assertTrue(self.do("force", side="both")["ok"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        calls.clear()
        r = self.do("cancel_force")
        self.assertTrue(r["ok"], r)
        self.assertTrue(calls and calls[-1][0] == 0, calls)
        self.assertIn("controllers_with_hands_left = true", self.driver())
        self.assertIn("controllers_with_hands_right = true", self.driver())

    def test_slow_update_does_not_block_cancel(self):
        self.apply()
        self.do("force", side="right")
        started, release = threading.Event(), threading.Event()

        def slow_feed(url, **kw):
            started.set()
            release.wait(4)
            return []

        self.panel._http_json = slow_feed
        check = threading.Thread(target=self.do, args=("check_update",))
        check.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertTrue(self.do("cancel_force")["ok"])
            self.assertTrue(check.is_alive())
            self.assertIn("hand_force_right = 0", self.conf())
        finally:
            release.set()
            check.join(5)

    def test_cancel_force_ends_lockout(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="both")["ok"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.assertIn("controllers_with_hands_right = false", self.driver())
        self.assertTrue(self.do("cancel_force")["ok"])
        st = self.panel.build_state()
        self.assertIsNone(st["force"])
        self.assertIn("controllers_with_hands_left = true", self.driver())
        self.assertIn("controllers_with_hands_right = true", self.driver())


    def test_find_boost_setting_gates_force_signal(self):
        self.apply()
        calls = []
        self.panel._signal_find_boost = lambda mask, ms=1500: calls.append((mask, ms))
        self.do("set_cooldown", sec=2)
        self.assertIs(self.panel.build_state()["findBoost"], False)  # default off
        self.assertTrue(self.do("force", side="left")["ok"])
        self.assertEqual(calls, [])
        self.panel._end_force()
        self.assertTrue(self.do("set_find_boost", on=True)["ok"])
        self.assertIs(self.panel.build_state()["findBoost"], True)
        self.assertTrue(self.do("force", side="left")["ok"])
        self.assertEqual(calls, [(1, 1500)])
        self.panel._end_force()
        self.assertTrue(self.do("set_find_boost", on=False)["ok"])
        self.assertTrue(self.do("force", side="left")["ok"])
        self.assertEqual(calls, [(1, 1500), (0, 0)])  # cancellation, then no new start while off
        self.panel._end_force()

    def test_force_not_cancelled_by_90hz_switch(self):
        """90Hz switched mid-session is the user's business: no background reading; force runs to its end."""
        self.apply()
        fh = self.home / ".config/frame-hand-tracking/fast_hands"
        write(fh, "60")
        self.do("set_cooldown", sec=30)
        r = self.do("force", side="both")
        self.assertTrue(r["ok"], r)
        write(fh, "90")
        stop = threading.Event()
        th = threading.Thread(target=self.panel.scheduler, args=(stop,), daemon=True)
        th.start()
        try:
            time.sleep(1.2)
            self.assertIsNotNone(self.panel.state()["force"])  # scheduler does not read fast_hands
        finally:
            stop.set()
            th.join(timeout=2)
        self.panel._end_force()

    def test_residual_and_damaged(self):
        self.apply()
        # forced uninstall: state lost but marker + backup remain
        self.panel.unmark()
        self.panel.marker.write_text("1")
        (self.home / ".config/fht-qam/state.json").unlink()
        self.panel._state = None
        self.panel.load_state()
        st = self.panel.build_state()
        self.assertTrue(st["residual"])
        self.assertFalse(st["damaged"])
        # with marker and no backup
        (self.panel.backup / "manifest.json").unlink()
        st = self.panel.build_state()
        self.assertTrue(st["damaged"])

    def test_version_gate(self):
        os.environ["FHT_QAM_UME_VERSION"] = "1.1.0"
        st = self.panel.build_state()
        self.assertFalse(st["compatible"])
        for ok in ("1.2.0", "v1.2.0", "1.2.0-npu", "1.2.0+cdsp_hmx", "1.2.0-cdsp_hmx.6d7162-qp1", " v1.2.0-npu "):
            os.environ["FHT_QAM_UME_VERSION"] = ok
            self.assertTrue(self.panel.build_state()["compatible"], ok)
        for bad in ("1.2.1", "1.1.4", "1.2.0-", "2.0.0", "1.2", "abc"):
            os.environ["FHT_QAM_UME_VERSION"] = bad
            self.assertFalse(self.panel.build_state()["compatible"], bad)
        os.environ["FHT_QAM_UME_VERSION"] = "1.1.0"
        self.do("set_ignore_version_warning", value=True)
        self.assertTrue(self.panel.build_state()["ignoreVersionWarning"])
        os.environ["FHT_QAM_UME_VERSION"] = "1.2.0"

    def test_not_installed(self):
        import shutil
        shutil.rmtree(self.home / ".config" / "frame-hand-tracking")
        shutil.rmtree(self.home / ".local" / "share" / "frame-hand-tracking")
        st = self.panel.build_state()
        self.assertFalse(st["umeInstalled"])
        self.assertFalse(st["master"])
        self.assertEqual(st["backend"], "-")
        self.assertEqual(st["service"], "stopped")
        r = self.do("backup_apply")
        self.assertFalse(r["ok"])
        self.assertIn("not installed", r["error"])
        # nothing was created where UmeFrame should live
        self.assertFalse((self.home / ".config" / "frame-hand-tracking").exists())
        self.assertFalse((self.panel.backup / "manifest.json").exists())

    def test_http_api(self):
        server = fht_qamd.make_server(self.panel, 0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=3) as r:
                st = json.loads(r.read())
                self.assertTrue(st["ok"])
                self.assertIn("state", st)
                self.assertTrue(st["state"]["master"])
            req = urllib.request.Request(
                "http://127.0.0.1:%d/api/action" % port,
                data=json.dumps({"action": "backup_apply"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as r:
                res = json.loads(r.read())
                self.assertTrue(res["ok"])
                self.assertTrue(res["state"]["backupExists"])
        finally:
            server.shutdown()
            server.server_close()

    # ---------- update channel
    def test_version_compare(self):
        gt = fht_qamd.version_gt
        self.assertTrue(gt("0.2.1", "0.2.0"))
        self.assertTrue(gt("v0.3.0", "0.2.9"))
        self.assertTrue(gt("0.3.0-beta.1", "0.2.1"))
        self.assertTrue(gt("0.3.0", "0.3.0-beta.1"))
        self.assertTrue(gt("0.3.0-beta.2", "0.3.0-beta.1"))
        self.assertFalse(gt("0.3.0-beta.1", "0.3.0"))
        self.assertFalse(gt("0.2.0", "0.2.0"))
        self.assertFalse(gt("garbage", "0.2.0"))
        self.assertEqual(fht_qamd.parse_version("v0.2.1-beta.1+abc"), ((0, 2, 1), "beta.1"))

    def test_update_channel_and_check(self):
        self.assertEqual(self.panel.version(), "0.2.0")
        stable = {"tag_name": "v0.2.1", "draft": False, "prerelease": False, "html_url": "https://example.invalid/r/0.2.1",
                  "body": "stable notes",
                  "assets": [{"name": "umeframe-quick-panel-0.2.1.tar.gz", "browser_download_url": "https://example.invalid/0.2.1.tar.gz",
                              "size": 10, "digest": "sha256:" + "a" * 64}]}
        beta = {"tag_name": "v0.3.0-beta.1", "draft": False, "prerelease": True, "html_url": "https://example.invalid/r/0.3.0-beta.1",
                "body": "",
                "assets": [{"name": "umeframe-quick-panel-0.3.0-beta.1.tar.gz", "browser_download_url": "https://example.invalid/b.tar.gz",
                            "size": 10, "digest": "sha256:" + "b" * 64}]}
        draft = {"tag_name": "v9.9.9", "draft": True, "prerelease": False, "assets": []}
        self.panel._http_json = lambda url, **kw: [draft, beta, stable]
        r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        info = r["updateInfo"]
        self.assertTrue(info["available"])
        self.assertEqual(info["latestVersion"], "0.2.1")
        self.assertEqual(info["sha256"], "a" * 64)
        # beta channel sees the prerelease and prefers the higher version
        self.do("set_update_channel", channel="beta")
        r = self.do("check_update")
        self.assertEqual(r["updateInfo"]["latestVersion"], "0.3.0-beta.1")
        self.assertTrue(r["updateInfo"]["available"])
        # switching channel clears cached info
        self.do("set_update_channel", channel="stable")
        self.assertIsNone(self.panel.state()["updateInfo"])
        r = self.do("set_update_channel", channel="nope")
        self.assertFalse(r["ok"])
        # install without check fails
        self.assertFalse(self.do("update_install")["ok"])

    def _update_package(self, version="0.2.1"):
        import io, tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            def add(name, data, mode=0o644):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = mode
                tf.addfile(info, io.BytesIO(data))
            add("VERSION", (version + "\n").encode())
            add("device/fht_qamd.py", b"NEW-DAEMON", 0o755)
            add("device/fht_qam.js", b"NEW-JS")
            add("device/lang/zh/settings.rml", b"NEW-RML")
        return buf.getvalue()

    def test_update_install_verifies_and_installs(self):
        import hashlib
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        pkg = self._update_package("0.2.1")
        sig = hashlib.sha256(pkg).hexdigest()
        self.panel.state()["updateInfo"] = {
            "available": True, "latestVersion": "0.2.1", "downloadUrl": "https://example.invalid/pkg.tar.gz",
            "sha256": sig, "assetName": "umeframe-quick-panel-0.2.1.tar.gz",
        }
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["installedVersion"], "0.2.1")
        self.assertEqual((self.install / "fht_qamd.py").read_bytes(), b"NEW-DAEMON")
        self.assertEqual((self.install / "fht_qam.js").read_bytes(), b"NEW-JS")
        self.assertEqual((self.install / "lang" / "zh" / "settings.rml").read_bytes(), b"NEW-RML")
        self.assertEqual((self.install / "VERSION").read_text().strip(), "0.2.1")
        self.assertEqual(self.panel.version(), "0.2.1")
        self.assertIsNone(self.panel.state()["updateInfo"])
        self.assertFalse((self.home / ".config/fht-qam/update.tmp").exists())

    def test_update_install_rejects_bad_checksum_and_paths(self):
        import hashlib, io, tarfile
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        pkg = self._update_package("0.2.2")
        self.panel.state()["updateInfo"] = {
            "available": True, "latestVersion": "0.2.2", "downloadUrl": "https://example.invalid/pkg.tar.gz",
            "sha256": "c" * 64,
        }
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        r = self.do("update_install")
        self.assertFalse(r["ok"])
        self.assertIn("checksum", r["error"])
        self.assertEqual((self.install / "fht_qamd.py").read_text() if (self.install / "fht_qamd.py").exists() else "", "")
        # path traversal member is rejected
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("device/../../evil.txt")
            info.size = 1
            tf.addfile(info, io.BytesIO(b"x"))
        evil = buf.getvalue()
        self.panel.state()["updateInfo"] = {
            "available": True, "latestVersion": "0.2.2", "downloadUrl": "https://example.invalid/e.tar.gz",
            "sha256": hashlib.sha256(evil).hexdigest(),
        }
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(evil)
        r = self.do("update_install")
        self.assertFalse(r["ok"])
        self.assertIn("bad archive", r["error"])
        self.assertFalse((self.install / "fht_qamd.py").exists())

    def test_update_feed_override(self):
        """Self-hosted / LAN feed (update.json with channels) works without GitHub API."""
        os.environ["FHT_QAM_UPDATE_FEED"] = "http://10.0.0.5:18080/update.json"
        try:
            feed = {"channels": {
                "stable": {"version": "0.2.0", "file": "s.tar.gz", "sha256": "a" * 64},
                "beta": {"version": "0.2.1-beta.1", "file": "b.tar.gz", "sha256": "b" * 64, "notes": "beta notes"},
            }}
            self.panel._http_json = lambda url, **kw: feed
            r = self.do("check_update")
            self.assertTrue(r["ok"], r)
            self.assertFalse(r["updateInfo"]["available"])
            self.assertEqual(r["updateInfo"]["latestVersion"], "0.2.0")
            self.assertEqual(r["updateInfo"]["feed"], "http://10.0.0.5:18080/update.json")
            self.do("set_update_channel", channel="beta")
            r = self.do("check_update")
            info = r["updateInfo"]
            self.assertTrue(info["available"])
            self.assertEqual(info["latestVersion"], "0.2.1-beta.1")
            self.assertEqual(info["downloadUrl"], "http://10.0.0.5:18080/b.tar.gz")
            self.assertEqual(info["sha256"], "b" * 64)
            self.assertEqual(info["notes"], "beta notes")
        finally:
            os.environ.pop("FHT_QAM_UPDATE_FEED", None)

    def _queue_update(self, version="0.2.1"):
        pkg = self._update_package(version)
        sig = hashlib.sha256(pkg).hexdigest()
        self.panel.state()["updateInfo"] = {
            "available": True, "latestVersion": version,
            "downloadUrl": "https://example.invalid/pkg.tar.gz",
            "sha256": sig, "assetName": "umeframe-quick-panel-%s.tar.gz" % version,
        }
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        return pkg

    def _github_release(self, tag, package_version, pkg_bytes, prerelease, extra_assets=()):
        name = "umeframe-quick-panel-%s.tar.gz" % package_version
        sig = hashlib.sha256(pkg_bytes).hexdigest()
        meta = {
            "version": package_version,
            "channel": "beta" if prerelease else "stable",
            "file": name,
            "sha256": sig,
            "size": len(pkg_bytes),
            "builtAt": 1,
        }
        assets = [
            {"name": name, "browser_download_url": "https://example.invalid/dl/" + name,
             "size": len(pkg_bytes), "digest": "sha256:" + sig},
            {"name": "update.json", "browser_download_url": "https://example.invalid/dl/update.json"},
        ] + list(extra_assets)
        release = {
            "tag_name": tag, "draft": False, "prerelease": bool(prerelease),
            "html_url": "https://example.invalid/releases/" + tag, "body": "notes for " + tag,
            "assets": assets,
        }
        return release, meta

    def test_update_semver_prerelease_ordering(self):
        self.assertEqual(fht_qamd.VERSION, "0.7.0-beta.1")
        self.assertEqual(fht_qamd.QP_PATCH_VERSION, "0.7.0")
        self.assertTrue(fht_qamd.version_gt("0.7.0", "0.7.0-beta.1"))
        self.assertTrue(fht_qamd.version_gt("0.7.0-beta.2", "0.7.0-beta.1"))
        self.assertTrue(fht_qamd.version_gt("0.7.0-beta.1", "0.6.7"))
        self.assertFalse(fht_qamd.version_gt("0.7.0-beta.1", "0.7.0"))
        self.assertFalse(fht_qamd.version_gt("0.7.0-beta.1", "0.7.0-beta.1"))
        self.assertTrue(fht_qamd._package_version_matches("0.7.0-beta.1", "0.7.0-beta.1"))
        self.assertTrue(fht_qamd._package_version_matches("0.7.0", "0.7.0-beta.1"))
        self.assertFalse(fht_qamd._package_version_matches("0.7.0-beta.1", "0.7.0"))

    def test_update_beta_tag_with_prerelease_package_version(self):
        """Beta tag v0.7.0-beta.1 + package VERSION 0.7.0-beta.1 works; stable tags keep working."""
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        write(self.install / "VERSION", "0.6.7\n")  # existing user upgrading to the 0.7 beta
        pkg = self._update_package("0.7.0-beta.1")
        release, meta = self._github_release("v0.7.0-beta.1", "0.7.0-beta.1", pkg, prerelease=True)
        calls = []

        def fake_http_json(url, **kw):
            calls.append(url)
            if "api.github.com" in url:
                return [release]
            if url.endswith("update.json"):
                return meta
            raise AssertionError("unexpected URL: %s" % url)

        self.do("set_update_channel", channel="beta")
        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
            r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        info = r["updateInfo"]
        self.assertTrue(info["available"], info)
        self.assertEqual(info["latestVersion"], "0.7.0-beta.1")
        self.assertEqual(info["latestTag"], "v0.7.0-beta.1")
        self.assertTrue(info["prerelease"])
        self.assertEqual(info["assetName"], "umeframe-quick-panel-0.7.0-beta.1.tar.gz")
        self.assertEqual(info["sha256"], meta["sha256"])
        self.assertTrue(any(u.endswith("update.json") for u in calls), calls)
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["installedVersion"], "0.7.0-beta.1")
        self.assertEqual((self.install / "VERSION").read_text(encoding="utf-8").strip(), "0.7.0-beta.1")
        self.assertEqual((self.install / "fht_qamd.py").read_bytes(), b"NEW-DAEMON")

        # Stable channel skips the prerelease (and drafts); stable tag path still works.
        self.do("set_update_channel", channel="stable")
        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
            r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        self.assertFalse(r["updateInfo"]["available"])
        self.assertIsNone(r["updateInfo"]["latestVersion"])

        pkg2 = self._update_package("0.7.1")
        stable_release, stable_meta = self._github_release("v0.7.1", "0.7.1", pkg2, prerelease=False)

        def fake_stable(url, **kw):
            if "api.github.com" in url:
                return [release, stable_release]
            if url.endswith("update.json"):
                return stable_meta
            raise AssertionError("unexpected URL: %s" % url)

        with mock.patch.object(self.panel, "_http_json", side_effect=fake_stable):
            r = self.do("check_update")
        info = r["updateInfo"]
        self.assertTrue(info["available"], info)
        self.assertEqual(info["latestVersion"], "0.7.1")
        self.assertEqual(info["latestTag"], "v0.7.1")
        self.assertFalse(info["prerelease"])
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg2)
        r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["installedVersion"], "0.7.1")

    def test_update_final_release_supersedes_beta(self):
        """An installed 0.7.0-beta.1 auto-updates to final 0.7.0 (semver: release > prerelease)."""
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        write(self.install / "VERSION", "0.7.0-beta.1\n")
        self.assertEqual(self.panel.version(), "0.7.0-beta.1")
        pkg = self._update_package("0.7.0")
        release, meta = self._github_release("v0.7.0", "0.7.0", pkg, prerelease=False)

        def fake_http_json(url, **kw):
            if "api.github.com" in url:
                return [release]
            if url.endswith("update.json"):
                return meta
            raise AssertionError("unexpected URL: %s" % url)

        # Default stable channel must see final 0.7.0 as newer than the installed beta.
        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
            r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        info = r["updateInfo"]
        self.assertTrue(info["available"], info)
        self.assertEqual(info["latestVersion"], "0.7.0")
        self.assertEqual(info["latestTag"], "v0.7.0")
        self.assertFalse(info["prerelease"])
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["installedVersion"], "0.7.0")
        self.assertEqual((self.install / "VERSION").read_text(encoding="utf-8").strip(), "0.7.0")

    def test_update_tolerates_tag_package_core_mismatch(self):
        """Robustness: beta tag v0.7.0-beta.1 with update.json package VERSION 0.7.0 is still tolerated."""
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        write(self.install / "VERSION", "0.6.7\n")
        pkg = self._update_package("0.7.0")
        release, meta = self._github_release("v0.7.0-beta.1", "0.7.0", pkg, prerelease=True)

        def fake_http_json(url, **kw):
            if "api.github.com" in url:
                return [release]
            if url.endswith("update.json"):
                return meta
            raise AssertionError("unexpected URL: %s" % url)

        self.do("set_update_channel", channel="beta")
        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
            r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        info = r["updateInfo"]
        self.assertTrue(info["available"], info)
        self.assertEqual(info["latestVersion"], "0.7.0")
        self.assertEqual(info["latestTag"], "v0.7.0-beta.1")
        self.assertEqual(info["assetName"], "umeframe-quick-panel-0.7.0.tar.gz")
        self.panel._http_get = lambda url, dest, **kw: dest.write_bytes(pkg)
        r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["installedVersion"], "0.7.0")
        self.do("set_update_channel", channel="stable")

    def test_update_metadata_fallbacks_and_offline(self):
        os.environ["FHT_QAM_TEST_NO_SERVICE_RESTART"] = "1"
        write(self.install / "VERSION", "0.6.7\n")
        pkg = self._update_package("0.7.0")
        release, meta = self._github_release("v0.7.0-beta.1", "0.7.0", pkg, prerelease=True)
        self.do("set_update_channel", channel="beta")
        # Offline API failure is reported gracefully (ActionError -> ok False).
        with mock.patch.object(self.panel, "_http_json", side_effect=OSError("offline")):
            r = self.do("check_update")
        self.assertFalse(r["ok"], r)
        self.assertIn("update check failed", r["error"])
        # update.json 404: fall back to tag-normalized package version + asset digest.
        def fake_http_json(url, **kw):
            if "api.github.com" in url:
                return [release]
            raise RuntimeError("GET update.json -> 404 not found")

        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
            r = self.do("check_update")
        self.assertTrue(r["ok"], r)
        info = r["updateInfo"]
        self.assertTrue(info["available"], info)
        self.assertEqual(info["latestVersion"], "0.7.0")
        self.assertEqual(info["latestTag"], "v0.7.0-beta.1")
        self.assertEqual(info["sha256"], meta["sha256"])
        self.assertEqual(info["assetName"], "umeframe-quick-panel-0.7.0.tar.gz")

    def test_update_feed_explicit_tag_and_explicit_pin(self):
        # GitHub release pinned by explicit tag in the update-feed config (tag:...).
        pkg = self._update_package("0.7.0")
        release, meta = self._github_release("v0.7.0-beta.1", "0.7.0", pkg, prerelease=True)
        os.environ["FHT_QAM_UPDATE_FEED"] = "tag:v0.7.0-beta.1"
        os.environ.pop("FHT_QAM_UPDATE_TAG", None)
        write(self.install / "VERSION", "0.6.7\n")
        try:
            def fake_http_json(url, **kw):
                if "api.github.com" in url:
                    return [release]
                if url.endswith("update.json"):
                    return meta
                raise AssertionError("unexpected URL: %s" % url)

            # Channel stays stable, but the explicit tag pin resolves the prerelease anyway.
            with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json):
                r = self.do("check_update")
            self.assertTrue(r["ok"], r)
            info = r["updateInfo"]
            self.assertTrue(info["available"], info)
            self.assertEqual(info["latestVersion"], "0.7.0")
            self.assertEqual(info["latestTag"], "v0.7.0-beta.1")
        finally:
            os.environ.pop("FHT_QAM_UPDATE_FEED", None)
        # LAN feed entry with only an explicit tag normalizes the package version (v0.7.0-beta.1 -> 0.7.0).
        sig = hashlib.sha256(pkg).hexdigest()
        os.environ["FHT_QAM_UPDATE_FEED"] = "http://10.0.0.5:18080/update.json"
        try:
            feed = {"tag": "v0.7.0-beta.1", "file": "umeframe-quick-panel-0.7.0.tar.gz", "sha256": sig, "size": len(pkg)}
            self.panel._http_json = lambda url, **kw: feed
            with mock.patch.object(self.panel, "_http_json", side_effect=lambda url, **kw: feed):
                r = self.do("check_update")
                # Tag-derived prerelease single entry requires the beta channel.
                self.assertTrue(r["ok"], r)
                self.assertFalse(r["updateInfo"]["available"])
                self.do("set_update_channel", channel="beta")
                r = self.do("check_update")
            self.assertTrue(r["ok"], r)
            info = r["updateInfo"]
            self.assertTrue(info["available"], info)
            self.assertEqual(info["latestVersion"], "0.7.0")
            self.assertEqual(info["latestTag"], "v0.7.0-beta.1")
            self.assertTrue(info["prerelease"])
        finally:
            os.environ.pop("FHT_QAM_UPDATE_FEED", None)
            self.do("set_update_channel", channel="stable")

    def test_patch_version_detection_and_health(self):
        self.assertEqual(fht_qamd.QP_PATCH_VERSION, "0.7.0")
        st = self.panel.build_state()
        self.assertFalse(st["patchMismatch"])
        self.assertEqual(st["patchStatus"], "unpatched")
        self.assertIsNone(st["patchActual"])
        self.set_patch_versions("0.7.0", "0.7.0")
        st = self.panel.build_state()
        self.assertFalse(st["patchMismatch"])
        self.assertEqual(st["patchStatus"], "ok")
        self.assertEqual(st["patchActual"], "0.7.0")
        self.assertEqual(st["patchExpected"], "0.7.0")
        self.assertFalse(st["showPatchMismatchDialog"])

        self.set_patch_versions("0.6.0", "0.6.0")
        with self.assertLogs("fht-qam", level="WARNING") as logs:
            self.panel.on_start()
        st = self.panel.build_state()
        self.assertTrue(st["patchMismatch"])
        self.assertEqual(st["patchActual"], "0.6.0")
        self.assertEqual(st["patchStatus"], "mismatch")
        self.assertTrue(st["showPatchMismatchDialog"])
        self.assertFalse(st["safeMode"])
        self.assertTrue(any("native patch version mismatch" in line for line in logs.output), logs.output)

        self.set_patch_versions("0.7.0", "0.6.0")
        self.assertEqual(self.panel.build_state()["patchActual"], "mixed")
        self.set_patch_versions(None, "0.6.0")
        self.assertTrue(self.panel.build_state()["patchMismatch"])
        write(Path(os.environ["FHT_QAM_DRIVER_PATH"]), "hand_off_ controllers_with_hands_ QP_PATCH_VERSION", True)
        write(Path(os.environ["FHT_QAM_TRACKER_PATH"]), "hand_off_left hand_force_left", True)
        self.panel._patch_version_cache = {}
        self.assertEqual(self.panel.build_state()["patchActual"], "unknown")

        server = fht_qamd.make_server(self.panel, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=3) as resp:
                data = json.loads(resp.read())
            self.assertTrue(data["patchMismatch"])
            self.assertEqual(data["patchActual"], "unknown")
            self.assertEqual(data["patchExpected"], "0.7.0")
        finally:
            server.shutdown()
            server.server_close()

    def test_patch_mismatch_defer_safe_mode_is_persistent_and_read_only(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.set_patch_versions("0.6.0", "0.6.0")
        self.panel.on_start()
        self.panel.restore_files()
        self.assertNotIn("controllers_with_hands_left", self.driver())
        r = self.do("patch_mismatch_defer")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertTrue(st["safeMode"])
        self.assertTrue(st["patchSafeMode"])
        self.assertTrue(st["patchMismatchHandled"])
        self.assertFalse(st["showPatchMismatchDialog"])

        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        st2 = restarted.build_state()
        self.assertTrue(st2["safeMode"])
        self.assertFalse(st2["showPatchMismatchDialog"])
        restarted.on_start()
        self.assertNotIn("controllers_with_hands_left", self.driver())
        self.assertNotIn("hand_force_left", self.conf())

        for action, payload in (
            ("set_master", {"on": False}),
            ("force", {"side": "left"}),
            ("backup_apply", {}),
            ("set_perm_off", {"side": "left", "on": True}),
            ("lang_sync", {}),
        ):
            res = self.do(action, **payload) if payload else self.do(action)
            self.assertFalse(res["ok"], (action, res))
            self.assertEqual(res.get("errorCode"), "safe_mode", (action, res))
            self.assertIn("Safe mode", res["error"])
        self.assertNotIn("controllers_with_hands_left", self.driver())

    def test_restore_from_mismatch_and_reapply_recovers_safe_mode(self):
        driver_before = self.driver()
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="left")["ok"])
        self.set_patch_versions("0.6.0", "0.6.0")
        self.panel.on_start()
        self.assertTrue(self.panel.build_state()["showPatchMismatchDialog"])
        self.assertTrue(self.do("patch_mismatch_defer")["ok"])
        self.assertEqual(self.do("set_master", on=False)["errorCode"], "safe_mode")

        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r.get("restored"), r)
        st = r["state"]
        self.assertFalse(st["modifiedApplied"])
        self.assertFalse(st["safeMode"])
        self.assertTrue(st["patchMismatchHandled"])
        self.assertFalse(st["showPatchMismatchDialog"])
        self.assertTrue(st["patchMismatch"])
        self.assertEqual(self.driver(), driver_before)
        self.assertFalse(self.panel.marker_present())

        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertFalse(r["state"]["safeMode"])
        self.assertTrue(r["state"]["modifiedApplied"])
        self.assertTrue(self.do("set_master", on=False)["ok"])
        self.assertFalse(self.panel.read_enabled())

    def test_http_api_security_host_origin_and_content_type(self):
        server = fht_qamd.make_server(self.panel, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def req(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            hdrs = {"Host": "127.0.0.1:%d" % port}
            hdrs.update(headers or {})
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            out_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
            conn.close()
            return status, out_headers, data

        try:
            status, headers, _ = req("GET", "/health")
            self.assertEqual(status, 200)
            self.assertNotIn("access-control-allow-origin", headers)
            self.assertEqual(req("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
            self.assertEqual(req("GET", "/api/state", headers={"Host": "127.0.0.1.evil.example"})[0], 403)
            self.assertEqual(req("GET", "/api/state", headers={"Origin": "http://evil.example"})[0], 403)
            self.assertEqual(req("POST", "/api/action", body=b'{"action":"opened"}',
                                 headers={"Origin": "http://evil.example",
                                          "Content-Type": "application/json"})[0], 403)
            self.assertEqual(req("POST", "/api/action", body=b'{"action":"opened"}',
                                 headers={"Origin": "null",
                                          "Content-Type": "application/json"})[0], 200)
            self.assertEqual(req("POST", "/api/action", body=b'{"action":"opened"}')[0], 415)
            self.assertEqual(req("POST", "/api/action", body=b'{"action":"opened"}',
                                 headers={"Content-Type": "text/plain"})[0], 415)
            status, headers, _ = req(
                "POST", "/api/action", body=b'{"action":"opened"}',
                headers={"Origin": "http://127.0.0.1:%d" % port,
                         "Content-Type": "application/json; charset=utf-8"},
            )
            self.assertEqual(status, 200)
            self.assertNotIn("access-control-allow-origin", headers)
            self.assertEqual(req("OPTIONS", "/api/action",
                                 headers={"Origin": "http://evil.example"})[0], 403)
        finally:
            server.shutdown()
            server.server_close()

    def test_http_api_allows_steam_ui_origin_with_cors(self):
        server = fht_qamd.make_server(self.panel, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def req(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            hdrs = {"Host": "127.0.0.1:%d" % port}
            hdrs.update(headers or {})
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            out_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
            conn.close()
            return status, out_headers, data

        try:
            for origin in ("https://steamloopback.host", "http://steamloopback.host"):
                # Cross-origin heartbeat GET must succeed and carry CORS headers.
                status, headers, data = req("GET", "/health", headers={"Origin": origin})
                self.assertEqual(status, 200, (origin, data))
                self.assertTrue(json.loads(data)["ok"])
                self.assertEqual(headers.get("access-control-allow-origin"), origin)
                self.assertIn("origin", headers.get("vary", "").lower())
                # State polling from the injected page.
                status, headers, _ = req("GET", "/api/state", headers={"Origin": origin})
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("access-control-allow-origin"), origin)
                # CORS preflight for JSON POST.
                status, headers, _ = req(
                    "OPTIONS", "/api/action",
                    headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                             "Access-Control-Request-Headers": "content-type"},
                )
                self.assertEqual(status, 204)
                self.assertEqual(headers.get("access-control-allow-origin"), origin)
                self.assertIn("POST", headers.get("access-control-allow-methods", ""))
                self.assertIn("content-type", headers.get("access-control-allow-headers", "").lower())
                # JSON action POST with the Steam UI origin is allowed.
                status, headers, data = req(
                    "POST", "/api/action", body=b'{"action":"ack_popups"}',
                    headers={"Origin": origin, "Content-Type": "application/json"},
                )
                self.assertEqual(status, 200, (origin, data))
                self.assertTrue(json.loads(data)["ok"])
                self.assertEqual(headers.get("access-control-allow-origin"), origin)
                # CSRF content-type guard still applies to allowed origins.
                self.assertEqual(req(
                    "POST", "/api/action", body=b'{"action":"ack_popups"}', headers={"Origin": origin}
                )[0], 415)
            # Foreign origins remain rejected, with no CORS grant.
            for method, body, extra in (
                ("GET", None, {}),
                ("POST", b'{"action":"opened"}', {"Content-Type": "application/json"}),
                ("OPTIONS", None, {"Access-Control-Request-Method": "POST"}),
            ):
                status, headers, _ = req(method, "/api/action" if method != "GET" else "/health",
                                         body=body, headers={"Origin": "https://evil.example", **extra})
                self.assertEqual(status, 403, (method, extra))
                self.assertNotIn("access-control-allow-origin", headers)
            # DNS-rebinding Host validation stays in force even with an allowed Origin.
            self.assertEqual(req("GET", "/health", headers={
                "Origin": "https://steamloopback.host", "Host": "evil.example",
            })[0], 403)
        finally:
            server.shutdown()
            server.server_close()

    def test_update_rejects_equal_or_older_version_unless_forced(self):
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False):
            for version in ("0.2.0", "0.1.9"):
                self._queue_update(version)
                calls = []
                self.panel._http_get = lambda url, dest, calls=calls, **kw: calls.append(url)
                r = self.do("update_install")
                self.assertFalse(r["ok"], (version, r))
                self.assertIn("downgrade", r["error"].lower(), r)
                self.assertEqual(calls, [])
            self._queue_update("0.2.0")
            r = self.do("update_install", force=True)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["installedVersion"], "0.2.0")

    def test_update_restores_then_replays_after_new_daemon_boot(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="left")["ok"])
        self._queue_update("0.2.1")
        seen = {}
        real_restore = self.panel.restore_files
        real_install = self.panel._install_files

        def restore_spy():
            seen["events"] = seen.get("events", []) + ["restore"]
            raw = json.loads(self.panel.state_file.read_text(encoding="utf-8"))
            seen["pending_during_restore"] = raw.get("updateReplayPending")
            return real_restore()

        def install_spy(src_dev, pkg_ver):
            seen["events"].append("install")
            seen["driver_before_install"] = self.driver()
            seen["conf_before_install"] = self.conf()
            return real_install(src_dev, pkg_ver)

        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False), \
                mock.patch.object(self.panel, "restore_files", side_effect=restore_spy), \
                mock.patch.object(self.panel, "_install_files", side_effect=install_spy):
            r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen["events"], ["restore", "install"])
        self.assertTrue(seen["pending_during_restore"])
        self.assertNotIn("controllers_with_hands_left", seen["driver_before_install"])
        self.assertNotIn("hand_force_left", seen["conf_before_install"])
        st = self.panel.build_state()
        self.assertTrue(st["updateLocked"])
        self.assertTrue(st["updateReplayPending"])
        self.assertEqual(st["updatePhase"], "replay_pending")
        self.assertEqual(self.do("force", side="right").get("errorCode"), "update_locked")
        self.assertEqual(self.do("set_master", on=False).get("errorCode"), "update_locked")

        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        self.assertTrue(restarted.build_state()["updateLocked"])
        with mock.patch.object(restarted, "apply_restart_protection") as protection:
            restarted.on_start()
            protection.assert_not_called()
        st2 = restarted.build_state()
        self.assertFalse(st2["updateLocked"])
        self.assertFalse(st2["updateReplayPending"])
        self.assertEqual(st2["updatePhase"], "idle")
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.assertIn("controllers_with_hands_right = true", self.driver())
        self.assertIn("hand_force_left = 1", self.conf())
        self.assertIn("hand_force_right = 0", self.conf())

    def test_update_crash_after_restore_resumes_replay_on_boot(self):
        class CrashError(BaseException):
            pass

        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="left")["ok"])
        self._queue_update("0.2.1")
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False), \
                mock.patch.object(self.panel, "_install_files", side_effect=CrashError("simulated crash")):
            with self.assertRaises(CrashError):
                self.do("update_install")
        raw = json.loads(self.panel.state_file.read_text(encoding="utf-8"))
        self.assertTrue(raw["updateReplayPending"])
        self.assertTrue(raw["modifiedApplied"])
        self.assertIsNotNone(raw["force"])
        self.assertNotIn("controllers_with_hands_left", self.driver())
        self.assertFalse((self.install / "fht_qamd.py").exists())

        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        self.assertTrue(restarted.build_state()["updateLocked"])
        with mock.patch.object(restarted, "apply_restart_protection") as protection:
            restarted.on_start()
            protection.assert_not_called()
        st = restarted.build_state()
        self.assertFalse(st["updateLocked"])
        self.assertFalse(st["updateReplayPending"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.assertIn("hand_force_left = 1", self.conf())

    def test_update_install_failure_rolls_back_by_replaying_settings(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="left")["ok"])
        self._queue_update("0.2.1")
        seen = {}

        def fail_install(src_dev, pkg_ver):
            seen["driver"] = self.driver()
            seen["conf"] = self.conf()
            raise OSError("simulated install failure")

        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False), \
                mock.patch.object(self.panel, "_install_files", side_effect=fail_install):
            r = self.do("update_install")
        self.assertFalse(r["ok"])
        self.assertIn("update install failed", r["error"])
        self.assertNotIn("controllers_with_hands_left", seen["driver"])
        self.assertNotIn("hand_force_left", seen["conf"])
        self.assertIn("controllers_with_hands_left = false", self.driver())
        self.assertIn("hand_force_left = 1", self.conf())
        st = self.panel.build_state()
        self.assertFalse(st["updateLocked"])
        self.assertFalse(st["updateReplayPending"])
        self.assertFalse(st["updateRecoveryRequired"])

    def test_update_rollback_failure_sets_loud_recovery_state(self):
        self.apply()
        self.do("set_cooldown", sec=30)
        self.assertTrue(self.do("force", side="left")["ok"])
        self._queue_update("0.2.1")
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False), \
                mock.patch.object(self.panel, "_install_files", side_effect=OSError("install broke")), \
                mock.patch.object(self.panel, "_apply_side_keys", side_effect=RuntimeError("replay broke")):
            r = self.do("update_install")
        self.assertFalse(r["ok"])
        self.assertIn("update failed; reinstall required", r["error"])
        st = r["state"]
        self.assertTrue(st["updateRecoveryRequired"])
        self.assertEqual(st["updateError"], "update failed; reinstall required")
        self.assertFalse(st["updateLocked"])

    def test_update_without_backup_skips_restore(self):
        self._queue_update("0.2.1")
        with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False), \
                mock.patch.object(self.panel, "restore_files") as restore:
            r = self.do("update_install")
        self.assertTrue(r["ok"], r)
        restore.assert_not_called()
        self.assertEqual((self.install / "fht_qamd.py").read_bytes(), b"NEW-DAEMON")
        st = self.panel.build_state()
        self.assertFalse(st["updateLocked"])
        self.assertFalse(st["updateReplayPending"])
        self.assertEqual(st["updatePhase"], "idle")

    def test_export_diagnostics_archive_layout_retention_and_download(self):
        self.apply()
        write(self.panel.qp_cfg / "qam.log", "LOG-LINE\n")
        write(self.panel.ume_cfg / "handtracking.conf", "enabled = 1\n")
        self.do("set_cooldown", sec=30)
        with mock.patch.object(self.panel, "_collect_journal", return_value=("JOURNAL-LINE\n", None)):
            r = self.do("export_diagnostics")
        self.assertTrue(r["ok"], r)
        path = Path(r["path"])
        expected_dir = (self.home / "Downloads").resolve()
        self.assertTrue(path.is_file())
        self.assertEqual(path.parent, expected_dir)
        self.assertEqual(r["bytes"], path.stat().st_size)
        self.assertTrue(path.name.startswith("fht-qam-diagnostics-"))
        self.assertTrue(path.name.endswith(".tar.gz"))
        with tarfile.open(path, "r:gz") as tf:
            names = set(tf.getnames())
            for name in ("state.json", "driver.txt", "handtracking.conf", "qam.log", "journal.txt"):
                self.assertIn(name, names)
            self.assertIn("LOG-LINE", tf.extractfile("qam.log").read().decode("utf-8"))
            self.assertIn("JOURNAL-LINE", tf.extractfile("journal.txt").read().decode("utf-8"))

        self.set_patch_versions("0.6.0", "0.6.0")
        self.panel.on_start()
        self.assertTrue(self.do("patch_mismatch_defer")["ok"])
        with mock.patch.object(self.panel, "_collect_journal", return_value=("J2\n", None)):
            r2 = self.do("export_diagnostics")
        self.assertTrue(r2["ok"], r2)
        time.sleep(0.01)
        with mock.patch.object(self.panel, "_collect_journal", return_value=("J3\n", None)):
            r3 = self.do("export_diagnostics")
        self.assertTrue(r3["ok"], r3)
        files = sorted(expected_dir.glob("fht-qam-diagnostics-*.tar.gz"))
        self.assertEqual(len(files), 2)
        self.assertFalse(path.exists())
        self.assertTrue(Path(r3["path"]).exists())

        server = fht_qamd.make_server(self.panel, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/diagnostics" % port, timeout=3) as resp:
                body = resp.read()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "application/gzip")
                self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                self.assertIn(Path(r3["path"]).name, resp.headers.get("Content-Disposition", ""))
            self.assertEqual(body, Path(r3["path"]).read_bytes())
        finally:
            server.shutdown()
            server.server_close()

    def test_export_diagnostics_size_cap_and_journal_warning(self):
        write(self.panel.qp_cfg / "qam.log", b"A" * (6 * 1024 * 1024), binary=True)
        with mock.patch.object(self.panel, "_collect_journal", return_value=("", "journalctl not available")):
            r = self.do("export_diagnostics")
        self.assertTrue(r["ok"], r)
        self.assertLessEqual(r["bytes"], fht_qamd.DIAGNOSTICS_MAX_BYTES)
        self.assertLessEqual(Path(r["path"]).stat().st_size, fht_qamd.DIAGNOSTICS_MAX_BYTES)
        self.assertIn("journalctl not available", r.get("warning", ""))
        with tarfile.open(Path(r["path"]), "r:gz") as tf:
            self.assertIn("qam.log", tf.getnames())

    # ---------- UmeFrame detection + not-found + backup-missing flows
    def test_ume_detect_registry_custom_root(self):
        custom = self.home / "custom-ume"
        write(custom / "bin" / "fht-trackerd", "hand_off_left hand_force_left", True)
        write(custom / "bin" / "fht_settings", "CUSTOM-SETTINGS", True)
        write(custom / "share" / "fht_settings" / "settings.rml", "CUSTOM-RML")
        write(custom / "share" / "fht_settings" / "fonts" / "simhei.ttf", "CUSTOM-FONT", True)
        write(custom / "driver" / "fht" / "bin" / "linux_arm64" / "driver_fht.so",
              "hand_off_ controllers_with_hands_", True)
        runtime = self.home / "SteamVR"
        write(runtime / "bin" / "vrpathreg.sh", "#!/bin/sh\n")
        write(self.home / ".config" / "openvr" / "openvrpaths.vrpath", json.dumps({
            "runtime": [str(runtime)],
            "external_drivers": [str(custom / "driver" / "fht")],
        }))
        show_out = (
            "Runtime path      : %s\nConfig path       : %s\n"
            "External drivers  :\n\t%s\n"
        ) % (runtime, self.home / ".config" / "openvr", custom / "driver" / "fht")
        self.panel._ume_cache = None
        with mock.patch.object(self.panel, "_run", return_value=(0, show_out, "")) as run:
            st = self.panel.build_state()
        self.assertTrue(st["umeInstalled"])
        self.assertEqual(Path(st["umePath"]), custom)
        self.assertTrue(run.called)
        self.assertTrue(any("show" in c[0][0] for c in run.call_args_list), run.call_args_list)
        # Backup capture + language apply resolve through the detected root.
        self.apply()
        man = json.loads((self.panel.backup / "manifest.json").read_text(encoding="utf-8"))
        ents = {e["rel"]: e for e in man["files"]}
        self.assertTrue(ents[".local/share/frame-hand-tracking/bin/fht_settings"]["existed"])
        self.assertEqual(ents[".local/share/frame-hand-tracking/bin/fht_settings"]["sha256"],
                         hashlib.sha256(b"CUSTOM-SETTINGS").hexdigest())
        self.assertTrue(self.do("set_lang", lang="zh")["ok"])
        r = self.do("lang_sync")
        self.assertTrue(r["ok"], r)
        self.assertEqual((custom / "bin" / "fht_settings").read_text(encoding="utf-8"), "ZHSETTINGS")
        self.assertEqual((custom / "share" / "fht_settings" / "settings.rml").read_text(encoding="utf-8"), "ZH-RML")
        # config files stay at the fixed XDG location
        self.assertTrue((self.home / ".config" / "frame-hand-tracking" / "driver.txt").is_file())

    def test_ume_detect_systemd_execstart_custom_root(self):
        custom = self.home / "opt-ume"
        write(custom / "bin" / "fht-trackerd", "hand_off_left hand_force_left", True)
        write(self.home / ".config" / "systemd" / "user" / "fht-trackerd.service",
              "[Service]\nExecStart=%h/opt-ume/bin/fht-trackerd\n")
        self.panel._ume_cache = None
        with mock.patch.object(self.panel, "_run", return_value=(127, "", "not found")):
            st = self.panel.build_state()
        self.assertTrue(st["umeInstalled"])
        self.assertEqual(Path(st["umePath"]), custom)

    def test_ume_detect_env_override(self):
        custom = self.home / "env-ume"
        write(custom / "bin" / "fht-trackerd", "x", True)
        with mock.patch.dict(os.environ, {"FHT_QAM_UME_PATH": str(custom)}):
            self.panel._ume_cache = None
            st = self.panel.build_state()
        self.assertTrue(st["umeInstalled"])
        self.assertEqual(Path(st["umePath"]), custom)
        missing = self.home / "does-not-exist"
        with mock.patch.dict(os.environ, {"FHT_QAM_UME_PATH": str(missing)}):
            st = self.panel.build_state()
        self.assertFalse(st["umeInstalled"])
        self.assertEqual(Path(st["umePath"]), missing)

    def test_official_uninstall_keeps_config_not_installed(self):
        import shutil
        self.apply()
        self.assertTrue(self.panel.build_state()["umeInstalled"])
        shutil.rmtree(self.home / ".local" / "share" / "frame-hand-tracking")
        self.panel._ume_cache = None
        driver_before = self.driver()
        conf_before = self.conf()
        self.panel.on_start()
        # not-found mode must not replay/write UmeFrame files on start
        self.assertEqual(self.driver(), driver_before)
        self.assertEqual(self.conf(), conf_before)
        st = self.panel.build_state()
        self.assertFalse(st["umeInstalled"])
        self.assertEqual(Path(st["umePath"]), self.home / ".local" / "share" / "frame-hand-tracking")
        self.assertTrue((self.home / ".config" / "frame-hand-tracking" / "handtracking.conf").is_file())
        for action, extra in (("set_master", {"on": False}), ("backup_apply", {}),
                              ("force", {"side": "left"}), ("set_perm_off", {"side": "left"}),
                              ("restore", {}), ("restore_fresh", {})):
            r = self.do(action, **extra)
            self.assertFalse(r["ok"], action)
            self.assertEqual(r.get("errorCode"), "ume_not_found", action)
        # panel-level actions stay available
        self.assertTrue(self.do("set_lang", lang="zh")["ok"])
        # uninstall stays available even when UmeFrame is not detected
        self.panel.uninstall_stage_delay = 0
        r = self.do("uninstall")
        self.assertTrue(r["ok"], r)
        self.wait_uninstall()
        progress = self.panel.uninstall_progress()
        self.assertTrue(progress.get("done"), progress)
        self.assertIsNone(progress.get("error"))
        # nothing resurrected in the removed install dir
        self.assertFalse((self.home / ".local" / "share" / "frame-hand-tracking" / "bin" / "fht_settings").exists())

    def test_backup_missing_dialog_continue_path(self):
        import shutil
        self.apply()
        shutil.rmtree(self.panel.backup)
        st = self.panel.build_state()
        self.assertTrue(st["backupMissing"])
        self.assertTrue(st["modifiedApplied"])
        self.assertIsNone(st["backupMissingChoice"])
        self.assertTrue(st["showBackupMissingDialog"])
        self.assertTrue(st["safeMode"])
        self.assertEqual(st["safeModeReason"], "backupMissing")
        # undecided → writes are read-only
        self.assertEqual(self.do("set_master", on=False)["errorCode"], "safe_mode")
        self.assertEqual(self.do("backup_apply")["errorCode"], "safe_mode")
        # choose 是 → continue
        r = self.do("backup_missing_choice", choice="continue")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertEqual(st["backupMissingChoice"], "continue")
        self.assertFalse(st["showBackupMissingDialog"])
        self.assertFalse(st["safeMode"])
        self.assertIsNone(st["safeModeReason"])
        self.assertTrue(self.do("set_master", on=False)["ok"])
        # restore rejected (no backup), but apply-and-backup is allowed and re-captures baseline
        r = self.do("restore")
        self.assertFalse(r["ok"])
        self.assertNotEqual(r.get("errorCode"), "safe_mode")
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["state"]["backupExists"])
        self.assertFalse(r["state"]["backupMissing"])
        # A fresh baseline was captured: the previous decision is cleared so a
        # future missing backup asks again (checkbox was not ticked).
        self.assertIsNone(r["state"]["backupMissingChoice"])
        panel2 = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        loaded = panel2.load_state()
        self.assertIsNone(loaded["backupMissingChoice"])

    def test_backup_missing_suppress_checkbox_persists(self):
        import shutil
        self.apply()
        shutil.rmtree(self.panel.backup)
        r = self.do("backup_missing_choice", choice="continue", suppress=True)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["state"]["backupMissingNeverShow"])
        self.assertFalse(r["state"]["showBackupMissingDialog"])
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        # ticking "Don't show this message again" keeps the decision across a rebuild
        self.assertEqual(r["state"]["backupMissingChoice"], "continue")
        self.assertTrue(r["state"]["backupMissingNeverShow"])
        shutil.rmtree(self.panel.backup)
        st = self.panel.build_state()
        self.assertTrue(st["backupMissing"])
        self.assertFalse(st["showBackupMissingDialog"])
        self.assertFalse(st["safeMode"])
        self.assertEqual(st["backupMissingChoice"], "continue")
        panel2 = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        loaded = panel2.load_state()
        self.assertTrue(loaded["backupMissingNeverShow"])
        self.assertEqual(loaded["backupMissingChoice"], "continue")

    def test_backup_missing_dialog_suppressed_when_damaged(self):
        self.apply()
        (self.panel.backup / "manifest.json").unlink()
        (self.panel.backup / "marker").write_text("1", encoding="utf-8")
        st = self.panel.build_state()
        self.assertTrue(st["backupMissing"])
        self.assertTrue(st["damaged"])
        self.assertFalse(st["showBackupMissingDialog"])
        # resolving the damaged state (no marker) brings the dialog back
        (self.panel.backup / "marker").unlink()
        st = self.panel.build_state()
        self.assertFalse(st["damaged"])
        self.assertTrue(st["showBackupMissingDialog"])

    def test_backup_missing_dialog_safe_path_persists(self):
        import shutil
        self.apply()
        shutil.rmtree(self.panel.backup)
        r = self.do("backup_missing_choice", choice="safe")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertEqual(st["backupMissingChoice"], "safe")
        self.assertFalse(st["showBackupMissingDialog"])
        self.assertTrue(st["backupMissing"])
        self.assertTrue(st["safeMode"])
        self.assertEqual(st["safeModeReason"], "backupMissing")
        self.assertEqual(self.do("set_master", on=False)["errorCode"], "safe_mode")
        self.assertEqual(self.do("backup_apply")["errorCode"], "safe_mode")
        # restore attempt is allowed through to the action and fails (no backup)
        r = self.do("restore")
        self.assertFalse(r["ok"])
        self.assertNotEqual(r.get("errorCode"), "safe_mode")
        # restart: still safe mode, dialog never re-shows
        panel2 = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        panel2.load_state()
        panel2.on_start()
        st2 = panel2.build_state()
        self.assertEqual(st2["backupMissingChoice"], "safe")
        self.assertFalse(st2["showBackupMissingDialog"])
        self.assertTrue(st2["safeMode"])
        self.assertEqual(st2["safeModeReason"], "backupMissing")
        self.assertTrue(st2["modifiedApplied"])
        self.assertFalse(st2["backupExists"])
        self.assertEqual(panel2.action({"action": "set_master", "on": False}).get("errorCode"), "safe_mode")
        # uninstall stays available in safe mode
        panel2.uninstall_stage_delay = 0
        r = panel2.action({"action": "uninstall"})
        self.assertTrue(r["ok"], r)
        deadline = time.time() + 5
        while time.time() < deadline:
            prog = panel2.uninstall_progress()
            if prog and prog.get("done") and not panel2._uninstall_active:
                break
            time.sleep(0.02)
        self.assertTrue(panel2.uninstall_progress().get("done"))

    def test_invalid_backup_missing_choice_rejected(self):
        self.apply()
        r = self.do("backup_missing_choice", choice="bogus")
        self.assertFalse(r["ok"])
        # backup still exists → nothing to decide
        r = self.do("backup_missing_choice", choice="continue")
        self.assertFalse(r["ok"])

    def test_parse_vrpathreg_drivers_variants(self):
        parse = fht_qamd.parse_vrpathreg_drivers
        linux = (
            "Runtime path : /home/s/.steam/steam/steamapps/common/SteamVR\n"
            "Config path  : /home/s/.config/openvr\n"
            "External drivers :\n"
            "\t/home/s/custom-ume/driver/fht\n"
            "\t/home/s/other/driver\n"
        )
        self.assertEqual(parse(linux), ["/home/s/custom-ume/driver/fht", "/home/s/other/driver"])
        windows = (
            "Runtime path      : C:\\Program Files (x86)\\Steam\\steamapps\\common\\SteamVR\n"
            "External drivers  :\n"
            "    C:\\Users\\x\\AppData\\Local\\FrameHandTracking\\driver\\fht\n"
        )
        self.assertEqual(parse(windows), ["C:\\Users\\x\\AppData\\Local\\FrameHandTracking\\driver\\fht"])
        inline = "External drivers: /opt/ume/driver/fht\n"
        self.assertEqual(parse(inline), ["/opt/ume/driver/fht"])
        fallback = "random header\n/opt/ume/driver/fht\n/opt/unrelated/driver\n"
        self.assertEqual(parse(fallback), ["/opt/ume/driver/fht"])
        self.assertEqual(parse("nothing here"), [])


class FakeCDPWebSocket:
    instances = []
    failing_teardown_urls = set()
    stall = False

    def __init__(self, url, timeout=None):
        self.url = url
        self.timeout = timeout
        self.sock = None
        self.messages = []
        self.events = []
        self.closed = False
        FakeCDPWebSocket.instances.append(self)

    def connect(self):
        pass

    def send(self, text):
        msg = json.loads(text)
        self.messages.append(msg)
        self.events.append(("send", msg["params"]["expression"]))

    def recv(self, timeout=5.0):
        if not self.messages:
            raise TimeoutError("no message")
        msg = self.messages[-1]
        expr = msg["params"]["expression"]
        if self.stall:
            time.sleep(min(float(timeout or 0.05), 0.03))
            raise TimeoutError("stalled websocket")
        if expr == fht_qamd.INJECTOR_TEARDOWN_JS and self.url in FakeCDPWebSocket.failing_teardown_urls:
            raise RuntimeError("simulated teardown failure")
        return json.dumps({"id": msg["id"], "result": {"result": {"type": "boolean", "value": True}}})

    def close(self):
        self.closed = True
        self.events.append(("close", None))


class InjectorTeardownTests(unittest.TestCase):
    def setUp(self):
        FakeCDPWebSocket.instances = []
        FakeCDPWebSocket.failing_teardown_urls = set()
        FakeCDPWebSocket.stall = False
        self.urls = ["ws://127.0.0.1:9333/devtools/page/1", "ws://127.0.0.1:9333/devtools/page/2"]

    def wait_for_injection(self, injector, count, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(FakeCDPWebSocket.instances) >= count and all(w.messages for w in FakeCDPWebSocket.instances):
                return
            time.sleep(0.01)
        self.fail("injector did not establish test connections")

    def test_injector_stop_evaluates_teardown_before_closing_each_ws(self):
        injector = fht_qamd.Injector(ROOT / "device" / "fht_qam.js", [9333], interval=0.05)
        with mock.patch.object(fht_qamd, "discover_cdp_targets", return_value=self.urls), \
                mock.patch.object(fht_qamd, "WebSocket", FakeCDPWebSocket):
            injector.start()
            self.wait_for_injection(injector, len(self.urls))
            injector.stop_event.set()
            injector.join(timeout=3.0)
        self.assertFalse(injector.is_alive())
        self.assertTrue(injector.cleanup_event.is_set())
        by_url = {w.url: w for w in FakeCDPWebSocket.instances}
        self.assertEqual(set(by_url), set(self.urls))
        for url in self.urls:
            ws = by_url[url]
            exprs = [m["params"]["expression"] for m in ws.messages]
            self.assertEqual(exprs.count(fht_qamd.INJECTOR_TEARDOWN_JS), 1, url)
            self.assertTrue(ws.closed, url)
            self.assertLess(
                ws.events.index(("send", fht_qamd.INJECTOR_TEARDOWN_JS)),
                ws.events.index(("close", None)),
            )

    def test_injector_stop_logs_teardown_failure_and_still_closes(self):
        FakeCDPWebSocket.failing_teardown_urls = {self.urls[1]}
        injector = fht_qamd.Injector(ROOT / "device" / "fht_qam.js", [9333], interval=0.05)
        with mock.patch.object(fht_qamd, "discover_cdp_targets", return_value=self.urls), \
                mock.patch.object(fht_qamd, "WebSocket", FakeCDPWebSocket), \
                self.assertLogs("fht-qam", level="WARNING") as logs:
            injector.start()
            self.wait_for_injection(injector, len(self.urls))
            injector.stop_event.set()
            injector.join(timeout=3.0)
        self.assertFalse(injector.is_alive())
        self.assertTrue(injector.cleanup_event.is_set())
        self.assertTrue(any("injector teardown" in line for line in logs.output), logs.output)
        for ws in FakeCDPWebSocket.instances:
            self.assertTrue(ws.closed, ws.url)
            exprs = [m["params"]["expression"] for m in ws.messages]
            self.assertIn(fht_qamd.INJECTOR_TEARDOWN_JS, exprs, ws.url)

    def test_teardown_timeout_is_bounded_across_all_connections(self):
        FakeCDPWebSocket.stall = True
        fakes = [FakeCDPWebSocket(url) for url in self.urls]
        injector = fht_qamd.Injector(ROOT / "device" / "fht_qam.js", [9333], interval=0.05)
        injector._conns = {ws.url: ws for ws in fakes}
        started = time.monotonic()
        injector._teardown_connections(timeout=0.3)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.8)
        for ws in fakes:
            self.assertTrue(ws.closed, ws.url)
            exprs = [m["params"]["expression"] for m in ws.messages]
            self.assertIn(fht_qamd.INJECTOR_TEARDOWN_JS, exprs, ws.url)
        self.assertEqual(injector._conns, {})

    def test_teardown_timeout_is_clamped_below_two_seconds(self):
        fakes = [FakeCDPWebSocket(url) for url in self.urls]
        injector = fht_qamd.Injector(ROOT / "device" / "fht_qam.js", [9333], interval=0.05)
        injector._conns = {ws.url: ws for ws in fakes}
        with mock.patch.object(injector, "_evaluate", side_effect=RuntimeError("stop")) as evaluate:
            injector._teardown_connections(timeout=99)
        self.assertEqual(evaluate.call_count, len(self.urls))
        for call in evaluate.call_args_list:
            self.assertLessEqual(call.kwargs["timeout"], 2.0)
        self.assertEqual(injector._conns, {})

    def test_sigterm_handler_stops_injector_and_shuts_down_server(self):
        injector = fht_qamd.Injector(ROOT / "device" / "fht_qam.js", [9333], interval=0.05)
        server = mock.Mock()
        handler = fht_qamd.make_stop_handler(injector.stop_event, [server])
        with mock.patch.object(fht_qamd, "discover_cdp_targets", return_value=self.urls[:1]), \
                mock.patch.object(fht_qamd, "WebSocket", FakeCDPWebSocket):
            injector.start()
            self.wait_for_injection(injector, 1)
            handler(signal.SIGTERM, None)
            self.assertTrue(injector.stop_event.is_set())
            self.assertTrue(injector.cleanup_event.wait(timeout=2.0))
            injector.join(timeout=1.0)
            deadline = time.time() + 1.0
            while time.time() < deadline and not server.shutdown.called:
                time.sleep(0.01)
        self.assertFalse(injector.is_alive())
        self.assertTrue(server.shutdown.called)
        ws = FakeCDPWebSocket.instances[0]
        self.assertTrue(ws.closed)
        self.assertIn(fht_qamd.INJECTOR_TEARDOWN_JS, [m["params"]["expression"] for m in ws.messages])


if __name__ == "__main__":
    unittest.main(verbosity=2)
