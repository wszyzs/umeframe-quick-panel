"""Tests for framely pack.py: zip structure, sha256 manifest, shebang checks."""
import hashlib
import importlib.util
import json
import sys
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "framely"))
import pack as pack_mod


class PackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = ROOT / ".tmp" / "test-pack" / "ume.umeframe-quick-panel-0.7.0-beta.1.framely"
        cls.out.parent.mkdir(parents=True, exist_ok=True)
        cls.path, cls.digest = pack_mod.pack(ROOT / "framely", cls.out)

    def test_zip_structure_and_hashes(self):
        with zipfile.ZipFile(self.path) as zf:
            names = zf.namelist()
            self.assertIn("manifest.json", names)
            self.assertEqual(len(names), len(set(names)), "duplicate zip entries")
            manifest = json.loads(zf.read("manifest.json"))
            payload_names = [n for n in names if n != "manifest.json"]
            self.assertEqual(set(payload_names), set(manifest["files"]))
            for rel, digest in manifest["files"].items():
                self.assertEqual(hashlib.sha256(zf.read(rel)).hexdigest(), digest)

    def test_executable_entries_have_shebang(self):
        manifest = json.loads(self.path.with_suffix(".json").read_text(encoding="utf-8")) if False else None
        with zipfile.ZipFile(self.path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
        entries = [manifest["backend"]["entry"]]
        for hook in ("onInstall", "onUninstall"):
            entries.append(manifest["lifecycle"][hook]["entry"])
        with zipfile.ZipFile(self.path) as zf:
            for entry in entries:
                self.assertTrue(zf.read(entry).startswith(b"#!"), "missing shebang: %s" % entry)

    def test_icon_is_valid_png(self):
        with zipfile.ZipFile(self.path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            icon = zf.read(manifest["icon"])
        dims = pack_mod.png_dimensions(icon)
        self.assertEqual(dims, (256, 256))

    def test_excluded_dev_files_not_packed(self):
        with zipfile.ZipFile(self.path) as zf:
            names = zf.namelist()
        for excluded in ("pack.py", "package.json", "src/QuickPage.tsx", "src/main.tsx"):
            self.assertNotIn(excluded, names)

    def test_output_digest_matches_file(self):
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.digest)

    def test_runtime_files_staged_in_zip(self):
        import tempfile
        with zipfile.ZipFile(self.path) as zf:
            names = zf.namelist()
        for rel in ("device/fht_qamd.py", "device/fht_qam.js", "device/lang/zh/fht_settings",
                    "device/lang/zh-Hant/simhei.ttf", "device/fht-qam.service.in", "VERSION", "install.sh",
                    "device/patch/prebuilt/patch-index.json",
                    "device/patch/prebuilt/diffs/minty-v1.2.0-arm64-fht-trackerd.bsdiff",
                    "device/patch/prebuilt/diffs/minty-v1.2.0-arm64-driver_fht.so.bsdiff",
                    "device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff",
                    "device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff"):
            self.assertIn(rel, names)
        with zipfile.ZipFile(self.path) as zf:
            self.assertEqual(zf.read("device/fht-qam.service.in"),
                             (ROOT / "device" / "fht-qam.service.in").read_bytes())
        with zipfile.ZipFile(self.path) as zf, tempfile.TemporaryDirectory() as tmp:
            zf.extractall(tmp)
            extracted = Path(tmp)
            for rel in ("device/fht_qamd.py", "device/fht_qam.js", "device/lang/zh/fht_settings",
                        "device/fht-qam.service.in", "VERSION", "install.sh", "page.js"):
                self.assertTrue((extracted / rel).is_file(), "missing after unpack: %s" % rel)

    def test_page_bundle_non_trivial(self):
        with zipfile.ZipFile(self.path) as zf:
            page = zf.read("page.js").decode("utf-8")
        self.assertGreater(len(page.encode("utf-8")), 2048, "page.js too small")
        self.assertIn("__framelyBridge", page)
        self.assertNotIn("uninstallProgress", page)
        self.assertIn("nativeMenuHint", page)
        self.assertIn("export_diagnostics", page)
        self.assertIn("Toggle semantics", page)
        self.assertIn("开关语义", page)

    def test_package_download_url_and_root_manifest_icon(self):
        root_manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(root_manifest["id"], "ume.umeframe-quick-panel")
        self.assertEqual(root_manifest["version"], "0.7.0-beta.1")
        self.assertEqual(root_manifest["icon"], "icon.png")
        self.assertEqual(root_manifest["files"], {})
        self.assertNotIn("downloadUrl", root_manifest)
        with zipfile.ZipFile(self.path) as zf:
            packaged = json.loads(zf.read("manifest.json"))
            self.assertEqual(packaged["downloadUrl"], pack_mod.DEFAULT_DOWNLOAD_URL)
            self.assertEqual(zf.read("icon.png"), (ROOT / "icon.png").read_bytes())
        for key in ("id", "name", "version", "description", "author", "details",
                    "tags", "icon", "backend", "lifecycle", "ui"):
            self.assertEqual(packaged[key], root_manifest[key], key)

    def test_release_json_generation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "release.json"
            document = pack_mod.release_json(self.path, out)
            self.assertEqual(document["schemaVersion"], 1)
            self.assertEqual(len(document["plugins"]), 1)
            plugin = document["plugins"][0]
            for required in ("id", "name", "version", "apiVersion", "author",
                             "description", "asset", "size", "sha256", "runAs"):
                self.assertIn(required, plugin)
            self.assertEqual(plugin["asset"], self.path.name)
            self.assertEqual(plugin["sha256"], self.digest)
            self.assertEqual(plugin["size"], self.path.stat().st_size)
            self.assertEqual(plugin["runAs"], "steamos")
            self.assertNotIn("downloadUrl", plugin)
            self.assertNotIn("backend", plugin)
            self.assertNotIn("files", plugin)
            icon_path = out.parent / plugin["icon"]
            self.assertTrue(icon_path.is_file())
            self.assertEqual(icon_path.read_bytes(), (ROOT / "icon.png").read_bytes())
            self.assertTrue(out.is_file())


if __name__ == "__main__":
    unittest.main()
