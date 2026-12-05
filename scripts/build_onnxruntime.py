#!/usr/bin/env python3
"""Build ONNX Runtime 1.31.0 from official source for Intel macOS (CPU only).

    python3 scripts/build_onnxruntime.py --root . [--source DIR] [--jobs N]

Why: the pinned docling-rs release links a prebuilt ONNX Runtime on Apple
Silicon and Windows, but neither pyke (ort-sys) nor Microsoft publishes an
osx-x86_64 1.31.0 runtime. The Intel engine is therefore an
`ort-load-dynamic` build that dlopens this library through ORT_DYLIB_PATH.

Rules (spec §5.1): official microsoft/onnxruntime source of the commit pinned
in upstream.json (GitHub archive whose embedded commit id is verified, or an
existing clean checkout passed with --source); CPU execution provider only (no CoreML,
XNNPACK, DNNL, OpenVINO...); no telemetry; deployment target from
upstream.json; native Intel macOS host only (Rosetta is refused).

Output in build/macos-x64/onnxruntime/ (inside the native macos-x64 CI artifact):
  libonnxruntime.dylib       the library (install name @loader_path/...)
  LICENSE, ThirdPartyNotices.txt
  onnxruntime-manifest.json  tag, commit, build command, environment,
                             compiler, SDK, architectures, dependencies, SHA-256
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_provenance import commit  # noqa: E402

TARGET = "macos-x64"
# System libraries a CPU-only ONNX Runtime may link; anything else is a
# dependency this component would have to bundle and license.
ALLOWED_DYLIBS = re.compile(r"^(/usr/lib/libc\+\+\.1\.dylib|/usr/lib/libSystem\.B\.dylib|"
                            r"/usr/lib/libobjc\.A\.dylib|/usr/lib/libiconv\.2\.dylib|"
                            r"/System/Library/Frameworks/(Foundation|CoreFoundation)\.framework/.*)$")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def run(command, **kwargs):
    print("+", " ".join(map(str, command)), flush=True)
    return subprocess.run(command, check=True, **kwargs)


def output_of(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout.strip()


def require_native_intel_mac():
    if platform.system() != "Darwin" or platform.machine() != "x86_64":
        raise ValueError("ONNX Runtime for macos-x64 is built on a native Intel macOS host only")
    translated = subprocess.run(["sysctl", "-in", "sysctl.proc_translated"], capture_output=True, text=True)
    if translated.stdout.strip() == "1":
        raise ValueError("Rosetta translation is not a native Intel build host")


def build_command(source, deployment_target, jobs, telemetry_flag):
    """The exact build.py invocation: shared library, CPU EP only, x86_64."""
    command = [
        str(source / "build.sh"), "--config", "Release", "--build_shared_lib",
        "--parallel", str(jobs), "--skip_tests", "--skip_submodule_sync",
        "--compile_no_warning_as_error", "--osx_arch", "x86_64",
        "--apple_deploy_target", deployment_target,
    ]
    if telemetry_flag:
        command.append("--no_telemetry")
    command += [
        "--cmake_extra_defines",
        "CMAKE_OSX_ARCHITECTURES=x86_64",
        "CMAKE_OSX_DEPLOYMENT_TARGET=" + deployment_target,
        "onnxruntime_BUILD_UNIT_TESTS=OFF",
        "onnxruntime_USE_KLEIDIAI=OFF",
        "onnxruntime_USE_COREML=OFF",
        "onnxruntime_USE_XNNPACK=OFF",
    ]
    return command


MARKER = ".docling-4d-source.json"


def fetch_archive(source, pin):
    """Download GitHub's source archive of the pinned commit and verify its commit id.

    An anonymous `git clone` of microsoft/onnxruntime failed on the hosted Intel
    runner (it prompted for credentials), so the official archive of the exact
    commit is used instead. GitHub writes the commit id into the archive's pax
    global header; it must equal the pin. The build needs no submodule
    (dependencies come from cmake/deps.txt with pinned hashes; build.sh runs with
    --skip_submodule_sync)."""
    import tarfile
    import urllib.request
    url = f"{pin['repository']}/archive/{pin['commit']}.tar.gz"
    archive = source.parent / f"onnxruntime-{pin['commit']}.tar.gz"
    source.parent.mkdir(parents=True, exist_ok=True)
    print("+ download", url, flush=True)
    with urllib.request.urlopen(url, timeout=600) as response, archive.open("wb") as stream:
        shutil.copyfileobj(response, stream, 1 << 20)
    prefix = f"onnxruntime-{pin['commit']}/"
    with tarfile.open(archive, "r:gz") as tar:
        embedded = tar.pax_headers.get("comment")
        if embedded != pin["commit"]:
            raise ValueError(f"ONNX Runtime archive commit is {embedded}, expected {pin['commit']}")
        members = []
        for member in tar.getmembers():
            if not member.name.startswith(prefix) or member.name == prefix.rstrip("/"):
                continue
            member.name = member.name[len(prefix):]
            members.append(member)
        shutil.rmtree(source, ignore_errors=True)
        source.mkdir(parents=True)
        tar.extractall(source, members=members, filter="data")
    record = {"repository": pin["repository"], "tag": pin["tag"], "commit": embedded,
              "url": url, "archive_sha256": sha256(archive)}
    (source / MARKER).write_text(json.dumps(record, indent=2) + "\n")
    archive.unlink()
    return record


def source_record(source):
    """{commit, ...} of a prepared source tree: a git checkout or a verified archive."""
    if (source / ".git").exists():
        if output_of(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"]):
            raise ValueError("ONNX Runtime source has local modifications")
        return {"commit": output_of(["git", "-C", str(source), "rev-parse", "HEAD"]), "kind": "git"}
    if (source / MARKER).is_file():
        return dict(json.loads((source / MARKER).read_text()), kind="archive")
    return None


def checkout(source, pin):
    record = source_record(source)
    if record is None or (record["kind"] == "archive" and record["commit"] != pin["commit"]):
        record = dict(fetch_archive(source, pin), kind="archive")
    if record["commit"] != pin["commit"]:
        raise ValueError(f"ONNX Runtime source is at {record['commit']}, expected {pin['commit']} ({pin['tag']})")
    version = (source / "VERSION_NUMBER").read_text().strip()
    if version != pin["version"]:
        raise ValueError(f"ONNX Runtime VERSION_NUMBER is {version}, expected {pin['version']}")
    return record


def inspect(library):
    archs = output_of(["lipo", "-archs", str(library)]).split()
    if archs != ["x86_64"]:
        raise ValueError(f"expected a thin x86_64 library, found {archs}")
    lines = output_of(["otool", "-L", str(library)]).splitlines()[1:]
    dependencies = [line.strip().split(" (")[0] for line in lines]
    own = dependencies[0] if dependencies and "onnxruntime" in dependencies[0] else None
    foreign = [d for d in dependencies if d != own and not ALLOWED_DYLIBS.match(d)]
    if foreign:
        raise ValueError("unexpected dynamic dependencies: " + ", ".join(foreign))
    exports = output_of(["nm", "-gU", str(library)])
    if "_OrtGetApiBase" not in exports:
        raise ValueError("library does not export OrtGetApiBase")
    providers = [p for p in ("CoreML", "Xnnpack", "Dnnl", "OpenVINO", "CUDA") if f"_OrtSessionOptionsAppendExecutionProvider_{p}" in exports]
    if providers:
        raise ValueError("non-CPU execution providers are compiled in: " + ", ".join(providers))
    minos = re.search(r"minos (\S+)", output_of(["otool", "-l", str(library)]))
    return {"architectures": archs, "dependencies": dependencies, "minos": minos[1] if minos else None}


def output_dir(root):
    return Path(root) / "build" / TARGET / "onnxruntime"


def build(root, source=None, jobs=None):
    root = Path(root).resolve()
    upstream = json.loads((root / "upstream.json").read_text(encoding="utf-8"))
    pin = upstream["onnxruntime"]
    if pin.get("execution_provider") != "cpu":
        raise ValueError("only the CPU execution provider is supported")
    deployment_target = upstream["macos_deployment_target"]
    require_native_intel_mac()
    source = Path(source).resolve() if source else root / "build" / "onnxruntime-src"
    record = checkout(source, pin)
    telemetry_flag = '"--no_telemetry"' in (source / "tools/ci_build/build_args.py").read_text()
    jobs = jobs or os.cpu_count() or 2
    command = build_command(source, deployment_target, jobs, telemetry_flag)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ORT_", "DOCLING_"))}
    env["MACOSX_DEPLOYMENT_TARGET"] = deployment_target
    run(command, cwd=source, env=env, timeout=4 * 3600)

    built = source / "build" / "MacOS" / "Release" / f"libonnxruntime.{pin['version']}.dylib"
    if not built.is_file():
        raise ValueError(f"build did not produce {built}")
    output = output_dir(root)
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    library = output / pin["intel_macos_library"]
    shutil.copyfile(built, library)
    # dlopen'ed by absolute path; an install name relative to the library keeps
    # it self-contained and avoids an absolute build-machine path in the binary.
    run(["install_name_tool", "-id", "@loader_path/" + library.name, str(library)])
    run(["strip", "-x", str(library)])
    library.chmod(0o755)
    for notice in ("LICENSE", "ThirdPartyNotices.txt"):
        shutil.copyfile(source / notice, output / notice)
    details = inspect(library)
    manifest = {
        "schema": 1,
        "target": TARGET,
        "library": library.name,
        "version": pin["version"],
        "repository": pin["repository"],
        "tag": pin["tag"],
        "source_commit": record["commit"],
        "source": {key: value for key, value in record.items() if key != "commit"},
        "execution_provider": "cpu",
        "build_command": [str(part).replace(str(source), "<source>") for part in command],
        "macos_deployment_target": deployment_target,
        "environment": {
            "macos": output_of(["sw_vers", "-productVersion"]),
            "xcode": output_of(["xcodebuild", "-version"]).splitlines()[0],
            "sdk": output_of(["xcrun", "--show-sdk-version"]),
            "compiler": output_of(["clang", "--version"]).splitlines()[0],
            "cmake": output_of(["cmake", "--version"]).splitlines()[0],
            "python": platform.python_version(),
        },
        **details,
        "license": "MIT",
        "notices": ["LICENSE", "ThirdPartyNotices.txt"],
        "sha256": sha256(library),
        "commit": commit(root),
    }
    (output / "onnxruntime-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return library, manifest


def verify(root, library=None):
    """Assembly-side check of the bundled Intel runtime against its manifest and pins."""
    root = Path(root).resolve()
    pin = json.loads((root / "upstream.json").read_text(encoding="utf-8"))["onnxruntime"]
    output = output_dir(root)
    library = Path(library) if library else output / pin["intel_macos_library"]
    manifest_path = output / "onnxruntime-manifest.json"
    if not library.is_file() or not manifest_path.is_file():
        raise ValueError("missing Intel ONNX Runtime or its manifest; run build_onnxruntime.py on Intel macOS")
    manifest = json.loads(manifest_path.read_text())
    for key, value in {"target": TARGET, "version": pin["version"], "tag": pin["tag"],
                       "source_commit": pin["commit"], "execution_provider": "cpu",
                       "sha256": sha256(library)}.items():
        if manifest.get(key) != value:
            raise ValueError(f"stale or mismatched ONNX Runtime manifest: {key}")
    for notice in manifest.get("notices", []):
        if not (output / notice).is_file():
            raise ValueError("missing ONNX Runtime notice: " + notice)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=".")
    parser.add_argument("--source", help="existing checkout of the pinned tag (default: build/onnxruntime-src)")
    parser.add_argument("--jobs", type=int)
    args = parser.parse_args()
    try:
        library, manifest = build(args.root, args.source, args.jobs)
    except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"build_onnxruntime: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"library": str(library), "sha256": manifest["sha256"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
