#!/usr/bin/env python3
"""Bind Windows signing outputs to verified native adapter and engine builds."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import urllib.request

import build_engine
import build_provenance

TARGET = "windows-x64"
REPOSITORY = "miyako/docling-4d"
CALLERS = {
    REPOSITORY + "/.github/workflows/ci.yml@refs/heads/main": ".github/workflows/ci.yml",
    REPOSITORY + "/.github/workflows/build.yml@refs/heads/main": ".github/workflows/build.yml",
}
SERVICE = ("miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
           "@64b109de5473650452815bffe045dc2006abfaf4")
FILES = ("docling.exe", "engine/docling-rs.exe")
ROOT_HASH = "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
SUBJECT = ("CN=\u682a\u5f0f\u4f1a\u793e\u30d5\u30a9\u30fc\u30c7\u30a3\u30fc\u30fb\u30b8\u30e3\u30d1\u30f3, "
           "O=\u682a\u5f0f\u4f1a\u793e\u30d5\u30a9\u30fc\u30c7\u30a3\u30fc\u30fb\u30b8\u30e3\u30d1\u30f3, "
           "L=\u6e0b\u8c37\u533a, S=Tokyo-to, C=JP")


def digest(value):
    match = re.fullmatch(r"(?:sha256:)?([a-fA-F0-9]{64})", str(value or ""))
    if not match:
        raise ValueError("invalid signing artifact digest")
    return match.group(1).lower()


def api_json(endpoint):
    request = urllib.request.Request(
        os.environ["GITHUB_API_URL"].rstrip("/") + endpoint,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def central(root):
    root = Path(root).resolve()
    directory = root / "build/windows-central"
    backup = root / "build/windows-unsigned"
    native = root / "build" / TARGET
    expected_files = {"evidence.json"} | {
        prefix + "/" + name for prefix in ("original", "signed") for name in FILES}
    if not directory.is_dir() or any(p.is_symlink() for p in (directory, *directory.rglob("*"))):
        raise ValueError("central artifact must contain regular files without symlinks")
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
    if actual != expected_files:
        raise ValueError("central artifact has an unexpected file layout")
    env = os.environ
    caller = env["GITHUB_WORKFLOW_REF"]
    if (env["GITHUB_REPOSITORY"] != REPOSITORY or caller not in CALLERS
            or env["GITHUB_REF"] != "refs/heads/main" or env["GITHUB_EVENT_NAME"] != "workflow_dispatch"):
        raise ValueError("unexpected central signing caller")
    run_id, attempt, sha = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"], env["GITHUB_SHA"]
    signed_id = env["SIGNED_ARTIFACT_ID"]
    if not all(re.fullmatch(r"[1-9][0-9]*", value) for value in (run_id, attempt, signed_id, env["UNSIGNED_ARTIFACT_ID"])):
        raise ValueError("invalid signing run or artifact ID")
    run = api_json(f"/repos/{REPOSITORY}/actions/runs/{run_id}")
    artifact = api_json(f"/repos/{REPOSITORY}/actions/artifacts/{signed_id}")
    run_meta = artifact.get("workflow_run") or {}
    if (str(run.get("id")) != run_id or str(run.get("run_attempt")) != attempt
            or run.get("event") != "workflow_dispatch" or run.get("path") != CALLERS[caller]
            or run.get("head_branch") != "main" or run.get("head_sha") != sha
            or str((run.get("repository") or {}).get("id")) != "1484596653"
            or str(artifact.get("id")) != signed_id or artifact.get("expired")
            or artifact.get("name") != f"windows-signed-{run_id}-{attempt}"
            or digest(artifact.get("digest")) != digest(env["SIGNED_ARTIFACT_DIGEST"])
            or str(run_meta.get("id")) != run_id or run_meta.get("head_sha") != sha
            or str(run_meta.get("repository_id")) != "1484596653"):
        raise ValueError("signed artifact metadata does not match this run")
    evidence = json.loads((directory / "evidence.json").read_text(encoding="utf-8"))
    source = evidence.get("source", {})
    expected = {"repository": REPOSITORY, "repository_id": "1484596653", "owner_id": "1725068",
                "workflow_ref": caller, "service_workflow_ref": SERVICE, "ref": "refs/heads/main",
                "event": "workflow_dispatch", "commit": sha, "run_id": run_id, "run_attempt": attempt,
                "artifact_id": env["UNSIGNED_ARTIFACT_ID"],
                "policy_ref": "miyako/4d-windows-signing@refs/heads/main"}
    if (evidence.get("schema_version") != 1 or not isinstance(source, dict)
            or any(str(source.get(key)) != value for key, value in expected.items())
            or not re.fullmatch(r"[0-9a-f]{40}", str(source.get("policy_sha", "")))
            or digest(source.get("artifact_sha256")) != digest(env["UNSIGNED_ARTIFACT_DIGEST"])):
        raise ValueError("central signing evidence does not match this run")
    items = evidence.get("files")
    if not isinstance(items, list) or len(items) != len(FILES) or any(not isinstance(item, dict) for item in items):
        raise ValueError("central signing evidence has an invalid file set")
    by_path = {item.get("path"): item for item in items}
    if set(by_path) != set(FILES):
        raise ValueError("central signing evidence has an unexpected file set")
    for name in FILES:
        item = by_path[name]
        signature = item.get("signature")
        original, signed = directory / "original" / name, directory / "signed" / name
        if (not isinstance(signature, dict) or build_provenance.sha256(original) != build_provenance.sha256(backup / name)
                or digest(item.get("original_sha256")) != build_provenance.sha256(original)
                or digest(item.get("signed_sha256")) != build_provenance.sha256(signed)
                or signature.get("valid") is not True or signature.get("timestamped") is not True
                or signature.get("subject") != SUBJECT
                or signature.get("profile_eku") != "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369"
                or str(signature.get("signer_root_sha256", "")).lower() != ROOT_HASH
                or str(signature.get("timestamp_root_sha256", "")).lower() != ROOT_HASH):
            raise ValueError("central signing evidence or binary does not match: " + name)
        compare_signed(backup / name, signed)
    for name in FILES:
        shutil.copyfile(directory / "signed" / name, native / name)
    shutil.copyfile(directory / "evidence.json", native / "windows-signing-evidence.json")


def paths(root, directory):
    config = json.loads((root / "template.json").read_text(encoding="utf-8"))
    upstream = build_engine.load_upstream(root)
    return ((directory / (config["cli"] + ".exe"), directory / "build-manifest.json"),
            (directory / "engine" / (upstream["docling_rs"]["executable"] + ".exe"),
             directory / "engine" / "engine-manifest.json"))


def snapshot(root):
    root = Path(root).resolve()
    native = root / "build" / TARGET
    backup = root / "build/windows-unsigned"
    adapter, engine = paths(root, native)
    status = build_provenance.verify(root, TARGET, adapter[0])
    if status.get("execution") != "passed":
        raise ValueError("Windows adapter native execution was not passed")
    build_engine.verify(root, TARGET)
    if backup.exists() or backup.is_symlink():
        raise ValueError("unsigned Windows snapshot already exists")
    for executable, manifest in (adapter, engine):
        if any(path.is_symlink() for path in (executable, manifest, *executable.parents)):
            raise ValueError("Windows signing inputs must not traverse symlinks")
    backup.mkdir()
    for executable, manifest in (adapter, engine):
        for source in (executable, manifest):
            destination = backup / source.relative_to(native)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)


def pe_layout(data):
    def need(condition):
        if not condition:
            raise ValueError("invalid or unsupported Windows PE image")

    need(len(data) >= 64 and data[:2] == b"MZ")
    offset = struct.unpack_from("<I", data, 0x3c)[0]
    need(offset >= 64 and offset + 24 <= len(data) and data[offset:offset + 4] == b"PE\0\0")
    need(struct.unpack_from("<H", data, offset + 4)[0] == 0x8664)
    optional_size = struct.unpack_from("<H", data, offset + 20)[0]
    optional = offset + 24
    need(optional_size >= 152 and optional + optional_size <= len(data))
    need(struct.unpack_from("<H", data, optional)[0] == 0x20b)
    need(struct.unpack_from("<I", data, optional + 108)[0] >= 5)
    checksum, certificate = optional + 64, optional + 112 + 8 * 4
    cert_offset, cert_size = struct.unpack_from("<II", data, certificate)
    return checksum, certificate, cert_offset, cert_size


def compare_signed(unsigned, signed):
    original, result = unsigned.read_bytes(), signed.read_bytes()
    checksum, directory, old_offset, old_size = pe_layout(original)
    new_checksum, new_directory, cert_offset, cert_size = pe_layout(result)
    if (old_offset or old_size or (checksum, directory) != (new_checksum, new_directory)
            or cert_offset < len(original) or cert_offset > len(original) + 7
            or cert_offset % 8 or cert_size < 8 or cert_offset + cert_size != len(result)
            or any(result[len(original):cert_offset])):
        raise ValueError("unexpected Windows signing certificate layout")
    before, after = bytearray(original), bytearray(result[:len(original)])
    for start, size in ((checksum, 4), (directory, 8)):
        before[start:start + size] = after[start:start + size] = b"\0" * size
    if before != after:
        raise ValueError("Windows signing changed executable content outside signature fields")


def verify_signature(path):
    env = dict(os.environ, SIGNED_FILE=str(path))
    subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference = 'Stop'; "
         "Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security/Microsoft.PowerShell.Security.psd1') -ErrorAction Stop; "
         "$s = Get-AuthenticodeSignature -LiteralPath $env:SIGNED_FILE -ErrorAction Stop; "
         "if ($s.Status -ne 'Valid') { throw ('Invalid Authenticode signature: ' + $s.Status) }"],
        env=env, check=True, timeout=60)


def finalize(root):
    root = Path(root).resolve()
    native = root / "build" / TARGET
    backup = root / "build/windows-unsigned"
    originals, signed = paths(root, backup), paths(root, native)
    adapter, engine = originals
    for pair in (*originals, *signed):
        for path in pair:
            if not path.is_file() or any(part.is_symlink() for part in (path, *path.parents)):
                raise ValueError("Windows signing files must be regular files without symlinks")
    status = build_provenance.verify(root, TARGET, adapter[0])
    if status.get("execution") != "passed":
        raise ValueError("Windows adapter native execution was not passed")
    build_engine.verify(root, TARGET, engine[0])
    updates = []
    for (original, original_manifest), (output, output_manifest) in zip(originals, signed):
        if original_manifest.read_bytes() != output_manifest.read_bytes():
            raise ValueError("Windows signing modified a native build manifest")
        compare_signed(original, output)
        verify_signature(output)
        manifest = json.loads(original_manifest.read_text(encoding="utf-8"))
        manifest["windows_signing"] = {
            "unsigned_binary_sha256": manifest["binary_sha256"],
            "signature": "authenticode-valid",
        }
        manifest["binary_sha256"] = build_provenance.sha256(output)
        updates.append((output_manifest, manifest))
    for manifest_path, manifest in updates:
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    build_provenance.verify(root, TARGET, signed[0][0])
    build_engine.verify(root, TARGET)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("snapshot", "central", "finalize"))
    parser.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args()
    try:
        {"snapshot": snapshot, "central": central, "finalize": finalize}[args.stage](args.root)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Windows signing provenance failed: {error}\n")


if __name__ == "__main__":
    main()
