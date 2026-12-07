import io
import json
import tarfile
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from linux_desktop_mcp.os_profile import copy_profile


class ProfileArchiveTests(unittest.TestCase):
    def archive(self, root, payload, extras=None):
        destination = "etc/gtk-3.0/settings.ini"
        manifest = {
            "schema": 1,
            "name": "test-system",
            "source": {"id": "debian", "version": "13", "architecture": "amd64"},
            "packages": [{"name": "hello", "version": "2.10"}],
            "files": [{"path": destination, "mode": 0o644, "sha256": sha256(payload).hexdigest()}],
        }
        archive_path = root / "profile.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            files = {"profile.json": json.dumps(manifest).encode(), "root/" + destination: payload, **(extras or {})}
            for path, data in files.items():
                member = tarfile.TarInfo(path)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        return archive_path

    def test_build_copies_manifest_files_and_regenerates_installer(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.archive(root, b"[Settings]\n", {
                "root/usr/local/share/unlisted": b"unlisted payload",
                "apply.sh": b"untrusted archive script",
                "packages.txt": b"extra-package\n",
            })
            output = root / "staged"
            copy_profile(source, output)
            self.assertEqual((output / "root/etc/gtk-3.0/settings.ini").read_bytes(), b"[Settings]\n")
            self.assertFalse((output / "root/usr/local/share/unlisted").exists())
            self.assertIn(b"apt_from_network", (output / "apply.sh").read_bytes())
            self.assertEqual((output / "packages.txt").read_bytes(), b"hello\n")

    def test_archive_cannot_include_parent_paths_or_workshop_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for path in ("root/usr/local/share/../../../../outside", "root/usr/local/bin/mint_mcp.py"):
                with self.subTest(path=path):
                    source = self.archive(root, b"[Settings]\n", {path: b"blocked"})
                    with self.assertRaises(ValueError):
                        copy_profile(source, root / "staged")

    def test_rejects_workshop_content_even_if_hash_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.archive(root, b"autologin-user=mintdev\n")
            with self.assertRaises(ValueError):
                copy_profile(source, root / "staged")


if __name__ == "__main__":
    unittest.main()
