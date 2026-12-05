#!/usr/bin/env python3
"""Provide the Intel macOS ONNX Runtime from the maintainer's vendored build.

    python3 scripts/onnxruntime_intel.py --root .

Why: the pinned docling-rs release links a prebuilt ONNX Runtime on Apple
Silicon and Windows, but no osx-x86_64 prebuilt exists, so the Intel engine
is an `ort-load-dynamic` build that dlopens a library through ORT_DYLIB_PATH.
The plan was to build ONNX Runtime 1.31.0 from source, but Microsoft removed
github.com/microsoft/onnxruntime around 2026-11-17, so that source is no
longer obtainable. The maintainer's vendored, Developer ID-signed and
notarized universal source build of ONNX Runtime 1.29.0 in
miyako/onnx-genai is used instead (the engine's `ort` crate requires ONNX
Runtime API >= 17 and no api-N feature is enabled, so 1.29 loads).

Rules: download only from the repository/commit pinned in upstream.json;
every file must match its pinned SHA-256; the x86_64 slice is extracted
byte-for-byte from the universal file (its per-slice code signature stays
intact); on macOS the slice is inspected (thin x86_64, system-only
dependencies, OrtGetApiBase exported, no non-CPU execution providers) and
`codesign --verify`ed. Assembly requires that inspection to have passed.

Output in build/macos-x64/onnxruntime/ (inside the native macos-x64 CI artifact):
  libonnxruntime.dylib       the thin x86_64 slice
  LICENSE, ThirdPartyNotices.txt, BUILD_INFO.json   from the vendored directory
  onnxruntime-manifest.json  source repository/commit/files, slice SHA-256, inspection
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_provenance import commit  # noqa: E402

TARGET = "macos-x64"
CPU_X86_64 = 0x01000007
NOTICES = ("LICENSE", "ThirdPartyNotices.txt", "BUILD_INFO.json")
# System libraries a CPU-only ONNX Runtime may link; anything else is a
# dependency this component would have to bundle and license.
# The vendored build was configured without --no_telemetry, so ONNX Runtime's
# posix usage telemetry (1DS client; OneCollector uploads, persisted device id)
# is compiled in and links CFNetwork/Network/SystemConfiguration/IOKit. Those
# are OS frameworks (nothing to bundle). The telemetry itself is switched off
# by the adapter, which always sets ORT_DISABLE_TELEMETRY=1 for the engine;
# telemetry() requires that switch to exist in the binary, and the Intel CI
# job checks at runtime, with the CI variables removed, that no device id is
# written.
ALLOWED_DYLIBS = re.compile(r"^(/usr/lib/libc\+\+\.1\.dylib|/usr/lib/libSystem\.B\.dylib|"
                            r"/usr/lib/libobjc\.A\.dylib|/usr/lib/libiconv\.2\.dylib|"
                            r"/System/Library/Frameworks/(Foundation|CoreFoundation|CFNetwork|Network|"
                            r"SystemConfiguration|IOKit)\.framework/.*)$")
# URLs that legitimately appear in a Developer ID-signed Mach-O (certificate chain).
SIGNING_URL = re.compile(rb"^https?://(crl|ocsp|www)\.apple\.com/")


KILL_SWITCH = b"ORT_DISABLE_TELEMETRY"


def telemetry(data):
    """Facts about the compiled-in usage telemetry; the kill switch must be present."""
    compiled = b"Microsoft12Applications6Events15TelemetrySystem" in data
    urls = sorted({match.group(0).decode("ascii", "replace")
                   for match in re.finditer(rb"https?://[A-Za-z0-9.-]+[A-Za-z0-9/._-]*", data)
                   if not SIGNING_URL.match(match.group(0))})
    collectors = [url for url in urls if re.search(r"events\.data\.microsoft|collector", url, re.I)]
    if (compiled or collectors) and KILL_SWITCH not in data:
        raise ValueError("vendored ONNX Runtime has telemetry without the ORT_DISABLE_TELEMETRY switch")
    return {"client_compiled": compiled, "collector_urls": collectors,
            "disabled_by": "ORT_DISABLE_TELEMETRY=1 (set by the docling adapter)" if compiled or collectors else None}


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def output_of(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout.strip()


def output_dir(root):
    return Path(root) / "build" / TARGET / "onnxruntime"


def pin_of(root):
    return json.loads((Path(root) / "upstream.json").read_text(encoding="utf-8"))["onnxruntime"]["intel_macos"]


def raw_url(pin, name):
    base = pin["repository"].replace("https://github.com/", "https://raw.githubusercontent.com/")
    return f"{base}/{pin['commit']}/{pin['directory']}/{name}"


def download(url):
    print("+ download", url, flush=True)
    with urllib.request.urlopen(url, timeout=600) as response:
        return response.read()


def x86_64_slice(data):
    """The x86_64 member of a universal (fat) Mach-O, byte-for-byte."""
    if data[:4] not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        raise ValueError("vendored ONNX Runtime is not a universal Mach-O")
    wide = data[:4] == b"\xca\xfe\xba\xbf"
    count = struct.unpack_from(">I", data, 4)[0]
    for index in range(count):
        if wide:
            cpu, _, offset, size, _, _ = struct.unpack_from(">IIQQII", data, 8 + index * 32)
        else:
            cpu, _, offset, size, _ = struct.unpack_from(">IIIII", data, 8 + index * 20)
        if cpu == CPU_X86_64:
            member = data[offset:offset + size]
            if len(member) != size or member[:4] != b"\xcf\xfa\xed\xfe":
                raise ValueError("malformed x86_64 slice in the vendored ONNX Runtime")
            return member
    raise ValueError("vendored ONNX Runtime has no x86_64 slice")


def inspect(library):
    archs = output_of(["lipo", "-archs", str(library)]).split()
    if archs != ["x86_64"]:
        raise ValueError(f"expected a thin x86_64 library, found {archs}")
    lines = output_of(["otool", "-L", str(library)]).splitlines()[1:]
    dependencies = [line.strip().split(" (")[0] for line in lines]
    own = dependencies[0] if dependencies and "onnxruntime" in dependencies[0] else None
    foreign = [d for d in dependencies if d != own and not ALLOWED_DYLIBS.match(d)]
    if foreign:
        raise ValueError("unexpected non-system dependencies: " + ", ".join(foreign))
    symbols = output_of(["nm", "-gU", str(library)])
    if "_OrtGetApiBase" not in symbols:
        raise ValueError("library does not export OrtGetApiBase")
    providers = sorted(set(re.findall(r"OrtSessionOptionsAppendExecutionProvider_(\w+)", symbols)) - {"CPU"})
    if providers:
        raise ValueError("non-CPU execution providers are compiled in: " + ", ".join(providers))
    subprocess.run(["codesign", "--verify", "--strict", str(library)], check=True)
    signature = subprocess.run(["codesign", "-dv", str(library)], capture_output=True, text=True).stderr
    minos = re.search(r"minos (\S+)", output_of(["otool", "-l", str(library)]))
    return {"architectures": archs, "dependencies": dependencies, "minos": minos[1] if minos else None,
            "signature": [line for line in signature.splitlines() if line.startswith(("Authority=", "TeamIdentifier=", "Timestamp="))]}


def fetch(root, fetcher=download):
    root = Path(root).resolve()
    pin = pin_of(root)
    files = {}
    for name, digest in pin["files"].items():
        data = fetcher(raw_url(pin, name))
        if sha256_bytes(data) != digest:
            raise ValueError(f"vendored {name} does not match its pinned SHA-256")
        files[name] = data
    library = x86_64_slice(files[pin["library"]])
    if sha256_bytes(library) != pin["x86_64_sha256"]:
        raise ValueError("extracted x86_64 slice does not match its pinned SHA-256")
    output = output_dir(root)
    output.mkdir(parents=True, exist_ok=True)
    for stale in output.iterdir():
        stale.unlink()
    target = output / "libonnxruntime.dylib"
    target.write_bytes(library)
    target.chmod(0o755)
    for name in NOTICES:
        (output / name).write_bytes(files[name])
    inspection = {"status": "not_run", "reason": "macOS tools (lipo/otool/nm/codesign) unavailable"}
    if platform.system() == "Darwin":
        inspection = dict(inspect(target), status="passed")
    telemetry_facts = telemetry(library)
    build_info = json.loads(files["BUILD_INFO.json"])
    manifest = {
        "schema": 1,
        "target": TARGET,
        "library": target.name,
        "version": pin["version"],
        "origin": "vendored",
        "repository": pin["repository"],
        "commit_pin": pin["commit"],
        "directory": pin["directory"],
        "files": pin["files"],
        "build_info": build_info,
        "execution_provider": "cpu",
        "sha256": sha256(target),
        "inspection": inspection,
        "telemetry": telemetry_facts,
        "license": "MIT",
        "notices": list(NOTICES),
        "commit": commit(root),
    }
    if build_info.get("version") != pin["version"]:
        raise ValueError("vendored BUILD_INFO.json version does not match the pin")
    (output / "onnxruntime-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return target, manifest


def verify(root, library=None):
    """Assembly-side check of the bundled Intel runtime against its manifest and pins."""
    root = Path(root).resolve()
    pin = pin_of(root)
    output = output_dir(root)
    library = Path(library) if library else output / "libonnxruntime.dylib"
    manifest_path = output / "onnxruntime-manifest.json"
    if not library.is_file() or not manifest_path.is_file():
        raise ValueError("missing Intel ONNX Runtime or its manifest; run onnxruntime_intel.py")
    manifest = json.loads(manifest_path.read_text())
    for key, value in {"target": TARGET, "version": pin["version"], "origin": "vendored",
                       "repository": pin["repository"], "commit_pin": pin["commit"],
                       "execution_provider": "cpu", "sha256": pin["x86_64_sha256"]}.items():
        if manifest.get(key) != value:
            raise ValueError(f"stale or mismatched ONNX Runtime manifest: {key}")
    if sha256(library) != pin["x86_64_sha256"]:
        raise ValueError("Intel ONNX Runtime does not match its pinned SHA-256")
    if (manifest.get("inspection") or {}).get("status") != "passed":
        raise ValueError("Intel ONNX Runtime inspection has not passed on macOS")
    for notice in manifest.get("notices", []):
        if not (output / notice).is_file():
            raise ValueError("missing ONNX Runtime notice: " + notice)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    try:
        library, manifest = fetch(args.root)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"onnxruntime_intel: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"library": str(library), "sha256": manifest["sha256"],
                      "inspection": manifest["inspection"]["status"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
