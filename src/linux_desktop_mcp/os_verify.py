import json
import os
import secrets
import shlex
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .os_image import DEBIAN_INITRD, DEBIAN_KERNEL, MINT_CHROOT, append_initrd, extract, require_commands, xorriso
from .os_profile import sha256, write_json


TEST_ACCOUNT = "profilecheck"
DEBCONF = """d-i debian-installer/locale string en_US.UTF-8
d-i keyboard-configuration/xkb-keymap select us
d-i console-setup/ask_detect boolean false
d-i netcfg/choose_interface select auto
d-i netcfg/get_hostname string linux-profile-test
d-i netcfg/hostname string linux-profile-test
d-i netcfg/get_domain string local
d-i mirror/country string manual
d-i mirror/http/hostname string deb.debian.org
d-i mirror/http/directory string /debian
d-i mirror/http/proxy string
d-i clock-setup/utc boolean true
d-i clock-setup/ntp boolean false
d-i time/zone string Etc/UTC
d-i passwd/root-login boolean false
d-i passwd/user-fullname string Linux Profile Test
d-i partman-auto/disk string /dev/vda
d-i partman-auto/method string regular
d-i partman-auto/choose_recipe select atomic
d-i partman-partitioning/confirm_write_new_label boolean true
d-i partman/choose_partition select finish
d-i partman/confirm boolean true
d-i partman/confirm_nooverwrite boolean true
d-i partman-lvm/device_remove_lvm boolean true
d-i partman-lvm/confirm boolean true
d-i partman-md/device_remove_md boolean true
d-i apt-setup/disable-cdrom-entries boolean true
d-i pkgsel/run_tasksel boolean false
d-i pkgsel/upgrade select none
popularity-contest popularity-contest/participate boolean false
d-i grub-installer/only_debian boolean true
d-i grub-installer/bootdev string /dev/vda
d-i finish-install/reboot_in_progress note
d-i debian-installer/exit/poweroff boolean true
"""
QA_SETUP = """set -eu
mkdir -p /target/etc/default/grub.d
cat > /target/etc/default/grub.d/95-profile-check.cfg <<'GRUB'
GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX console=ttyS0,115200n8"
GRUB_TIMEOUT=0
GRUB
"""
DISPLAY_MANAGERS = {"lightdm", "gdm3", "sddm", "lxdm", "xdm", "greetd"}


def check_script(profile: dict, digest: str, check_desktop: bool) -> str:
    checks = ["set -eu\n", f'test "$(cat /var/lib/linux-profile/applied)" = {shlex.quote(digest)}\n',
              "echo 'Profile receipt verified.'\n",
              "if getent passwd mintdev >/dev/null; then echo 'Workshop account found.' >&2; exit 1; fi\n",
              "if grep -Eq 'no_timer_check|workshop' /proc/cmdline; then exit 1; fi\n",
              "test ! -e /etc/grub.d/09_workshop_tcg\n",
              "test ! -e /etc/default/grub.d/99-workshop-tcg.cfg\n",
              "test ! -d /var/lib/linux-desktop-mcp\n",
              "test ! -x /usr/local/bin/linux-desktop-mcp\n"]
    if profile["files"]:
        checks.append("cd /\nsha256sum --quiet --check <<'PROFILE_FILES'\n")
        for entry in profile["files"]:
            # sha256sum uses backslash escapes only for names with a literal backslash.
            path = entry["path"].replace("\\", "\\\\")
            prefix = "\\" if path != entry["path"] else ""
            checks.append(f"{prefix}{entry['sha256']}  ./{path}\n")
            if path.startswith("etc/skel/"):
                checks.append(f"{prefix}{entry['sha256']}  ./home/{TEST_ACCOUNT}/{path.removeprefix('etc/skel/')}\n")
        checks.append("PROFILE_FILES\n")
    checks.append("""while IFS= read -r package; do
    test "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed || {
        echo "Package missing: $package" >&2; exit 1;
    }
done <<'PROFILE_PACKAGES'
""")
    checks.extend(item["name"] + "\n" for item in profile["packages"])
    checks.append("PROFILE_PACKAGES\n")
    if check_desktop:
        checks.append("""for i in $(seq 1 60); do
    if systemctl is-active --quiet display-manager; then break; fi
    sleep 1
done
systemctl is-active display-manager
""")
    return "".join(checks)


