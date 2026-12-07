import asyncio
import os
from contextlib import asynccontextmanager

from Xlib import XK

from .wayland import WaylandDesktop
from .x11 import X11Desktop


KEY_NAMES = {
    "ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L", "shift": "Shift_L",
    "super": "Super_L", "win": "Super_L", "meta": "Super_L",
    "enter": "Return", "return": "Return", "ret": "Return", "tab": "Tab",
    "esc": "Escape", "escape": "Escape", "space": "space", "spc": "space",
    "backspace": "BackSpace", "home": "Home", "end": "End",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "pageup": "Page_Up", "pgup": "Page_Up", "pagedown": "Page_Down", "pgdn": "Page_Down",
    "delete": "Delete", "del": "Delete", "insert": "Insert", "ins": "Insert",
    "period": "period", "backtick": "grave", "quote": "apostrophe", "plus": "plus",
}


def character_keysym(char: str) -> int:
    code = ord(char)
    return code if code <= 0xff else 0x1000000 | code


def named_keysym(name: str) -> int:
    name = name.strip()
    lower = name.lower()
    if len(lower) == 1 and lower.isprintable():
        return character_keysym(lower)
    if lower.startswith("f") and lower[1:].isascii() and lower[1:].isdigit():
        name = lower.upper()
    symbol = XK.string_to_keysym(KEY_NAMES.get(lower, name))
    if not symbol:
        raise ValueError(f"Unknown key {name!r}. Use a key name such as Enter or ctrl+alt+t.")
    return symbol


async def send_chord(backend, codes: tuple[int, ...], hold: float):
    pressed = []
    try:
        for code in codes:
            pressed.append(code)
            await backend.send_key(code, True)
        await asyncio.sleep(hold)
    finally:
        for code in reversed(pressed):
            await backend.send_key(code, False)


def check_point(x: int, y: int, width: int, height: int):
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"Point ({x}, {y}) is outside the {width} × {height} display.")


class Desktop:
    def __init__(self):
        self.lock = asyncio.Lock()
        session_type = os.environ.get("XDG_SESSION_TYPE")
        if session_type == "wayland" or (session_type != "x11" and os.environ.get("WAYLAND_DISPLAY")):
            self.backend = "wayland"
            self.wayland = WaylandDesktop()
        elif os.environ.get("DISPLAY"):
            self.backend = "x11"
        else:
            self.backend = "headless"

    async def status(self) -> dict:
        async with self.lock:
            report = {"backend": self.backend, "shell_available": True}
            try:
                if self.backend == "wayland":
                    await self.wayland.discover()
                    if not self.wayland.session or self.wayland.closed:
                        return {
                            **report, "status": "permission_required",
                            "reason": "Open a desktop tool and approve monitor and input sharing in the portal dialog.",
                        }
                    if self.wayland.frame_size is None:
                        return {**report, "status": "ready"}
                    width, height = self.wayland.frame_size
                elif self.backend == "x11":
                    with X11Desktop() as desktop:
                        width, height = await desktop.dimensions()
                        if not desktop.has_input:
                            return {
                                **report, "status": "screenshot_only", "width": width, "height": height,
                                "reason": "This X11 display has no XTEST input extension.",
                            }
                else:
                    return {
                        **report, "status": "headless",
                        "reason": "Start the MCP client from a graphical session to use desktop tools.",
                    }
            except Exception as exc:
                return {**report, "status": "unavailable", "reason": str(exc) or type(exc).__name__}
            return {**report, "status": "ready", "width": width, "height": height}

    @asynccontextmanager
    async def connection(self):
        async with self.lock:
            if self.backend == "wayland":
                await self.wayland.open()
                yield self.wayland
            elif self.backend == "x11":
                with X11Desktop() as desktop:
                    yield desktop
            else:
                raise RuntimeError("Desktop tools need a graphical session. Shell commands are available here.")

    async def close(self):
        if self.backend == "wayland":
            await self.wayland.close()

    async def mouse(self, action, x, y, button, end_x, end_y, scroll_steps) -> str:
        async with self.connection() as backend:
            width, height = await backend.dimensions()
            check_point(x, y, width, height)
            if action == "drag":
                if end_x is None or end_y is None:
                    raise ValueError("A drag needs end_x and end_y.")
                check_point(end_x, end_y, width, height)
            await backend.move(x, y)
            if action == "move":
                return "Moved"
            await asyncio.sleep(0.05)
            if action == "scroll":
                await backend.scroll(scroll_steps)
                return "Scrolled"
            for _ in range(2 if action == "double_click" else 1):
                try:
                    await backend.button(button, True)
                    if action == "drag":
                        for i in range(1, 21):
                            await backend.move(round(x + (end_x - x) * i / 20), round(y + (end_y - y) * i / 20))
                            await asyncio.sleep(0.02)
                    else:
                        await asyncio.sleep(0.04)
                finally:
                    await backend.button(button, False)
                if action == "double_click":
                    await asyncio.sleep(0.06)
            return "Dragged" if action == "drag" else "Clicked"

    async def key(self, combo: str, hold_ms: int) -> str:
        symbols = [named_keysym(name) for name in combo.split("+")]
        async with self.connection() as backend:
            await send_chord(backend, backend.keycodes(symbols), hold_ms / 1000)
        return f"Pressed {combo}"

    async def type_text(self, text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if any(not char.isprintable() and char not in "\t\n" for char in text):
            raise ValueError("Use key for control keys.")
        async with self.connection() as backend:
            for char in text:
                if char == "\t":
                    symbol = XK.XK_Tab
                elif char == "\n":
                    symbol = XK.XK_Return
                else:
                    symbol = character_keysym(char)
                try:
                    codes = backend.keycodes([symbol])
                except ValueError:
                    # GTK supports Unicode entry for characters outside the X11 keymap.
                    prefix = backend.keycodes([XK.XK_Control_L, XK.XK_Shift_L, XK.XK_u])
                    await send_chord(backend, prefix, 0.012)
                    for digit in format(ord(char), "x"):
                        await send_chord(backend, backend.keycodes([ord(digit)]), 0.012)
                    codes = backend.keycodes([XK.XK_Return])
                await send_chord(backend, codes, 0.012)
        return f"Typed {len(text)} characters"
