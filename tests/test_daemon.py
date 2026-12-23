import contextlib
import hashlib
import io
import importlib.util
import json
import os
import sys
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
        self.assertIn("controllers_with_hands = true", self.driver())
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
                self.assertTrue(state["spawned"])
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

        def slow_feed(url):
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
        self.panel._http_json = lambda url: [draft, beta, stable]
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
        self.panel._http_get = lambda url, dest: dest.write_bytes(pkg)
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
        self.panel._http_get = lambda url, dest: dest.write_bytes(pkg)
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
        self.panel._http_get = lambda url, dest: dest.write_bytes(evil)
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
            self.panel._http_json = lambda url: feed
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
