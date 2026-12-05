"""Docling resource assembly/packaging gate (no native tools needed)."""

import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import docling_assets  # noqa: E402


def universal(archs=(0x01000007, 0x0100000C)):
    header = b"\xca\xfe\xba\xbe" + struct.pack(">I", len(archs))
    for cpu in archs:
        header += struct.pack(">IIIII", cpu, 0, 4096, 32, 12)
    return header + b"\0" * 64


class DoclingAssetsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.component = Path(self.temporary.name) / "docling-4d"
        resources = self.component / "Resources"
        (resources / "bin/macOS").mkdir(parents=True)
        (resources / "bin/Windows").mkdir(parents=True)
        (resources / "models").mkdir()
        (resources / "licenses").mkdir()
        (resources / "bin/macOS/docling-rs").write_bytes(universal())
        (resources / "bin/macOS/libonnxruntime.dylib").write_bytes(b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x01000007))
        pe = bytearray(512)
        pe[:2] = b"MZ"
        struct.pack_into("<I", pe, 0x3C, 128)
        pe[128:132] = b"PE\0\0"
        struct.pack_into("<H", pe, 132, 0x8664)
        (resources / "bin/Windows/docling-rs.exe").write_bytes(bytes(pe))
        for name in docling_assets.REQUIRED_NOTICES:
            (resources / "licenses" / name).write_text("notice")
        self.resources = resources
        patcher = patch.object(docling_assets.models, "verify", return_value={"status": "passed"})
        self.verify = patcher.start()
        self.addCleanup(patcher.stop)

    def test_complete_resources_pass(self):
        self.assertTrue(docling_assets.validate(ROOT, self.component))
        self.verify.assert_called_once_with(self.resources / "models")

    def test_thin_or_wrong_engine_fails(self):
        (self.resources / "bin/macOS/docling-rs").write_bytes(universal((0x0100000C,)))
        with self.assertRaisesRegex(ValueError, "x86_64 and arm64"):
            docling_assets.validate(ROOT, self.component)

    def test_runtime_must_be_x86_64(self):
        (self.resources / "bin/macOS/libonnxruntime.dylib").write_bytes(b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C))
        with self.assertRaisesRegex(ValueError, "x86_64"):
            docling_assets.validate(ROOT, self.component)

    def test_missing_pieces_fail(self):
        for relative in ("bin/Windows/docling-rs.exe", "bin/macOS/libonnxruntime.dylib",
                         "licenses/onnxruntime-ThirdPartyNotices.txt", "licenses/THIRD-PARTY-RUST.md"):
            with self.subTest(relative=relative):
                backup = (self.resources / relative).read_bytes()
                (self.resources / relative).unlink()
                with self.assertRaises(ValueError):
                    docling_assets.validate(ROOT, self.component)
                (self.resources / relative).write_bytes(backup)

    def test_model_verification_failure_propagates(self):
        self.verify.side_effect = ValueError("model bundle does not match")
        with self.assertRaisesRegex(ValueError, "model bundle"):
            docling_assets.validate(ROOT, self.component)

    def test_symlinked_component_rejected(self):
        link_root = Path(self.temporary.name) / "link.4dbase"
        link_root.symlink_to(self.component, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            docling_assets.validate(ROOT, link_root)


if __name__ == "__main__":
    unittest.main()
