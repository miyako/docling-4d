"""Engine / ONNX Runtime build policy (no compiler needed)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_engine  # noqa: E402
import onnxruntime_intel  # noqa: E402

UPSTREAM = json.loads((ROOT / "upstream.json").read_text(encoding="utf-8"))


class EnginePolicyTests(unittest.TestCase):
    def test_pin_is_exact(self):
        pin = UPSTREAM["docling_rs"]
        self.assertEqual(pin["tag"], "v2.94.2")
        self.assertEqual(pin["version"], "2.94.2")
        self.assertRegex(pin["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(UPSTREAM["onnxruntime"]["statically_linked"]["version"], "1.31.0")
        self.assertEqual(UPSTREAM["onnxruntime"]["intel_macos"]["version"], "1.29.0")
        self.assertEqual(UPSTREAM["onnxruntime"]["intel_macos"]["commit"], "964c4ac6aef691a655564a22c19ed53b3dcb42dd")
        self.assertEqual(UPSTREAM["models"]["snapshot"], "models-v1-4bf6ab59c6bf")

    def test_features_default_plus_chunking_and_dynamic_runtime_only_on_intel(self):
        self.assertEqual(build_engine.features_for(UPSTREAM, "macos-arm64"), ["chunking"])
        self.assertEqual(build_engine.features_for(UPSTREAM, "windows-x64"), ["chunking"])
        self.assertEqual(build_engine.features_for(UPSTREAM, "macos-x64"), ["chunking", "ort-load-dynamic"])

    def test_gpu_and_optional_features_are_refused(self):
        for feature in ("directml", "cuda", "coreml", "pdfium", "serve", "web-browser"):
            upstream = json.loads(json.dumps(UPSTREAM))
            upstream["docling_rs"]["cargo_features"].append(feature)
            with self.subTest(feature=feature), self.assertRaisesRegex(ValueError, "forbidden"):
                build_engine.features_for(upstream, "macos-arm64")

    def test_version_line(self):
        features = build_engine.check_version_line(
            "docling-rs 2.94.2 (chunking, mcp, heif); ONNX Runtime 1.31", UPSTREAM, ["chunking"])
        self.assertEqual(features, ["chunking", "heif", "mcp"])
        for line in ("docling-rs 2.94.1 (chunking)", "docling-rs 2.94.2 (mcp, heif)", "something else"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                build_engine.check_version_line(line, UPSTREAM, ["chunking"])

    def test_non_native_target_is_refused(self):
        with patch.object(build_engine, "host_target", return_value="macos-arm64"):
            with self.assertRaisesRegex(ValueError, "native"):
                build_engine.build(ROOT, "macos-x64")
            with self.assertRaisesRegex(ValueError, "native"):
                build_engine.build(ROOT, "windows-x64")

    def test_verify_rejects_missing_stale_and_dev_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copy2(ROOT / "upstream.json", root / "upstream.json")
            with self.assertRaisesRegex(ValueError, "missing engine"):
                build_engine.verify(root, "macos-arm64")
            output = root / "build/macos-arm64/engine"
            output.mkdir(parents=True)
            engine = output / "docling-rs"
            engine.write_bytes(b"engine")
            manifest = {
                "target": "macos-arm64", "release_target": True,
                "upstream": {k: UPSTREAM["docling_rs"][k] for k in ("repository", "tag", "commit", "version")},
                "upstream_json_sha256": build_engine.sha256(root / "upstream.json"),
                "features": ["chunking"], "commit": None,
                "binary_sha256": build_engine.sha256(engine), "execution": "passed",
            }
            (output / "engine-manifest.json").write_text(json.dumps(manifest))
            self.assertEqual(build_engine.verify(root, "macos-arm64")["target"], "macos-arm64")
            engine.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "binary_sha256"):
                build_engine.verify(root, "macos-arm64")
            engine.write_bytes(b"engine")
            for key, value in (("release_target", False), ("execution", "not_run"), ("features", [])):
                (output / "engine-manifest.json").write_text(json.dumps(dict(manifest, **{key: value})))
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                    build_engine.verify(root, "macos-arm64")


class OnnxRuntimeIntelTests(unittest.TestCase):
    """The vendored Intel runtime: pinned files, byte-exact x86_64 slice, verify gate."""

    PIN = UPSTREAM["onnxruntime"]["intel_macos"]

    @staticmethod
    def fat(x86, arm=b"\xcf\xfa\xed\xfe" + b"A" * 60):
        import struct
        header = struct.pack(">II", 0xCAFEBABE, 2)
        offset_x86, offset_arm = 4096, 4096 + 4096
        header += struct.pack(">IIIII", 0x01000007, 3, offset_x86, len(x86), 12)
        header += struct.pack(">IIIII", 0x0100000C, 0, offset_arm, len(arm), 14)
        data = bytearray(offset_arm + len(arm))
        data[:len(header)] = header
        data[offset_x86:offset_x86 + len(x86)] = x86
        data[offset_arm:] = arm
        return bytes(data)

    def test_slice_extraction_is_byte_exact(self):
        x86 = b"\xcf\xfa\xed\xfe" + bytes(range(256)) * 3
        self.assertEqual(onnxruntime_intel.x86_64_slice(self.fat(x86)), x86)
        with self.assertRaisesRegex(ValueError, "universal"):
            onnxruntime_intel.x86_64_slice(x86)

    def fixture(self, root, files):
        upstream = json.loads((ROOT / "upstream.json").read_text())
        upstream["onnxruntime"]["intel_macos"]["files"] = {n: onnxruntime_intel.sha256_bytes(d) for n, d in files.items()}
        upstream["onnxruntime"]["intel_macos"]["x86_64_sha256"] = onnxruntime_intel.sha256_bytes(
            onnxruntime_intel.x86_64_slice(files["libonnxruntime.dylib"]))
        (root / "upstream.json").write_text(json.dumps(upstream))

    def test_fetch_checks_every_pinned_digest_and_verify_requires_macos_inspection(self):
        x86 = b"\xcf\xfa\xed\xfe" + b"x" * 100
        files = {"libonnxruntime.dylib": self.fat(x86), "LICENSE": b"MIT", "ThirdPartyNotices.txt": b"notices",
                 "BUILD_INFO.json": json.dumps({"version": "1.29.0", "source_revision": "a" * 40}).encode()}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, files)
            requested = []

            def fetcher(url):
                requested.append(url)
                return files[url.rsplit("/", 1)[1]]
            with patch("platform.system", return_value="Linux"):
                library, manifest = onnxruntime_intel.fetch(root, fetcher)
            self.assertTrue(all(url.startswith(
                f"https://raw.githubusercontent.com/miyako/onnx-genai/{self.PIN['commit']}/onnxruntime/1.29.0/")
                for url in requested))
            self.assertEqual(library.read_bytes(), x86)
            self.assertEqual(manifest["inspection"]["status"], "not_run")
            with self.assertRaisesRegex(ValueError, "inspection"):
                onnxruntime_intel.verify(root)
            path = root / "build/macos-x64/onnxruntime/onnxruntime-manifest.json"
            path.write_text(json.dumps(dict(manifest, inspection={"status": "passed"})))
            onnxruntime_intel.verify(root)
            path.write_text(json.dumps(dict(manifest, inspection={"status": "passed"}, commit_pin="0" * 40)))
            with self.assertRaisesRegex(ValueError, "commit_pin"):
                onnxruntime_intel.verify(root)
            path.write_text(json.dumps(dict(manifest, inspection={"status": "passed"})))
            (root / "build/macos-x64/onnxruntime/ThirdPartyNotices.txt").unlink()
            with self.assertRaisesRegex(ValueError, "notice"):
                onnxruntime_intel.verify(root)
            tampered = dict(files, LICENSE=b"changed")
            with self.assertRaisesRegex(ValueError, "LICENSE"):
                onnxruntime_intel.fetch(root, lambda url: tampered[url.rsplit("/", 1)[1]])

    def test_telemetry_requires_the_kill_switch(self):
        client = b"N9Microsoft12Applications6Events15TelemetrySystemE\0https://mobile.events.data.microsoft.com/OneCollector/1.0\0"
        with self.assertRaisesRegex(ValueError, "ORT_DISABLE_TELEMETRY"):
            onnxruntime_intel.telemetry(client)
        facts = onnxruntime_intel.telemetry(client + b"ORT_DISABLE_TELEMETRY\0http://ocsp.apple.com/ocsp03\0")
        self.assertTrue(facts["client_compiled"])
        self.assertEqual(facts["collector_urls"], ["https://mobile.events.data.microsoft.com/OneCollector/1.0"])
        self.assertIn("ORT_DISABLE_TELEMETRY=1", facts["disabled_by"])
        self.assertEqual(onnxruntime_intel.telemetry(b"plain"),
                         {"client_compiled": False, "collector_urls": [], "disabled_by": None})

    def test_dependency_allowlist(self):
        for allowed in ("/usr/lib/libc++.1.dylib", "/usr/lib/libSystem.B.dylib",
                        "/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation"):
            self.assertTrue(onnxruntime_intel.ALLOWED_DYLIBS.match(allowed), allowed)
        for allowed in ("/System/Library/Frameworks/CFNetwork.framework/Versions/A/CFNetwork",
                        "/System/Library/Frameworks/IOKit.framework/Versions/A/IOKit"):
            self.assertTrue(onnxruntime_intel.ALLOWED_DYLIBS.match(allowed), allowed)
        for foreign in ("/opt/homebrew/lib/libprotobuf.dylib", "@rpath/libdnnl.dylib",
                        "/System/Library/Frameworks/CoreML.framework/Versions/A/CoreML"):
            self.assertFalse(onnxruntime_intel.ALLOWED_DYLIBS.match(foreign), foreign)

if __name__ == "__main__":
    unittest.main()
