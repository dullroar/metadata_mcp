"""Shared storage policy conformance tests. Use synthetic devices and local scratch."""
import errno
import os
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import mcp_fs_policy as fs


class StoragePolicy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.child = self.root / "child"
        self.child.mkdir()

    def test_only_verified_profile_prefix_expands(self):
        from mcp_windows import profile_path
        def short_name(path, buf, size):
            buf.value = "C:/Users/PROFIL~1"
            return len(buf.value)
        with patch.dict(os.environ, USERPROFILE="C:/Users/Profile Name"), \
                patch("mcp_windows.c.windll", create=True) as dll:
            dll.kernel32.GetShortPathNameW.side_effect = short_name
            path = PureWindowsPath("C:/Users/PROFIL~1/CHILD~1")
            self.assertEqual(profile_path(path), PureWindowsPath("C:/Users/Profile Name/CHILD~1"))
            other = PureWindowsPath("C:/Users/OTHER~1/x")
            self.assertEqual(profile_path(other), other)

    def test_scoped_paths(self):
        with fs.scope(input_root=str(self.child), output_root=str(self.root)):
            self.assertEqual(fs.locate("x", roots=[self.root]), (self.child, Path("x")))
            self.assertEqual(fs.locate("x", output=True, roots=[self.root])[0], self.root)
            for name in (self.root / "sibling", "../sibling", "//host/share", "x:stream"):
                with self.assertRaises(fs.Denied):
                    fs.locate(name, roots=[self.root])
        self.assertEqual(fs.locate("x", roots=[self.root])[0], self.root)
        with self.assertRaises(fs.Denied):
            fs.locate(self.root / "sibling", roots=[self.child])

    def test_hidden_protected_and_glob(self):
        with self.assertRaisesRegex(fs.Denied, "hidden"):
            fs.locate(".report", roots=[self.root], glob=True)
        with fs.scope(include_hidden=True):
            fs.locate(".report", roots=[self.root])
            for name in [".ssh/key", ".env.dev", ".codex/auth.json", ".aws/credentials",
                         "Microsoft/Protect/key", "Google/Chrome/User Data/Login Data"]:
                with self.assertRaisesRegex(fs.Denied, "protected_path"):
                    fs.locate(name, roots=[self.root])

    def test_cloud_and_windows_flags(self):
        native = PureWindowsPath("E:/photo")
        ctx = dict(fs._FIELDS)
        cloud = [(0x400, 0x9000301a, 0)]
        fs._attributes(cloud, native, ctx, False, False)
        for flag, tag, reason in [(0x400, 0xa0000003, "link"), (2, 0, "hidden"),
                                  (4, 0, "system"), (0x400, 0x1234, "link")]:
            with self.assertRaisesRegex(fs.Denied, reason):
                fs._attributes([(flag, tag, 0)], native, ctx, False, False)
        offline = [(0x401400, 0x9000001a, 512)]
        with self.assertRaisesRegex(fs.Denied, "hydration_required"):
            fs._attributes(offline, native, ctx, False, False)
        ctx["allow_hydration"] = True
        fs._attributes(offline, native, ctx, False, False)
        with self.assertRaisesRegex(fs.Denied, "hydration_required"):
            fs._attributes(offline, native, ctx, False, True)
        with self.assertRaisesRegex(fs.Denied, "hydration_limit"):
            fs._attributes([(0x1000, 0, 2**30)], native, ctx, False, False)

    def test_hotplug_and_mapped_drive(self):
        mounts = {
            Path("/mnt/e"): ("9p", "0:1", "/", "E:\\", "aname=drvfs"),
            Path("/mnt/z"): ("9p", "0:2", "/", "Z:\\", "aname=drvfs"),
            Path("/media/network"): ("cifs", "0:3", "/", "//host/share", ""),
            Path("/media/fixed"): ("ext4", "8:1", "/", "/dev/sda1", ""),
            Path("/run/media/usb"): ("exfat", "8:2", "/", "/dev/sdb1", ""),
        }
        with patch.object(fs, "_removable", side_effect=lambda dev: dev == "8:2"):
            self.assertEqual(list(fs._external(mounts, {"E": "usb"})),
                             [Path("/mnt/e"), Path("/run/media/usb")])
            mounts.pop(Path("/run/media/usb"))
            self.assertEqual(list(fs._external(mounts, {})), [])

    @unittest.skipIf(os.name == "nt", "Linux mount policy")
    def test_nested_mount_and_link(self):
        mounts = fs._mounts()
        mounts[self.child] = ("nfs", "0:4", "/", "host:/private", "")
        with patch.object(fs, "_mounts", return_value=mounts), self.assertRaises(fs.Denied):
            fs.locate("child/item", roots=[self.root])
        (self.child / "escape").symlink_to(self.root)
        with self.assertRaises(fs.Denied):
            fs.locate("escape/item", roots=[self.child])
        with patch.dict(os.environ, TEMP="/", TMP="/usr/bin"):
            self.assertFalse({"/", "/usr/bin"} & set(fs.list_roots()["input_roots"]))

    def test_no_replace_without_hard_links(self):
        stage, dest = self.root / "stage", self.root / "dest"
        stage.write_bytes(b"first")
        with patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "unsupported")):
            fs.publish(stage, dest)
            stage.write_bytes(b"second")
            with self.assertRaises(FileExistsError):
                fs.publish(stage, dest)
        self.assertEqual(dest.read_bytes(), b"first")
