"""Docling-specific component resources: engine, Intel ONNX Runtime, models, notices.

Called by `ci_config.py assemble` after the template's adapter assembly, and by
`package_component.py` before packaging, when `upstream.json` is present.

Assembled layout (component/<name>/Resources/):
  bin/macOS/docling-rs              universal engine (lipo of both native slices)
  bin/macOS/libonnxruntime.dylib    vendored CPU ONNX Runtime 1.29.0 (x86_64 slice)
  bin/Windows/docling-rs.exe        Windows x64 engine
  models/                           pinned model snapshot, verified against
                                    cli/models-manifest.json (no .models/ level)
  licenses/                         adapter/engine/runtime notices

Inputs (all produced from the same revision and checked here):
  build/<target>/engine/            build_engine.py output + engine-manifest.json
  build/macos-x64/onnxruntime/      onnxruntime_intel.py output + manifest
  build/models/                     models.py fetch output
"""
import json
from pathlib import Path
import shutil
import struct
import subprocess

import build_engine
import onnxruntime_intel
import models

ENGINE = "docling-rs"
RUNTIME = "libonnxruntime.dylib"
REQUIRED_NOTICES = ("THIRD-PARTY-RUST.md", "docling.rs-LICENSE.txt", "README.md")
# Assembled from the Intel runtime directory under versioned names.
INTEL_NOTICES = {"LICENSE": "LICENSE.txt", "ThirdPartyNotices.txt": "ThirdPartyNotices.txt",
                 "onnxruntime-manifest.json": "build.json"}
# Earlier unversioned names; removed so a reassembled tree carries no stale notice.
STALE_NOTICES = ("onnxruntime-LICENSE.txt", "onnxruntime-ThirdPartyNotices.txt", "onnxruntime-build.json")


def onnxruntime_notices(root):
    """Notice file names, with their pinned SHA-256 where committed, for both ONNX Runtime builds."""
    pins = json.loads((Path(root) / "upstream.json").read_text(encoding="utf-8"))["onnxruntime"]
    intel = pins["intel_macos"]["version"]
    names = {f"onnxruntime-{intel}-{suffix}": None for suffix in INTEL_NOTICES.values()}
    for name, entry in pins["statically_linked"]["notices"]["files"].items():
        names[name] = entry["sha256"]
    return intel, names


def _no_symlinks(path):
    if any(part.is_symlink() for part in [path, *path.parents]):
        raise ValueError("Docling resource paths must not traverse symlinks: " + str(path))


def assemble(root, resources):
    """Assemble the engine/runtime/models/notices into `resources` (component Resources/)."""
    root, resources = Path(root), Path(resources)
    upstream = json.loads((root / "upstream.json").read_text(encoding="utf-8"))
    _no_symlinks(resources)
    for target in build_engine.RELEASE_TARGETS:
        build_engine.verify(root, target)
    onnxruntime_intel.verify(root)
    intel = root / "build/macos-x64/engine" / ENGINE
    arm = root / "build/macos-arm64/engine" / ENGINE
    windows = root / "build/windows-x64/engine" / (ENGINE + ".exe")
    mac_engine = resources / "bin/macOS" / ENGINE
    mac_engine.parent.mkdir(parents=True, exist_ok=True)
    (resources / "bin/Windows").mkdir(parents=True, exist_ok=True)
    subprocess.run(["lipo", "-create", str(intel), str(arm), "-output", str(mac_engine)], check=True)
    for arch in ("x86_64", "arm64"):
        subprocess.run(["lipo", str(mac_engine), "-verify_arch", arch], check=True)
    mac_engine.chmod(0o755)
    shutil.copyfile(windows, resources / "bin/Windows" / (ENGINE + ".exe"))
    (resources / "bin/Windows" / (ENGINE + ".exe")).chmod(0o755)
    runtime_dir = root / "build/macos-x64/onnxruntime"
    shutil.copyfile(runtime_dir / RUNTIME, resources / "bin/macOS" / RUNTIME)
    (resources / "bin/macOS" / RUNTIME).chmod(0o755)

    source = root / "build/models"
    models.verify(source)
    destination = resources / "models"
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, symlinks=False)
    models.verify(destination)

    licenses = resources / "licenses"
    licenses.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / upstream["docling_rs"]["submodule"] / "LICENSE", licenses / "docling.rs-LICENSE.txt")
    intel, _ = onnxruntime_notices(root)
    for stale in STALE_NOTICES:
        (licenses / stale).unlink(missing_ok=True)
    for source_name, suffix in INTEL_NOTICES.items():
        shutil.copyfile(runtime_dir / source_name, licenses / f"onnxruntime-{intel}-{suffix}")
    provenance = {target: json.loads((root / "build" / target / "engine/engine-manifest.json").read_text())
                  for target in build_engine.RELEASE_TARGETS}
    (licenses / "docling-rs-build.json").write_text(json.dumps(provenance, indent=2) + "\n")
    validate(root, resources.parent)
    return resources


def _universal(path, architectures=frozenset({0x01000007, 0x0100000C})):
    data = path.read_bytes()[:4096]
    if len(data) < 8 or data[:4] not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        raise ValueError(f"{path.name} must be a universal Mach-O")
    wide = data[:4] == b"\xca\xfe\xba\xbf"
    count = struct.unpack_from(">I", data, 4)[0]
    size = 32 if wide else 20
    found = {struct.unpack_from(">I", data, 8 + i * size)[0] for i in range(count)}
    if count != 2 or found != set(architectures):
        raise ValueError(f"{path.name} must contain exactly x86_64 and arm64 slices")


def _thin_x86_64(path):
    data = path.read_bytes()[:8]
    if data[:4] != b"\xcf\xfa\xed\xfe" or struct.unpack_from("<I", data, 4)[0] != 0x01000007:
        raise ValueError(f"{path.name} must be a thin x86_64 Mach-O library")


def _pe_x64(path):
    data = path.read_bytes()[:4096]
    offset = struct.unpack_from("<I", data, 0x3C)[0] if len(data) >= 64 and data[:2] == b"MZ" else 0
    if (offset < 64 or len(data) < offset + 6 or data[offset:offset + 4] != b"PE\0\0"
            or struct.unpack_from("<H", data, offset + 4)[0] != 0x8664):
        raise ValueError(f"{path.name} must be an x64 PE executable")


def validate(root, component):
    """Packaging gate: every Docling resource is present, well-formed and verified."""
    component = Path(component)
    resources = component / "Resources"
    _no_symlinks(resources)
    for path in (resources / "bin/macOS" / ENGINE, resources / "bin/macOS" / RUNTIME,
                 resources / "bin/Windows" / (ENGINE + ".exe")):
        if not path.is_file() or path.is_symlink():
            raise ValueError("missing Docling resource: " + str(path))
    _universal(resources / "bin/macOS" / ENGINE)
    _thin_x86_64(resources / "bin/macOS" / RUNTIME)
    _pe_x64(resources / "bin/Windows" / (ENGINE + ".exe"))
    models.verify(resources / "models", Path(root) / "cli/models-manifest.json")
    _, runtime_notices = onnxruntime_notices(root)
    for name in (*REQUIRED_NOTICES, *runtime_notices):
        path = resources / "licenses" / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError("missing Docling notice: " + str(path))
        if runtime_notices.get(name) and onnxruntime_intel.sha256(path) != runtime_notices[name]:
            raise ValueError("ONNX Runtime notice does not match its pinned SHA-256: " + name)
    for stale in STALE_NOTICES:
        if (resources / "licenses" / stale).exists():
            raise ValueError("stale unversioned ONNX Runtime notice: " + stale)
    return True
