"""Unit tests for framely hook scripts (mocked systemctl / HTTP / subprocess)."""
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
HOOKS = HERE.parent / "framely" / "hooks"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


hook_common = load_module("hook_common", HOOKS / "hook_common.py")
uninstall_hook = load_module("uninstall_hook", HOOKS / "uninstall_hook.py")
sys.path.insert(0, str(HERE.parent / "framely"))
backend = load_module("framely_backend", HERE.parent / "framely" / "backend.py")


class RestoreFreshTests(unittest.TestCase):
    def test_daemon_up_uses_api(self):
        with mock.patch.object(hook_common, "daemon_action", return_value={"ok": True, "restored": True}) as action:
            result = hook_common.restore_fresh()
            action.assert_called_once_with("restore_fresh")
        self.assertTrue(result["ok"])

    def test_daemon_dead_falls_back_to_restore_only(self):
        with mock.patch.object(hook_common, "daemon_action", return_value={"ok": False, "error": "conn refused"}), \
             mock.patch.object(hook_common, "DAEMON") as daemon, \
             mock.patch.object(hook_common, "run") as runner:
            daemon.is_file.return_value = True
            runner.return_value = mock.Mock(returncode=0)
            result = hook_common.restore_fresh()
            args = runner.call_args[0][0]
            self.assertIn("--restore-only", args)
        self.assertTrue(result["ok"])

    def test_daemon_dead_and_no_script_fails_cleanly(self):
        with mock.patch.object(hook_common, "daemon_action", return_value={"ok": False}), \
             mock.patch.object(hook_common, "DAEMON", Path("/nonexistent/fht_qamd.py")):
            result = hook_common.restore_fresh()
        self.assertFalse(result["ok"])


class BackendHookTests(unittest.TestCase):
    def test_on_start_starts_service(self):
        with mock.patch.object(hook_common, "reset_deadline") as reset, \
                mock.patch.object(backend, "systemctl") as ctl:
            ctl.return_value = mock.Mock(returncode=0)
            result = backend.install_daemon({})
            ctl.assert_called_once_with("start", backend.SERVICE)
            reset.assert_called_once()
        self.assertTrue(result["started"])

    def test_on_start_failure_raises(self):
        with mock.patch.object(backend, "systemctl") as ctl:
            ctl.return_value = mock.Mock(returncode=1, stderr="failed")
            with self.assertRaises(RuntimeError):
                backend.install_daemon({})

    def test_on_stop_restores_then_stops(self):
        calls = []
        with mock.patch.object(hook_common, "reset_deadline") as reset, \
             mock.patch.object(hook_common, "daemon_action", return_value={"ok": True, "restored": True}), \
             mock.patch.object(backend, "systemctl", side_effect=lambda *a: calls.append(a) or mock.Mock(returncode=0)):
            result = backend.stop_daemon({})
        self.assertEqual(calls, [("stop", hook_common.SERVICE)])
        reset.assert_called_once()
        self.assertTrue(result["restored"])

    def test_on_stop_restore_failure_stops_nothing(self):
        """Restore failure must still stop the service (finally), then raise."""
        with mock.patch.object(hook_common, "daemon_action", return_value={"ok": False, "error": "boom"}), \
             mock.patch.object(backend, "systemctl") as ctl:
            ctl.return_value = mock.Mock(returncode=0)
            with self.assertRaises(RuntimeError):
                backend.stop_daemon({})
            ctl.assert_called_once_with("stop", backend.SERVICE)

    def test_on_stop_uninstall_defers_to_uninstall_hook(self):
        with mock.patch.object(hook_common, "reset_deadline") as reset, \
                mock.patch.object(hook_common, "restore_fresh") as restore, \
                mock.patch.object(backend, "systemctl") as ctl:
            result = backend.stop_daemon({"phase": "onStop", "reason": "uninstall"})
        reset.assert_called_once()
        restore.assert_not_called()
        ctl.assert_not_called()
        self.assertEqual(result, {"deferred": "uninstall"})

    def test_on_stop_treats_in_progress_uninstall_as_success(self):
        with mock.patch.object(hook_common, "restore_fresh",
                               return_value={"ok": False, "error": "Uninstall is in progress"}), \
                mock.patch.object(backend, "systemctl") as ctl:
            ctl.return_value = mock.Mock(returncode=0)
            result = backend.stop_daemon({})
        ctl.assert_called_once_with("stop", backend.SERVICE)
        self.assertEqual(result, {"deferred": "uninstall", "uninstallInProgress": True})


