import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

from .session import session_file


PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?\Z")
SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}\Z")
DISTROS = {"debian", "ubuntu", "linuxmint"}
DESKTOP_CONFIG = (
    "etc/X11/icewm", "etc/xdg/icewm", "etc/xdg/mimeapps.list", "etc/gtk-3.0/settings.ini",
    "etc/gtk-4.0/settings.ini", "etc/xdg/gtk-3.0/settings.ini", "etc/xdg/gtk-4.0/settings.ini",
    "etc/lightdm/lightdm.conf.d", "etc/lightdm/slick-greeter.conf", "etc/plymouth/plymouthd.conf",
)
USER_CONFIG = (
    ".config/icewm", ".config/gtk-3.0/settings.ini", ".config/gtk-3.0/gtk.css",
    ".config/gtk-4.0/settings.ini", ".config/gtk-4.0/gtk.css", ".config/mimeapps.list",
    ".config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml",
    ".config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml", ".themes", ".icons",
    ".local/share/themes", ".local/share/icons", ".local/share/backgrounds",
)
ASSET_DIRS = ("themes", "icons", "backgrounds", "applications", "xsessions", "wayland-sessions",
              "dbus-1/services", "plymouth/themes")
SHARED_ASSETS = tuple(f"usr/share/{name}" for name in ASSET_DIRS)
LOCAL_ASSETS = tuple(f"usr/local/share/{name}" for name in ASSET_DIRS)
EXPLICIT_ROOTS = (*DESKTOP_CONFIG, *SHARED_ASSETS, *LOCAL_ASSETS, "usr/local/bin", "usr/local/share",
                  "etc/xdg", "etc/lightdm", "etc/default/grub.d", "etc/grub.d", "etc/systemd/system")
WORKSHOP = re.compile(rb"(?i)(mintdev|mint_workshop|mint-workshop|StrangerLinux|no_timer_check|"
                      rb"09_workshop_tcg|99-workshop-tcg|mint_mcp\.py|mint_vm\.py|guest_command\.py|"
                      rb"apply_desktop\.py|Start-MintVM\.ps1|linux[_-]desktop[_-]mcp|autologin-user\s*=)")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
BLOCKED_NAMES = {".git", ".codex", ".ssh", ".gnupg", ".cache", "icon-theme.cache", "authorized_keys", "credentials", "secrets",
                 "shadow", "passwd", "sudoers", "id_rsa", "id_ed25519"}
BLOCKED_EXTENSIONS = {".key", ".pem", ".p12", ".pfx", ".kdbx"}


def state_dir() -> Path:
    return session_file().parent


