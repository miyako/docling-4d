"""Verify the native-to-signed Windows provenance boundary without credentials."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_engine
import build_provenance
import windows_signing_provenance as signing


def pe():
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3c, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, 0x8664)
    struct.pack_into("<H", data, 148, 240)
    struct.pack_into("<H", data, 152, 0x20b)
    struct.pack_into("<I", data, 152 + 108, 16)
    return bytes(data)


def signed_pe(data):
    result = bytearray(data)
    checksum, directory, _, _ = signing.pe_layout(result)
    padding = (-len(result)) % 8
    result.extend(b"\0" * padding)
    cert_offset = len(result)
    result.extend(b"certificate-data")
    struct.pack_into("<I", result, checksum, 1234)
    struct.pack_into("<II", result, directory, cert_offset, len(result) - cert_offset)
    return bytes(result)


class WindowsSigningProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("template.json", "package.json", "upstream.json"):
            shutil.copyfile(ROOT / name, self.root / name)
        (self.root / "cli").mkdir()
        self.native = self.root / "build/windows-x64"
        (self.native / "engine").mkdir(parents=True)
        self.adapter = self.native / "docling.exe"
        self.engine = self.native / "engine/docling-rs.exe"
        self.adapter.write_bytes(pe())
        self.engine.write_bytes(pe() + b"engine")
        build_provenance.record(self.root, signing.TARGET, self.adapter, True, "test")
        upstream = build_engine.load_upstream(self.root)
        manifest = {
            "target": signing.TARGET, "release_target": True,
            "upstream": {k: upstream["docling_rs"][k] for k in ("repository", "tag", "commit", "version")},
            "upstream_json_sha256": build_engine.sha256(self.root / "upstream.json"),
            "features": build_engine.features_for(upstream, signing.TARGET),
            "commit": None, "binary_sha256": build_engine.sha256(self.engine), "execution": "passed",
        }
        (self.engine.parent / "engine-manifest.json").write_text(json.dumps(manifest))

    def sign(self):
        for path in (self.adapter, self.engine):
            path.write_bytes(signed_pe(path.read_bytes()))

    def test_signed_binaries_preserve_native_identity_and_bind_both_hashes(self):
        originals = [build_provenance.sha256(path) for path in (self.adapter, self.engine)]
        signing.snapshot(self.root)
        self.sign()
        with patch.object(signing, "verify_signature") as verify:
            signing.finalize(self.root)
        self.assertEqual(verify.call_count, 2)
        for index, manifest in enumerate((build_provenance.verify(self.root, signing.TARGET, self.adapter),
                                          build_engine.verify(self.root, signing.TARGET))):
            self.assertEqual(manifest["execution"], "passed")
            self.assertEqual(manifest["windows_signing"]["unsigned_binary_sha256"], originals[index])
        self.engine.write_bytes(self.engine.read_bytes() + b"tampered")
        with self.assertRaisesRegex(ValueError, "binary_sha256"):
            build_engine.verify(self.root, signing.TARGET)

    def test_rejects_stale_native_artifacts_before_signing(self):
        self.adapter.write_bytes(pe() + b"tampered")
        with self.assertRaisesRegex(ValueError, "stale"):
            signing.snapshot(self.root)
        self.assertFalse((self.root / "build/windows-unsigned").exists())

    def test_requires_native_execution_and_an_appended_certificate(self):
        manifest_path = self.native / "build-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["execution"] = "not_run"
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "execution was not passed"):
            signing.snapshot(self.root)
        manifest["execution"] = "passed"
        manifest_path.write_text(json.dumps(manifest))
        signing.snapshot(self.root)
        with patch.object(signing, "verify_signature"), self.assertRaisesRegex(ValueError, "certificate layout"):
            signing.finalize(self.root)

    def test_rejects_changed_code_manifests_and_invalid_signatures(self):
        signing.snapshot(self.root)
        self.sign()
        original_signed = self.engine.read_bytes()
        self.engine.write_bytes(original_signed[:400] + b"X" + original_signed[401:])
        with patch.object(signing, "verify_signature"), self.assertRaisesRegex(ValueError, "changed executable"):
            signing.finalize(self.root)
        self.engine.write_bytes(original_signed)
        manifest = self.native / "build-manifest.json"
        before = manifest.read_bytes()
        manifest.write_bytes(before + b" ")
        with self.assertRaisesRegex(ValueError, "modified a native build manifest"):
            signing.finalize(self.root)
        manifest.write_bytes(before)
        with patch.object(signing, "verify_signature", side_effect=ValueError("invalid signature")):
            with self.assertRaisesRegex(ValueError, "invalid signature"):
                signing.finalize(self.root)
        self.assertEqual(manifest.read_bytes(), before)

    def test_signature_verifier_uses_powershell_7_and_fails_closed(self):
        with patch.object(signing.subprocess, "run") as run:
            signing.verify_signature(self.adapter)
        args, kwargs = run.call_args
        self.assertEqual(args[0][:4], ["pwsh", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn("Import-Module (Join-Path $PSHOME", args[0][4])
        self.assertIn("-ErrorAction Stop", args[0][4])
        self.assertIn("$s.Status -ne 'Valid'", args[0][4])
        self.assertEqual(kwargs["env"]["SIGNED_FILE"], str(self.adapter))
        self.assertTrue(kwargs["check"])
        self.assertEqual(kwargs["timeout"], 60)
        with patch.object(signing.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "pwsh")):
            with self.assertRaises(subprocess.CalledProcessError):
                signing.verify_signature(self.adapter)

    def test_second_signature_failure_leaves_both_manifests_unchanged(self):
        signing.snapshot(self.root)
        self.sign()
        manifests = [self.native / "build-manifest.json", self.native / "engine/engine-manifest.json"]
        before = [path.read_bytes() for path in manifests]
        with patch.object(signing, "verify_signature", side_effect=[None, subprocess.CalledProcessError(1, "pwsh")]):
            with self.assertRaises(subprocess.CalledProcessError):
                signing.finalize(self.root)
        self.assertEqual([path.read_bytes() for path in manifests], before)

    def test_central_evidence_binds_both_native_binaries_and_run(self):
        signing.snapshot(self.root)
        directory = self.root / "build/windows-central"
        environment = {
            "GITHUB_REPOSITORY": signing.REPOSITORY, "GITHUB_WORKFLOW_REF": next(iter(signing.CALLERS)),
            "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "a" * 40,
            "SIGNED_ARTIFACT_ID": "456", "SIGNED_ARTIFACT_DIGEST": "b" * 64,
            "UNSIGNED_ARTIFACT_ID": "789", "UNSIGNED_ARTIFACT_DIGEST": "c" * 64,
        }
        source = {
            "repository": signing.REPOSITORY, "repository_id": "1484596653", "owner_id": "1725068",
            "workflow_ref": next(iter(signing.CALLERS)), "service_workflow_ref": signing.SERVICE,
            "ref": "refs/heads/main", "event": "workflow_dispatch", "commit": "a" * 40,
            "run_id": "123", "run_attempt": "1", "artifact_id": "789", "artifact_sha256": "c" * 64,
            "policy_ref": "miyako/4d-windows-signing@refs/heads/main", "policy_sha": "d" * 40,
        }
        signature = {"valid": True, "timestamped": True, "subject": signing.SUBJECT,
                     "profile_eku": "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369",
                     "signer_root_sha256": signing.ROOT_HASH, "timestamp_root_sha256": signing.ROOT_HASH}
        items = []
        for name in signing.FILES:
            original = (self.native / name).read_bytes()
            signed = signed_pe(original)
            for kind, data in (("original", original), ("signed", signed)):
                target = directory / kind / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            items.append({"path": name, "original_sha256": build_provenance.sha256(directory / "original" / name),
                          "signed_sha256": build_provenance.sha256(directory / "signed" / name),
                          "signature": dict(signature)})
        evidence = {"schema_version": 1, "source": source, "files": items}
        evidence_path = directory / "evidence.json"
        evidence_path.write_text(json.dumps(evidence))
        run = {"id": 123, "run_attempt": 1, "event": "workflow_dispatch",
               "path": ".github/workflows/ci.yml", "head_branch": "main",
               "head_sha": "a" * 40, "repository": {"id": 1484596653}}
        artifact = {"id": 456, "expired": False, "name": "windows-signed-123-1",
                    "digest": "sha256:" + "b" * 64,
                    "workflow_run": {"id": 123, "head_sha": "a" * 40, "repository_id": 1484596653}}
        with patch.dict(os.environ, environment), patch.object(signing, "api_json", side_effect=[run, artifact]):
            signing.central(self.root)
        self.assertEqual(self.engine.read_bytes(), (directory / "signed/engine/docling-rs.exe").read_bytes())
        release_caller = signing.REPOSITORY + "/.github/workflows/build.yml@refs/heads/main"
        environment["GITHUB_WORKFLOW_REF"] = release_caller
        evidence["source"]["workflow_ref"] = release_caller
        run["path"] = ".github/workflows/build.yml"
        evidence_path.write_text(json.dumps(evidence))
        with patch.dict(os.environ, environment), patch.object(signing, "api_json", side_effect=[run, artifact]):
            signing.central(self.root)
        with patch.object(signing, "verify_signature"):
            signing.finalize(self.root)
        for mutation in ("wrong-claim", "wrong-signature", "changed-original"):
            altered = json.loads(json.dumps(evidence))
            if mutation == "wrong-claim":
                altered["source"]["run_attempt"] = "2"
            elif mutation == "wrong-signature":
                altered["files"][1]["signature"]["timestamped"] = False
            else:
                altered["files"][1]["original_sha256"] = "e" * 64
            evidence_path.write_text(json.dumps(altered))
            with self.subTest(mutation=mutation), patch.dict(os.environ, environment), \
                    patch.object(signing, "api_json", side_effect=[run, artifact]), self.assertRaises(ValueError):
                signing.central(self.root)

    @unittest.skipUnless(os.name == "nt", "requires Windows Authenticode")
    def test_real_authenticode_with_inherited_windows_powershell_module_path(self):
        system_root = Path(os.environ["SystemRoot"])
        windows_powershell = system_root / "System32/WindowsPowerShell/v1.0"
        with patch.dict(os.environ, {"PSModulePath": str(windows_powershell / "Modules")}):
            signing.verify_signature(windows_powershell / "powershell.exe")
            with self.assertRaises(subprocess.CalledProcessError):
                signing.verify_signature(self.adapter)


if __name__ == "__main__":
    unittest.main()
