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
            env = launcher.server_env("grpc-token", "8765", "pc-token", "/sdk")
        self.assertEqual(env["SID_ALLOWED_HOSTS"], "100.64.0.1:8620,mac:8620,mac.example.ts.net:8620")
        self.assertEqual(env["SID_PC_URL"], "http://127.0.0.1:8765")
        self.assertEqual(env["SID_PC_TOKEN"], "pc-token")
        self.assertEqual(env["SID_GRPC_TOKEN"], "grpc-token")
        self.assertEqual(env["ANDROID_HOME"], "/sdk")
        self.assertTrue(env["PATH"].startswith("/sdk/platform-tools:"))

    def test_server_env_explicit_key_overrides_launcher_environment(self):
        launcher = load_launcher()
        with patch.dict(os.environ, {"SID_LLM_KEY": "launcher-copy"}, clear=True):
            env = launcher.server_env("grpc-token", "8765", "pc-token", "/sdk", "server-only")
        self.assertEqual(env["SID_LLM_KEY"], "server-only")

    def test_android_env_points_emulator_at_repository_avd(self):
        launcher = load_launcher()
        env = launcher.android_env("/sdk")
        self.assertEqual(env["ANDROID_HOME"], "/sdk")
        self.assertEqual(env["ANDROID_SDK_ROOT"], "/sdk")
        self.assertTrue(env["ANDROID_AVD_HOME"].endswith("/avd"))


if __name__ == "__main__":
    unittest.main()
