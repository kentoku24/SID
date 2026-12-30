"""Android VM access: emulator gRPC for screen/touch (low latency), adb for everything else."""
import asyncio
import io
import os
import re
import shlex
import sys
import time
import xml.etree.ElementTree as ET

import grpc
from PIL import Image

from paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "data" / "proto"))  # generated from the emulator's own .proto
import emulator_controller_pb2 as pb  # noqa: E402
import emulator_controller_pb2_grpc as pbg  # noqa: E402

SERIAL = os.environ.get("SID_ANDROID_SERIAL", "emulator-5554")
KEYS = {
    "back": 4, "home": 3, "recents": 187, "enter": 66, "delete": 67, "tab": 61, "escape": 111,
    "power": 26, "wake": 224, "volume_up": 24, "volume_down": 25, "search": 84, "paste": 279,
    "left": 21, "right": 22, "up": 19, "down": 20,
}


class Device:
    def __init__(self):
        target = os.environ.get("SID_GRPC_TARGET", "localhost:8554")
        token = os.environ.get("SID_GRPC_TOKEN", "")
        self.metadata = [("authorization", f"Bearer {token}")] if token else None
        self.channel = grpc.aio.insecure_channel(target, options=[("grpc.max_receive_message_length", 64 << 20)])
        self.emu = pbg.EmulatorControllerStub(self.channel)
        self.width, self.height = 720, 1600  # natural (portrait) size, updated from `wm size`
        self.view = (720, 1600)  # size of the latest frame, swaps when an app rotates the screen
        self.rotation = 0  # Android display rotation in quarter turns (0..3)
        self.raw = None  # last framebuffer (bytes, w, h), always in natural orientation
        self.jpeg = b""
        self.seq = 0
        self.changed_at = 0.0
        self.new_frame = asyncio.Condition()
        self.booted = False

    async def adb(self, *args, timeout=60) -> str:
        p = await asyncio.create_subprocess_exec(
            "adb", "-s", SERIAL, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise RuntimeError(f"adb {args[0]} timed out")
        return out.decode("utf-8", "replace")

    async def shell(self, *args, **kw) -> str:
        return await self.adb("shell", shlex.join(str(a) for a in args), **kw)

    async def wait_boot(self):
        while True:
            try:
                if (await self.shell("getprop", "sys.boot_completed", timeout=10)).strip() == "1":
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(3)
        m = re.search(r"(\d+)x(\d+)", await self.shell("wm", "size"))
        if m:
            self.width, self.height = int(m[1]), int(m[2])
        await self.shell("settings", "put", "system", "screen_off_timeout", "2147483647")
        await self.shell("settings", "put", "system", "accelerometer_rotation", "0")
        await self.shell("svc", "power", "stayon", "true")
        # The virtual touch panel advertises a stylus, which makes the keyboard pop up handwriting tutorials.
        await self.shell("settings", "put", "secure", "stylus_handwriting_enabled", "0")
        await self.key("wake")
        await self.shell("wm", "dismiss-keyguard")
        self.booted = True

    # ---- screen ----
    async def stream_forever(self):
        fmt = pb.ImageFormat(format=pb.ImageFormat.RGB888)
        while True:
            try:
                async for f in self.emu.streamScreenshot(fmt, metadata=self.metadata):
                    w, h = f.format.width, f.format.height
                    if w and len(f.image) == w * h * 3:
                        self.raw = (f.image, w, h)
                        await self._publish()
            except grpc.aio.AioRpcError as e:
                print("screen stream:", e.code(), flush=True)
            await asyncio.sleep(2)

    async def _publish(self):
        jpeg, view = await asyncio.to_thread(self._encode, *self.raw, self.rotation)
        if jpeg == self.jpeg:
            return
        async with self.new_frame:
            self.jpeg, self.view = jpeg, view
            self.seq += 1
            self.changed_at = time.monotonic()
            self.new_frame.notify_all()

    @staticmethod
    def _encode(raw, w, h, rotation):
        img = Image.frombuffer("RGB", (w, h), raw, "raw", "RGB", 0, 1)
        if rotation:  # the framebuffer stays portrait when Android rotates: turn it upright
            img = img.transpose((Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_270)[rotation - 1])
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        return buf.getvalue(), img.size

    async def watch_rotation(self):
        while True:
            await asyncio.sleep(1)
            if not self.booted:
                continue
            try:
                m = re.search(r"\bmRotation=(\d)", await self.shell("dumpsys", "window", "displays", timeout=10))
            except RuntimeError:
                continue
            if m and int(m[1]) != self.rotation:
                self.rotation = int(m[1])
                if self.raw:
                    await self._publish()

    async def settle(self, quiet=1.0, limit=6.0):
        """Wait until the screen stops changing (spinners keep changing, hence the limit)."""
        start = time.monotonic()
        await asyncio.sleep(0.4)
        while time.monotonic() - start < limit:
            if time.monotonic() - self.changed_at >= quiet:
                return
            await asyncio.sleep(0.1)

    # ---- input. x, y are fractions (0..1) of the frame as currently displayed ----
    def _to_touch(self, x, y):
        x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
        # The gRPC touch API works in natural (portrait) coordinates; undo the display rotation.
        x, y = ((x, y), (1 - y, x), (1 - x, 1 - y), (y, 1 - x))[self.rotation]
        return round(x * (self.width - 1)), round(y * (self.height - 1))

    async def touch(self, x, y, down: bool):
        px, py = self._to_touch(x, y)
        await self.emu.sendTouch(pb.TouchEvent(touches=[pb.Touch(x=px, y=py, identifier=0, pressure=1024 if down else 0)]),
                                 metadata=self.metadata)

    async def tap(self, x, y, hold=0.08):
        await self.touch(x, y, True)
        await asyncio.sleep(hold)
        await self.touch(x, y, False)

    async def swipe(self, x1, y1, x2, y2, duration=0.3):
        steps = max(int(duration / 0.02), 5)
        await self.touch(x1, y1, True)
        for i in range(1, steps + 1):
            await asyncio.sleep(duration / steps)
            await self.touch(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, True)
        await asyncio.sleep(0.05)
        await self.touch(x2, y2, False)

    async def key(self, name):
        await self.shell("input", "keyevent", KEYS[name])

    async def text(self, value: str):
        """Type any Unicode text: `input text` is ASCII only, so go through the clipboard."""
        for i, line in enumerate(value.split("\n")):
            if i:
                await self.key("enter")
            if line:
                await self.emu.setClipboard(pb.ClipData(text=line), metadata=self.metadata)
                await asyncio.sleep(0.3)
                await self.key("paste")
                await asyncio.sleep(0.2)

    async def clear_field(self):
        await self.shell("input", "keycombination", 113, 29)  # Ctrl+A
        await self.key("delete")

    # ---- UI tree / apps ----
    async def elements(self, limit=120):
        await self.shell("rm", "-f", "/sdcard/sid_ui.xml")
        await self.shell("uiautomator", "dump", "/sdcard/sid_ui.xml", timeout=30)
        raw = await self.shell("cat", "/sdcard/sid_ui.xml")
        try:
            root = ET.fromstring(raw[raw.index("<"):])
        except (ValueError, ET.ParseError):
            return None
        w, h = self.view
        out = []
        for n in root.iter("node"):
            m = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", n.get("bounds", ""))
            if not m:
                continue
            x1, y1, x2, y2 = map(int, m.groups())
            if x2 <= x1 or y2 <= y1:
                continue
            flags = [k for k in ("clickable", "long-clickable", "scrollable", "checkable") if n.get(k) == "true"]
            flags += [k for k in ("checked", "selected", "focused", "password") if n.get(k) == "true"]
            if n.get("enabled") == "false":
                flags.append("disabled")
            cls = n.get("class", "").rsplit(".", 1)[-1]
            text, desc = n.get("text", ""), n.get("content-desc", "")
            actionable = {"clickable", "long-clickable", "scrollable", "checkable"} & set(flags)
            if not (text or desc or actionable or cls == "EditText"):
                continue
            out.append({
                "cls": cls, "text": text[:100], "desc": desc[:100], "id": n.get("resource-id", "").rsplit("/", 1)[-1],
                "flags": flags, "x": (x1 + x2) / 2 / w, "y": (y1 + y2) / 2 / h,
            })
        return out[:limit]

    async def foreground(self) -> str:
        out = await self.shell("dumpsys", "activity", "activities")
        m = re.search(r"(?:topResumedActivity|mResumedActivity)[=:].*? ([\w.]+/[\w.$]+)", out)
        return m[1] if m else "unknown"

    async def packages(self):
        out = await self.shell("cmd", "package", "query-activities", "--brief", "-a",
                               "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER")
        return sorted({l.strip().split("/")[0] for l in out.splitlines() if re.fullmatch(r"\s*[\w.]+/[\w.$]+\s*", l)})

    async def open_app(self, package: str):
        if not re.fullmatch(r"[\w.]+", package):
            raise ValueError("invalid package name")
        out = await self.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")
        if "No activities found" in out or "monkey aborted" in out:
            raise ValueError(f"cannot launch {package}; use list_apps")

    async def open_url(self, url: str):
        out = await self.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url)
        if "Error" in out:
            raise ValueError(out.strip()[-200:])
