# Linux Desktop MCP

Let an MCP client run shell commands, take screenshots, and use the keyboard and mouse on the Linux machine where the server runs. The server communicates over stdio and uses the account and session that launched it.

## Install

Run this on the Linux system you want to control, using the account whose shell and desktop the agent will use. For a VM, run the installer inside the guest.

```sh
curl -fsSL https://github.com/TimeShallHalt/linux-desktop-mcp/releases/latest/download/install.sh | sh
```

The installer uses [uv](https://docs.astral.sh/uv/concepts/tools/) to install the command and its Python dependencies in an isolated environment. It bootstraps uv when needed. uv can download a compatible Python if the system lacks one. The usual command path is `~/.local/bin/linux-desktop-mcp`. The installer prints the full path for your machine.

Use the same command to install a newer release. To uninstall the server, run `uv tool uninstall linux-desktop-mcp`.

## Connect an MCP client

### Setup 1 for an agent on Linux

The agent launches `linux-desktop-mcp` directly on the same Linux system. Register it with Codex using the path printed by the installer.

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

### Setup 2 for an agent on the VM host

The agent runs on the Windows, macOS, or Linux host. It launches the MCP server inside the guest over SSH.

1. **In the Linux guest**, run the installer and enable the guest's SSH server. Set up key-based access from the host using the same guest account. Use the VM's private address or a loopback port forwarded to the guest's SSH port. [OpenSSH setup for Ubuntu and Mint](https://ubuntu.com/server/docs/how-to/security/openssh-server/)
2. **In the VM's graphical terminal**, run the command below to enable screenshot and input tools for that desktop. Repeat after signing into a new graphical session, then reconnect the host client. Shell-only setups can skip this step.

   ```sh
   ~/.local/bin/linux-desktop-mcp share-desktop
   ```

3. **On the host**, verify SSH access and register the MCP server. Replace `your-user@vm-address` with your SSH destination or host alias. For a non-default SSH port, add `-p PORT` before the destination. `BatchMode=yes` requires the host key and authentication to be set up before the agent connects. [OpenSSH client options](https://man.openbsd.org/ssh_config#BatchMode)

   ```sh
   ssh -T -x -o BatchMode=yes your-user@vm-address '~/.local/bin/linux-desktop-mcp --vm doctor'
   codex mcp add linux-vm -- ssh -T -x -o BatchMode=yes your-user@vm-address '~/.local/bin/linux-desktop-mcp --vm'
   ```

   On Windows, register from PowerShell and pass `ProgramData` so OpenSSH can start in a client that filters its environment.

   ```powershell
   codex mcp add linux-vm --env "ProgramData=$env:ProgramData" -- ssh -T -x -o BatchMode=yes your-user@vm-address '~/.local/bin/linux-desktop-mcp --vm'
   ```

   For an MCP client that uses an `mcpServers` JSON object, register `ssh` as the command.

   ```json
   {
     "mcpServers": {
       "linux-vm": {
         "command": "ssh",
         "args": ["-T", "-x", "-o", "BatchMode=yes", "your-user@vm-address", "~/.local/bin/linux-desktop-mcp --vm"]
       }
     }
   }
   ```

   On Windows, add `"env": {"ProgramData": "C:\\ProgramData"}` to the `linux-vm` object, using the value of `$env:ProgramData` on your host.

Use the guest path printed by the installer if it differs from the examples. If `doctor` reports `headless`, shell tools are ready and the guest still needs a registered desktop for screenshots and input. With Wayland, approve the monitor and input prompt in the VM window when the agent makes its first desktop call.

## Desktop requirements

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
