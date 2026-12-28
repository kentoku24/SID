"""Loaded into the Blender GUI: runs Python sent by pcd.py on the main thread, so the result shows on screen."""
import contextlib
import io
import json
import queue
import socket
import threading
import traceback

import bpy

jobs = queue.Queue()
namespace = {"bpy": bpy, "__name__": "sid"}  # persists between calls


def serve(server):
    while True:
        conn, _ = server.accept()
        try:
            jobs.put((conn, json.loads(conn.makefile("rb").readline())["code"]))
        except Exception:
            conn.close()


def view_context():
    """Timers run without a window context; many operators need the 3D viewport."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next(r for r in area.regions if r.type == "WINDOW")
                return bpy.context.temp_override(window=window, area=area, region=region)
    return contextlib.nullcontext()


def pump():
    if not jobs.empty():
        conn, code = jobs.get()
        out, ok = io.StringIO(), True
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                with view_context():
                    exec(compile(code, "<sid>", "exec"), namespace)
                    bpy.ops.ed.undo_push(message="SID")
            except BaseException:
                ok = False
                traceback.print_exc()
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps({"ok": ok, "output": out.getvalue()[-6000:]}).encode())
        conn.close()
    return 0.1


bpy.context.preferences.view.show_splash = False
try:
    s = socket.create_server(("127.0.0.1", 9001))
except OSError:  # another Blender window already serves
    pass
else:
    threading.Thread(target=serve, args=(s,), daemon=True).start()
    bpy.app.timers.register(pump, persistent=True)
