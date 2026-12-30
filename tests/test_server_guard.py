import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "sid"))

if os.path.exists(os.path.join(ROOT, "data", "proto", "emulator_controller_pb2.py")):
    import server
else:
    server = None


@unittest.skipIf(server is None, "run ./run.sh start once to generate the emulator protobuf bindings")
class ServerGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_port_80_accepts_browser_host_without_explicit_port(self):
        async def handler(request):
            return "ok"

        request = SimpleNamespace(host="mac.example.ts.net", headers={})
        with patch.object(server, "PORT", 80), \
                patch.object(server, "ALLOWED_HOSTS", {"mac.example.ts.net:80"}):
            self.assertEqual(await server.guard(request, handler), "ok")


if __name__ == "__main__":
    unittest.main()
