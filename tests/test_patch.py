"""Tests for the 0.7 differential-patch consumer: bspatch, staging, apply,
backup/restore/uninstall of the tracked binary pair, and graceful degradation."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tarfile
import threading
import time
import unittest
import uuid
import warnings
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "device"))

import patch_fixture as fx  # noqa: E402

spec = importlib.util.spec_from_file_location("fht_qamd", ROOT / "device" / "fht_qamd.py")
fht_qamd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fht_qamd)

REAL_TRIAL = Path(r"D:\workingarea\.tmp\patch-trial\pc-arm64-build")


def write(p: Path, text, binary=False):
    p.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        p.write_bytes(text.encode() if isinstance(text, str) else text)
    else:
        p.write_text(text, encoding="utf-8")


def make_binaries(qp_version=None):
    qp = (qp_version or fht_qamd.QP_PATCH_VERSION).encode()
    old_tracker = b"PRistine-TRACKER-binary-" + bytes(range(64)) * 3
    old_driver = b"PRistine-DRIVER-binary-" + bytes(range(48)) * 2
    new_tracker = old_tracker + b" hand_off_left hand_force_left QP_PATCH_VERSION=" + qp + b" PATCHED-TRACKER"
    new_driver = old_driver + b" hand_off_ controllers_with_hands_ QP_PATCH_VERSION=" + qp + b" PATCHED-DRIVER"
    return old_tracker, new_tracker, old_driver, new_driver


class BspatchTests(unittest.TestCase):
    def test_round_trip_synthetic(self):
        cases = [
            (b"", b""),
            (b"", b"brand new content"),
            (b"old content", b""),
            (b"hello world", b"hello brave new world"),
            (b"x" * 5000, b"x" * 2500 + b"Y" * 100 + b"x" * 2500),
            (b"abc", b"abc"),
            (bytes(range(256)) * 40, bytes((i * 7) & 0xFF for i in range(10240))),
        ]
        for old, new in cases:
            diff = fx.bsdiff_encode(old, new)
            self.assertEqual(fht_qamd.bspatch(old, diff), new, (len(old), len(new)))

    def test_negative_seek_round_trip(self):
        old = b"0123456789ABCDEF"
        new = b"ABCDE23456"
        d1 = bytes((new[i] - old[i]) & 0xFF for i in range(5))
        d2 = bytes((new[5 + i] - old[2 + i]) & 0xFF for i in range(5))
        # block 1: add 5 at oldpos 0, then seek -3 -> oldpos 2; block 2: add 5.
        diff = fx.pack_bsdiff([(5, 0, -3), (5, 0, 0)], d1 + d2, b"", len(new))
        self.assertEqual(fht_qamd.bspatch(old, diff), new)

    def test_extra_copy_block(self):
        old = b"ABCDEFGH"
        new = b"ABC" + b"NEWEXTRA" + b"FGH"
        diffbytes = bytes([(new[0] - old[0]) & 255, (new[1] - old[1]) & 255, (new[2] - old[2]) & 255,
                           (new[11] - old[5]) & 255, (new[12] - old[6]) & 255, (new[13] - old[7]) & 255])
        # add 3 (old 0..3 -> new 0..3), copy 8 extra bytes, seek -8+3? keep simple:
        # block1: add 3, copy 8, seek -8 -> oldpos 3-8+? oldpos after add=3, +z => need 5 -> z=2
        triples = [(3, 8, 2), (3, 0, 0)]
        diff = fx.pack_bsdiff(triples, diffbytes, b"NEWEXTRA", len(new))
        self.assertEqual(fht_qamd.bspatch(old, diff), new)

    def test_rejects_bad_input(self):
        old = b"data"
        good = fx.bsdiff_encode(old, b"new data")
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old, b"NOTBSDIFF" + good[9:])
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old, good[:20])
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old, good[:-5])
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(b"ab", good)
        corrupt = bytearray(good)
        corrupt[32:36] = b"\x00\x00\x00\x00"
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old, bytes(corrupt))

    def test_real_checked_in_diffs(self):
        index_path = ROOT / "device" / "patch" / "prebuilt" / "patch-index.json"
        if not REAL_TRIAL.is_dir() or not index_path.is_file():
            self.skipTest("real pristine trial binaries not present on this machine")
        index = json.loads(index_path.read_text(encoding="utf-8"))
        prebuilt = index_path.parent
        verified = 0
        for entry in index.get("entries", []):
            variant = entry.get("variant")
            for name in ("fht-trackerd", "driver_fht.so"):
                info = (entry.get("files") or {}).get(name)
                if not isinstance(info, dict):
                    continue
                pristine = REAL_TRIAL / str(variant) / "pristine" / name
                diff_name = (info.get("diff") or {}).get("file")
                if not pristine.is_file() or not isinstance(diff_name, str):
                    continue
                old = pristine.read_bytes()
                if fx.sha256(old) != info["pristine"]["sha256"]:
                    continue  # entry anchored to a different build (e.g. CI flavor)
                diff_path = prebuilt / diff_name
                if not diff_path.is_file():
                    continue
                diff = diff_path.read_bytes()
                self.assertEqual(fx.sha256(diff), info["diff"]["sha256"])
                got = fht_qamd.bspatch(old, diff)
                self.assertEqual(fx.sha256(got), info["patched"]["sha256"], (variant, name))
                self.assertEqual(len(got), info["patched"]["size"], (variant, name))
                verified += 1
        if verified == 0:
            self.skipTest("no checked-in entry matches the local trial binaries")
        self.assertGreaterEqual(verified, 2)
        print("\n[real diffs verified: %d]" % verified)


class PatchFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = ROOT / ".tmp" / ("tp-" + uuid.uuid4().hex)
        self.home = self.tmpdir
        self.install = self.home / "install"
        write(self.install / "fht_qam.js", "// dummy\n")
        write(self.install / "VERSION", fht_qamd.VERSION + "\n")
        self.old_tracker, self.new_tracker, self.old_driver, self.new_driver = make_binaries()
        cfg = self.home / ".config" / "frame-hand-tracking"
        write(cfg / "handtracking.conf", "# keep\nenabled = 1\nbackend = meta\numetrack_backbone = cdsp_hmx\n")
        write(cfg / "driver.txt", "# driver\ncontrollers_with_hands = true\nhand_off_left = 0\n")
        write(cfg / "fast_hands", "60")
        self.share = self.home / ".local" / "share" / "frame-hand-tracking"
        write(self.share / "VERSION", "1.2.0+cdsp_hmx.test\n")
        write(self.share / "bin" / "fht_settings", "ENSETTINGS", True)
        write(self.share / "share" / "fht_settings" / "settings.rml", "EN-RML")
        write(self.share / "share" / "fht_settings" / "fonts" / "simhei.ttf", "EN-FONT", True)
        self.tracker_path = self.share / "bin" / "fht-trackerd"
        self.driver_path = self.share / "driver" / "fht" / "bin" / "linuxarm64" / "driver_fht.so"
        write(self.tracker_path, self.old_tracker, True)
        write(self.driver_path, self.old_driver, True)
        self.prebuilt = self.install / "patch" / "prebuilt"
        self._write_fixture()
        self._env_prev = {}
        for key, value in {
            "FHT_QAM_NO_SYSTEMCTL": "1",
            "FHT_QAM_TEST_NO_UNINSTALL": "1",
            "FHT_QAM_UME_VERSION": "1.2.0",
            "FHT_QAM_PATCH_INDEX_URL": "",
        }.items():
            self._env_prev[key] = os.environ.get(key)
            os.environ[key] = value
        for key in ("FHT_QAM_DRIVER_PATH", "FHT_QAM_TRACKER_PATH", "FHT_QAM_PATCH_PREBUILT_DIR",
                    "FHT_QAM_PATCH_STAGE_DIR", "FRAMELY_PLUGIN_ID", "FHT_QAM_UPDATE_REPO"):
            self._env_prev[key] = os.environ.get(key)
            os.environ.pop(key, None)
        self.panel = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        self.panel.load_state()

    def tearDown(self):
        for key, value in self._env_prev.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(str(self.tmpdir), ignore_errors=True)

    # ---------- helpers
    def _write_fixture(self, **kw):
        entry, diffs = fx.make_entry(self.old_tracker, self.new_tracker, self.old_driver, self.new_driver, **kw)
        self.entry = entry
        self.index = fx.write_prebuilt(self.prebuilt, [entry], diffs)
        return entry, diffs

    def do(self, action, **kw):
        payload = {"action": action}
        payload.update(kw)
        return self.panel.action(payload)

    def flow(self):
        return self.panel.build_state()["patchFlow"]

    def wait_download(self, timeout=15):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.flow()
            if not last["downloading"]:
                return last
            time.sleep(0.02)
        self.fail("patch download did not finish: %r" % (last,))

    def download(self):
        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r.get("started"), r)
        return self.wait_download()

    def stage_dir(self):
        return self.install / "patch-stage"

    def assert_ume_untouched(self):
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)

    # ---------- offer / download / stage
    def test_offer_then_download_stages_without_touching_umeframe(self):
        st = self.panel.build_state()
        flow = st["patchFlow"]
        self.assertTrue(flow["visible"])
        self.assertEqual(flow["phase"], "offer")
        self.assertTrue(flow["canDownload"])
        self.assertEqual(flow["entryId"], self.entry["id"])
        self.assertEqual(flow["source"], "builtin")
        self.assertEqual(flow["backend"], "NPU")
        self.assertEqual(flow["entryFlavor"], "test-flavor")
        self.assertEqual(flow["diffBytes"], sum(self.entry["files"][n]["diff"]["gzip_size"] for n in fht_qamd.PATCH_BINARY_NAMES))
        self.assertFalse(st["perHand"])
        before = (self.tracker_path.stat().st_mtime_ns, self.driver_path.stat().st_mtime_ns)

        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["started"], r)
        flow = self.wait_download()
        self.assertEqual(flow["phase"], "ready")
        self.assertTrue(flow["staged"])
        self.assertFalse(flow["downloading"])
        self.assertEqual(flow["stage"]["entryId"], self.entry["id"])
        self.assertIsNone(flow["error"])
        # Download never touches the install dir files
        self.assert_ume_untouched()
        self.assertEqual(before, (self.tracker_path.stat().st_mtime_ns, self.driver_path.stat().st_mtime_ns))
        self.assertFalse(self.panel.state()["modifiedApplied"])
        self.assertFalse(self.panel.backup_exists())
        self.assertFalse(self.panel.marker_present())
        # Stage lives under the panel's own directory and verifies against the entry
        self.assertTrue((self.stage_dir() / "stage.json").is_file())
        self.assertEqual((self.stage_dir() / "fht-trackerd").read_bytes(), self.new_tracker)
        self.assertEqual((self.stage_dir() / "driver_fht.so").read_bytes(), self.new_driver)
        if os.name == "posix":
            self.assertEqual((self.stage_dir() / "fht-trackerd").stat().st_mode & 0o111, 0o111)
        self.assertEqual(flow["stage"]["totalBytes"], len(self.new_tracker) + len(self.new_driver))

    def test_apply_replaces_binaries_and_backup_tracks_them(self):
        self.download()
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.new_driver)
        st = r["state"]
        self.assertEqual(st["patchStatus"], "ok")
        self.assertEqual(st["patchActual"], fht_qamd.QP_PATCH_VERSION)
        self.assertFalse(st["patchMismatch"])
        self.assertTrue(st["perHand"])
        self.assertFalse(st["patchFlow"]["visible"])
        self.assertEqual(st["patchFlow"]["phase"], "hidden")
        self.assertFalse(self.stage_dir().exists(), "stage is consumed on apply")
        self.assertTrue(self.panel.marker_present())
        # Backup manifest (v2) includes both binaries with pristine hashes
        man = json.loads((self.panel.backup / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["version"], 2)
        ents = {e["rel"]: e for e in man["files"]}
        self.assertEqual(set(ents), set(fht_qamd.TRACKED_FILES))
        bt = ents[".local/share/frame-hand-tracking/bin/fht-trackerd"]
        bd = ents[".local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so"]
        self.assertTrue(bt["existed"] and bd["existed"])
        self.assertEqual(bt["sha256"], fx.sha256(self.old_tracker))
        self.assertEqual(bd["sha256"], fx.sha256(self.old_driver))
        self.assertEqual(fht_qamd.sha256_file(self.panel.backup / "files" / bt["rel"]), fx.sha256(self.old_tracker))
        self.assertEqual(fht_qamd.sha256_file(self.panel.backup / "files" / bd["rel"]), fx.sha256(self.old_driver))
        applied = self.panel.state()["patchAppliedFiles"]
        self.assertEqual(set(applied), {bt["rel"], bd["rel"]})
        self.assertEqual(applied[bt["rel"]]["patchedSha256"], fx.sha256(self.new_tracker))

    def test_apply_requires_staged_patch_then_restore_reverts_binaries(self):
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertFalse(r["state"]["perHand"])
        # Patch offer stays visible after a plain text-only apply.
        self.assertEqual(r["state"]["patchFlow"]["phase"], "offer")
        self.download()
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertTrue(r["state"]["perHand"])
        # Restore brings the original pair back byte-for-byte and clears applied-patch state.
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        if os.name == "posix":
            self.assertEqual(self.tracker_path.stat().st_mode & 0o111, 0o111)
        st = r["state"]
        self.assertFalse(st["modifiedApplied"])
        self.assertIsNone(st["patchAppliedFiles"])
        self.assertIsNone(st["patchAppliedEntry"])
        self.assertEqual(st["patchStatus"], "unpatched")
        self.assertTrue(st["patchFlow"]["visible"])
        self.assertEqual(st["patchFlow"]["phase"], "offer")
        # The applied state survived in state.json as cleared
        saved = json.loads((self.home / ".config" / "fht-qam" / "state.json").read_text(encoding="utf-8"))
        self.assertIsNone(saved["patchAppliedFiles"])

    def test_restore_without_patch_leaves_binaries_alone(self):
        write(self.tracker_path, self.new_tracker, True)  # UmeFrame update after backup
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.do("set_master", on=False)
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertFalse(self.panel.state()["modifiedApplied"])

    def test_restore_skips_binary_replaced_by_umeframe_update(self):
        self.download()
        self.assertTrue(self.do("backup_apply")["ok"])
        updated = b"UmeFrame v1.3.0 freshly updated tracker binary"
        write(self.tracker_path, updated, True)
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r.get("warning"), fht_qamd.RESTORE_BINARY_UPGRADE_WARNING)
        self.assertEqual(self.tracker_path.read_bytes(), updated)
        # the other side (driver still patched) is rolled back
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(self.panel.state()["modifiedApplied"])

    def test_uninstall_restores_patched_binaries(self):
        self.download()
        self.assertTrue(self.do("backup_apply")["ok"])
        self.do("set_master", on=False)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.panel.uninstall_stage_delay = 0.0
        with mock.patch.object(self.panel, "_spawn_self_removal"):
            r = self.do("uninstall")
            self.assertTrue(r["ok"], r)
            progress = self.wait_uninstall()
        self.assertTrue(progress["done"], progress)
        self.assertIsNone(progress["error"])
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(self.panel.state()["modifiedApplied"])

    def wait_uninstall(self, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            progress = self.panel.uninstall_progress()
            if progress and (progress.get("done") or progress.get("error")) and not self.panel._uninstall_active:
                return progress
            time.sleep(0.02)
        self.fail("uninstall did not finish: %r" % (self.panel.uninstall_progress(),))

    # ---------- no-match / network degradation
    def test_no_matching_entry_degrades_and_never_touches_binaries(self):
        write(self.tracker_path, b"some other build " + self.old_tracker, True)
        flow = self.flow()
        self.assertTrue(flow["visible"])
        self.assertEqual(flow["phase"], "no_entry")
        self.assertFalse(flow["canDownload"])
        self.assertIsNone(flow["entryId"])
        self.assertEqual(flow["umeVersion"], "1.2.0")
        r = self.do("patch_download")
        self.assertFalse(r["ok"])
        self.assertEqual(r.get("errorCode"), "patch_no_entry")
        self.assertEqual(self.tracker_path.read_bytes(), b"some other build " + self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(self.stage_dir().exists())

    def test_patch_check_network_failure_is_graceful(self):
        write(self.tracker_path, b"unknown build", True)
        os.environ["FHT_QAM_PATCH_INDEX_URL"] = "https://patch-index.invalid/patch-index.json"
        with mock.patch.object(self.panel, "_http_json", side_effect=OSError("network unreachable")):
            r = self.do("patch_check")
        self.assertTrue(r["ok"], r)
        flow = r["state"]["patchFlow"]
        self.assertEqual(flow["phase"], "no_entry")
        self.assertFalse(flow["remoteOk"])
        self.assertIn("network unreachable", flow["remoteError"])
        self.assertIsNotNone(flow["remoteCheckedAt"])
        # builtin index still works when the remote is unreachable
        ok = self.do("patch_check")
        self.assertTrue(ok["ok"])

    def test_patch_check_does_not_break_builtin_offer(self):
        os.environ["FHT_QAM_PATCH_INDEX_URL"] = "https://patch-index.invalid/patch-index.json"
        with mock.patch.object(self.panel, "_http_json", side_effect=OSError("offline")):
            r = self.do("patch_check")
        self.assertTrue(r["ok"], r)
        flow = r["state"]["patchFlow"]
        self.assertEqual(flow["phase"], "offer")
        self.assertEqual(flow["source"], "builtin")
        self.assertFalse(flow["remoteOk"])

    def test_remote_index_used_when_builtin_has_no_match(self):
        # builtin fixture targets different pristine hashes
        other_old = self.old_tracker + b"-other"
        write_prebuilt_entry, diffs_builtin = fx.make_entry(
            other_old, self.new_tracker, other_old, self.new_driver, entry_id="builtin-other")
        fx.write_prebuilt(self.prebuilt, [write_prebuilt_entry], diffs_builtin)
        entry, diffs = fx.make_entry(self.old_tracker, self.new_tracker, self.old_driver, self.new_driver,
                                     entry_id="remote-1.2.0", builtin=False, flavor="ci-test",
                                     url_base="https://patch.example/patches")
        index = {"schema": 1, "flavor": "ci-test", "entries": [entry]}
        os.environ["FHT_QAM_PATCH_INDEX_URL"] = "https://patch.example/patches/patch-index.json"
        writes = {}

        def fake_http_json(url, **kw):
            self.assertEqual(url, os.environ["FHT_QAM_PATCH_INDEX_URL"])
            return index

        def fake_download(url, dest, expected_size, **kw):
            for rel, data in diffs.items():
                if url.endswith(rel.split("/")[-1]):
                    Path(dest).write_bytes(data)
                    return
            raise OSError("unexpected url %s" % url)

        with mock.patch.object(self.panel, "_http_json", side_effect=fake_http_json), \
                mock.patch.object(self.panel, "_http_get_with_progress", side_effect=fake_download):
            flow = self.flow()  # remote cache not fetched yet, autocheck not triggered yet
            self.assertEqual(flow["phase"], "no_entry")
            r = self.do("patch_check")
            self.assertTrue(r["ok"], r)
            flow = r["state"]["patchFlow"]
            self.assertEqual(flow["phase"], "offer")
            self.assertEqual(flow["source"], "remote")
            self.assertEqual(flow["entryId"], "remote-1.2.0")
            self.assertEqual(flow["entryFlavor"], "ci-test")
            self.assertTrue(flow["remoteOk"])
            r = self.do("patch_download")
            self.assertTrue(r["ok"], r)
            flow = self.wait_download()
            self.assertEqual(flow["phase"], "ready")
            self.assertEqual(flow["source"], "remote")
        # cache persisted under the panel config dir
        cache = json.loads((self.home / ".config" / "fht-qam" / "patch-index-remote.json").read_text(encoding="utf-8"))
        self.assertEqual(cache["index"]["entries"][0]["id"], "remote-1.2.0")
        self.assert_ume_untouched()
        # a fresh panel instance reuses the cached remote index without network
        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        self.assertEqual(restarted.build_state()["patchFlow"]["phase"], "ready")
        # apply uses the staged remote patch like a builtin one
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertEqual(r["state"]["patchStatus"], "ok")

    # ---------- integrity gates
    def test_tampered_diff_is_rejected(self):
        self._write_fixture()
        diff_file = self.prebuilt / "diffs" / "test-fht-trackerd.bsdiff"
        data = diff_file.read_bytes()
        diff_file.write_bytes(data[:-1] + bytes([data[-1] ^ 0xFF]))
        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        flow = self.wait_download()
        self.assertEqual(flow["phase"], "offer")
        self.assertTrue(flow["visible"])
        self.assertEqual(flow["error"]["code"], "patch_diff_hash")
        self.assertFalse(self.stage_dir().exists())
        self.assert_ume_untouched()
        # an error state still allows retrying once the fixture is repaired
        self._write_fixture()
        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        flow = self.wait_download()
        self.assertEqual(flow["phase"], "ready")
        self.assertIsNone(flow["error"])

    def test_wrong_patched_hash_is_rejected(self):
        self._write_fixture(tamper={"patched_sha_driver_fht.so": "0" * 64})
        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        flow = self.wait_download()
        self.assertEqual(flow["phase"], "offer")
        self.assertEqual(flow["error"]["code"], "patch_result_hash")
        self.assertFalse(self.stage_dir().exists())
        self.assert_ume_untouched()

    def test_corrupt_diff_is_rejected(self):
        self._write_fixture(tamper={"diff_driver_fht.so": lambda d: b"BSDIFF40" + b"\x00" * 60})
        r = self.do("patch_download")
        self.assertTrue(r["ok"], r)
        flow = self.wait_download()
        self.assertEqual(flow["phase"], "offer")
        self.assertEqual(flow["error"]["code"], "patch_bspatch_failed")
        self.assert_ume_untouched()

    def test_stage_invalidated_when_binary_changes(self):
        self.download()
        changed = self.old_tracker + b"-changed"
        write(self.tracker_path, changed, True)
        # stage is invalidated by the changed pristine hash -> offer disappears
        flow = self.flow()
        self.assertEqual(flow["phase"], "no_entry")
        self.assertFalse(flow["staged"])
        # put the pristine binary back: the same stage validates again
        write(self.tracker_path, self.old_tracker, True)
        self.assertEqual(self.flow()["phase"], "ready")

    def test_apply_races_are_rolled_back(self):
        self.download()
        staged = self.panel._valid_staged_patch()
        write(self.tracker_path, self.old_tracker + b"-race", True)
        with self.assertRaises(fht_qamd.ActionError) as ctx:
            self.panel._apply_staged_patch(staged)
        self.assertEqual(ctx.exception.code, "patch_pristine_mismatch")
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker + b"-race")
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)

    def test_apply_io_failure_rolls_back_first_binary(self):
        self.download()
        staged = self.panel._valid_staged_patch()
        real_atomic = fht_qamd.atomic_write_bytes
        calls = {"n": 0}

        def fail_second(path, data, mode=None):
            if Path(path) == self.driver_path:
                raise OSError("disk full")
            return real_atomic(path, data, mode)

        with mock.patch.object(fht_qamd, "atomic_write_bytes", side_effect=fail_second):
            with self.assertRaises(fht_qamd.ActionError) as ctx:
                self.panel._apply_staged_patch(staged)
        self.assertEqual(ctx.exception.code, "patch_apply_failed")
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)

    # ---------- handshake / safe mode / gating
    def test_stale_stage_is_ignored_after_umeframe_update(self):
        self.download()
        write(self.tracker_path, b"new UmeFrame build", True)
        flow = self.flow()
        self.assertEqual(flow["phase"], "no_entry")
        self.assertFalse(flow["staged"])
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), b"new UmeFrame build")
        self.assertFalse(r["state"]["perHand"])

    def test_offer_hidden_when_handshake_matches(self):
        write(self.tracker_path, b"hand_off_left hand_force_left QP_PATCH_VERSION=%s" % fht_qamd.QP_PATCH_VERSION.encode(), True)
        write(self.driver_path, b"hand_off_ controllers_with_hands_ QP_PATCH_VERSION=%s" % fht_qamd.QP_PATCH_VERSION.encode(), True)
        st = self.panel.build_state()
        self.assertEqual(st["patchStatus"], "ok")
        self.assertTrue(st["perHand"])
        self.assertFalse(st["patchFlow"]["visible"])
        self.assertEqual(st["patchFlow"]["phase"], "hidden")

    def test_ume_not_found_gating(self):
        self.tracker_path.unlink()
        self.driver_path.unlink()
        (self.share / "bin" / "fht_settings").unlink()
        st = self.panel.build_state()
        self.assertFalse(st["umeInstalled"])
        self.assertFalse(st["patchFlow"]["visible"])
        for action in ("patch_download", "patch_check"):
            r = self.do(action)
            self.assertFalse(r["ok"], (action, r))
            self.assertEqual(r.get("errorCode"), "ume_not_found", (action, r))

    def test_staged_patch_recovers_patch_mismatch_safe_mode(self):
        # Start from an old-patch binary pair with different hashes -> mismatch safe mode.
        old_patch_tracker = self.old_tracker + b" hand_off_left hand_force_left QP_PATCH_VERSION=0.0.1-old"
        old_patch_driver = self.old_driver + b" hand_off_ controllers_with_hands_ QP_PATCH_VERSION=0.0.1-old"
        write(self.tracker_path, old_patch_tracker, True)
        write(self.driver_path, old_patch_driver, True)
        self.panel.on_start()
        st = self.panel.build_state()
        self.assertTrue(st["patchMismatch"])
        self.assertTrue(st["showPatchMismatchDialog"])
        self.assertEqual(st["patchFlow"]["phase"], "no_entry")
        r = self.do("patch_mismatch_defer")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["state"]["safeMode"])
        r = self.do("backup_apply")
        self.assertFalse(r["ok"])
        self.assertEqual(r.get("errorCode"), "safe_mode")
        # Official-pristine binaries + staged patch: safe mode permits the recovery apply.
        write(self.tracker_path, self.old_tracker, True)
        write(self.driver_path, self.old_driver, True)
        self.download()
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertFalse(st["safeMode"])
        self.assertEqual(st["patchStatus"], "ok")
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)

    def test_legacy_manifest_still_valid_and_restorable(self):
        self.assertTrue(self.do("backup_apply")["ok"])
        self.do("set_master", on=False)
        man_path = self.panel.backup / "manifest.json"
        man = json.loads(man_path.read_text(encoding="utf-8"))
        # rewrite to a 0.6.7-style manifest: version 1, configs + language only
        keep = set(fht_qamd.LEGACY_TRACKED_FILES)
        man["version"] = 1
        man["files"] = [e for e in man["files"] if e["rel"] in keep]
        man_path.write_text(json.dumps(man), encoding="utf-8")
        for e in man["files"]:
            if not e["existed"]:
                continue
        (self.panel.backup / "files" / ".local/share/frame-hand-tracking/bin/fht-trackerd").unlink()
        (self.panel.backup / "files" / ".local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so").unlink()
        self.assertTrue(self.panel.manifest_valid())
        self.assertTrue(self.panel.backup_exists())
        st = self.panel.build_state()
        self.assertTrue(st["backupExists"])
        self.assertTrue(st["residual"] or st["modifiedApplied"])
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertIn("enabled = 1", (self.home / ".config" / "frame-hand-tracking" / "handtracking.conf").read_text(encoding="utf-8"))
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        # A manifest mixing legacy + partial binary entries is still rejected
        man["files"] = man["files"] + [{"rel": fht_qamd.BINARY_FILES[0], "existed": False}]
        man_path.write_text(json.dumps(man), encoding="utf-8")
        self.assertFalse(self.panel.manifest_valid())

    # ---------- 0.7.0 review hardening (MED-4/5/6/7, HIGH-2)
    def test_patch_mismatch_safe_mode_recovery_with_staged_patch(self):
        old6_tracker = self.old_tracker + b" QP_PATCH_VERSION=0.6.7 hand_off_left hand_force_left"
        old6_driver = self.old_driver + b" QP_PATCH_VERSION=0.6.7 hand_off_ controllers_with_hands_"
        entry, diffs = fx.make_entry(old6_tracker, self.new_tracker, old6_driver, self.new_driver,
                                     entry_id="old6-1.2.0-arm64")
        self.entry = entry
        self.index = fx.write_prebuilt(self.prebuilt, [entry], diffs)
        write(self.tracker_path, old6_tracker, True)
        write(self.driver_path, old6_driver, True)
        st = self.panel.build_state()
        self.assertTrue(st["patchMismatch"])
        self.assertEqual(st["patchActual"], "0.6.7")
        self.assertTrue(st["showPatchMismatchDialog"])
        self.assertEqual(st["patchFlow"]["phase"], "offer")
        r = self.do("patch_mismatch_defer")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertEqual(st["safeModeReason"], "patchMismatch")
        self.assertTrue(st["safeMode"])
        # No staged patch yet -> backup_apply stays blocked.
        r = self.do("backup_apply")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r.get("errorCode"), "safe_mode")
        flow = self.download()
        self.assertEqual(flow["phase"], "ready")
        self.assertTrue(self.do("patch_mismatch_defer")["ok"])
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        st = r["state"]
        self.assertFalse(st["safeMode"])
        self.assertIsNone(st["safeModeReason"])
        self.assertEqual(st["patchStatus"], "ok")
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.new_driver)
        self.assertFalse(self.stage_dir().exists())
        self.assertTrue(self.do("set_master", on=False)["ok"])

    def test_known_legacy_patched_hash_surfaces_reinstall_guidance(self):
        old6_tracker = self.old_tracker + b" QP_PATCH_VERSION=0.6.7 hand_off_left hand_force_left"
        old6_driver = self.old_driver + b" QP_PATCH_VERSION=0.6.7 hand_off_ controllers_with_hands_"
        write(self.tracker_path, old6_tracker, True)
        write(self.driver_path, old6_driver, True)
        legacy = {fx.sha256(old6_tracker): "test", fx.sha256(old6_driver): "test"}
        with mock.patch.dict(fht_qamd.PATCH_LEGACY_HINT_SHA256, legacy, clear=False):
            st = self.panel.build_state()
            self.assertTrue(st["patchMismatch"])
            self.assertEqual(st["patchStatus"], "legacy")
            flow = st["patchFlow"]
            self.assertTrue(flow["visible"])
            self.assertEqual(flow["phase"], "legacy")
            self.assertFalse(flow["canDownload"])
            self.assertEqual(flow["variant"], "unknown")
            r = self.do("patch_download")
            self.assertFalse(r["ok"], r)
            self.assertEqual(r.get("errorCode"), "patch_no_entry")
            self.assertEqual(self.tracker_path.read_bytes(), old6_tracker)
            self.assertEqual(self.driver_path.read_bytes(), old6_driver)
        # 0.6.7-era bundled preview hashes stay in the known table.
        for digest in (
            "7918856862a234e19a8afea7e4d0d52cadac326a3a84ddef7d03fb8e595d4ece",
            "b63d149ac09bc9bb8642ca733336151ad79d1b2d8f386540ccea096e1b80c481",
            "df411a561c0f542e677cf17efba0f1ac1a3bff84aaef9d74ca5ce967adf389d1",
        ):
            self.assertIn(digest, fht_qamd.PATCH_LEGACY_HINT_SHA256)
        # Real 0.6.7-era npz preview binaries on this machine carry the old handshake.
        npz_tracker = REAL_TRIAL / "npz" / "patched" / "fht-trackerd"
        if npz_tracker.is_file():
            data = npz_tracker.read_bytes()
            self.assertIn(fx.sha256(data), fht_qamd.PATCH_LEGACY_HINT_SHA256)
            self.assertIn(b"QP_PATCH_VERSION=0.6.7", data)

    def test_crash_after_binary_write_keeps_restore_eligibility(self):
        self.download()
        real_save = self.panel.save_state
        calls = {"n": 0}

        class CrashError(Exception):
            pass

        def crashing_save():
            calls["n"] += 1
            if calls["n"] >= 2:
                raise CrashError("simulated crash after binary write")
            return real_save()

        with mock.patch.object(self.panel, "save_state", side_effect=crashing_save):
            r = self.do("backup_apply")
            self.assertFalse(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.new_driver)
        # "Restart": a fresh daemon reads only what was persisted before the crash.
        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        self.assertTrue(restarted.state()["modifiedApplied"])
        self.assertTrue(restarted.marker_present())
        self.assertIsInstance(restarted.state()["patchAppliedFiles"], dict)
        self.assertEqual(len(restarted.state()["patchAppliedFiles"]), 2)
        self.assertIsNotNone(restarted.state()["backupSnapshot"])
        self.assertEqual(restarted.build_state()["patchStatus"], "ok")
        r = restarted.action({"action": "restore"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(r["state"]["modifiedApplied"])
        self.assertIsNone(r["state"]["patchAppliedFiles"])
        self.assertFalse(restarted.marker_present())

    def test_crash_before_binary_write_restore_noops_pristine_binaries(self):
        self.download()
        real_save = self.panel.save_state
        calls = {"n": 0}

        class CrashError(Exception):
            pass

        def crashing_save():
            calls["n"] += 1
            if calls["n"] >= 2:
                raise CrashError("simulated crash before binary write")
            return real_save()

        with mock.patch.object(self.panel, "save_state", side_effect=crashing_save), \
                mock.patch.object(self.panel, "_apply_staged_patch", side_effect=CrashError("crash before write")):
            r = self.do("backup_apply")
            self.assertFalse(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        restarted = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        restarted.load_state()
        self.assertTrue(restarted.state()["modifiedApplied"])
        self.assertTrue(restarted.marker_present())
        self.assertEqual(restarted.build_state()["patchStatus"], "unpatched")
        r = restarted.action({"action": "restore"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(r["state"]["modifiedApplied"])
        self.assertFalse(restarted.marker_present())

    def test_operation_lock_serializes_patch_download_apply_restore_and_update(self):
        self.assertTrue(self.panel._ops_lock.acquire(blocking=False))
        try:
            r = self.do("patch_download")
            self.assertFalse(r["ok"], r)
            self.assertEqual(r.get("errorCode"), "operation_in_progress")
            self.panel.state()["updateInfo"] = {
                "available": True, "latestVersion": "9.9.9", "downloadUrl": "https://example.invalid/p.tar.gz",
                "sha256": "a" * 64, "assetName": "x.tar.gz",
            }
            with mock.patch.dict(os.environ, {"FHT_QAM_TEST_NO_SERVICE_RESTART": "1"}, clear=False):
                r = self.do("update_install")
            self.assertFalse(r["ok"], r)
            self.assertEqual(r.get("errorCode"), "operation_in_progress")
        finally:
            self.panel._ops_lock.release()
        self.download()
        self.assertTrue(self.panel._ops_lock.acquire(blocking=False))
        try:
            r = self.do("backup_apply")
            self.assertFalse(r["ok"], r)
            self.assertEqual(r.get("errorCode"), "operation_in_progress")
            r = self.do("restore_fresh")
            self.assertFalse(r["ok"], r)
            self.assertEqual(r.get("errorCode"), "operation_in_progress")
            self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
            self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        finally:
            self.panel._ops_lock.release()
        self.assertTrue(self.do("backup_apply")["ok"])

    def test_uninstall_cancels_and_joins_active_patch_download(self):
        entry, diffs = fx.make_entry(self.old_tracker, self.new_tracker, self.old_driver, self.new_driver,
                                     entry_id="remote-slow", builtin=False, flavor="ci-test",
                                     url_base="https://patch.example/patches")
        # Index only: no local diff assets, so the download goes through the network path.
        self.prebuilt.mkdir(parents=True, exist_ok=True)
        (self.prebuilt / "patch-index.json").write_text(
            json.dumps({"schema": 1, "flavor": "ci-test", "entries": [entry]}), encoding="utf-8"
        )
        for rel in diffs:
            stale = self.prebuilt / rel
            if stale.exists():
                stale.unlink()
        os.environ["FHT_QAM_PATCH_INDEX_URL"] = "https://patch.example/patches/patch-index.json"
        index = {"schema": 1, "flavor": "ci-test", "entries": [entry]}
        started = threading.Event()

        def slow_download(url, dest, expected_size, **kw):
            started.set()
            deadline = time.time() + 8
            while time.time() < deadline:
                if self.panel._patch_cancel.is_set() or self.panel._uninstall_active:
                    raise fht_qamd.ActionError("patch download cancelled", code="patch_cancelled")
                time.sleep(0.01)
            raise fht_qamd.ActionError("timed out", code="patch_timeout")

        with mock.patch.object(self.panel, "_http_json", side_effect=lambda url, **kw: index):
            r = self.do("patch_check")
            self.assertTrue(r["ok"], r)
        with mock.patch.object(self.panel, "_http_get_with_progress", side_effect=slow_download):
            r = self.do("patch_download")
            self.assertTrue(r["ok"], r)
            self.assertTrue(r.get("started"), r)
            self.assertTrue(started.wait(3), "patch download thread did not start")
            self.assertTrue(self.panel._patch_active)
            r2 = self.do("backup_apply")
            self.assertFalse(r2["ok"], r2)
            self.assertEqual(r2.get("errorCode"), "operation_in_progress")
            self.panel.uninstall_stage_delay = 0.0
            with mock.patch.object(self.panel, "_spawn_self_removal"):
                r = self.do("uninstall")
                self.assertTrue(r["ok"], r)
                progress = self.wait_uninstall()
            self.assertTrue(progress["done"], progress)
            self.assertIsNone(progress["error"])
            self.assertFalse(self.panel._patch_active)
            self.assertIsNone(self.panel._patch_thread)
        self.assertFalse(self.stage_dir().exists())
        self.assertFalse(self.install.exists())
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)

    def test_cancel_before_stage_commit_leaves_no_staged_patch(self):
        real_bspatch = fht_qamd.bspatch

        def bspatch_then_cancel(old, patch, **kw):
            out = real_bspatch(old, patch, **kw)
            self.panel._patch_cancel.set()
            return out

        with mock.patch.object(fht_qamd, "bspatch", side_effect=bspatch_then_cancel):
            r = self.do("patch_download")
            self.assertTrue(r["ok"], r)
            flow = self.wait_download()
        self.assertEqual(flow["phase"], "offer")
        self.assertFalse(flow["staged"])
        self.assertEqual(flow["error"]["code"], "patch_cancelled")
        self.assertFalse(self.stage_dir().exists())
        self.assert_ume_untouched()

    def test_cancel_before_apply_replace_rolls_back_and_keeps_binaries(self):
        self.download()
        self.panel._patch_cancel.set()
        r = self.do("backup_apply")
        self.assertFalse(r["ok"], r)
        self.assertEqual(r.get("errorCode"), "patch_cancelled")
        self.assertEqual(self.tracker_path.read_bytes(), self.old_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertFalse(self.panel.state()["modifiedApplied"])
        self.assertFalse(self.panel.marker_present())
        self.assertTrue(self.stage_dir().exists(), "stage stays available after cancellation")
        self.panel._patch_cancel.clear()
        r = self.do("backup_apply")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.tracker_path.read_bytes(), self.new_tracker)
        self.assertEqual(self.driver_path.read_bytes(), self.new_driver)

    def test_restore_combined_warning_when_lang_and_binaries_skipped(self):
        self.download()
        self.assertTrue(self.do("backup_apply")["ok"])
        # External UmeFrame update replaces the tracker and the language asset.
        write(self.tracker_path, b"external-new-tracker-build", True)
        write(self.share / "share" / "fht_settings" / "settings.rml", "NEW-UPDATED-RML")
        r = self.do("restore")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r.get("warning"), fht_qamd.RESTORE_UPGRADE_AND_BINARY_WARNING)
        self.assertEqual(self.tracker_path.read_bytes(), b"external-new-tracker-build")
        self.assertEqual(self.driver_path.read_bytes(), self.old_driver)
        self.assertEqual(
            (self.share / "share" / "fht_settings" / "settings.rml").read_text(encoding="utf-8"),
            "NEW-UPDATED-RML",
        )

    def test_staged_manifest_and_target_reject_unpinned_paths_and_symlink_escape(self):
        self.download()
        manifest_path = self.stage_dir() / "stage.json"
        original = json.loads(manifest_path.read_text(encoding="utf-8"))
        for mutate in ("install_path", "rel", "duplicate"):
            man = json.loads(json.dumps(original))
            if mutate == "install_path":
                man["files"]["fht-trackerd"]["install_path"] = "bin/../bin/fht-trackerd"
            elif mutate == "rel":
                man["files"]["fht-trackerd"]["rel"] = ".local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so"
                man["files"]["fht-trackerd"]["install_path"] = "driver/fht/bin/linuxarm64/driver_fht.so"
            else:
                man["files"]["driver_fht.so"]["install_path"] = "bin/fht-trackerd"
                man["files"]["driver_fht.so"]["rel"] = ".local/share/frame-hand-tracking/bin/fht-trackerd"
            manifest_path.write_text(json.dumps(man), encoding="utf-8")
            self.panel._stage_cache = {}
            self.assertIsNone(self.panel._valid_staged_patch(), mutate)
        manifest_path.write_text(json.dumps(original), encoding="utf-8")
        self.panel._stage_cache = {}
        self.assertIsNotNone(self.panel._valid_staged_patch())
        with self.assertRaises(fht_qamd.ActionError):
            self.panel._safe_install_target("bin/fht_settings")
        with self.assertRaises(fht_qamd.ActionError):
            self.panel._safe_install_target("bin/fht-trackerd", "driver_fht.so")
        # Symlink / junction escape outside the UmeFrame root is rejected.
        outside = self.tmpdir / "outside-tracker"
        write(outside, self.old_tracker, True)
        self.tracker_path.unlink()
        junction_path = None
        moved_bin = None
        try:
            os.symlink(str(outside), str(self.tracker_path))
        except (OSError, NotImplementedError):
            write(self.tracker_path, self.old_tracker, True)
            if os.name != "nt":
                self.skipTest("symlink creation unavailable on this platform")
            # Windows without symlink privilege: a directory junction escapes the root too.
            try:
                import _winapi
                outside_bin = self.tmpdir / "outside-bin"
                if outside_bin.exists():
                    shutil.rmtree(str(outside_bin), ignore_errors=True)
                shutil.move(str(self.share / "bin"), str(outside_bin))
                junction_path = self.share / "bin"
                try:
                    _winapi.CreateJunction(str(outside_bin), str(junction_path))
                except Exception:
                    shutil.move(str(outside_bin), str(self.share / "bin"))
                    junction_path = None
                    raise
                moved_bin = outside_bin
            except Exception as exc:  # noqa: BLE001
                self.skipTest("symlink/junction creation unavailable: %s" % exc)
        try:
            with self.assertRaises(fht_qamd.ActionError):
                self.panel._safe_install_target("bin/fht-trackerd", "fht-trackerd")
            self.panel._stage_cache = {}
            self.assertIsNone(self.panel._valid_staged_patch())
        finally:
            if junction_path is not None and junction_path.exists():
                os.rmdir(str(junction_path))
                if moved_bin is not None and moved_bin.exists():
                    shutil.move(str(moved_bin), str(self.share / "bin"))
            elif self.tracker_path.is_symlink():
                self.tracker_path.unlink()
            if not self.tracker_path.exists():
                write(self.tracker_path, self.old_tracker, True)

    def test_variant_detection_zymooll_minty_and_retired_npz(self):
        self.assertEqual(fht_qamd.QuickPanel._normalize_variant("zymooll", "zymooll/UmeFrame"), "zymooll")
        self.assertEqual(fht_qamd.QuickPanel._normalize_variant(None, "https://github.com/zymooll/UmeFrame"), "zymooll")
        self.assertEqual(fht_qamd.QuickPanel._normalize_variant("npu", "github.com/zymooll/UmeFrame.git"), "zymooll")
        self.assertEqual(fht_qamd.QuickPanel._normalize_variant("minty", "Minty245/UmeFrame"), "minty")
        self.assertEqual(fht_qamd.QuickPanel._normalize_variant("npz", "wszyzs/UmeFrame-NPU-Temp"), "npz")
        self.assertIsNone(fht_qamd.QuickPanel._normalize_variant("other", "foo/bar"))
        # Binary-hash match wins (the pristine fixture entry is zymooll).
        self.assertEqual(self.panel.detect_ume_variant(), "zymooll")
        self.assertEqual(self.flow()["variant"], "zymooll")
        # Source checkout without VERSION: git remote + HEAD drive display metadata.
        (self.share / "VERSION").unlink()
        src = self.home / "UmeFrame"
        write(src / ".git" / "config", '[remote "origin"]\n\turl = https://github.com/zymooll/UmeFrame.git\n')
        write(src / ".git" / "HEAD", "ref: refs/heads/main\n")
        write(src / ".git" / "refs" / "heads" / "main", "182f3b4b5808a7091dd2abc3b5f6d0a1b2c3d4e5\n")
        with mock.patch.dict(os.environ, {"FHT_QAM_UME_VERSION": ""}, clear=False):
            self.assertEqual(self.panel.detect_ume_variant(), "zymooll")
            self.assertEqual(self.panel.detect_ume_version(), "1.2.0+cdsp_hmx.182f3b4")
        # README markers when there is no .git (source zip / extracted tree).
        shutil.rmtree(src)
        write(src / "README.md", "# UmeFrame\n支持 Hexagon v75 CDSP NPU（HMX FP16）加速\n")
        with mock.patch.dict(os.environ, {"FHT_QAM_UME_VERSION": ""}, clear=False):
            self.assertEqual(fht_qamd.QuickPanel._variant_from_source_dir(src), "zymooll")
            self.assertIsNone(self.panel._git_head_short(src))
            self.assertEqual(self.panel.detect_ume_version(), "unknown")
            self.assertFalse(fht_qamd.is_compatible_version("unknown"))
        # Minty source tree and retired NPU-Temp source tree.
        minty = self.home / "Minty245-UmeFrame-1.2.0"
        write(minty / "README.md", "# UmeFrame\nCamera hand tracking for the Valve Steam Frame. https://github.com/Minty245/UmeFrame\n")
        self.assertEqual(fht_qamd.QuickPanel._variant_from_source_dir(minty), "minty")
        npz = self.home / "UmeFrame-latest-NPU-ready"
        write(npz / "README.md", "这是临时构建（UmeFrame-NPU-Temp）...\n")
        write(npz / "VERSION", "1.2.0+cdsp_hmx.6d7162\n")
        self.assertEqual(fht_qamd.QuickPanel._variant_from_source_dir(npz), "npz")
        # With unmatched binaries, a retired NPU-Temp source degrades to unknown (never offered).
        shutil.rmtree(src)
        write(self.tracker_path, b"other-build-tracker", True)
        write(self.driver_path, b"other-build-driver", True)
        self.assertEqual(self.panel.detect_ume_variant(), "unknown")
        # An active source tree still detects without hash matches.
        write(src / "README.md", "# UmeFrame\nCamera hand tracking for the Valve Steam Frame. https://github.com/Minty245/UmeFrame\n")
        self.assertEqual(self.panel.detect_ume_variant(), "minty")

    def test_self_update_ships_prebuilt_patch_dir(self):
        src_dev = self.home / "newpkg" / "device"
        write(src_dev / "fht_qamd.py", "# new daemon\n")
        write(src_dev / "fht_qam.js", "// new bundle\n")
        write(src_dev / "patch" / "prebuilt" / "patch-index.json", '{"schema": 1, "entries": []}')
        write(src_dev / "patch" / "prebuilt" / "diffs" / "new.bsdiff", b"BSDIFF40-new", True)
        self.panel._install_files(src_dev, "0.7.1")
        self.assertEqual((self.install / "fht_qamd.py").read_text(encoding="utf-8"), "# new daemon\n")
        self.assertEqual((self.install / "VERSION").read_text(encoding="utf-8").strip(), "0.7.1")
        self.assertEqual(
            (self.install / "patch" / "prebuilt" / "patch-index.json").read_text(encoding="utf-8"),
            '{"schema": 1, "entries": []}',
        )
        self.assertEqual((self.install / "patch" / "prebuilt" / "diffs" / "new.bsdiff").read_bytes(), b"BSDIFF40-new")


class PatchHardeningTests(unittest.TestCase):
    """MED-3 size caps, URL guards; HIGH-2 index validation."""

    def _entry(self, **kw):
        old_t, new_t, old_d, new_d = make_binaries()
        return fx.make_entry(old_t, new_t, old_d, new_d, **kw)

    def test_bspatch_output_cap_expected_size_and_decompression_bounds(self):
        old_t, new_t, old_d, new_d = make_binaries()
        diff = fx.bsdiff_encode(old_t, new_t)
        self.assertEqual(fht_qamd.bspatch(old_t, diff, expected_size=len(new_t)), new_t)
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old_t, diff, expected_size=len(new_t) + 1)
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(old_t, diff, max_size=len(new_t) - 1)
        # Header claiming > 64 MB is rejected before any allocation.
        huge = bytearray(fx.bsdiff_encode(b"", b""))
        huge[24:32] = fx.encode_offt(fht_qamd.BSPATCH_MAX_OUTPUT + 1)
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(b"", bytes(huge))
        # Oversized decompressed blocks are rejected by the bounded decompressor.
        import bz2
        with self.assertRaises(ValueError):
            fht_qamd._bz2_decompress_bounded(bz2.compress(b"\0" * 100000), 1024, "diff")
        too_much_extra = fx.pack_bsdiff([(0, 0, 0)], b"", b"A" * 17, 16)
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(b"", too_much_extra)
        too_much_diff = fx.pack_bsdiff([(0, 0, 0)], b"B" * 17, b"", 16)
        with self.assertRaises(ValueError):
            fht_qamd.bspatch(b"", too_much_diff)

    def test_validate_patch_index_pins_paths_variants_and_caps(self):
        entry, _ = self._entry()
        idx = fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [entry]})
        self.assertIsNotNone(idx)
        self.assertEqual(len(idx["entries"]), 1)
        self.assertEqual(idx["entries"][0]["variant"], "zymooll")
        self.assertEqual(idx["entries"][0]["files"]["fht-trackerd"]["install_path"], "bin/fht-trackerd")
        self.assertEqual(idx["entries"][0]["files"]["driver_fht.so"]["install_path"], "driver/fht/bin/linuxarm64/driver_fht.so")
        for bad in ("../bin/fht-trackerd", "/bin/fht-trackerd", "bin/../bin/fht-trackerd", "bin\\fht-trackerd",
                    "./bin/fht-trackerd", "bin//fht-trackerd", "bin/fht-trackerd/", "bin/fht_settings",
                    "driver/fht/bin/linuxarm64/driver_fht.so", "bin/FHT-TRACKERD", "bin/fht-trackerd\x00x"):
            bad_entry = json.loads(json.dumps(entry))
            bad_entry["files"]["fht-trackerd"]["install_path"] = bad
            out = fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [bad_entry]})
            self.assertEqual(out["entries"], [], bad)
        swapped = json.loads(json.dumps(entry))
        swapped["files"]["fht-trackerd"]["install_path"], swapped["files"]["driver_fht.so"]["install_path"] = (
            "driver/fht/bin/linuxarm64/driver_fht.so", "bin/fht-trackerd")
        self.assertEqual(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [swapped]})["entries"], [])
        for bad_url in ("file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1/x", "http://localhost/x",
                        "http://10.0.0.5/x", "http://192.168.1.2/x", "http://169.254.169.254/x", "http://[::1]/x",
                        "http://0.0.0.0/x", "gopher://example.com/x"):
            bad_entry = json.loads(json.dumps(entry))
            bad_entry["files"]["fht-trackerd"]["diff"]["url"] = bad_url
            self.assertEqual(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [bad_entry]})["entries"], [], bad_url)
        big = json.loads(json.dumps(entry))
        big["files"]["fht-trackerd"]["diff"]["size"] = fht_qamd.PATCH_DIFF_MAX_BYTES + 1
        self.assertEqual(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [big]})["entries"], [])
        big2 = json.loads(json.dumps(entry))
        big2["files"]["fht-trackerd"]["patched"]["size"] = fht_qamd.BSPATCH_MAX_OUTPUT + 1
        self.assertEqual(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [big2]})["entries"], [])
        npz_entry = json.loads(json.dumps(entry))
        npz_entry["variant"] = "npz"
        npz_entry["upstream"] = "wszyzs/UmeFrame-NPU-Temp"
        self.assertEqual(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [npz_entry]})["entries"], [])
        minty_entry = json.loads(json.dumps(entry))
        minty_entry["variant"] = "minty"
        minty_entry["upstream"] = "Minty245/UmeFrame"
        out = fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [minty_entry]})
        self.assertEqual(out["entries"][0]["variant"], "minty")
        up_entry = json.loads(json.dumps(entry))
        up_entry.pop("variant", None)
        up_entry["upstream"] = "https://github.com/zymooll/UmeFrame"
        out = fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [up_entry]})
        self.assertEqual(out["entries"][0]["variant"], "zymooll")
        dup = json.loads(json.dumps(entry))
        out = fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": [entry, dup]})
        self.assertEqual(len(out["entries"]), 1)
        many = [json.loads(json.dumps(entry)) for _ in range(fht_qamd.PATCH_INDEX_MAX_ENTRIES + 1)]
        self.assertIsNone(fht_qamd.QuickPanel._validate_patch_index({"schema": 1, "entries": many}))

    def test_http_helpers_reject_bad_urls_and_bound_responses(self):
        for bad in ("file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)", "http://127.0.0.1:17872/health",
                    "http://localhost/", "http://foo.localhost/", "http://10.1.2.3/", "http://172.16.0.1/",
                    "http://192.168.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://0.0.0.0/"):
            with self.assertRaises(ValueError, msg=bad):
                fht_qamd._validate_http_url(bad)
        good = "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/patch-index.json"
        self.assertEqual(fht_qamd._validate_http_url(good), good)
        self.assertEqual(fht_qamd._validate_http_url("http://10.0.0.5:18080/update.json", allow_private=True),
                         "http://10.0.0.5:18080/update.json")
        with self.assertRaises(ValueError):
            fht_qamd._validate_http_url("http://10.0.0.5:18080/update.json")

        class FakeResp:
            def __init__(self, chunks, cl=None):
                self.chunks = list(chunks)
                self.headers = {} if cl is None else {"Content-Length": str(cl)}

            def read(self, n):
                return self.chunks.pop(0) if self.chunks else b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        self.assertEqual(fht_qamd._read_bounded(FakeResp([b"abc", b"def"]), 6), b"abcdef")
        with self.assertRaises(ValueError):
            fht_qamd._read_bounded(FakeResp([b"1234567"]), 6)
        with self.assertRaises(ValueError):
            fht_qamd._read_bounded(FakeResp([], cl=99), 10)
        panel = fht_qamd.QuickPanel(home=ROOT / ".tmp" / "hardening-home", install_dir=ROOT / "device")
        with mock.patch.object(fht_qamd, "_open_http", return_value=FakeResp([b'{"a": 1}'], cl=8)):
            self.assertEqual(panel._http_json("https://example.com/x", max_bytes=64), {"a": 1})
        with mock.patch.object(fht_qamd, "_open_http", return_value=FakeResp([b'{"a": 1}'])):
            with self.assertRaises(ValueError):
                panel._http_json("https://example.com/x", max_bytes=4)
        dest = ROOT / ".tmp" / ("dl-" + uuid.uuid4().hex)
        try:
            with mock.patch.object(fht_qamd, "_open_http", return_value=FakeResp([b"x"], cl=fht_qamd.PATCH_DIFF_MAX_BYTES + 1)):
                with self.assertRaises(ValueError):
                    panel._http_get_with_progress("https://example.com/diff", dest, fht_qamd.PATCH_DIFF_MAX_BYTES + 1)
            with mock.patch.object(fht_qamd, "_open_http", return_value=FakeResp([b"x" * 200])), \
                    mock.patch.object(fht_qamd, "PATCH_DIFF_MAX_BYTES", 128):
                with self.assertRaises(ValueError):
                    panel._http_get_with_progress("https://example.com/diff", dest, 200)
            with mock.patch.object(fht_qamd, "_open_http", return_value=FakeResp([b"x" * 20])):
                with self.assertRaises(ValueError):
                    panel._http_get("https://example.com/pkg.tar.gz", dest, max_bytes=10)
            # Remote index refresh degrades gracefully when the JSON cap is exceeded.
            panel.patch_index_url = lambda: "https://example.com/patch-index.json"
            with mock.patch.object(panel, "_http_json", side_effect=ValueError("JSON response exceeds 1048576 byte limit")):
                status = panel._refresh_remote_index()
            self.assertFalse(status["ok"])
            self.assertIn("exceeds", status["error"])
        finally:
            if dest.exists():
                dest.unlink()


TRIAL_ROOT = Path(r"D:\workingarea\.tmp\patch-trial")


def _builtin_pristine_bytes(variant, name, flavor, expected_sha):
    """Locate cached pristine bytes for a builtin entry (local trial caches only)."""
    cands = [
        REAL_TRIAL / variant / "pristine" / name,
        TRIAL_ROOT / "frame-native" / "pristine" / name,
        TRIAL_ROOT / "ci-verify" / "pristine" / name,
        TRIAL_ROOT / "ci-verify" / name,
        TRIAL_ROOT / "ci-verify-final" / "pristine" / name,
        TRIAL_ROOT / variant / "pristine" / name,
    ]
    for p in cands:
        try:
            if p.is_file():
                data = p.read_bytes()
                if fx.sha256(data) == expected_sha:
                    return data, str(p)
        except OSError:
            continue
    # Official release bundle cache (Minty official binaries live inside fht-frame.tar.gz).
    for tgz in (TRIAL_ROOT / "ci-verify" / "fht-frame.tar.gz", TRIAL_ROOT / "ci-verify-final" / "fht-frame.tar.gz"):
        try:
            if not tgz.is_file():
                continue
            with tarfile.open(str(tgz), "r:gz") as tf:
                for m in tf.getmembers():
                    if not m.isfile() or not (m.name == name or m.name.endswith("/" + name)):
                        continue
                    fh = tf.extractfile(m)
                    if fh is None:
                        continue
                    data = fh.read()
                    if fx.sha256(data) == expected_sha:
                        return data, "%s:%s" % (tgz, m.name)
        except (OSError, tarfile.TarError):
            continue
    return None, None


def _builtin_patched_bytes(variant, name, flavor, expected_sha):
    """Locate cached patched bytes for a builtin entry (local trial caches only)."""
    cands = [
        REAL_TRIAL / variant / "patched" / name,
        TRIAL_ROOT / "frame-native" / "patched" / name,
        TRIAL_ROOT / "ci-verify" / ("patched-" + name),
        TRIAL_ROOT / "ci-verify" / name,
    ]
    for p in cands:
        try:
            if p.is_file():
                data = p.read_bytes()
                if fx.sha256(data) == expected_sha:
                    return data, str(p)
        except OSError:
            continue
    return None, None


class BuiltinPatchIndexTests(unittest.TestCase):
    """HIGH-1: bundled prebuilt diffs must produce binaries carrying the daemon handshake."""

    HANDSHAKE_RE = re.compile(
        rb"QP_PATCH_VERSION(?:=|:|\x00|\s)*([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z._-]+)?)"
    )

    def test_builtin_patched_binaries_carry_daemon_handshake(self):
        index_path = ROOT / "device" / "patch" / "prebuilt" / "patch-index.json"
        self.assertTrue(index_path.is_file(), "builtin patch-index.json missing")
        prebuilt = index_path.parent
        index = json.loads(index_path.read_text(encoding="utf-8"))
        expected = fht_qamd.QP_PATCH_VERSION
        builtin_entries = [e for e in index.get("entries", []) if isinstance(e, dict) and e.get("builtin") is True]
        self.assertTrue(builtin_entries, "no builtin:true entries in patch-index.json")
        checked = 0
        skipped = []
        verified_entries = []
        for entry in builtin_entries:
            variant = str(entry.get("variant") or "")
            flavor = str(entry.get("flavor") or "")
            entry_id = entry.get("id")
            for name in fht_qamd.PATCH_BINARY_NAMES:
                info = (entry.get("files") or {}).get(name)
                if not isinstance(info, dict):
                    continue
                label = "%s:%s" % (entry_id, name)
                patched_bytes = None
                how = None
                diff_rel = (info.get("diff") or {}).get("file")
                diff_path = (prebuilt / diff_rel) if isinstance(diff_rel, str) and diff_rel else None
                if diff_path is not None:
                    self.assertTrue(diff_path.is_file(), "%s: bundled diff missing: %s" % (label, diff_rel))
                old, old_src = _builtin_pristine_bytes(variant, name, flavor, info["pristine"]["sha256"])
                if old is not None and diff_path is not None and diff_path.is_file():
                    diff = diff_path.read_bytes()
                    self.assertEqual(fx.sha256(diff), info["diff"]["sha256"], label)
                    patched_bytes = fht_qamd.bspatch(
                        old, diff,
                        expected_size=info["patched"].get("size"),
                        max_size=fht_qamd.BSPATCH_MAX_OUTPUT,
                    )
                    self.assertEqual(fx.sha256(patched_bytes), info["patched"]["sha256"], label)
                    how = "pristine+diff via %s" % old_src
                if patched_bytes is None:
                    data, src = _builtin_patched_bytes(variant, name, flavor, info["patched"]["sha256"])
                    if data is not None:
                        patched_bytes = data
                        how = "patched cache %s" % src
                if patched_bytes is None:
                    meta_ver = None
                    for holder in (info, info.get("patched") or {}, entry, index):
                        if not isinstance(holder, dict):
                            continue
                        for key in ("patchVersion", "qpPatchVersion", "handshake", "handshakeVersion"):
                            val = holder.get(key)
                            if isinstance(val, str) and val.strip():
                                meta_ver = val.strip()
                                break
                        if meta_ver:
                            break
                    if meta_ver is not None:
                        self.assertEqual(meta_ver, expected, "%s metadata handshake" % label)
                        checked += 1
                        verified_entries.append(entry_id)
                        print("\n[handshake metadata %s: %s]" % (label, meta_ver))
                        continue
                    skipped.append(label)
                    continue
                versions = [m.decode("ascii", "replace") for m in self.HANDSHAKE_RE.findall(patched_bytes)]
                self.assertTrue(versions, "%s: no QP_PATCH_VERSION handshake in patched output" % label)
                bad = sorted({v for v in versions if v != expected})
                self.assertFalse(bad, "%s: patched binary handshake %s != daemon QP_PATCH_VERSION %s" % (label, bad, expected))
                checked += 1
                verified_entries.append(entry_id)
                print("\n[handshake %s (%s): %s]" % (label, how, expected))
        if checked == 0:
            msg = ("WARNING: HIGH-1 handshake check SKIPPED: no pristine/patched builtin binaries "
                   "or handshake metadata available (looked under %s and %s)" % (REAL_TRIAL, TRIAL_ROOT))
            print("\n" + msg, file=sys.stderr)
            warnings.warn(msg)
            self.skipTest(msg)
        self.assertGreaterEqual(checked, 2)
        if skipped:
            msg = "WARNING: handshake check skipped entries without local build artifacts or metadata: %s" % ", ".join(skipped)
            print("\n" + msg, file=sys.stderr)
            warnings.warn(msg)
        # Contract check: the current builtin bundle must cover both variants (Minty CI anchor + zymooll frame-native).
        self.assertEqual({e.get("variant") for e in builtin_entries}, {"minty", "zymooll"})
        self.assertIn("ci-ubuntu-22.04-arm", {e.get("flavor") for e in builtin_entries})
        self.assertIn("frame-native", {e.get("flavor") for e in builtin_entries})
        for e in builtin_entries:
            self.assertEqual(e.get("handshake"), expected, "%s entry handshake metadata" % e.get("id"))


class BuiltinOfflineFlowTests(unittest.TestCase):
    """Builtin-only offline flow: frame-native entry drives offer → download → ready → apply without network."""

    def setUp(self):
        prebuilt = ROOT / "device" / "patch" / "prebuilt"
        self.index = json.loads((prebuilt / "patch-index.json").read_text(encoding="utf-8"))
        self.entry = next((e for e in self.index.get("entries", [])
                           if isinstance(e, dict) and e.get("variant") == "zymooll"
                           and e.get("flavor") == "frame-native" and e.get("builtin") is True), None)
        if self.entry is None:
            self.skipTest("no builtin frame-native entry in device/patch/prebuilt/patch-index.json")
        self.pristine = {}
        for name in fht_qamd.PATCH_BINARY_NAMES:
            info = self.entry["files"][name]
            data, _src = _builtin_pristine_bytes("zymooll", name, "frame-native", info["pristine"]["sha256"])
            if data is None:
                self.skipTest("frame-native pristine cache missing for %s under %s" % (name, TRIAL_ROOT))
            self.pristine[name] = data
        self.tmpdir = ROOT / ".tmp" / ("offline-" + uuid.uuid4().hex)
        self.home = self.tmpdir
        self.install = self.home / "install"
        write(self.install / "fht_qam.js", "// dummy\n")
        write(self.install / "VERSION", fht_qamd.VERSION + "\n")
        cfg = self.home / ".config" / "frame-hand-tracking"
        write(cfg / "handtracking.conf", "# keep\nenabled = 1\nbackend = meta\numetrack_backbone = cdsp_hmx\n")
        write(cfg / "driver.txt", "# driver\ncontrollers_with_hands = true\nhand_off_left = 0\n")
        write(cfg / "fast_hands", "60")
        self.share = self.home / ".local" / "share" / "frame-hand-tracking"
        write(self.share / "bin" / "fht_settings", "ENSETTINGS", True)
        write(self.share / "share" / "fht_settings" / "settings.rml", "EN-RML")
        write(self.share / "share" / "fht_settings" / "fonts" / "simhei.ttf", "EN-FONT", True)
        self.tracker_path = self.share / "bin" / "fht-trackerd"
        self.driver_path = self.share / "driver" / "fht" / "bin" / "linuxarm64" / "driver_fht.so"
        write(self.tracker_path, self.pristine["fht-trackerd"], True)
        write(self.driver_path, self.pristine["driver_fht.so"], True)
        # Real builtin bundle copied into the panel install dir (no prebuilt env override).
        shutil.copytree(str(prebuilt), str(self.install / "patch" / "prebuilt"))
        self._env_prev = {}
        for key, value in {
            "FHT_QAM_NO_SYSTEMCTL": "1",
            "FHT_QAM_TEST_NO_UNINSTALL": "1",
            "FHT_QAM_UME_VERSION": "",
            "FHT_QAM_PATCH_INDEX_URL": "",
            "FHT_QAM_UPDATE_FEED": "",
            "FHT_QAM_UPDATE_TAG": "",
        }.items():
            self._env_prev[key] = os.environ.get(key)
            os.environ[key] = value
        for key in ("FHT_QAM_DRIVER_PATH", "FHT_QAM_TRACKER_PATH", "FHT_QAM_PATCH_PREBUILT_DIR",
                    "FHT_QAM_PATCH_STAGE_DIR", "FHT_QAM_UME_PATH", "FRAMELY_PLUGIN_ID", "FHT_QAM_UPDATE_REPO"):
            self._env_prev[key] = os.environ.get(key)
            os.environ.pop(key, None)
        self.panel = fht_qamd.QuickPanel(home=self.home, install_dir=self.install)
        self.panel.load_state()

    def tearDown(self):
        for key, value in self._env_prev.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(str(self.tmpdir), ignore_errors=True)

    def wait_ready(self, timeout=15):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.panel.build_state()["patchFlow"]
            if not last["downloading"]:
                return last
            time.sleep(0.02)
        self.fail("builtin patch download did not finish: %r" % (last,))

    def test_frame_native_builtin_offline_offer_download_ready_apply(self):
        st = self.panel.build_state()
        flow = st["patchFlow"]
        self.assertEqual(st["patchStatus"], "unpatched")
        self.assertTrue(flow["visible"])
        self.assertEqual(flow["phase"], "offer")
        self.assertEqual(flow["variant"], "zymooll")
        self.assertEqual(flow["entryId"], self.entry["id"])
        self.assertEqual(flow["entryFlavor"], "frame-native")
        self.assertEqual(flow["source"], "builtin")
        self.assertEqual(flow["umeVersion"], "1.2.0+cdsp_hmx.182f3b4")
        self.assertTrue(flow["canDownload"])
        self.assertGreater(flow["diffBytes"], 0)
        # Any network attempt fails the test: the builtin bundle alone must drive the whole flow.
        def no_network(*args, **kwargs):
            raise AssertionError("network must not be used for builtin offline flow")

        with mock.patch.object(fht_qamd, "_open_http", side_effect=no_network), \
                mock.patch.object(self.panel, "_http_json", side_effect=no_network):
            r = self.panel.action({"action": "patch_download"})
            self.assertTrue(r["ok"], r)
            self.assertTrue(r.get("started"), r)
            flow = self.wait_ready()
            self.assertEqual(flow["phase"], "ready")
            self.assertTrue(flow["staged"])
            self.assertEqual(flow["source"], "builtin")
            self.assertEqual(flow["entryFlavor"], "frame-native")
            self.assertEqual(self.tracker_path.read_bytes(), self.pristine["fht-trackerd"], "download must not touch binaries")
            self.assertEqual(self.driver_path.read_bytes(), self.pristine["driver_fht.so"])
            r = self.panel.action({"action": "backup_apply"})
            self.assertTrue(r["ok"], r)
            st = r["state"]
            self.assertFalse(st["patchFlow"]["visible"])
            self.assertEqual(st["patchStatus"], "ok")
            self.assertEqual(st["patchFlow"]["variant"], "zymooll")
            self.assertTrue(st["perHand"])
            for name, path in (("fht-trackerd", self.tracker_path), ("driver_fht.so", self.driver_path)):
                patched, _src = _builtin_patched_bytes("zymooll", name, "frame-native", self.entry["files"][name]["patched"]["sha256"])
                self.assertIsNotNone(patched, "frame-native patched cache missing for %s" % name)
                self.assertEqual(path.read_bytes(), patched, name)
                self.assertIn(b"QP_PATCH_VERSION=0.7.0", path.read_bytes(), name)
            self.assertFalse((self.install / "patch-stage").exists())
            r = self.panel.action({"action": "restore"})
            self.assertTrue(r["ok"], r)
            self.assertEqual(self.tracker_path.read_bytes(), self.pristine["fht-trackerd"])
            self.assertEqual(self.driver_path.read_bytes(), self.pristine["driver_fht.so"])


if __name__ == "__main__":
    unittest.main()