def installer_boot(image: Path, kind: str, work: Path, script: str, password: str) -> list[str]:
    kernel, initrd = work / "kernel", work / "initrd"
    seed = DEBCONF + (f"d-i passwd/username string {TEST_ACCOUNT}\n"
                     f"d-i passwd/user-password password {password}\n"
                     f"d-i passwd/user-password-again password {password}\n")
    if kind == "debian":
        extract(image, DEBIAN_KERNEL, kernel)
        extract(image, DEBIAN_INITRD, initrd)
        seed += "d-i preseed/late_command string /bin/sh /cdrom/linux-profile/install.sh && /bin/sh /profile-qa-setup.sh\n"
        setup = QA_SETUP + ("chroot /target /usr/sbin/update-grub\n"
                            "cp /profile-qa-check.sh /target/var/tmp/profile-qa-check.sh\n")
        append_initrd(initrd, {"preseed.cfg": seed, "profile-qa-setup.sh": setup, "profile-qa-check.sh": script})
        arguments = "auto=true priority=critical vga=normal console=ttyS0,115200n8 --- console=ttyS0,115200n8"
    else:
        extract(image, "/casper/vmlinuz", kernel)
        extract(image, "/casper/initrd.lz", initrd)
        private = work / "qa"
        private.mkdir()
        seed = "\n".join(line for line in seed.splitlines() if not line.startswith("d-i mirror/")) + "\n"
        seed += """d-i keyboard-configuration/modelcode string pc105
d-i keyboard-configuration/layoutcode string us
d-i keyboard-configuration/variantcode string
d-i keyboard-configuration/optionscode string
ubiquity ubiquity/summary note
ubiquity ubiquity/reboot boolean true
ubiquity ubiquity/download_updates boolean false
ubiquity ubiquity/use_nonfree boolean false
ubiquity ubiquity/success_command string /bin/sh /cdrom/linux-profile/install.sh && /bin/sh /cdrom/profile-qa/setup.sh
"""
        (private / "preseed.cfg").write_text(seed, encoding="utf-8")
        (private / "check.sh").write_text(script, encoding="utf-8")
        setup = QA_SETUP + MINT_CHROOT + ("run_in_target /usr/sbin/update-grub\n"
                                         "cp /cdrom/profile-qa/check.sh /target/var/tmp/profile-qa-check.sh\n")
        (private / "setup.sh").write_text(setup, encoding="utf-8")
        test_iso = work / "test.iso"
        xorriso("-indev", image, "-outdev", test_iso, "-map", private, "/profile-qa",
                "-boot_image", "any", "replay", "-commit", "-end")
        image = test_iso
        arguments = ("boot=casper automatic-ubiquity username=mint hostname=mint noprompt "
                     "file=/cdrom/profile-qa/preseed.cfg console=ttyS0,115200n8")
    return ["-cdrom", str(image), "-kernel", str(kernel), "-initrd", str(initrd), "-append", arguments]


def qemu(disk: Path, kind: str) -> list[str]:
    use_kvm = "microsoft" not in os.uname().release.lower() and os.access("/dev/kvm", os.R_OK | os.W_OK)
    # This disk is disposable. Skipping host flushes speeds up package installation.
    drive = f"file={str(disk).replace(',', ',,')},format=qcow2,if=virtio,cache=unsafe"
    return ["qemu-system-x86_64", "-name", "linux-profile-test", "-display", "none", "-monitor", "none",
            "-serial", "stdio", "-no-reboot", "-m", "4096" if kind == "linuxmint" else "3072", "-smp", "4",
            "-accel", "kvm" if use_kvm else "tcg,thread=multi", "-cpu", "host" if use_kvm else "max",
            "-drive", drive,
            "-netdev", "user,id=guestnet", "-device", "virtio-net-pci,netdev=guestnet,romfile="]


@contextmanager
def console(arguments: list[str], log: Path):
    with log.open("wb") as stdout:
        process = subprocess.Popen(arguments, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.STDOUT)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdin.close()


def wait_for_console(process, stream, token: bytes, timeout: int):
    limit = time.monotonic() + timeout
    recent = b""
    while time.monotonic() < limit:
        if data := stream.read(65536):
            recent = (recent + data)[-131072:]
            if token in recent:
                return
        elif process.poll() is not None:
            raise RuntimeError(f"The test VM exited before {token.decode()!r} appeared.")
        else:
            time.sleep(0.25)
    raise TimeoutError(f"The test VM did not reach {token.decode()!r} within {timeout} seconds.")


def enter(process, text: str):
    process.stdin.write(text.encode() + b"\n")
    process.stdin.flush()


def verify_image(job: Path, image: dict) -> dict:
    require_commands("xorriso", "qemu-img", "qemu-system-x86_64")
    iso = Path(image["iso"])
    if sha256(iso) != image["sha256"]:
        raise ValueError("The installer ISO no longer matches its recorded checksum.")
    profile_file = Path(image["profile"])
    profile = json.loads(profile_file.read_text(encoding="utf-8"))
    kind = image["installer"]
    check_desktop = kind == "linuxmint" or any(
        item["name"] in DISPLAY_MANAGERS or item["name"].startswith("task-") and "desktop" in item["name"]
        for item in profile["packages"]
    )
    password = secrets.token_urlsafe(18)
    log_install = job / "install-console.log"
    log_boot = job / "boot-console.log"

    with tempfile.TemporaryDirectory(dir=job, prefix="vm-") as directory:
        work = Path(directory)
        disk = work / "clean.qcow2"
        subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), "32G"], check=True)
        script = check_script(profile, sha256(profile_file), check_desktop)
        args = installer_boot(iso, kind, work, script, password)
        print("Installing into a fresh virtual disk", flush=True)
        install_timeout = 7200 if kind == "linuxmint" else 3600
        with console(qemu(disk, kind) + args, log_install) as installer:
            if installer.wait(timeout=install_timeout):
                raise RuntimeError("QEMU failed during installation. Check install-console.log.")

        print("Booting from the installed disk and checking a fresh login", flush=True)
        with console(qemu(disk, kind) + ["-boot", "c"], log_boot) as installed:
            with log_boot.open("rb") as stream:
                wait_for_console(installed, stream, b" login:", 240)
                enter(installed, TEST_ACCOUNT)
                wait_for_console(installed, stream, b"Password:", 30)
                enter(installed, password)
                wait_for_console(installed, stream, (TEST_ACCOUNT + "@").encode(), 60)
                marker = secrets.token_hex(8)
                enter(installed, f"/bin/sh /var/tmp/profile-qa-check.sh && printf '\\n%s%s\\n' 'PROFILE_PASS_' '{marker}'")
                wait_for_console(installed, stream, ("PROFILE_PASS_" + marker).encode(), 120)

    result = {"passed": True, "installation": "fresh virtual disk", "boot": "installed disk without ISO",
              "login": "disposable serial-console account", "desktop": "display manager active" if check_desktop else "headless profile",
              "packages_verified": len(profile["packages"]), "files_verified": len(profile["files"]),
              "install_log": str(log_install), "boot_log": str(log_boot)}
    write_json(job / "verification.json", result)
    return result