class UninstallHookTests(unittest.TestCase):
    def test_success_polls_done_then_waits_inactive(self):
        stages = [
            {"phase": "stopping_injector", "done": False},
            {"phase": "removing_service", "done": False},
            {"phase": "done", "done": True},
        ]
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=True), \
             mock.patch.object(uninstall_hook, "daemon_action", return_value={"ok": True, "started": True}), \
             mock.patch.object(hook_common, "uninstall_progress", side_effect=stages), \
             mock.patch.object(hook_common.time, "sleep"), \
             mock.patch.object(uninstall_hook, "process_running", return_value=False), \
             mock.patch.object(uninstall_hook, "wait_service_inactive", return_value=True) as wait:
            code = uninstall_hook.main()
            wait.assert_called_once()
        self.assertEqual(code, 0)

    def test_uninstall_error_returns_nonzero(self):
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=True), \
             mock.patch.object(uninstall_hook, "daemon_action", return_value={"ok": True}), \
             mock.patch.object(hook_common, "uninstall_progress",
                               return_value={"phase": "restoring_files", "done": True, "error": "restore failed"}), \
             mock.patch.object(hook_common.time, "sleep"), \
             mock.patch.object(uninstall_hook, "wait_service_inactive") as wait:
            code = uninstall_hook.main()
            wait.assert_not_called()
        self.assertEqual(code, 1)

    def test_service_never_inactive_returns_nonzero(self):
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=True), \
             mock.patch.object(uninstall_hook, "daemon_action", return_value={"ok": True}), \
             mock.patch.object(hook_common, "uninstall_progress",
                               return_value={"phase": "done", "done": True}), \
             mock.patch.object(hook_common.time, "sleep"), \
             mock.patch.object(uninstall_hook, "wait_service_inactive", return_value=False):
            code = uninstall_hook.main()
        self.assertEqual(code, 1)

    def test_uninstall_request_fails(self):
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=True), \
                mock.patch.object(uninstall_hook, "daemon_action", return_value={"ok": False, "error": "no daemon"}):
            code = uninstall_hook.main()
        self.assertEqual(code, 1)

    def test_daemon_unavailable_returns_nonzero(self):
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=False), \
                mock.patch.object(uninstall_hook, "unit_file_exists", return_value=True), \
                mock.patch.object(uninstall_hook, "daemon_action") as action:
            code = uninstall_hook.main()
        action.assert_not_called()
        self.assertEqual(code, 1)

    def test_already_uninstalled_returns_zero(self):
        with mock.patch.object(uninstall_hook, "ensure_daemon_running", return_value=False), \
                mock.patch.object(uninstall_hook, "unit_file_exists", return_value=False), \
                mock.patch.object(uninstall_hook, "process_running", return_value=False), \
                mock.patch.object(uninstall_hook, "daemon_action") as action:
            code = uninstall_hook.main()
        action.assert_not_called()
        self.assertEqual(code, 0)

    def test_ensure_daemon_running_starts_stopped_service(self):
        with mock.patch.object(hook_common, "daemon_healthy", side_effect=[False, False, True]), \
                mock.patch.object(hook_common, "systemctl") as ctl, \
                mock.patch.object(hook_common.time, "sleep"):
            ctl.return_value = mock.Mock(returncode=0)
            self.assertTrue(hook_common.ensure_daemon_running())
        ctl.assert_called_once_with("start", hook_common.SERVICE)

    def test_ensure_daemon_running_skips_start_when_healthy(self):
        with mock.patch.object(hook_common, "daemon_healthy", return_value=True), \
                mock.patch.object(hook_common, "systemctl") as ctl:
            self.assertTrue(hook_common.ensure_daemon_running())
        ctl.assert_not_called()


class DeadlineTests(unittest.TestCase):
    def test_reset_deadline_restores_expired_budget(self):
        old = hook_common._DEADLINE_START
        try:
            hook_common._DEADLINE_START = hook_common.time.monotonic() - 100
            self.assertEqual(hook_common.deadline_remaining(), 0.0)
            hook_common.reset_deadline()
            self.assertGreater(hook_common.deadline_remaining(), 10)
        finally:
            hook_common._DEADLINE_START = old

    def test_run_supplies_user_bus_env_when_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(hook_common.subprocess, "run") as runner:
            runner.return_value = mock.Mock(returncode=0)
            hook_common.run(["systemctl", "--user", "is-active"], timeout=2)
        env = runner.call_args.kwargs["env"]
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/%d" % uid)
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/%d/bus" % uid)

    def test_vendored_installer_sets_user_bus_env(self):
        text = (HERE.parent / "framely" / "install.sh").read_text(encoding="utf-8")
        self.assertIn('XDG_RUNTIME_DIR="/run/user/$(id -u)"', text)
        self.assertIn('DBUS_SESSION_BUS_ADDRESS="unix:path=${XDG_RUNTIME_DIR}/bus"', text)

    def test_budget_raises_after_expiry(self):
        with mock.patch.object(hook_common, "deadline_remaining", return_value=0.0):
            with self.assertRaises(TimeoutError):
                hook_common.budget(4)

    def test_budget_clamps_to_remaining(self):
        with mock.patch.object(hook_common, "deadline_remaining", return_value=1.5):
            self.assertEqual(hook_common.budget(4), 1.5)

    def test_slow_response_total_within_deadline(self):
        """Simulate slow daemon + slow systemctl; total wall time ≤ 12 s."""
        import time as _time
        start = _time.monotonic()
        def slow_daemon(action, timeout=None):
            _time.sleep(0.4)
            return {"ok": False, "error": "simulated timeout"}
        def slow_systemctl(*args, **kwargs):
            _time.sleep(0.4)
            return mock.Mock(returncode=0)
        with mock.patch.object(hook_common, "daemon_action", side_effect=slow_daemon), \
             mock.patch.object(hook_common, "run", side_effect=slow_systemctl), \
             mock.patch.object(hook_common, "DAEMON") as daemon, \
             mock.patch.object(hook_common.time, "sleep"):
            daemon.is_file.return_value = True
            hook_common.restore_fresh()
        elapsed = _time.monotonic() - start
        self.assertLess(elapsed, hook_common.HOOK_DEADLINE, "hook exceeded shared deadline")


class ManifestTests(unittest.TestCase):
    def test_manifest_fields_and_hooks(self):
        manifest = json.loads((HERE.parent / "framely" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["apiVersion"], 1)
        self.assertTrue(manifest["backend"]["autostart"])
        self.assertEqual(manifest["lifecycle"]["onInstall"]["entry"], "hooks/install.sh")
        self.assertEqual(manifest["lifecycle"]["onUninstall"]["entry"], "hooks/uninstall.sh")
        self.assertTrue(manifest["lifecycle"]["onStart"])
        self.assertTrue(manifest["lifecycle"]["onStop"])
        self.assertLessEqual(manifest["lifecycle"]["timeoutSeconds"], 15)


if __name__ == "__main__":
    unittest.main()
