import gzip
import hashlib
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile

from .os_profile import sha256, state_dir, write_json


DEBIAN_INITRD = "/install.amd/initrd.gz"
DEBIAN_GUI_INITRD = "/install.amd/gtk/initrd.gz"
DEBIAN_KERNEL = "/install.amd/vmlinuz"
PROFILE_ON_ISO = "/linux-profile"
DEBIAN_PRESEED = "d-i preseed/late_command string /bin/sh /cdrom/linux-profile/install.sh\n"
MINT_PRESEED = "ubiquity ubiquity/success_command string /bin/sh /cdrom/linux-profile/install.sh\n"
MINT_CHROOT = """run_in_target() {
    unshare --mount --propagation private /bin/sh -ec '
        for path in /dev /dev/pts /proc /sys /run; do
            if ! mountpoint -q "/target$path"; then
                mount --bind "$path" "/target$path"
            fi
        done
        exec chroot /target "$@"
    ' profile-target "$@"
}
"""


def require_commands(*names: str):
    missing = [name for name in names if shutil.which(name) is None]
    if missing:
        raise RuntimeError("Install the image tools on the build machine: " + ", ".join(missing))


def xorriso(*args):
    subprocess.run(["xorriso", "-abort_on", "FAILURE", *map(str, args)], check=True)


def extract(iso: Path, source: str, destination: Path):
    xorriso("-osirrox", "on", "-indev", iso, "-extract", source, destination)
    if not destination.is_file() or destination.is_symlink():
        raise ValueError(f"Expected a regular file in the base ISO: {source}")
    destination.chmod(0o644)


def read_url(url: str) -> str:
    with urllib.request.urlopen(url, timeout=45) as response:
        return response.read(1024 * 1024).decode("utf-8")


def official_iso(source: dict) -> Path:
    version = re.escape(source["version"])
    if source["id"] == "debian":
        directory = "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/"
        manifest = "SHA256SUMS"
        filename = re.compile(rf"debian-{version}(?:\.\d+)*-amd64-netinst\.iso\Z")
    else:
        edition = source.get("edition", "")
        if edition not in {"cinnamon", "mate", "xfce"}:
            raise ValueError("Choose a matching official Linux Mint ISO with base_iso.")
        directory = f"https://mirrors.edge.kernel.org/linuxmint/stable/{source['version']}/"
        manifest = "sha256sum.txt"
        filename = re.compile(rf"linuxmint-{version}-{edition}-64bit\.iso\Z")

    for line in read_url(directory + manifest).splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and re.fullmatch(r"[0-9a-f]{64}", fields[0]) and filename.fullmatch(fields[1].lstrip("*")):
            expected, name = fields[0], fields[1].lstrip("*")
            break
    else:
        raise ValueError("A matching ISO was not found in the current release directory. Supply the official base_iso.")

    cache = state_dir() / "iso-cache"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = cache / name
    if path.is_file() and sha256(path) == expected:
        return path
    print(f"Downloading {name} from the distribution mirror", flush=True)
    with NamedTemporaryFile(dir=cache, delete=False) as output:
        scratch = Path(output.name)
        try:
            with urllib.request.urlopen(directory + name, timeout=120) as response:
                shutil.copyfileobj(response, output, length=1024 * 1024)
            output.flush()
            if sha256(scratch) != expected:
                raise ValueError("The downloaded ISO does not match the published SHA-256.")
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)
    return path


def media_kind(source: dict) -> str:
    if source["architecture"] != "amd64" or source["id"] not in {"debian", "linuxmint"}:
        raise ValueError("Installer ISO builds support amd64 Debian netinst and Linux Mint media. "
                         "Apply the portable profile to recreate other supported APT systems.")
    return source["id"]


def check_base(iso: Path, source: dict, work: Path):
    extract(iso, "/.disk/info", work / "disk-info")
    label = (work / "disk-info").read_text(encoding="utf-8").lower()
    version = re.escape(source["version"])
    if source["id"] == "debian":
        match = re.search(rf"\bdebian gnu/linux {version}(?:\.\d+)*\b.*amd64.*netinst", label)
    else:
        match = re.search(rf"\blinux mint {version}\b", label) and any(arch in label for arch in ("amd64", "64-bit", "64bit"))
    if not match:
        raise ValueError(f"The base ISO does not match the profile distribution and release. Found {label.strip()!r}.")


def cpio_entry(name: str, data: bytes, mode: int, inode: int) -> bytes:
    filename = name.encode() + b"\0"
    fields = (inode, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(filename), 0)
    entry = b"070701" + "".join(f"{value:08x}" for value in fields).encode() + filename
    return entry + b"\0" * (-len(entry) % 4) + data + b"\0" * (-len(data) % 4)


def append_initrd(initrd: Path, files: dict[str, str]):
    archive = b"".join(cpio_entry(name, data.encode(), 0o100644, index)
                       for index, (name, data) in enumerate(files.items(), 1))
    archive += cpio_entry("TRAILER!!!", b"", 0, len(files) + 1)
    with initrd.open("ab") as output:
        output.write(gzip.compress(archive, mtime=0))


