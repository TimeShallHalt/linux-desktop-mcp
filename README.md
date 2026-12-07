# Linux Desktop MCP

Let an MCP client run shell commands, take screenshots, and use the keyboard and mouse on the Linux machine where the server runs. The server communicates over stdio and uses the account and session that launched it.

## Install

Run this on Linux as the user who will run the MCP client.

```sh
curl -fsSL https://github.com/TimeShallHalt/linux-desktop-mcp/releases/latest/download/install.sh | sh
```

The installer uses [uv](https://docs.astral.sh/uv/concepts/tools/) to install the command and its Python dependencies in an isolated environment. It bootstraps uv when needed. uv can download a compatible Python if the system lacks one. The usual command path is `~/.local/bin/linux-desktop-mcp`. The installer prints the full path for your machine.

Use the same command to install a newer release. To uninstall the server, run `uv tool uninstall linux-desktop-mcp`.

## Connect an MCP client

For Codex on Linux, register the command with the path printed by the installer.

```sh
codex mcp add linux-desktop -- "$HOME/.local/bin/linux-desktop-mcp"
```

For clients that use an `mcpServers` JSON object, set `command` to the absolute path on your machine.

```json
{
  "mcpServers": {
    "linux-desktop": {
      "command": "/home/your-user/.local/bin/linux-desktop-mcp",
      "args": []
    }
  }
}
```

Launch the client from your graphical session for desktop tools. Run `~/.local/bin/linux-desktop-mcp doctor` to check session access. If the client filters environment variables, pass through `DISPLAY` and `XAUTHORITY` for X11, or `WAYLAND_DISPLAY`, `XDG_SESSION_TYPE`, `XDG_RUNTIME_DIR`, and `DBUS_SESSION_BUS_ADDRESS` for Wayland.

| Session | Available tools |
| --- | --- |
| Headless Linux | `desktop_status` and `run_command` |
| X11 | All tools on an accessible X display with XTEST enabled |
| Wayland | All tools on a shared monitor where the compositor supports the XDG Remote Desktop and ScreenCast portals |

Wayland desktop tools need PipeWire and GStreamer with `gst-launch-1.0`, `pipewiresrc`, `videoconvert`, and `pngenc`. On Debian and Ubuntu these come from `gstreamer1.0-tools`, `gstreamer1.0-pipewire`, `gstreamer1.0-plugins-base`, and `gstreamer1.0-plugins-good`. The first desktop call asks you to approve sharing a monitor and keyboard and pointer input. The compositor controls which sessions and devices it can share. See the [XDG Remote Desktop portal documentation](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html).

## Tools

| Tool | Action |
| --- | --- |
| `desktop_status` | Check available tools and the display size when known. |
| `screenshot` | Capture the X11 screen or the shared Wayland monitor as a PNG. |
| `mouse` | Move, click, double-click, drag, or scroll using screenshot pixels. Positive scroll steps scroll down. |
| `key` | Press a key or chord such as `Enter`, `ctrl+alt+t`, or `super`. |
| `type_text` | Type into the focused application. Newlines press Enter. Unicode support varies by keymap and application. |
| `run_command` | Run Bash when available, or `/bin/sh`. Set `cwd` and a timeout as needed. The result includes the exit code, timeout and truncation flags, and up to 64 KiB each of stdout and stderr. `sudo=true` uses `sudo -n` and the machine's existing sudo policy. |
