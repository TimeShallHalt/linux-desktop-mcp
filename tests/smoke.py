"""Exercise an installed server over MCP, with DISPLAY set for X11 checks."""

import argparse
import asyncio
import base64
import io
import json
import os
import shlex
import sys
import tempfile

from PIL import Image
from Xlib import X, XK, display
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def checked_call(session, name, arguments=None):
    result = await session.call_tool(name, arguments)
    assert not result.isError, (name, result.content)
    if result.structuredContent is not None:
        return result.structuredContent
    content = result.content[0]
    if content.type == "text" and content.text.startswith("{"):
        return json.loads(content.text)
    return content


async def check_shell(session):
    result = await checked_call(session, "run_command", {"command": "printf out; printf err >&2; exit 7"})
    assert result == {
        "exit_code": 7, "stdout": "out", "stderr": "err", "timed_out": False, "truncated": False,
    }, result
    with tempfile.TemporaryDirectory() as directory:
        result = await checked_call(session, "run_command", {"command": "pwd", "cwd": directory})
        assert result["stdout"].strip() == directory, result

    python = shlex.quote(sys.executable)
    command = f"{python} -c 'import sys; sys.stdout.write(70000*\"a\"); sys.stderr.write(70000*\"b\")'"
    result = await checked_call(session, "run_command", {"command": command})
    assert result["exit_code"] == 0 and result["truncated"], result["exit_code"]
    assert result["stdout"] == "a" * 65536 and result["stderr"] == "b" * 65536

    result = await checked_call(session, "run_command", {
        "command": "printf started; sleep 30 & wait", "timeout_seconds": 1,
    })
    assert result["timed_out"] and result["stdout"] == "started", result


def events(connection):
    connection.sync()
    return [connection.next_event() for _ in range(connection.pending_events())]


async def check_x11(session, status):
    assert status["backend"] == "x11" and status["status"] == "ready", status
    result = await checked_call(session, "screenshot")
    with Image.open(io.BytesIO(base64.b64decode(result.data))) as screenshot:
        assert screenshot.format == "PNG"
        assert screenshot.size == (status["width"], status["height"])

    connection = display.Display()
    try:
        screen = connection.screen()
        window = screen.root.create_window(
            0, 0, 400, 300, 0, screen.root_depth,
            event_mask=X.KeyPressMask | X.ButtonPressMask | X.ButtonReleaseMask,
        )
        window.map()
        window.set_input_focus(X.RevertToParent, X.CurrentTime)
        connection.sync()

        await checked_call(session, "mouse", {"action": "drag", "x": 10, "y": 20, "end_x": 80, "end_y": 90})
        pointer = screen.root.query_pointer()
        assert (pointer.root_x, pointer.root_y) == (80, 90)
        assert [(item.type, item.detail, item.root_x, item.root_y) for item in events(connection)] == [
            (X.ButtonPress, 1, 10, 20), (X.ButtonRelease, 1, 80, 90),
        ]
        await checked_call(session, "mouse", {"action": "scroll", "x": 80, "y": 90, "scroll_steps": 2})
        assert [item.detail for item in events(connection) if item.type == X.ButtonPress] == [5, 5]
        invalid = await session.call_tool("mouse", {"action": "move", "x": -1, "y": 0})
        assert invalid.isError
        pointer = screen.root.query_pointer()
        assert (pointer.root_x, pointer.root_y) == (80, 90)

        await checked_call(session, "key", {"combo": "ctrl+alt+t"})
        chord = events(connection)
        assert connection.keycode_to_keysym(chord[-1].detail, 0) == XK.XK_t
        assert chord[-1].state & (X.ControlMask | X.Mod1Mask) == X.ControlMask | X.Mod1Mask

        await checked_call(session, "type_text", {"text": "Linux 42!\t\n"})
        keys = [connection.keycode_to_keysym(item.detail, bool(item.state & X.ShiftMask))
                for item in events(connection)]
        assert [key for key in keys if key != XK.XK_Shift_L] == [
            *map(ord, "Linux 42!"), XK.XK_Tab, XK.XK_Return,
        ], keys
    finally:
        connection.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command")
    parser.add_argument("--x11", action="store_true")
    args = parser.parse_args()
    environment = {"DISPLAY": os.environ["DISPLAY"], "XDG_SESSION_TYPE": "x11"} if args.x11 else {}
    if args.x11 and "XAUTHORITY" in os.environ:
        environment["XAUTHORITY"] = os.environ["XAUTHORITY"]
    server = StdioServerParameters(command=args.command, env=environment)
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "desktop_status", "screenshot", "mouse", "key", "type_text", "run_command",
            "export_system_profile", "build_system_image", "verify_system_image", "system_job_status",
        }
        await check_shell(session)
        status = await checked_call(session, "desktop_status")
        if args.x11:
            await check_x11(session, status)
        else:
            assert status["status"] == "headless" and status["shell_available"], status
            assert (await session.call_tool("screenshot")).isError
        print(json.dumps(status), "passed")


if __name__ == "__main__":
    asyncio.run(main())
