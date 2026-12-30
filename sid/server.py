"""Web UI: live screen, manual control, and the SID chat."""
import asyncio
import json
import os

from aiohttp import WSMsgType, web

import memory
from agent import Agent
from device import KEYS, Device
from pc import PC
from paths import ROOT

PORT = int(os.environ.get("SID_PORT", "8620"))
ALLOWED_HOSTS = {h.strip() for h in os.environ.get("SID_ALLOWED_HOSTS", "").split(",") if h.strip()}


@web.middleware
async def guard(request, handler):
    # Host check defeats DNS rebinding, Origin check stops other web pages from driving the phone.
    host = request.host
    if PORT == 80 and ":" not in host:
        host = f"{host}:80"
    if ALLOWED_HOSTS and host not in ALLOWED_HOSTS:
        raise web.HTTPForbidden(text="unknown host")
    origin = request.headers.get("Origin")
    if origin and origin.split("://", 1)[-1] != request.host:
        raise web.HTTPForbidden(text="cross-origin request")
    return await handler(request)


async def index(request):
    return web.FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-cache"})


async def pc_shot(request):
    return web.Response(body=request.app["pc"].jpeg, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def shot(request):
    return web.Response(body=request.app["device"].jpeg, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def memory_search(request):
    return web.Response(text=await asyncio.to_thread(memory.search, request.query.get("q", "")))


async def state(request):
    d, a = request.app["device"], request.app["agent"]
    return web.json_response({"booted": d.booted, "running": a.running, "size": d.view, "frame": d.seq,
                              "pc": request.app["pc"].online})


async def screen_ws(request):
    """Server -> client: JPEG frames. The client acks each one, so slow links drop frames instead of lagging."""
    device = request.app["pc" if request.path.endswith("/pc") else "device"]
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    sent = -1
    try:
        while not ws.closed:
            async with device.new_frame:
                await device.new_frame.wait_for(lambda: device.seq != sent)
            sent = device.seq
            await ws.send_bytes(device.jpeg)
            if (await ws.receive(timeout=30)).type != WSMsgType.TEXT:
                break
    except (ConnectionError, asyncio.TimeoutError):
        pass
    return ws


async def control_ws(request):
    """Client -> server: input events. Server -> client: agent log."""
    device, agent, pc = request.app["device"], request.app["agent"], request.app["pc"]
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    queue = asyncio.Queue()
    for event in agent.log:
        queue.put_nowait(event)
    queue.put_nowait({"kind": "status", "text": "running" if agent.running else "idle"})
    for part, text in agent.live.items():  # joined in the middle of a reply: send what there is so far
        queue.put_nowait({"kind": "delta", "part": part, "text": text})
    agent.listeners.add(queue)

    async def pump():
        while True:
            await ws.send_json(await queue.get())

    sender = asyncio.create_task(pump())
    pressed = None
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
                kind = m["type"]
                if kind == "task":
                    if m["text"].strip():
                        agent.submit(m["text"].strip())
                elif kind == "stop":
                    agent.stop()
                elif kind == "reset":
                    agent.reset()
                elif kind == "pc":
                    await pc.input(**m["event"])
                    if m["event"]["type"] != "move":
                        agent.manual = agent.running
                elif not device.booted:
                    continue
                elif kind == "touch":
                    pressed = (float(m["x"]), float(m["y"]))
                    await device.touch(*pressed, m["down"])
                    if not m["down"]:
                        pressed = None
                    agent.manual = agent.running
                elif kind == "key" and m["key"] in KEYS:
                    await device.key(m["key"])
                    agent.manual = agent.running
                elif kind == "text":
                    await device.text(m["text"])
                    agent.manual = agent.running
            except Exception as e:
                queue.put_nowait({"kind": "error", "text": f"{type(e).__name__}: {e}"})
    finally:
        agent.listeners.discard(queue)
        sender.cancel()
        if pressed:  # disconnected while dragging: do not leave the finger down
            await device.touch(*pressed, False)
    return ws


async def startup(app):
    device = Device()
    pc = app["pc"] = PC()
    app["device"], app["agent"] = device, Agent(device, pc)
    app["jobs"] = [asyncio.create_task(device.wait_boot()), asyncio.create_task(device.stream_forever()),
                   asyncio.create_task(device.watch_rotation()), asyncio.create_task(pc.stream_forever())]


def main():
    app = web.Application(middlewares=[guard])
    app.on_startup.append(startup)
    app.add_routes([web.get("/", index), web.get("/shot.jpg", shot), web.get("/state", state), web.get("/memory", memory_search),
                    web.get("/ws/screen", screen_ws),
                    web.get("/ws/screen/pc", screen_ws), web.get("/pc.jpg", pc_shot), web.get("/ws/control", control_ws)])
    web.run_app(app, host=os.environ.get("SID_BIND_HOST", "0.0.0.0"), port=PORT, access_log=None)


if __name__ == "__main__":
    main()