def install_hook(profile: Path, kind: str):
    revision = sha256(profile / "profile.json")
    # Ubiquity's success hook runs after its target mounts have been removed.
    chroot_setup = MINT_CHROOT if kind == "linuxmint" else ""
    runner = "run_in_target" if kind == "linuxmint" else "in-target"
    (profile / "install.sh").write_text(f"""#!/bin/sh
set -eu
{chroot_setup}mkdir -p /target/var/tmp
destination=$(mktemp -d /target/var/tmp/linux-profile.XXXXXX)
trap 'rm -rf -- "$destination"' EXIT
inside=${{destination#/target}}
cp -R /cdrom/linux-profile/. "$destination/"
{runner} /bin/sh "$inside/apply.sh"
mkdir -p /target/var/lib/linux-profile
printf '%s\\n' '{revision}' > /target/var/lib/linux-profile/applied
echo 'Custom system profile applied.'
""", encoding="utf-8")


def mint_changes(iso: Path, work: Path, profile: Path) -> dict[str, Path]:
    changes = {}
    for path, pattern in (
        ("/boot/grub/grub.cfg", r"(?m)^[ \t]*linux(?:efi)?[ \t]+/casper/[^\n]+$"),
        ("/isolinux/live.cfg", r"(?m)^[ \t]*append[ \t]+[^\n]*\bboot=casper\b[^\n]*$"),
    ):
        local = work / Path(path).name
        extract(iso, path, local)
        # Casper reads the preseeding file before the installer launches.
        changed, count = re.subn(pattern, lambda line: insert_boot_arg(line[0], "file=/cdrom/linux-profile/preseed.cfg"),
                                 local.read_text(encoding="utf-8"))
        if not count:
            raise RuntimeError(f"The Mint ISO does not have the expected boot entries in {path}.")
        local.write_text(changed, encoding="utf-8")
        changes[path] = local
    (profile / "preseed.cfg").write_text(MINT_PRESEED, encoding="utf-8")
    return changes


def insert_boot_arg(line: str, arg: str) -> str:
    # The stock boot configuration may already point at an installer seed.
    head, sep, end = line.partition(" --")
    head = re.sub(r"\s+(?:preseed/)?file=/cdrom/\S+", "", head)
    return f"{head} {arg}{sep}{end}"


def sum_media_file(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def update_media_checksums(iso: Path, changes: dict[str, Path], profile: Path, work: Path) -> Path:
    checksums = work / "md5sum.txt"
    extract(iso, "/md5sum.txt", checksums)
    replaced = set()
    rows = []
    for line in checksums.read_text(encoding="utf-8").splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2:
            relative = "/" + fields[1].lstrip("*").removeprefix("./").lstrip("/")
            if relative in changes:
                line = f"{sum_media_file(changes[relative])}  .{relative}"
                replaced.add(relative)
        rows.append(line)
    for path, local in changes.items():
        if path not in replaced:
            rows.append(f"{sum_media_file(local)}  .{path}")
    for path in sorted(profile.rglob("*")):
        if path.is_file():
            rows.append(f"{sum_media_file(path)}  .{PROFILE_ON_ISO}/{path.relative_to(profile).as_posix()}")
    checksums.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return checksums


def build_iso(job: Path, profile: dict, base_iso: str | None) -> dict:
    require_commands("xorriso")
    kind = media_kind(profile["source"])
    work = job / "media"
    work.mkdir()
    base = Path(base_iso).expanduser().resolve(strict=True) if base_iso else official_iso(profile["source"])
    if not base.is_file():
        raise ValueError("The base ISO must be a regular file on the build machine.")
    check_base(base, profile["source"], work)
    bundle = job / "profile"
    install_hook(bundle, kind)
    if kind == "debian":
        changes = {}
        for path, name in ((DEBIAN_INITRD, "initrd.gz"), (DEBIAN_GUI_INITRD, "gtk-initrd.gz")):
            initrd = work / name
            extract(base, path, initrd)
            append_initrd(initrd, {"preseed.cfg": DEBIAN_PRESEED})
            changes[path] = initrd
    else:
        changes = mint_changes(base, work, bundle)

    changes["/md5sum.txt"] = update_media_checksums(base, changes, bundle, work)
    output = job / f"{profile['name']}.iso"
    partial = work / "image.iso"
    mapped = [argument for path, local in changes.items() for argument in ("-map", local, path)]
    xorriso("-indev", base, "-outdev", partial, *mapped, "-map", bundle, PROFILE_ON_ISO,
            "-boot_image", "any", "replay", "-commit", "-end")
    revision = sha256(partial)
    partial.replace(output)
    checksum = job / "SHA256SUMS"
    checksum.write_text(f"{revision}  {output.name}\n", encoding="utf-8")
    result = {"iso": str(output), "sha256": revision, "checksums": str(checksum),
              "profile": str(bundle / "profile.json"), "installer": kind}
    write_json(job / "image.json", result)
    shutil.rmtree(work)
    return result
