import io
import sys
from contextlib import redirect_stdout

from PIL import ImageGrab
from Xlib import X, XK, display
from Xlib.ext import xtest


BUTTONS = {"left": 1, "middle": 2, "right": 3}


class X11Desktop:
    def __enter__(self):
        # Python Xlib may print an Xauthority warning. Stdout carries MCP messages.
        with redirect_stdout(sys.stderr):
            self.display = display.Display()
        self.root = self.display.screen().root
        self.has_input = self.display.has_extension("XTEST")
        return self

    def __exit__(self, *_):
        self.display.close()

    async def dimensions(self) -> tuple[int, int]:
        geometry = self.root.get_geometry()
        return geometry.width, geometry.height

    async def capture(self) -> bytes:
        with ImageGrab.grab(xdisplay=self.display.get_display_name()) as image:
            with io.BytesIO() as png:
                image.save(png, format="PNG")
                return png.getvalue()

    def event(self, event_type: int, detail: int = 0, **fields):
        if not self.has_input:
            raise RuntimeError("X11 input needs the XTEST extension on this display.")
        xtest.fake_input(self.display, event_type, detail, **fields)
        self.display.flush()

    async def move(self, x: int, y: int):
        self.event(X.MotionNotify, root=self.root, x=x, y=y)

    async def button(self, name: str, down: bool):
        self.event(X.ButtonPress if down else X.ButtonRelease, BUTTONS[name])

    async def scroll(self, steps: int):
        button = 5 if steps > 0 else 4
        for _ in range(abs(steps)):
            self.event(X.ButtonPress, button)
            self.event(X.ButtonRelease, button)

    def keycodes(self, symbols: list[int]) -> tuple[int, ...]:
        shift = self.display.keysym_to_keycode(XK.XK_Shift_L)
        codes = []
        for symbol in symbols:
            for code, level in self.display.keysym_to_keycodes(symbol):
                if level in (0, 1):
                    if level == 1:
                        codes.append(shift)
                    codes.append(code)
                    break
            else:
                raise ValueError(f"Keysym 0x{symbol:x} is unavailable in the X11 keyboard map.")
        return tuple(dict.fromkeys(codes))

    async def send_key(self, code: int, down: bool):
        self.event(X.KeyPress if down else X.KeyRelease, code)
