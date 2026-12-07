import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path


DISPLAY_VARIABLES = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
SESSION_VARIABLES = (*DISPLAY_VARIABLES, "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                     "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION", "XDG_DATA_DIRS")


def desktop_backend(environment: Mapping[str, str]) -> str:
    session_type = environment.get("XDG_SESSION_TYPE")
    if session_type == "wayland" or (session_type != "x11" and environment.get("WAYLAND_DISPLAY")):
        return "wayland"
    if environment.get("DISPLAY"):
        return "x11"
    return "headless"


def session_file() -> Path:
    state_dir = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state_dir.is_absolute():
        state_dir = Path.home() / ".local" / "state"
    return state_dir / "linux-desktop-mcp" / "desktop.json"


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def share_desktop() -> Path:
    if desktop_backend(os.environ) == "headless":
        raise ValueError("Run share-desktop from a terminal in the VM's graphical session.")

    path = session_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment = {name: os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)}
    record = {"boot_id": boot_id(), "environment": environment}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        scratch = Path(output.name)
        try:
            json.dump(record, output)
            output.flush()
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)
    return path


def use_shared_desktop():
    # SSH can set display values for X11 forwarding or identify its own TTY session.
    for name in DISPLAY_VARIABLES:
        os.environ.pop(name, None)

    try:
        record = json.loads(session_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return

    if not isinstance(record, dict) or not isinstance(record.get("environment"), dict):
        raise ValueError("The shared desktop record is invalid. Run share-desktop in the VM again.")
    if record.get("boot_id") != boot_id():
        return
    environment = record["environment"]
    os.environ.update({name: environment[name] for name in SESSION_VARIABLES
                       if isinstance(environment.get(name), str) and "\0" not in environment[name]})
