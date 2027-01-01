import os
import unittest
from unittest.mock import patch

from aiohttp import web

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sid"))

from pc import PC


class PCTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_uses_configured_http_url(self):
        async def ok(request):
            self.assertEqual(request.headers.get("Authorization"), "Bearer pc-token")
            return web.json_response({"ok": True})

        app = web.Application()
        app.add_routes([web.get("/ok", ok)])
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            with patch.dict(os.environ, {"SID_PC_URL": f"http://127.0.0.1:{port}", "SID_PC_TOKEN": "pc-token"}):
                pc = PC()
                self.assertEqual(await pc.request("GET", "/ok"), {"ok": True})
                if pc._session:
                    await pc._session.close()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
