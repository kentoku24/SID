"""Client of the virtual PC (desktop/pcd.py), over the Unix socket both containers share."""
import asyncio
import os
import time

import aiohttp

from paths import ROOT

SOCKET = os.environ.get("SID_PC_SOCKET", str(ROOT / "data" / "pcsock" / "pcd.sock"))


class PC:
    def __init__(self):
        self.url = os.environ.get("SID_PC_URL", "").rstrip("/")
        self.token = os.environ.get("SID_PC_TOKEN", "")
        self.jpeg = b""
        self.seq = 0
        self.changed_at = 0.0
        self.new_frame = asyncio.Condition()
        self.online = False
        self._session = None

    async def request(self, method, path, timeout=30, **kw):
        if self._session is None:
            connector = None if self.url else aiohttp.UnixConnector(SOCKET)
            self._session = aiohttp.ClientSession(connector=connector)
        headers = kw.pop("headers", {})
        if self.token:
            headers = {**headers, "Authorization": f"Bearer {self.token}"}
        try:
            async with self._session.request(method, (self.url or "http://pc") + path, headers=headers,
                                             timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
                if r.status >= 400:
                    raise RuntimeError(f"PC HTTP {r.status}: {(await r.text())[:200]}")
                if r.content_type == "application/json":
                    return await r.json()
                return await r.read(), r.headers
        except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
            raise RuntimeError(f"the virtual PC does not answer ({type(e).__name__})")

    async def stream_forever(self):
        remote = -1
        while True:
            try:
                body, headers = await self.request("GET", f"/frame?after={remote}")
                self.online = True
                if body:
                    remote = int(headers["X-Seq"])
                    async with self.new_frame:
                        self.jpeg = body
                        self.seq += 1
                        self.changed_at = time.monotonic()
                        self.new_frame.notify_all()
                    await asyncio.sleep(0.07)
            except RuntimeError:
                self.online, remote = False, -1
                await asyncio.sleep(2)

    async def settle(self, quiet=0.8, limit=5.0):
        start = time.monotonic()
        await asyncio.sleep(0.4)
        while time.monotonic() - start < limit and time.monotonic() - self.changed_at < quiet:
            await asyncio.sleep(0.1)

    async def input(self, **event):
        await self.request("POST", "/input", json=event, timeout=130)

    async def run(self, command, timeout=60):
        return await self.request("POST", "/run", json={"command": command, "timeout": timeout}, timeout=timeout + 20)

    async def blender(self, code, timeout=120):
        return await self.request("POST", "/blender", json={"code": code, "timeout": timeout}, timeout=timeout + 80)

    async def windows(self):
        return await self.request("GET", "/windows")