def os_values(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.isidentifier():
            fields = shlex.split(value, comments=True)
            values[key] = fields[0] if fields else ""
    return values


def command_output(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=45, env={**os.environ, "LC_ALL": "C"})


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def profile_file_hash(file: Path, output=None) -> str | None:
    digest = hashlib.sha256()
    previous = b""
    with file.open("rb") as stream:
        for data in iter(lambda: stream.read(65536), b""):
            sample = previous + data
            if WORKSHOP.search(sample) or PRIVATE_KEY.search(sample):
                return None
            if output is not None:
                output.write(data)
            digest.update(data)
            previous = data[-256:]
    return digest.hexdigest()


def write_json(path: Path, value):
    output = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    scratch = Path(output.name)
    try:
        with output:
            json.dump(value, output, indent=2, sort_keys=True)
            output.write("\n")
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def package_inventory(exclude: list[str]) -> list[dict]:
    manual = set(command_output("apt-mark", "showmanual").split())
    packages = []
    rows = command_output("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${binary:Package}\t${Version}\n")
    for row in rows.splitlines():
        status, name, version = row.split("\t", 2)
        base = name.split(":", 1)[0]
        if not status.startswith("ii") or not PACKAGE.fullmatch(name) or not ({name, base} & manual):
            continue
        # The installer supplies the target kernel and firmware for its own release.
        if (name in exclude or base in exclude or WORKSHOP.search(base.encode())
                or re.match(r"linux-(image|headers|modules|tools|objects)(?:-extra|-unsigned)?-\d", base)
                or base in {"wslu", "wsl-setup", "ubuntu-wsl", "casper", "ubiquity"}):
            continue
        packages.append({"name": name, "version": version})
    return sorted(packages, key=lambda item: item["name"])


def beneath(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == root or path.startswith(root + "/") for root in roots)


def clean_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and path == "/".join(parts) and all(
        part != ".." and part.lower() not in BLOCKED_NAMES and not WORKSHOP.search(part.encode())
        and PurePosixPath(part).suffix.lower() not in BLOCKED_EXTENSIONS
        and all(char.isprintable() for char in part) for part in parts
    )


def target_allowed(path: str) -> bool:
    if path.startswith("etc/skel/"):
        return clean_path(path) and beneath(path.removeprefix("etc/skel/"), USER_CONFIG)
    return clean_path(path) and beneath(path, EXPLICIT_ROOTS)


def owned_assets() -> set[str]:
    all_paths = set()
    for listing in Path("/var/lib/dpkg/info").glob("*.list"):
        for path in listing.read_text(encoding="utf-8", errors="replace").splitlines():
            relative = path.removeprefix("/")
            if beneath(relative, SHARED_ASSETS):
                all_paths.add(relative)
    return all_paths


def capture_files(profile_dir: Path, includes: list[str]) -> tuple[list[dict], list[str]]:
    home = Path.home()
    roots = [(Path("/") / name, name, False) for name in (*DESKTOP_CONFIG, *LOCAL_ASSETS)]
    roots += [(Path("/") / name, name, True) for name in SHARED_ASSETS]
    roots += [(home / name, "etc/skel/" + name, False) for name in USER_CONFIG]
    for path in includes:
        relative = path.removeprefix("/")
        if not path.startswith("/") or not target_allowed(relative):
            raise ValueError(f"Unsupported profile inclusion: {path}. Select a system desktop file or asset.")
        if relative in {"usr/local/bin", "usr/local/share", "etc/xdg", "etc/lightdm", "etc/grub.d",
                        "etc/default/grub.d", "etc/systemd/system"}:
            raise ValueError(f"Select named files under {path}.")
        if not Path(path).exists():
            raise FileNotFoundError(f"Profile inclusion does not exist: {path}")
        roots.append((Path(path), relative, False))

    files = {}
    skipped = set()
    owned = owned_assets()
    for source, target, only_custom in roots:
        if not source.exists() or source.is_symlink():
            continue
        candidates = source.rglob("*") if source.is_dir() else (source,)
        for file in sorted(candidates):
            relative = (Path(target) / file.relative_to(source)).as_posix()
            if file.is_symlink() or not file.is_file() or file.resolve() != file or (only_custom and relative in owned):
                continue
            if not target_allowed(relative):
                skipped.add(relative)
                continue
            destination = profile_dir / "root" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                with destination.open("wb") as output:
                    digest = profile_file_hash(file, output)
                if digest is not None:
                    mode = 0o755 if file.stat().st_mode & stat.S_IXUSR else 0o644
                    destination.chmod(mode)
                    files[relative] = {"path": relative, "mode": mode, "sha256": digest}
                    continue
            except PermissionError:
                pass
            destination.unlink(missing_ok=True)
            files.pop(relative, None)
            skipped.add(relative)
    return sorted(files.values(), key=lambda item: item["path"]), sorted(skipped)


APPLY_HEADER = """#!/bin/sh
set -eu
bundle=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
test "$(id -u)" -eq 0 || { echo 'Run the profile installer as root.' >&2; exit 1; }
. /etc/os-release
"""
APPLY_PACKAGES = """
set --
while IFS= read -r package; do
    if [ "$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)" != installed ]; then
        set -- "$@" "$package"
    fi
done < "$bundle/packages.txt"
if [ "$#" -gt 0 ]; then
    # During installation APT can still have an entry for the installer CD.
    sources=$(mktemp -d)
    trap 'rm -rf -- "$sources"' EXIT
    if [ -f /etc/apt/sources.list ]; then
        sed '/^[[:space:]]*deb.*[[:space:]]cdrom:/d' /etc/apt/sources.list > "$sources/00-main.list"
    fi
    for path in /etc/apt/sources.list.d/*.list; do
        if [ -f "$path" ]; then
            sed '/^[[:space:]]*deb.*[[:space:]]cdrom:/d' "$path" > "$sources/${path##*/}"
        fi
    done
    for path in /etc/apt/sources.list.d/*.sources; do
        if [ -f "$path" ]; then
            awk 'BEGIN {RS=""; ORS="\\n\\n"} $0 !~ /(^|\\n)URIs:[[:space:]]*cdrom:/ {print}' \
                "$path" > "$sources/${path##*/}"
        fi
    done
    apt_from_network() {
        apt-get -o Dir::Etc::sourcelist=/dev/null -o "Dir::Etc::sourceparts=$sources" "$@"
    }
    apt_from_network update
    DEBIAN_FRONTEND=noninteractive apt_from_network -y --no-remove --no-install-recommends install -- "$@"
fi
"""


def write_apply_script(directory: Path, profile: dict):
    source = profile["source"]
    expected = shlex.quote(f"{source['id']}:{source['version']}:{source['architecture']}")
    commands = [APPLY_HEADER, f'test "$ID:$VERSION_ID:$(dpkg --print-architecture)" = {expected} || '
                "{ echo 'Install on the matching distribution, release, and architecture.' >&2; exit 1; }\n",
                APPLY_PACKAGES]
    user_files = []
    user_directories = set()
    for entry in profile["files"]:
        path = entry["path"]
        quoted = shlex.quote(path)
        mode = f"{entry['mode']:04o}"
        commands.append(f'install -D -T -m {mode} -- "$bundle/root/"{quoted} /{quoted}\n')
        if path.startswith("etc/skel/"):
            home_path = PurePosixPath(path.removeprefix("etc/skel/"))
            user_directories.update(parent.as_posix() for parent in home_path.parents if parent.parts)
            user_files.append(f'    install -D -T -o "$account" -g "$group" -m {mode} -- /{quoted} '
                              f'"$home/"{shlex.quote(home_path.as_posix())}\n')
    if user_files:
        commands += ["""account=$(getent passwd 1000 | cut -d: -f1)
home=$(getent passwd 1000 | cut -d: -f6)
case "$home" in
  /home/*)
    group=$(id -gn "$account")
""", *(f'    install -d -o "$account" -g "$group" -- "$home/"{shlex.quote(path)}\n'
       for path in sorted(user_directories)), *user_files, "    ;;\nesac\n"]
    if any(entry["path"].startswith("etc/systemd/system/") for entry in profile["files"]):
        # Selected unit files are available for normal systemctl enablement.
        commands.append("if [ -d /run/systemd/system ]; then systemctl daemon-reload; fi\n")
    if any(beneath(entry["path"], ("usr/share/plymouth/themes", "etc/plymouth/plymouthd.conf"))
           for entry in profile["files"]):
        commands.append("if command -v update-initramfs >/dev/null; then update-initramfs -u -k all; fi\n")
    (directory / "apply.sh").write_text("".join(commands), encoding="utf-8", newline="\n")
    (directory / "packages.txt").write_text("".join(item["name"] + "\n" for item in profile["packages"]),
                                            encoding="utf-8", newline="\n")


def read_profile(directory: Path) -> dict:
    manifest = json.loads((directory / "profile.json").read_text(encoding="utf-8"))
    source = manifest["source"]
    if (manifest["schema"] != 1 or not SLUG.fullmatch(manifest["name"]) or source["id"] not in DISTROS
            or not SLUG.fullmatch(source["version"]) or not SLUG.fullmatch(source["architecture"])):
        raise ValueError("The profile manifest has an unsupported format.")
    for item in manifest["packages"]:
        if not PACKAGE.fullmatch(item["name"]) or WORKSHOP.search(item["name"].encode()):
            raise ValueError("The profile lists an invalid or excluded package.")
    for entry in manifest["files"]:
        path = entry["path"]
        file = directory / "root" / path
        expected = entry["sha256"]
        if (not target_allowed(path) or entry["mode"] not in (0o644, 0o755) or not file.is_file()
                or file.resolve() != file.absolute() or not isinstance(expected, str)
                or profile_file_hash(file) != expected):
            raise ValueError(f"Missing or invalid profile file: {path}")
    return manifest


def import_archive(source: Path, destination: Path):
    try:
        with tarfile.open(source, "r:gz") as archive:
            for member in archive:
                name = member.name
                if name in {"apply.sh", "packages.txt"} or member.isdir():
                    continue
                if not member.isfile() or (name != "profile.json"
                                            and not (name.startswith("root/") and target_allowed(name[5:]))):
                    raise ValueError(f"Unsupported file in the profile archive: {name}")
                path = destination / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as saved, path.open("xb") as output:
                    shutil.copyfileobj(saved, output)
    except tarfile.TarError as exc:
        raise ValueError("The profile archive must be an exported .tar.gz file.") from exc


def copy_profile(source: Path, destination: Path) -> dict:
    source = source.resolve(strict=True)
    if source.is_file():
        with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
            import_archive(source, Path(staging))
            return copy_profile(Path(staging), destination)
    profile = read_profile(source)
    profile.pop("skipped_files", None)
    destination.mkdir(mode=0o700)
    for entry in profile["files"]:
        path = Path("root") / entry["path"]
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / path, target)
    write_json(destination / "profile.json", profile)
    profile = read_profile(destination)
    write_apply_script(destination, profile)
    return profile


