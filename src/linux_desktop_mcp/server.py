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

from . import commands, os_jobs
from .desktop import Desktop
from .os_profile import export_profile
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
        "use the server's current working directory by default. Use sudo only for authorized administration. "
        "To recreate this Linux system, call build_system_image. It exports a reusable profile when no "
        "profile path is supplied. Follow background builds and installation tests with system_job_status."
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


@mcp.tool()
async def export_system_profile(name: str = "custom-linux", include_paths: list[str] | None = None,
                                exclude_packages: list[str] | None = None) -> dict:
    """Export selected APT packages, desktop settings, and assets from this Debian, Ubuntu, or Mint system. Returns a portable archive and an editable profile directory."""
    return await asyncio.to_thread(export_profile, name, include_paths or [], exclude_packages or [])


@mcp.tool()
async def build_system_image(profile_path: str | None = None, name: str = "custom-linux", base_iso: str | None = None,
                             verify: bool = True, include_paths: list[str] | None = None,
                             exclude_packages: list[str] | None = None) -> dict:
    """Start a background installer ISO build from a profile archive, profile directory, or this running system. Uses amd64 Debian netinst or Mint media. Verification installs the image in a fresh VM."""
    return await asyncio.to_thread(os_jobs.begin_build, profile_path, name, base_iso, verify,
                                   include_paths or [], exclude_packages or [])


@mcp.tool()
async def verify_system_image(build_job_id: str) -> dict:
    """Start a new fresh-VM installation test for the ISO from a completed build job."""
    return await asyncio.to_thread(os_jobs.begin_verification, build_job_id)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def system_job_status(job_id: str, log_offset: Annotated[int, Field(ge=0)] | None = None) -> dict:
    """Check an image build or verification job after reconnecting. Includes artifacts, recent logs and the next log offset."""
    return await asyncio.to_thread(os_jobs.status, job_id, log_offset)


async def diagnose():
    async with lifespan(mcp) as desktop:
        print(json.dumps(await desktop.status(), indent=2))


def main():
    parser = argparse.ArgumentParser(description="Local Linux desktop and shell tools over MCP stdio")
    parser.add_argument(
        "action", nargs="?", choices=["doctor", "share-desktop", "export-profile", "build-image", "verify-image", "job-status"],
    )
    parser.add_argument("argument", nargs="?", help="profile archive or directory for build-image, or a job ID")
    parser.add_argument("--vm", action="store_true", help="use the guest desktop registered with share-desktop")
    parser.add_argument("--name", default="custom-linux", help="name for an exported profile")
    parser.add_argument("--include", action="append", default=[], help="include a named system desktop file or asset")
    parser.add_argument("--exclude-package", action="append", default=[], help="omit a package from the profile")
    parser.add_argument("--base-iso", help="use a matching official installer ISO on this system")
    parser.add_argument("--no-verify", action="store_true", help="build the ISO without starting an installation test")
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('linux-desktop-mcp')}")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux Desktop MCP runs on Linux.")
    try:
        if args.action == "share-desktop":
            print(f"Registered the current desktop in {share_desktop()}. Reconnect the host MCP client.")
            return
        if args.action == "export-profile":
            print(json.dumps(export_profile(args.name, args.include, args.exclude_package), indent=2))
            return
        if args.action == "build-image":
            print(json.dumps(os_jobs.begin_build(args.argument, args.name, args.base_iso, not args.no_verify,
                                                 args.include, args.exclude_package), indent=2))
            return
        if args.action in {"verify-image", "job-status"}:
            if args.argument is None:
                parser.error(f"{args.action} needs a job ID.")
            operation = os_jobs.begin_verification if args.action == "verify-image" else os_jobs.status
            print(json.dumps(operation(args.argument), indent=2))
            return
        if args.vm:
            use_shared_desktop()
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    if args.action == "doctor":
        asyncio.run(diagnose())
    else:
        mcp.run(transport="stdio")
