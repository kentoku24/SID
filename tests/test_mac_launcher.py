import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def load_launcher():
    spec = importlib.util.spec_from_file_location(
        "mac_launcher_test", os.path.join(os.path.dirname(__file__), "..", "sid", "mac_launcher.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MacLauncherTest(unittest.TestCase):
    def test_prune_logs_keeps_five_rotated_logs_and_current_log(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            for i in range(8):
                path = data / f"server.20261228-00000{i}.log"
                path.write_text(str(i))
                os.utime(path, (1000000000 + i, 1000000000 + i))
            (data / "server.log").write_text("current")
            launcher.prune_logs("server", data)
            self.assertEqual(len(list(data.glob("server.*.log"))), 5)
            self.assertTrue((data / "server.log").exists())
            self.assertFalse((data / "server.20261228-000000.log").exists())

    def test_pid_file_matches_process_identity(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "server.pid"
            launcher.write_pid_file(path, os.getpid())
            self.assertTrue(launcher.pid_matches(path, "python"))
            self.assertFalse(launcher.pid_matches(path, "definitely-not-this-process"))

    def test_parse_emulator_target_uses_last_grpc_line(self):
        launcher = load_launcher()
        log = "noise\nINFO | Started GRPC server at 127.0.0.1:8554, security = Local\nINFO | Started GRPC server at [::1]:8554, security = Local\n"
        self.assertEqual(launcher.parse_emulator_target(log), "[::1]:8554")
        self.assertEqual(launcher.parse_emulator_target(""), "localhost:8554")

    def test_server_env_contains_host_pc_and_grpc_configuration(self):
        launcher = load_launcher()
        values = {
            "SID_PORT": "8620",
            "SID_BIND_HOST": "100.64.0.1",
            "SID_HOST_NAME": "mac",
            "SID_HOST_FQDN": "mac.example.ts.net",
            "SID_LLM_KEY": "secret",
            "PATH": "/usr/bin",
        }
        with patch.dict(os.environ, values, clear=True):
            env = launcher.server_env("grpc-token", "8765", "pc-token", "/sdk", "emulator-5556")
        self.assertEqual(env["SID_ALLOWED_HOSTS"], "100.64.0.1:8620,mac:8620,mac.example.ts.net:8620")
        self.assertEqual(env["SID_PC_URL"], "http://127.0.0.1:8765")
        self.assertEqual(env["SID_PC_TOKEN"], "pc-token")
        self.assertEqual(env["SID_GRPC_TOKEN"], "grpc-token")
        self.assertEqual(env["SID_ANDROID_SERIAL"], "emulator-5556")
        self.assertEqual(env["ANDROID_HOME"], "/sdk")
        self.assertTrue(env["PATH"].startswith("/sdk/platform-tools:"))

    def test_server_env_explicit_key_overrides_launcher_environment(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {"SID_BIND_HOST": "100.64.0.1", "SID_LLM_KEY": "launcher-copy"}, clear=True):
            env = launcher.server_env("grpc-token", "8765", "pc-token", "/sdk", "emulator-5554", "server-only")
        self.assertEqual(env["SID_LLM_KEY"], "server-only")

    def test_server_env_requires_tailscale_bind_host(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                launcher.server_env("grpc-token", "8765", "pc-token", "/sdk", "emulator-5554")

    def test_restart_pc_without_bind_host_fails_before_lifecycle_changes(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "ensure_pc_image") as ensure_pc_image:
            with self.assertRaises(RuntimeError):
                launcher.restart_pc()
        ensure_pc_image.assert_not_called()

    def test_android_env_points_emulator_at_repository_avd(self):
        launcher = load_launcher()
        env = launcher.android_env("/sdk")
        self.assertEqual(env["ANDROID_HOME"], "/sdk")
        self.assertEqual(env["ANDROID_SDK_ROOT"], "/sdk")
        self.assertTrue(env["ANDROID_AVD_HOME"].endswith("/avd"))

    def test_avd_image_missing_detects_absent_sdk_image(self):
        launcher = load_launcher()
        image = "system-images/android-35/google_apis_playstore/arm64-v8a"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            avd = root / "avd" / "sid.avd"
            avd.mkdir(parents=True)
            (avd / "config.ini").write_text(f"image.sysdir.1={image}/\n")
            sdk = root / "sdk"
            sdk.mkdir()
            self.assertEqual(launcher.avd_system_image(root / "avd"), image)
            self.assertEqual(launcher.sdk_package_for_image(image),
                             "system-images;android-35;google_apis_playstore;arm64-v8a")
            self.assertTrue(launcher.avd_image_missing(sdk, root / "avd"))
            target = sdk / image
            target.mkdir(parents=True)
            (target / "system.img").write_text("image")
            self.assertFalse(launcher.avd_image_missing(sdk, root / "avd"))

    def test_choose_emulator_port_skips_busy_pair(self):
        launcher = load_launcher()
        busy = {5554, 5555}
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(launcher, "loopback_port_free", side_effect=lambda port: port not in busy):
            self.assertEqual(launcher.choose_emulator_port(), 5556)

    def test_choose_emulator_port_rejects_range_adb_does_not_scan(self):
        launcher = load_launcher()
        with patch.object(launcher, "loopback_port_free", return_value=True):
            with patch.dict(os.environ, {"SID_EMULATOR_PORT": "5586"}, clear=True):
                with self.assertRaises(RuntimeError):
                    launcher.choose_emulator_port()
            with patch.dict(os.environ, {"SID_EMULATOR_PORT": "5584"}, clear=True):
                self.assertEqual(launcher.choose_emulator_port(), 5584)

    def test_emulator_console_port_reads_process_arguments(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "emulator.pid").write_text("123\n")
            with patch.object(launcher, "DATA", data), \
                    patch.object(launcher, "output", return_value="qemu-system-aarch64 -avd sid -port 5556 -grpc 8554"):
                self.assertEqual(launcher.emulator_console_port(), 5556)
                self.assertEqual(launcher.emulator_serial(), "emulator-5556")

    def test_start_emulator_uses_automatic_grpc_allocation(self):
        launcher = load_launcher()

        class Process:
            pid = 123

            def poll(self):
                return None

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            data = root / "data"
            data.mkdir()
            discovery = root / "pid_123.ini"
            discovery.write_text("grpc.token=token\n")
            with patch.object(launcher, "DATA", data), \
                    patch.object(launcher, "android_home", return_value="/sdk"), \
                    patch.object(launcher, "android_env", return_value={}), \
                    patch.object(launcher, "choose_emulator_port", return_value=5556), \
                    patch.object(launcher, "discovery_file", return_value=discovery), \
                    patch.object(launcher, "write_pid_file"), \
                    patch.object(launcher.subprocess, "run"), \
                    patch.object(launcher.subprocess, "Popen", return_value=Process()) as popen:
                launcher.start_emulator()
        args = popen.call_args.args[0]
        self.assertEqual(args[args.index("-grpc") + 1], "auto")
        self.assertIn("-grpc-use-token", args)

    def test_write_token_repairs_permissive_existing_file(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "pcd.token"
            path.write_text("old\n")
            os.chmod(path, 0o644)
            launcher.write_token(path, "secret")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_text(), "secret\n")

    def test_write_token_refuses_symlink(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "target"
            target.write_text("target\n")
            path = Path(d) / "pcd.token"
            path.symlink_to(target)
            with self.assertRaises(OSError):
                launcher.write_token(path, "secret")
            self.assertEqual(target.read_text(), "target\n")

    def test_emulator_token_caches_discovery_token(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            pid = os.getpid()
            (data / "emulator.pid").write_text(f"{pid}\n")
            discovery = data / "pid.ini"
            discovery.write_text("grpc.token=abc==\n")
            with patch.object(launcher, "DATA", data), \
                    patch.object(launcher, "emulator_alive", return_value=True), \
                    patch.object(launcher, "discovery_file", return_value=discovery):
                self.assertEqual(launcher.emulator_token(), "abc==")
            cached = (data / "emulator-grpc.token").read_text().splitlines()
            self.assertEqual(cached, [str(pid), launcher.process_stamp(pid), "abc=="])
            self.assertEqual((data / "emulator-grpc.token").stat().st_mode & 0o777, 0o600)

    def test_emulator_token_uses_cache_for_same_process(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            pid = os.getpid()
            (data / "emulator.pid").write_text(f"{pid}\n")
            stamp = launcher.process_stamp(pid)
            (data / "emulator-grpc.token").write_text(f"{pid}\n{stamp}\ncached\n")
            with patch.object(launcher, "DATA", data), \
                    patch.object(launcher, "emulator_alive", return_value=True), \
                    patch.object(launcher, "discovery_file", return_value=data / "missing.ini"):
                self.assertEqual(launcher.emulator_token(), "cached")

    def test_emulator_token_rejects_cache_for_other_process(self):
        launcher = load_launcher()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            pid = os.getpid()
            (data / "emulator.pid").write_text(f"{pid}\n")
            (data / "emulator-grpc.token").write_text(f"{pid + 1}\nstamp\ncached\n")
            with patch.object(launcher, "DATA", data), \
                    patch.object(launcher, "emulator_alive", return_value=True), \
                    patch.object(launcher, "discovery_file", return_value=data / "missing.ini"):
                self.assertEqual(launcher.emulator_token(), "")


    def test_watchdog_step_restarts_dead_server(self):
        launcher = load_launcher()
        with patch.object(launcher, "emulator_alive", return_value=True), \
                patch.object(launcher, "server_alive", return_value=False), \
                patch.object(launcher, "start_server") as start_server, \
                patch.object(launcher, "start_emulator") as start_emulator:
            launcher.watchdog_step("key")
        start_server.assert_called_once_with("key")
        start_emulator.assert_not_called()

    def test_watchdog_step_emulator_restart_takes_server_down(self):
        launcher = load_launcher()
        with patch.object(launcher, "emulator_alive", return_value=False), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "start_emulator") as start_emulator, \
                patch.object(launcher, "signal_pid_file") as signal_pid_file, \
                patch.object(launcher, "stop_pid_file"), \
                patch.object(launcher, "start_server") as start_server:
            launcher.watchdog_step("key")
        start_emulator.assert_called_once_with()
        signal_pid_file.assert_called_once()
        start_server.assert_called_once_with("key")

    def test_watchdog_step_leaves_healthy_system_alone(self):
        launcher = load_launcher()
        with patch.object(launcher, "emulator_alive", return_value=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "start_server") as start_server, \
                patch.object(launcher, "start_emulator") as start_emulator:
            launcher.watchdog_step("key")
        start_server.assert_not_called()
        start_emulator.assert_not_called()

    def test_stop_processes_signals_watchdog_before_server(self):
        launcher = load_launcher()
        signaled = []
        with patch.object(launcher, "watchdog_alive", return_value=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "emulator_alive", return_value=False), \
                patch.object(launcher, "signal_pid_file", side_effect=lambda path, sig: signaled.append(path.name)), \
                patch.object(launcher, "stop_pid_file"):
            launcher.stop_processes()
        self.assertEqual(signaled, ["watchdog.pid", "server.pid"])

    def test_restart_pc_keeps_server_when_connection_is_unchanged(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {"SID_BIND_HOST": "100.64.0.1"}, clear=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "ensure_pc_image"), \
                patch.object(launcher, "remove_pc"), \
                patch.object(launcher, "ensure_directories"), \
                patch.object(launcher, "start_pc"), \
                patch.object(launcher, "pc_port", return_value="8765"), \
                patch.object(launcher, "pc_token", return_value="token"), \
                patch.object(launcher, "signal_pid_file") as signal_pid_file, \
                patch.object(launcher, "start_server") as start_server:
            launcher.restart_pc()
        signal_pid_file.assert_not_called()
        start_server.assert_not_called()

    def test_restart_pc_restarts_server_when_connection_changes(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {"SID_BIND_HOST": "100.64.0.1"}, clear=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "ensure_pc_image"), \
                patch.object(launcher, "remove_pc"), \
                patch.object(launcher, "ensure_directories"), \
                patch.object(launcher, "start_pc"), \
                patch.object(launcher, "pc_port", side_effect=["8765", "8766"]), \
                patch.object(launcher, "pc_token", return_value="token"), \
                patch.object(launcher, "signal_pid_file") as signal_pid_file, \
                patch.object(launcher, "stop_pid_file"), \
                patch.object(launcher, "watchdog_alive", return_value=False), \
                patch.object(launcher, "start_server") as start_server:
            launcher.restart_pc()
        signal_pid_file.assert_called_once()
        start_server.assert_called_once()

    def test_restart_pc_changed_connection_defers_to_watchdog(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {"SID_BIND_HOST": "100.64.0.1"}, clear=True), \
                patch.object(launcher, "server_alive", return_value=True), \
                patch.object(launcher, "ensure_pc_image"), \
                patch.object(launcher, "remove_pc"), \
                patch.object(launcher, "ensure_directories"), \
                patch.object(launcher, "start_pc"), \
                patch.object(launcher, "pc_port", side_effect=["8765", "8766"]), \
                patch.object(launcher, "pc_token", return_value="token"), \
                patch.object(launcher, "signal_pid_file"), \
                patch.object(launcher, "stop_pid_file"), \
                patch.object(launcher, "watchdog_alive", return_value=True), \
                patch.object(launcher, "start_server") as start_server:
            launcher.restart_pc()
        start_server.assert_not_called()

    def test_start_launches_watchdog(self):
        launcher = load_launcher()
        with patch.object(launcher, "ensure_directories"), \
                patch.object(launcher, "setup_android"), \
                patch.object(launcher, "ensure_pc_image"), \
                patch.object(launcher, "start_pc"), \
                patch.object(launcher, "start_emulator"), \
                patch.object(launcher, "start_server"), \
                patch.object(launcher, "start_watchdog") as start_watchdog, \
                patch.object(launcher, "host_url", return_value="url"):
            launcher.start("key")
        start_watchdog.assert_called_once_with("key")


if __name__ == "__main__":
    unittest.main()