def export_profile(name: str, includes: list[str], exclude: list[str]) -> dict:
    if not SLUG.fullmatch(name):
        raise ValueError("Use a profile name with letters, numbers, dashes, dots or underscores.")
    info = os_values(Path("/etc/os-release"))
    if info.get("ID") not in DISTROS:
        raise ValueError("System profile export currently supports Debian, Ubuntu, and Linux Mint.")
    source = {"id": info["ID"], "version": info["VERSION_ID"],
              "codename": info.get("VERSION_CODENAME", ""),
              "architecture": command_output("dpkg", "--print-architecture").strip()}
    if source["id"] == "linuxmint":
        source["edition"] = os_values(Path("/etc/linuxmint/info")).get("EDITION", "Cinnamon").split()[0].lower()
    packages = package_inventory(exclude)
    directory = state_dir() / "profiles" / f"{name}-{uuid4().hex[:12]}"
    directory.mkdir(mode=0o700, parents=True)
    files, skipped = capture_files(directory, includes)
    profile = {"schema": 1, "name": name, "source": source, "packages": packages, "files": files,
               "skipped_files": skipped}
    write_json(directory / "profile.json", profile)
    write_apply_script(directory, profile)
    archive = directory.with_name(directory.name + ".tar.gz")
    descriptor = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream, tarfile.open(fileobj=stream, mode="w:gz") as output:
        for path in sorted(directory.iterdir()):
            output.add(path, arcname=path.name)
    return {"profile": str(directory), "archive": str(archive), "source": source,
            "packages": len(packages), "files": len(files), "skipped_files": len(skipped)}
