"""Control daemon of the virtual PC. Uses a shared Unix socket on Linux, or token-authenticated TCP on macOS."""
import asyncio
import hashlib
import hmac
import io
import json
import os
import signal

from aiohttp import web
from PIL import ImageGrab

SOCKET = "/run/sid/pcd.sock"
TOKEN = os.environ.get("SID_PCD_TOKEN", "")
if os.environ.get("SID_PCD_PORT") and not TOKEN:
    raise RuntimeError("TCP mode requires SID_PCD_TOKEN")
BUTTONS = {"left": 1, "middle": 2, "right": 3}
input_lock = asyncio.Lock()
frame = {"seq": 0, "hash": b"", "jpeg": b""}
grab_lock = asyncio.Lock()


async def run(*args, stdin=None, timeout=10):
    p = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(p.communicate(stdin), timeout)
    return out.decode("utf-8", "replace")


def grab():
    img = ImageGrab.grab(xdisplay=":0").convert("RGB")
    digest = hashlib.md5(img.tobytes()).digest()
    if digest != frame["hash"]:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        frame.update(seq=frame["seq"] + 1, hash=digest, jpeg=buf.getvalue())


async def get_frame(request):
    """Long poll: answers as soon as the screen differs from frame `after`, or 204 after 5 s."""
    after = int(request.query.get("after", -1))
    for _ in range(50):
        async with grab_lock:
            await asyncio.to_thread(grab)
        if frame["seq"] != after:
            return web.Response(body=frame["jpeg"], content_type="image/jpeg", headers={"X-Seq": str(frame["seq"])})
        await asyncio.sleep(0.1)
    return web.Response(status=204)


async def do_input(request):
    m = await request.json()
    kind = m["type"]
    async with input_lock:
        if "x" in m:
            x, y = (min(max(float(m[k]), 0.0), 1.0) for k in "xy")
            await run("xdotool", "mousemove", str(round(x * 1279)), str(round(y * 799)))
        if kind in ("down", "up"):
            await run("xdotool", "mouse" + kind, str(BUTTONS[m.get("button", "left")]))
        elif kind == "click":
            await run("xdotool", "click", "--repeat", str(int(m.get("count", 1))), "--delay", "80",
                      str(BUTTONS[m.get("button", "left")]))
        elif kind == "scroll":
            button = {"up": 4, "down": 5, "left": 6, "right": 7}[m["direction"]]
            await run("xdotool", "click", "--repeat", str(min(max(int(m.get("amount", 3)), 1), 30)), str(button))
        elif kind == "key":
            await run("xdotool", "key", "--clearmodifiers", "--", *str(m["keys"]).split())
        elif kind == "text":
            await type_text(str(m["text"]))
    return web.json_response({"ok": True})


async def type_text(text):
    if text.isascii():  # real key presses: works in terminals and in Blender
        await run("xdotool", "type", "--delay", "8", "--", text, timeout=120)
        return
    # anything else goes through the clipboard; terminals paste with ctrl+shift+v
    p = await asyncio.create_subprocess_exec("xclip", "-selection", "clipboard", stdin=asyncio.subprocess.PIPE,
                                             stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    p.stdin.write(text.encode())
    p.stdin.close()
    await p.wait()
    window = (await run("xdotool", "getactivewindow")).strip()
    terminal = "terminal" in (await run("xprop", "-id", window or "0x0", "WM_CLASS")).lower()
    await run("xdotool", "key", "--clearmodifiers", "ctrl+shift+v" if terminal else "ctrl+v")
    await asyncio.sleep(0.2)


async def shell(request):
    m = await request.json()
    timeout = min(max(float(m.get("timeout") or 60), 1), 600)
    # output goes to a file, so that a program left in the background does not keep the call open
    path = f"/tmp/run-{id(request)}.log"
    with open(path, "wb") as log:
        p = await asyncio.create_subprocess_exec("bash", "-c", m["command"], cwd=os.environ["HOME"], stdout=log,
                                                 stderr=log, stdin=asyncio.subprocess.DEVNULL, start_new_session=True)
    try:
        code = await asyncio.wait_for(p.wait(), timeout)
    except asyncio.TimeoutError:
        os.killpg(p.pid, signal.SIGKILL)
        code = f"killed after {timeout:.0f}s"
    with open(path, "rb") as log:
        log.seek(max(os.path.getsize(path) - 6000, 0))
        out = log.read().decode("utf-8", "replace")
    os.unlink(path)
    return web.json_response({"code": code, "output": out})


async def bridge(code, timeout):
    reader, writer = await asyncio.open_connection("127.0.0.1", 9001)
    writer.write(json.dumps({"code": code}).encode() + b"\n")
    await writer.drain()
    try:
        return json.loads(await asyncio.wait_for(reader.read(), timeout))
    finally:
        writer.close()


async def blender(request):
    """Run Python inside the Blender window on the desktop, starting Blender if needed."""
    m = await request.json()
    timeout = min(max(float(m.get("timeout") or 120), 1), 900)
    try:
        try:
            return web.json_response(await bridge(m["code"], timeout))
        except ConnectionRefusedError:
            await asyncio.create_subprocess_exec(
                "blender", "--python", "/opt/sid/blender_bridge.py", cwd=os.environ["HOME"], start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        for _ in range(120):
            await asyncio.sleep(0.5)
            try:
                return web.json_response(await bridge(m["code"], timeout))
            except ConnectionRefusedError:
                pass
        return web.json_response({"ok": False, "output": "Blender did not start"})
    except asyncio.TimeoutError:
        return web.json_response({"ok": False, "output": f"no answer from Blender within {timeout:.0f}s (still busy)"})


async def windows(request):
    out = await run("wmctrl", "-l")
    titles = [line.split(None, 3)[3] for line in out.splitlines() if len(line.split(None, 3)) == 4]
    active = (await run("xdotool", "getactivewindow", "getwindowname")).strip()
    return web.json_response({"windows": [t for t in titles if t not in ("Desktop", "xfce4-panel")], "active": active})


@web.middleware
async def token_guard(request, handler):
    authorization = request.headers.get("Authorization", "")
    if TOKEN and not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise web.HTTPForbidden(text="invalid PC token")
    return await handler(request)


app = web.Application(middlewares=[token_guard], client_max_size=4 << 20)
app.add_routes([web.get("/frame", get_frame), web.post("/input", do_input), web.post("/run", shell),
                web.post("/blender", blender), web.get("/windows", windows)])
if __name__ == "__main__":
    if os.environ.get("SID_PCD_PORT"):
        web.run_app(app, host="0.0.0.0", port=int(os.environ["SID_PCD_PORT"]), access_log=None)
    else:
        web.run_app(app, path=SOCKET, access_log=None)
