#!/bin/sh
set -eu

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$1" -o "$2"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$2" "$1"
    else
        printf '%s\n' 'Install curl or wget to download uv.' >&2
        return 1
    fi
}

install_linux_desktop_mcp() {
    if [ "$(uname -s)" != Linux ]; then
        printf '%s\n' 'Linux Desktop MCP requires Linux.' >&2
        return 1
    fi

    uv_bin=$(command -v uv || true)
    if [ -z "$uv_bin" ]; then
        uv_dir=${XDG_BIN_HOME:-"$HOME/.local/bin"}
        uv_bin=$uv_dir/uv
        if [ ! -x "$uv_bin" ]; then
            scratch=$(mktemp -d)
            trap 'rm -rf -- "$scratch"' EXIT
            download https://astral.sh/uv/0.12.7/install.sh "$scratch/uv-install.sh"
            UV_UNMANAGED_INSTALL="$uv_dir" sh "$scratch/uv-install.sh"
        fi
    fi

    wheel='https://github.com/TimeShallHalt/linux-desktop-mcp/releases/download/v0.3.0/linux_desktop_mcp-0.3.0-py3-none-any.whl#sha256=638c2a2f24376b1496f4bce41af7aef50b2cf34e2fa94aabce7cc912481534d5'
    "$uv_bin" tool install "$wheel"
    executable=$("$uv_bin" tool dir --bin)/linux-desktop-mcp
    "$executable" --version
    printf '\nUse this command in your MCP client\n%s\n\nRun "%s" doctor to check desktop access.\n' \
        "$executable" "$executable"
}

install_linux_desktop_mcp
