import asyncio
import os
import sys
import unittest
from unittest.mock import patch

import grpc

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "sid"))
sys.path.insert(0, os.path.join(ROOT, "data", "proto"))

if os.path.exists(os.path.join(ROOT, "data", "proto", "emulator_controller_pb2.py")):
    import emulator_controller_pb2 as pb
    import emulator_controller_pb2_grpc as pbg
    from device import Device
else:
    pb = pbg = Device = None


@unittest.skipIf(pbg is None, "run ./run.sh start once to generate the emulator protobuf bindings")
class DeviceGrpcTest(unittest.IsolatedAsyncioTestCase):
    class Controller(pbg.EmulatorControllerServicer if pbg else object):
        def __init__(self):
            self.metadata = []

        async def streamScreenshot(self, request, context):
            self.metadata.append(context.invocation_metadata())
            frame = pb.ImageFormat(format=pb.ImageFormat.RGB888, width=1, height=1)
            yield pb.Image(format=frame, image=b"\x00\x00\x00")

    async def test_screen_stream_uses_configured_target_and_bearer_token(self):
        controller = self.Controller()
        server = grpc.aio.server()
        pbg.add_EmulatorControllerServicer_to_server(controller, server)
        port = server.add_insecure_port("127.0.0.1:0")
        await server.start()
        device = None
        stream = None
        try:
            env = {"SID_GRPC_TARGET": f"127.0.0.1:{port}", "SID_GRPC_TOKEN": "test-token"}
            with patch.dict(os.environ, env):
                device = Device()
                stream = asyncio.create_task(device.stream_forever())
                async with device.new_frame:
                    await asyncio.wait_for(device.new_frame.wait_for(lambda: device.seq == 1), 3)
            metadata = dict(controller.metadata[0])
            self.assertEqual(metadata.get("authorization"), "Bearer test-token")
        finally:
            if stream:
                stream.cancel()
                try:
                    await stream
                except asyncio.CancelledError:
                    pass
            if device:
                await device.channel.close()
            await server.stop(None)


if __name__ == "__main__":
    unittest.main()
