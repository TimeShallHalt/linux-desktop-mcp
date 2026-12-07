# Linux Desktop MCP

Let an MCP client manage a Linux system and turn its installed packages and desktop customizations into a reusable profile or installer. The server also runs shell commands, takes screenshots, and sends keyboard and mouse input. It communicates over stdio and uses the account and session that launched it.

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

| Session | Screenshot and input access |
| --- | --- |
| Headless Linux | Requires a graphical session |
| X11 | An accessible X display with XTEST enabled |
| Wayland | A shared monitor where the compositor supports the XDG Remote Desktop and ScreenCast portals |

Shell commands, profile export, and image jobs also work in a headless session when their dependencies are available.

Wayland desktop tools need PipeWire and GStreamer with `gst-launch-1.0`, `pipewiresrc`, `videoconvert`, and `pngenc`. On Debian and Ubuntu these come from `gstreamer1.0-tools`, `gstreamer1.0-pipewire`, `gstreamer1.0-plugins-base`, and `gstreamer1.0-plugins-good`. The first desktop call asks you to approve sharing a monitor and keyboard and pointer input. The compositor controls which sessions and devices it can share. See the [XDG Remote Desktop portal documentation](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html).

## Recreate an existing system

Ask the connected agent **“Turn this Linux system into a reusable installer and verify it in a fresh VM.”** The agent can call `build_system_image` without a profile path to export the current system, build an installer, and start the installation test. It can reconnect and resume checking the job by ID.

### Export a portable profile

`export_system_profile` works on Debian, Ubuntu, and Linux Mint. It returns an editable directory and a `.tar.gz` archive with manually installed APT packages, selected desktop settings, and custom desktop assets. The package manifest records source versions. APT resolves compatible versions from the target release's configured repositories.

The profile puts selected user desktop settings in the defaults for a new account. It selects individual system settings and assets from desktop directories and leaves user accounts, home directories, authentication files, and machine identity with the source system. Review `profile.json` and the selected assets before sharing a profile. Use `include_paths` for specific local launchers and assets, and `exclude_packages` to omit packages such as device-specific tools. Locally installed packages and Flatpaks may need separate installation media or repositories.

```sh
linux-desktop-mcp export-profile --name my-system
```

The archive includes `apply.sh`. Extract it into an empty directory and run `sudo sh apply.sh` there on a matching fresh Debian, Ubuntu, or Mint installation. The script installs the selected APT packages and restores the desktop files. It can also seed the first user's desktop settings.

### Build an installer in the background

The ISO builder supports `amd64` Debian netinst and Linux Mint installer media. It uses the matching distribution installer and applies the profile to the installed system. The live environment on Mint uses the stock desktop. The installer prompts for the target disk and recipient account as usual. It needs network access to retrieve packages outside the base media. [Debian installer preseeding](https://www.debian.org/releases/stable/amd64/apb.en.html)

On a Debian-family build machine, install `xorriso` for image builds and the QEMU packages for VM verification.

```sh
sudo apt-get install xorriso qemu-system-x86 qemu-utils
```

The builder can download the current matching official ISO and check it against the distribution checksum. Supply `--base-iso` for an existing matching ISO or an older release. Ubuntu profiles can be applied to an existing Ubuntu installation using the portable archive.

```sh
# Capture this system, build an ISO, and verify it in a fresh VM.
linux-desktop-mcp build-image --name my-system

# Build from a saved profile and installer media.
linux-desktop-mcp build-image /path/my-system.tar.gz --base-iso /path/base.iso

# Poll the ID returned by the build.
linux-desktop-mcp job-status JOB_ID
```

The job reports its stage, log, ISO path, SHA-256, and package manifest. These files are in the Linux user's state directory. When using the VM host setup, the build and artifacts are inside the Linux guest.

### Verify the installation in a fresh VM

Verification uses a new QEMU virtual disk and temporary installation answers. It boots the installed disk independently of the ISO, signs in with a disposable console account, and checks the selected packages and file checksums. For desktop builds it also checks that the display manager is running. The verification report and separate installer and boot logs are available through the job status.

Allow an hour or more for a Linux Mint installation under QEMU software emulation.

Use `--no-verify` to build first and `linux-desktop-mcp verify-image BUILD_JOB_ID` to run the test separately. This validates the installation in QEMU. Hardware and graphical sign-in compatibility can be checked on the intended machine.

## Tools

| Tool | Action |
| --- | --- |
| `desktop_status` | Check available tools and the display size when known. |
| `screenshot` | Capture the X11 screen or the shared Wayland monitor as a PNG. |
| `mouse` | Move, click, double-click, drag, or scroll using screenshot pixels. Positive scroll steps scroll down. |
| `key` | Press a key or chord such as `Enter`, `ctrl+alt+t`, or `super`. |
| `type_text` | Type into the focused application. Newlines press Enter. Unicode support varies by keymap and application. |
| `run_command` | Run Bash when available, or `/bin/sh`. Set `cwd` and a timeout as needed. The result includes the exit code, timeout and truncation flags, and up to 64 KiB each of stdout and stderr. `sudo=true` uses `sudo -n` and the machine's existing sudo policy. |
| `export_system_profile` | Export the current APT and desktop profile as a reusable archive. |
| `build_system_image` | Start a background installer ISO build from the current system or an exported profile. |
| `verify_system_image` | Install a built image on a fresh test disk and verify the installed system. |
| `system_job_status` | Read progress, logs, artifacts, and verification results by job ID. |
