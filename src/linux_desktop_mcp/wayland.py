import asyncio
import io
import os
import shutil
from contextlib import suppress
from uuid import uuid4

from PIL import Image
from dbus_fast import Variant
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError


PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
REQUEST_XML = f"""<node><interface name="{REQUEST}">
  <method name="Close"/>
  <signal name="Response"><arg type="u"/><arg type="a{{sv}}"/></signal>
</interface></node>"""
SESSION_XML = f"""<node><interface name="{SESSION}">
  <method name="Close"/>
  <signal name="Closed"><arg type="a{{sv}}"/></signal>
</interface></node>"""
KEYBOARD_AND_POINTER = 3
MONITOR = 1
BUTTONS = {"left": 0x110, "middle": 0x112, "right": 0x111}


class WaylandDesktop:
    def __init__(self):
        self.bus = None
        self.session = None
        self.session_path = None
        self.closed = False
        self.frame_size = None

    async def discover(self):
        if self.bus:
            if self.bus.connected:
                return
            await self.close()
        launcher = shutil.which("gst-launch-1.0")
        if launcher is None:
            raise RuntimeError("Wayland capture needs GStreamer tools and its PipeWire and PNG plugins.")
        try:
            self.bus = MessageBus(negotiate_unix_fd=True)
            await asyncio.wait_for(self.bus.connect(), 5)
            info = await asyncio.wait_for(self.bus.introspect(PORTAL, PORTAL_PATH), 5)
            desktop = self.bus.get_proxy_object(PORTAL, PORTAL_PATH, info)
            self.remote = desktop.get_interface("org.freedesktop.portal.RemoteDesktop")
            self.screencast = desktop.get_interface("org.freedesktop.portal.ScreenCast")
            devices, sources = await asyncio.wait_for(asyncio.gather(
                self.remote.get_available_device_types(),
                self.screencast.get_available_source_types(),
            ), 5)
            if devices & KEYBOARD_AND_POINTER != KEYBOARD_AND_POINTER or not sources & MONITOR:
                raise RuntimeError("The Wayland portal needs keyboard, pointer, and monitor sharing support.")
        except BaseException:
            await self.close()
            raise
        self.launcher = launcher

    async def request(self, method, *args, options=None):
        token = "linux_desktop_" + uuid4().hex
        sender = self.bus.unique_name[1:].replace(".", "_")
        expected_path = f"{PORTAL_PATH}/request/{sender}/{token}"
        request = self.bus.get_proxy_object(PORTAL, expected_path, REQUEST_XML).get_interface(REQUEST)
        future = asyncio.get_running_loop().create_future()

        def response(code, results):
            if not future.done():
                future.set_result((code, results))

        request.on_response(response)
        try:
            path = await asyncio.wait_for(method(
                *args, {**(options or {}), "handle_token": Variant("s", token)},
            ), 10)
            if path != expected_path:
                request_to_close = self.bus.get_proxy_object(PORTAL, path, REQUEST_XML).get_interface(REQUEST)
                await asyncio.wait_for(request_to_close.call_close(), 2)
                raise RuntimeError("The desktop portal returned an unexpected request path.")
            code, results = await asyncio.wait_for(future, 90)
        finally:
            request.off_response(response)
            if not future.done() or future.cancelled():
                with suppress(DBusError, OSError, asyncio.TimeoutError):
                    await asyncio.wait_for(request.call_close(), 2)
                future.cancel()
        if code:
            raise RuntimeError("Wayland sharing was declined or the desktop could not start it.")
        return {name: result.value for name, result in results.items()}

    def session_closed(self, _details):
        self.closed = True
        self.frame_size = None

    async def open(self):
        if self.closed:
            await self.close()
        await self.discover()
        if self.session is not None:
            return
        try:
            created = await self.request(self.remote.call_create_session, options={
                "session_handle_token": Variant("s", "linux_desktop_" + uuid4().hex),
            })
            self.session_path = created["session_handle"]
            self.session = self.bus.get_proxy_object(PORTAL, self.session_path, SESSION_XML).get_interface(SESSION)
            self.session.on_closed(self.session_closed)
            await self.request(self.remote.call_select_devices, self.session_path, options={
                "types": Variant("u", KEYBOARD_AND_POINTER),
            })
            await self.request(self.screencast.call_select_sources, self.session_path, options={
                "types": Variant("u", MONITOR), "multiple": Variant("b", False),
            })
            started = await self.request(self.remote.call_start, self.session_path, "")
            streams = started.get("streams", [])
            if len(streams) != 1 or started.get("devices", 0) & KEYBOARD_AND_POINTER != KEYBOARD_AND_POINTER:
                raise RuntimeError("Allow sharing one monitor and its keyboard and pointer to use Wayland tools.")
            self.node_id, properties = streams[0]
            self.logical_size = properties.get("logical_size", properties.get("size"))
        except BaseException:
            await self.close()
            raise

    async def close(self):
        try:
            if self.session and self.bus.connected:
                if not self.closed:
                    with suppress(DBusError, OSError, asyncio.TimeoutError):
                        await asyncio.wait_for(self.session.call_close(), 2)
                self.session.off_closed(self.session_closed)
        finally:
            if self.bus:
                self.bus.disconnect()
            self.bus = self.session = self.session_path = self.frame_size = None
            self.closed = False

    async def capture(self) -> bytes:
        fd = await asyncio.wait_for(self.screencast.call_open_pipe_wire_remote(self.session_path, {}), 5)
        try:
            process = await asyncio.create_subprocess_exec(
                self.launcher, "-q", "pipewiresrc", f"fd={fd}", f"path={self.node_id}",
                "num-buffers=1", "!", "videoconvert", "!", "pngenc", "snapshot=true", "!", "fdsink", "fd=1",
                pass_fds=(fd,), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        finally:
            os.close(fd)
        try:
            png, stderr = await asyncio.wait_for(process.communicate(), 12)
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
        if process.returncode or not png:
            error = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"GStreamer could not capture the shared monitor. {error}")
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            self.frame_size = image.size
        return png

    async def dimensions(self) -> tuple[int, int]:
        if self.frame_size is None:
            await self.capture()
        return self.frame_size

    async def move(self, x: int, y: int):
        width, height = await self.dimensions()
        size = self.logical_size.value if self.logical_size else (width, height)
        await asyncio.wait_for(self.remote.call_notify_pointer_motion_absolute(
            self.session_path, {}, self.node_id, x * size[0] / width, y * size[1] / height,
        ), 3)

    async def button(self, name: str, down: bool):
        await asyncio.wait_for(self.remote.call_notify_pointer_button(
            self.session_path, {}, BUTTONS[name], int(down),
        ), 3)

    async def scroll(self, steps: int):
        if steps:
            await asyncio.wait_for(self.remote.call_notify_pointer_axis_discrete(
                self.session_path, {}, 0, steps,
            ), 3)

    @staticmethod
    def keycodes(symbols: list[int]) -> tuple[int, ...]:
        return tuple(dict.fromkeys(symbols))

    async def send_key(self, code: int, down: bool):
        await asyncio.wait_for(self.remote.call_notify_keyboard_keysym(
            self.session_path, {}, code, int(down),
        ), 3)
