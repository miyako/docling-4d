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
import build_onnxruntime  # noqa: E402

UPSTREAM = json.loads((ROOT / "upstream.json").read_text(encoding="utf-8"))


class EnginePolicyTests(unittest.TestCase):
    def test_pin_is_exact(self):
        pin = UPSTREAM["docling_rs"]
        self.assertEqual(pin["tag"], "v2.94.2")
        self.assertEqual(pin["version"], "2.94.2")
        self.assertRegex(pin["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(UPSTREAM["onnxruntime"]["version"], "1.31.0")
        self.assertEqual(UPSTREAM["onnxruntime"]["commit"], "402979ac1bef89dcd55add41eaa7277c407599eb")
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


class OnnxRuntimePolicyTests(unittest.TestCase):
    def test_build_command_is_cpu_only_x86_64(self):
        command = build_onnxruntime.build_command(Path("/src"), "13.4", 8, True)
        self.assertIn("--build_shared_lib", command)
        self.assertIn("--no_telemetry", command)
        self.assertEqual(command[command.index("--osx_arch") + 1], "x86_64")
        self.assertEqual(command[command.index("--apple_deploy_target") + 1], "13.4")
        for define in ("CMAKE_OSX_ARCHITECTURES=x86_64", "onnxruntime_USE_COREML=OFF",
                       "onnxruntime_USE_XNNPACK=OFF", "onnxruntime_BUILD_UNIT_TESTS=OFF"):
            self.assertIn(define, command)
        self.assertFalse([part for part in command if part.startswith("--use_")])
        self.assertNotIn("--no_telemetry", build_onnxruntime.build_command(Path("/src"), "13.4", 8, False))

    def test_only_native_intel_macos_builds(self):
        with patch("platform.system", return_value="Darwin"), patch("platform.machine", return_value="arm64"):
            with self.assertRaisesRegex(ValueError, "native Intel"):
                build_onnxruntime.require_native_intel_mac()
        with patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="x86_64"):
            with self.assertRaisesRegex(ValueError, "native Intel"):
                build_onnxruntime.require_native_intel_mac()

    def test_dependency_allowlist(self):
        for allowed in ("/usr/lib/libc++.1.dylib", "/usr/lib/libSystem.B.dylib",
                        "/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation"):
            self.assertTrue(build_onnxruntime.ALLOWED_DYLIBS.match(allowed), allowed)
        for foreign in ("/opt/homebrew/lib/libprotobuf.dylib", "@rpath/libdnnl.dylib",
                        "/System/Library/Frameworks/CoreML.framework/Versions/A/CoreML"):
            self.assertFalse(build_onnxruntime.ALLOWED_DYLIBS.match(foreign), foreign)

    def test_verify_binds_pin_and_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copy2(ROOT / "upstream.json", root / "upstream.json")
            output = root / "build/macos-x64/onnxruntime"
            output.mkdir(parents=True)
            library = output / "libonnxruntime.dylib"
            library.write_bytes(b"dylib")
            for notice in ("LICENSE", "ThirdPartyNotices.txt"):
                (output / notice).write_text("notice")
            pin = UPSTREAM["onnxruntime"]
            manifest = {"target": "macos-x64", "version": pin["version"], "tag": pin["tag"],
                        "source_commit": pin["commit"], "execution_provider": "cpu",
                        "sha256": build_onnxruntime.sha256(library),
                        "notices": ["LICENSE", "ThirdPartyNotices.txt"]}
            (output / "onnxruntime-manifest.json").write_text(json.dumps(manifest))
            build_onnxruntime.verify(root)
            (output / "onnxruntime-manifest.json").write_text(json.dumps(dict(manifest, source_commit="0" * 40)))
            with self.assertRaisesRegex(ValueError, "source_commit"):
                build_onnxruntime.verify(root)
            (output / "onnxruntime-manifest.json").write_text(json.dumps(manifest))
            (output / "ThirdPartyNotices.txt").unlink()
            with self.assertRaisesRegex(ValueError, "notice"):
                build_onnxruntime.verify(root)


class OnnxRuntimeSourceArchiveTests(unittest.TestCase):
    """The pinned commit is fetched as a GitHub archive whose embedded id is checked."""

    def archive(self, commit, version="1.31.0"):
        import io
        import tarfile
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT,
                          pax_headers={"comment": commit}) as tar:
            prefix = f"onnxruntime-{UPSTREAM['onnxruntime']['commit']}/"
            for name, data in ((prefix + "VERSION_NUMBER", version.encode() + b"\n"),
                               (prefix + "tools/ci_build/build_args.py", b"'--no_telemetry'\n")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        buffer.seek(0)
        return buffer

    def test_matching_archive_is_extracted_and_recorded(self):
        pin = UPSTREAM["onnxruntime"]
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "src"
            with patch("urllib.request.urlopen", return_value=self.archive(pin["commit"])) as opened:
                record = build_onnxruntime.checkout(source, pin)
            self.assertEqual(opened.call_args[0][0], f"{pin['repository']}/archive/{pin['commit']}.tar.gz")
            self.assertEqual(record["commit"], pin["commit"])
            self.assertEqual(record["kind"], "archive")
            self.assertEqual((source / "VERSION_NUMBER").read_text().strip(), "1.31.0")
            self.assertTrue((source / "tools/ci_build/build_args.py").is_file())
            # A second run reuses the verified tree without downloading.
            with patch("urllib.request.urlopen", side_effect=AssertionError("no download")):
                self.assertEqual(build_onnxruntime.checkout(source, pin)["commit"], pin["commit"])

    def test_wrong_embedded_commit_or_version_is_refused(self):
        pin = UPSTREAM["onnxruntime"]
        with tempfile.TemporaryDirectory() as temp:
            with patch("urllib.request.urlopen", return_value=self.archive("f" * 40)):
                with self.assertRaisesRegex(ValueError, "archive commit"):
                    build_onnxruntime.checkout(Path(temp) / "a", pin)
            with patch("urllib.request.urlopen", return_value=self.archive(pin["commit"], "1.30.0")):
                with self.assertRaisesRegex(ValueError, "VERSION_NUMBER"):
                    build_onnxruntime.checkout(Path(temp) / "b", pin)


if __name__ == "__main__":
    unittest.main()
