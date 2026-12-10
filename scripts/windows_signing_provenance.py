#!/usr/bin/env python3
"""Bind Windows signing outputs to verified native adapter and engine builds."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess

import build_engine
import build_provenance

TARGET = "windows-x64"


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
    parser.add_argument("stage", choices=("snapshot", "finalize"))
    parser.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args()
    try:
        (snapshot if args.stage == "snapshot" else finalize)(args.root)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Windows signing provenance failed: {error}\n")


if __name__ == "__main__":
    main()
