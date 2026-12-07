import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Annotated, Literal

from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import ToolAnnotations
from pydantic import Field

from . import commands
from .desktop import Desktop
from .session import share_desktop, use_shared_desktop


@asynccontextmanager
async def lifespan(_server: FastMCP) -> AsyncIterator[Desktop]:
    desktop = Desktop()
    try:
        yield desktop
    finally:
        await desktop.close()


mcp = FastMCP(
    "linux_desktop",
    instructions=(
        "Use the shell and the graphical session of the local Linux user. Run desktop_status "
        "to check desktop access. Mouse coordinates are pixels in the latest screenshot. "
        "Wayland desktop tools may prompt the user to share a monitor and input. Shell commands "
        "use the server's current working directory by default. Use sudo only for authorized administration."
    ),
    lifespan=lifespan,
    log_level="WARNING",
)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def desktop_status(ctx: Context) -> dict:
    """Check the active Linux desktop backend, pixel dimensions when known, and shell availability."""
    return await ctx.request_context.lifespan_context.status()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def screenshot(ctx: Context) -> Image:
    """Return a PNG of the X11 display or the monitor shared through the Wayland portal."""
    async with ctx.request_context.lifespan_context.connection() as backend:
        return Image(data=await backend.capture(), format="png")


@mcp.tool()
async def mouse(
    ctx: Context,
    action: Literal["move", "click", "double_click", "drag", "scroll"],
    x: int,
    y: int,
    button: Literal["left", "middle", "right"] = "left",
    end_x: int | None = None,
    end_y: int | None = None,
    scroll_steps: Annotated[int, Field(ge=-30, le=30)] = 3,
) -> str:
    """Use screenshot pixels counted from the top left. Supply end_x/end_y to drag. Positive steps scroll down."""
    return await ctx.request_context.lifespan_context.mouse(action, x, y, button, end_x, end_y, scroll_steps)


@mcp.tool()
async def key(
    ctx: Context,
    combo: Annotated[str, Field(min_length=1, max_length=100)],
    hold_ms: Annotated[int, Field(ge=0, le=2000)] = 50,
) -> str:
    """Press a key or shortcut such as Enter, ctrl+alt+t, alt+tab, shift+end, or super."""
    return await ctx.request_context.lifespan_context.key(combo, hold_ms)


@mcp.tool()
async def type_text(ctx: Context, text: Annotated[str, Field(max_length=3000)]) -> str:
    """Type into the focused application. Newlines press Enter. Unicode support depends on the desktop and application."""
    return await ctx.request_context.lifespan_context.type_text(text)


@mcp.tool()
async def run_command(
    command: str,
    sudo: bool = False,
    cwd: str | None = None,
    timeout_seconds: Annotated[int, Field(ge=1, le=300)] = 60,
) -> dict:
    """Run a local noninteractive shell command. sudo=true uses sudo -n. Returns exit code and up to 64 KiB per stream."""
    return await asyncio.to_thread(commands.run, command, sudo, cwd, timeout_seconds)


async def diagnose():
    async with lifespan(mcp) as desktop:
        print(json.dumps(await desktop.status(), indent=2))


def main():
    parser = argparse.ArgumentParser(description="Local Linux desktop and shell tools over MCP stdio")
    parser.add_argument(
        "action", nargs="?", choices=["doctor", "share-desktop"],
        help="check tool availability or register the current desktop for a VM host",
    )
    parser.add_argument("--vm", action="store_true", help="use the guest desktop registered with share-desktop")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('linux-desktop-mcp')}")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux Desktop MCP runs on Linux.")
    try:
        if args.action == "share-desktop":
            print(f"Registered the current desktop in {share_desktop()}. Reconnect the host MCP client.")
            return
        if args.vm:
            use_shared_desktop()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.action == "doctor":
        asyncio.run(diagnose())
    else:
        mcp.run(transport="stdio")
