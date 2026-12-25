"""Tests for tools/publish.py release-tooling selectors (no network/token needed)."""
import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

spec = importlib.util.spec_from_file_location("uqp_publish", ROOT / "tools" / "publish.py")
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)


class PublishToolingTests(unittest.TestCase):
    def test_resolve_tag_matches_package_version(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(ver, "0.7.0-beta.1")
        with mock.patch.object(sys, "argv", ["publish.py"]):
            tag, explicit = pub.resolve_tag()
        self.assertEqual((tag, explicit), ("v" + ver, False))
        with mock.patch.object(sys, "argv", ["publish.py", "--tag", "v" + ver]):
            tag, explicit = pub.resolve_tag()
        self.assertEqual((tag, explicit), ("v" + ver, True))
        with mock.patch.object(sys, "argv", ["publish.py", "--tag", ver]):
            tag, explicit = pub.resolve_tag()
        self.assertEqual((tag, explicit), ("v" + ver, True))
        for bad in ("v0.7.0", "v0.7.0-beta.2", "v0.6.7"):
            with mock.patch.object(sys, "argv", ["publish.py", "--tag", bad]):
                with self.assertRaises(SystemExit):
                    pub.resolve_tag()

    def test_resolve_notes_default_and_explicit(self):
        tag = "v" + (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(pub.resolve_notes(tag).name, "RELEASE_NOTES_v0.7.0-beta.1.md")
        self.assertEqual(pub.resolve_notes(tag, "RELEASE_NOTES_v0.7.0-beta.1.md").name, "RELEASE_NOTES_v0.7.0-beta.1.md")
        with self.assertRaises(SystemExit):
            pub.resolve_notes(tag, "RELEASE_NOTES_missing.md")

    def test_non_prepared_rebuilds_with_tag_channel_then_checks(self):
        calls = []
        tag = "v" + (ROOT / "VERSION").read_text(encoding="utf-8").strip()

        def fake_rebuild(owner, channel=None):
            calls.append(("rebuild", owner, channel))
            return ["make_release.py", "--channel", channel] if channel else ["make_release.py"]

        argv = ["publish.py", "--tag", tag, "--notes", "RELEASE_NOTES_v0.7.0-beta.1.md"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(pub, "set_update_repo", side_effect=fake_rebuild) as rebuild, \
                mock.patch.object(pub, "validate_prepared", side_effect=lambda: calls.append(("validate",))), \
                mock.patch.object(pub, "update_channel_of_dist", return_value="beta"), \
                mock.patch.object(pub, "ensure_repo", side_effect=StopIteration("network")):
            with self.assertRaises(StopIteration):
                pub.main()
        rebuild.assert_called_once_with("wszyzs", "beta")
        self.assertEqual(calls, [("rebuild", "wszyzs", "beta"), ("validate",)])
        # set_update_repo passes --channel to make_release.py
        with mock.patch.object(pub, "req", side_effect=RuntimeError("no network")), \
                mock.patch.object(pub.subprocess, "check_call") as check_call:
            pub.set_update_repo("wszyzs", "beta")
        self.assertEqual(check_call.call_args[0][0][-2:], ["--channel", "beta"])

    def test_non_prepared_channel_mismatch_after_rebuild_is_fatal(self):
        tag = "v" + (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        argv = ["publish.py", "--tag", tag, "--notes", "RELEASE_NOTES_v0.7.0-beta.1.md"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(pub, "set_update_repo") as rebuild, \
                mock.patch.object(pub, "validate_prepared"), \
                mock.patch.object(pub, "update_channel_of_dist", return_value="stable"), \
                mock.patch.object(pub, "ensure_repo") as ensure_repo:
            with self.assertRaises(SystemExit):
                pub.main()
        rebuild.assert_called_once_with("wszyzs", "beta")
        ensure_repo.assert_not_called()

    def test_prepared_dry_run_uses_selectors_without_token(self):
        tag = "v" + (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        argv = ["publish.py", "--tag", tag, "--notes", "RELEASE_NOTES_v0.7.0-beta.1.md", "--prepared", "--dry-run"]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(pub, "validate_prepared") as validate, \
                mock.patch.object(pub, "update_channel_of_dist", return_value="beta"), \
                redirect_stdout(buf):
            rc = pub.main()
        self.assertEqual(rc, 0)
        validate.assert_called_once_with()
        out = buf.getvalue()
        self.assertIn("tag: " + tag + " (explicit)", out)
        self.assertIn("prerelease: True", out)
        self.assertIn("notes: RELEASE_NOTES_v0.7.0-beta.1.md", out)
        self.assertIn("update.json channel: beta", out)
        self.assertIn("would create release: tag=%s" % tag, out)
        self.assertIn("dist validated", out)


if __name__ == "__main__":
    unittest.main()
