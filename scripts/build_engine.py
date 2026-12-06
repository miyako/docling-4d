#!/usr/bin/env python3
"""Build the pinned upstream docling-rs engine natively and record its provenance.

    python3 scripts/build_engine.py --root . --target macos-arm64
    python3 scripts/build_engine.py --root . --target macos-x64 \
        --onnxruntime build/macos-x64/onnxruntime/libonnxruntime.dylib

The engine is built from the `upstream/docling.rs` submodule at the exact
commit in upstream.json with its own Cargo.lock (`--locked`), the upstream
default features plus `chunking`, and on Intel macOS `ort-load-dynamic`
(no prebuilt x86_64 ONNX Runtime exists; the component bundles the
maintainer's vendored build, see onnxruntime_intel.py). No GPU/pdfium/serve features.

Output: build/<target>/engine/docling-rs[.exe] and engine-manifest.json,
binding the upstream tag/commit, features, toolchain, this repository's commit
and the binary's SHA-256. Native targets only: Rust is never cross-built for
a release artifact. `--target linux-x64` is a development target (the
adapter's real-engine Python tests on Linux); assembly never accepts it.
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

TRIPLES = {
    "macos-arm64": "aarch64-apple-darwin",
    "macos-x64": "x86_64-apple-darwin",
    "windows-x64": "x86_64-pc-windows-msvc",
    "linux-x64": "x86_64-unknown-linux-gnu",
}
RELEASE_TARGETS = ("macos-arm64", "macos-x64", "windows-x64")
FORBIDDEN_FEATURES = {"cuda", "tensorrt", "directml", "coreml", "xnnpack", "pdfium", "web-browser", "serve"}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_upstream(root):
    upstream = json.loads((root / "upstream.json").read_text(encoding="utf-8"))
    if upstream.get("schema") != 1:
        raise ValueError("unsupported upstream.json schema")
    return upstream


def host_target():
    if platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64"):
        return "linux-x64"
    from build_cli import native_target  # macOS/Windows rules incl. Rosetta/ARM emulation
    return native_target()


def features_for(upstream, target):
    pin = upstream["docling_rs"]
    features = list(pin["cargo_features"])
    if target in ("macos-x64", "linux-x64"):
        features += pin["intel_macos_extra_features"]
    if FORBIDDEN_FEATURES & set(features):
        raise ValueError("forbidden engine features: " + ", ".join(sorted(FORBIDDEN_FEATURES & set(features))))
    return features


def verify_submodule(root, upstream):
    pin = upstream["docling_rs"]
    source = root / pin["submodule"]
    if not (source / "Cargo.lock").is_file():
        raise ValueError(f"upstream source missing: run `git submodule update --init {pin['submodule']}`")
    head = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    if head != pin["commit"]:
        raise ValueError(f"upstream submodule is at {head}, expected {pin['commit']} ({pin['tag']})")
    dirty = subprocess.run(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, text=True, check=True).stdout.strip()
    if dirty:
        raise ValueError("upstream submodule has local modifications:\n" + dirty)
    return source


def engine_version(executable, env):
    result = subprocess.run([str(executable), "--version"], capture_output=True, text=True,
                            env=env, timeout=60, check=False)
    line = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    if result.returncode or not line:
        raise ValueError(f"engine --version failed ({result.returncode}): {result.stderr.strip()}")
    return line


def check_version_line(line, upstream, features):
    match = re.match(r"docling-rs (\S+) \(([^)]*)\)", line)
    if not match or match[1] != upstream["docling_rs"]["version"]:
        raise ValueError("engine reports an unexpected version: " + line)
    reported = {item.strip() for item in match[2].split(",")}
    if "chunking" not in reported:
        raise ValueError("engine lacks the chunking feature: " + line)
    return sorted(reported)


def build(root, target, onnxruntime=None, jobs=None):
    root = Path(root).resolve()
    upstream = load_upstream(root)
    if target not in TRIPLES:
        raise ValueError("unknown engine target: " + target)
    native = host_target()
    if target != native:
        raise ValueError(f"engine target {target} does not match the native host {native}; "
                         "Rust release artifacts are built on native runners only")
    source = verify_submodule(root, upstream)
    features = features_for(upstream, target)
    output = root / "build" / target / "engine"
    if any(path.is_symlink() for path in [output, *output.parents]):
        raise ValueError("engine build output must not traverse symlinks")
    output.mkdir(parents=True, exist_ok=True)
    name = upstream["docling_rs"]["executable"] + (".exe" if target == "windows-x64" else "")
    executable = output / name
    executable.unlink(missing_ok=True)
    (output / "engine-manifest.json").unlink(missing_ok=True)

    env = os.environ.copy()
    for variable in list(env):
        if variable.startswith(("DOCLING_", "ORT_")) or variable in ("CARGO_BUILD_TARGET", "RUSTFLAGS"):
            env.pop(variable)
    if target.startswith("macos-"):
        env["MACOSX_DEPLOYMENT_TARGET"] = upstream["macos_deployment_target"]
    env["CARGO_TARGET_DIR"] = str(root / "build" / target / "engine-cargo")
    command = ["cargo", "build", "--release", "--locked", "-p", upstream["docling_rs"]["cargo_package"],
               "--target", TRIPLES[target], "--features", ",".join(features)]
    if jobs:
        command += ["--jobs", str(jobs)]
    toolchain = subprocess.run(["rustc", "--version"], capture_output=True, text=True, check=True,
                               env=env).stdout.strip()
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=source, env=env, check=True, timeout=4 * 3600)
    built = Path(env["CARGO_TARGET_DIR"]) / TRIPLES[target] / "release" / name
    shutil.copyfile(built, executable)
    executable.chmod(0o755)

    # Native check: the engine starts and reports the pinned version/features.
    # The Intel engine dlopens ONNX Runtime; give it the bundled library.
    run_env = {k: v for k, v in env.items() if not k.startswith(("DOCLING_", "ORT_"))}
    run_env["DOCLING_RS_EP"] = "cpu"
    runtime = None
    if onnxruntime:
        runtime = Path(onnxruntime).resolve()
        if not runtime.is_file():
            raise ValueError(f"ONNX Runtime library not found: {runtime}")
        run_env["ORT_DYLIB_PATH"] = str(runtime)
    line = engine_version(executable, run_env)
    reported = check_version_line(line, upstream, features)
    if target == "macos-x64" and "ONNX Runtime" not in line:
        raise ValueError("the Intel engine did not load ONNX Runtime; pass --onnxruntime with the "
                         "Intel runtime from onnxruntime_intel.py: " + line)

    manifest = {
        "schema": 1,
        "target": target,
        "release_target": target in RELEASE_TARGETS,
        "triple": TRIPLES[target],
        "upstream": {k: upstream["docling_rs"][k] for k in ("repository", "tag", "commit", "version")},
        "upstream_json_sha256": sha256(root / "upstream.json"),
        "cargo_lock_sha256": sha256(source / "Cargo.lock"),
        "features": features,
        "reported_version": line,
        "reported_features": reported,
        "macos_deployment_target": env.get("MACOSX_DEPLOYMENT_TARGET"),
        "toolchain": toolchain,
        "commit": commit(root),
        "binary_sha256": sha256(executable),
        "onnxruntime_sha256": sha256(runtime) if runtime else None,
        "execution": "passed",
    }
    (output / "engine-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return executable, manifest


def verify(root, target, executable=None):
    """Assembly-side check: the engine was built for this target from the pin and this revision."""
    root = Path(root).resolve()
    upstream = load_upstream(root)
    output = root / "build" / target / "engine"
    name = upstream["docling_rs"]["executable"] + (".exe" if target == "windows-x64" else "")
    executable = Path(executable) if executable else output / name
    manifest_path = output / "engine-manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink() or not executable.is_file():
        raise ValueError(f"missing engine or engine-manifest.json for {target}; build it natively")
    manifest = json.loads(manifest_path.read_text())
    expected = {
        "target": target,
        "release_target": True,
        "upstream": {k: upstream["docling_rs"][k] for k in ("repository", "tag", "commit", "version")},
        "upstream_json_sha256": sha256(root / "upstream.json"),
        "features": features_for(upstream, target),
        "commit": commit(root),
        "binary_sha256": sha256(executable),
        "execution": "passed",
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"stale or mismatched engine manifest for {target}: {key}")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=".")
    parser.add_argument("--target", required=True, choices=sorted(TRIPLES))
    parser.add_argument("--onnxruntime", help="ONNX Runtime library for the native check (required on macos-x64)")
    parser.add_argument("--jobs", type=int)
    args = parser.parse_args()
    if args.target == "macos-x64" and not args.onnxruntime:
        parser.error("--onnxruntime is required for macos-x64 (ort-load-dynamic engine)")
    try:
        executable, manifest = build(args.root, args.target, args.onnxruntime, args.jobs)
    except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(f"build_engine: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"engine": str(executable), "sha256": manifest["binary_sha256"],
                      "version": manifest["reported_version"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
