import importlib.util
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web


def load_pcd(token, port=""):
    with patch.dict(os.environ, {"SID_PCD_TOKEN": token, "SID_PCD_PORT": port}):
        spec = importlib.util.spec_from_file_location(
            "pcd_test", os.path.join(os.path.dirname(__file__), "..", "desktop", "pcd.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class PcdAuthTest(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_token_guard(self):
        pcd = load_pcd("secret", "8765")
        handler = AsyncMock(return_value=web.Response(text="ok"))
        self.assertIs(await pcd.token_guard(SimpleNamespace(headers={"Authorization": "Bearer secret"}), handler),
                      handler.return_value)
        with self.assertRaises(web.HTTPForbidden):
            await pcd.token_guard(SimpleNamespace(headers={}), handler)

    def test_tcp_mode_requires_token(self):
        with self.assertRaisesRegex(RuntimeError, "SID_PCD_TOKEN"):
            load_pcd("", "8765")


if __name__ == "__main__":
    unittest.main()
