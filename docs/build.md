# Building docling-4d

All three native targets must be built from the **same commit**. Assembly
refuses stale or mixed manifests. The adapter, engine and Intel runtime each
write a manifest that binds the commit, the inputs and the binary SHA-256.

| Target | Runner (CI) | Notes |
|---|---|---|
| `macos-arm64` | `macos-15` | engine statically links ORT 1.31.0 |
| `macos-x64` | `macos-15-intel` | vendored ORT 1.29.0 (x86_64 slice), engine uses `ort-load-dynamic` |
| `windows-x64` | `windows-2022` | MSVC, static CRT for the adapter |

Prerequisites:

* Python 3.12. CI uses Rust 1.99.1; upstream's minimum is 1.92.
* `git submodule update --init upstream/docling.rs`, at the pinned commit
  `cf57df5a`.

Cross-compiling the engine is not supported: build each target on its own
native host.

## 1. Adapter (`cli/`)

```sh
python3 scripts/build_cli.py --root . --target macos-arm64
```

This builds `build/<target>/docling[.exe]` and runs the native protocol
vectors in `tests/cli-contract.json`. Cases marked `"stage":"component"` need
the assembled engine and models; they run in the host and acceptance stages.
It also writes `build-manifest.json`.

## 2. Intel macOS ONNX Runtime

```sh
python3 scripts/onnxruntime_intel.py --root .
```

There is no prebuilt osx-x86_64 ONNX Runtime, and the source can no longer
be built: Microsoft removed `github.com/microsoft/onnxruntime` around
2026-11-17. The component therefore uses the maintainer's vendored ONNX
Runtime **1.29.0**. It is a universal source build, Developer ID-signed and
notarized, kept in
[miyako/onnx-genai](https://github.com/miyako/onnx-genai/tree/main/onnxruntime)
at commit `964c4ac6aef691a655564a22c19ed53b3dcb42dd`, directory
`onnxruntime/1.29.0`. Its `BUILD_INFO.json` records source revision
`2e2543fbe9fae542f921d47a72d21d5a4ef0b710`.

The script does the following:

1. Downloads `libonnxruntime.dylib`, `LICENSE`, `ThirdPartyNotices.txt` and
   `BUILD_INFO.json` from raw.githubusercontent.com at that commit. Each must
   match its SHA-256 in `upstream.json`.
2. Extracts the x86_64 slice byte for byte, so its own code signature stays
   valid. The slice must match the pinned `x86_64_sha256`.
3. On macOS, inspects the slice:
   * thin x86_64;
   * system dependencies only;
   * `OrtGetApiBase` exported;
   * no non-CPU execution provider;
   * `codesign --verify --strict` passes.

   It records the signature authority and the minimum macOS version.

Output in `build/macos-x64/onnxruntime/`:

* `libonnxruntime.dylib`
* `LICENSE`
* `ThirdPartyNotices.txt`
* `BUILD_INFO.json`
* `onnxruntime-manifest.json`

Assembly refuses the runtime unless the macOS inspection passed. The engine's
`ort` 2.0.0-rc.15 needs ONNX Runtime API 17 or later; no `api-N` feature is
enabled, so 1.29 loads. The Intel CI job proves that the models actually run
on 1.29 by running the real engine test suite natively against this library.

## 3. Engine (`docling-rs`)

```sh
python3 scripts/build_engine.py --root . --target macos-arm64
python3 scripts/build_engine.py --root . --target macos-x64 \
    --onnxruntime build/macos-x64/onnxruntime/libonnxruntime.dylib
python3 scripts/build_engine.py --root . --target windows-x64
```

The script does the following:

1. Verifies that the submodule is at the pinned commit and clean.
2. Strips inherited `DOCLING_*`/`ORT_*` variables and sets
   `MACOSX_DEPLOYMENT_TARGET=13.4`.
3. Runs `cargo build --release --locked -p docling-cli --features chunking`,
   adding `ort-load-dynamic` on Intel. Any feature that would add network,
   VLM or GPU capability is refused.
4. Copies `build/<target>/engine/docling-rs[.exe]` and runs `--version` (with
   `ORT_DYLIB_PATH` on Intel).
5. Writes `engine-manifest.json`.

## 4. Models

```sh
python3 scripts/models.py fetch --dest build/models
```

See [models.md](models.md). This step needs network access to github.com
(the snapshot release) and deb.debian.org (the Liberation fonts).

## 5. Assembly, notices, compile, package

Restore all three `build/<target>/` folders, either from local native builds
or from the CI `cli-<target>` artifacts of the same commit. Then run:

```sh
python3 scripts/ci_config.py assemble --root .
python3 scripts/licenses.py --root . check
python3 scripts/compile_component.py --root . --tool4d /path/to/tool4d
python3 scripts/package_component.py --root . --repository miyako/docling-4d --tag 0.1.0 --unpack-test
python3 scripts/test_4d.py --root . --tool4d /path/to/tool4d --component build/release-test/docling-4d.4dbase
```

Assembly builds the following:

* The universal `Resources/bin/macOS/docling` and `docling-rs`, by lipo-ing
  the two slices. Each architecture is verified with its own
  `lipo -verify_arch` call.
* The copies of `Resources/bin/Windows/docling.exe` and `docling-rs.exe`.
* `Resources/bin/macOS/libonnxruntime.dylib`.
* `Resources/models/`, verified again.
* The engine and runtime notices and their build provenance.

`package_component.py` additionally calls `docling_assets.validate`. It
refuses a component in any of these cases:

* the universal engine is not exactly x86_64 plus arm64;
* the runtime is not a thin x86_64 library;
* the Windows engine is not PE x64;
* the models do not verify;
* a notice is missing.

`scripts/accept_local.py` runs the source-host, compile, package and
compiled-host stages together. The engine artifacts must already be present,
because it does not build them.

`THIRD-PARTY-RUST.md` is generated from the locked dependency graphs of the
adapter and of `docling-cli` for all three triples:

```sh
python3 scripts/licenses.py --root . generate
```

CI fails when this file is stale (`licenses.py check`).

## CI

`ci.yml` runs these jobs:

* **configuration**: static tests, workflow contract, icons, notices check,
  and the matrix.
* **native** (×3):
  * adapter tests and build;
  * submodule checkout;
  * the vendored Intel ORT fetch and inspection, plus real conversions
    with the models (Intel job only);
  * engine build.
  
  Each job uploads `cli-<target>` with the adapter, engine and manifests; the
  Intel job also includes the runtime.
* **assembly** (`macos-15`): model fetch, universal assembly, and optional
  hosted tool4d acceptance when `FOURD_ENABLED=true`.

`build.yml` reuses `ci.yml` and fetches the models again in its compile job.
Before Windows signing it verifies and snapshots both native manifests and
executables. The pinned central signer signs the two exact Windows executables;
the release job verifies central run, artifact and signing evidence, then
validates Authenticode and requires the signed
images to differ only in PE signature fields and appended certificate data.
The manifests retain the tested unsigned hashes and bind the signed hashes;
native execution evidence applies to the unsigned builds.
It publishes only after compiled-host acceptance, and only when someone with
access dispatches it on main.

`release-policy.json` requires Developer ID signing and Apple notarization for
every release. Apple signing covers the adapter, engine, Intel ONNX Runtime
and compiled 4D libraries. The released ZIP is repacked from the notarized,
stapled DMG and revalidated in a compiled 4D host before publication.

Do not deploy the central release integration or remove the existing direct
signing FIC until the central signer has passed a nonpublishing canary. CI's manual main-branch dispatch
offers two separate, default-off options: `windows_oidc_probe` prints only the
OIDC subject without signing, and `windows_signing_canary` signs and verifies
the native Windows artifact without publishing. CI's native build still runs.
The canary calls the signer pinned at
`64b109de5473650452815bffe045dc2006abfaf4`, verifies its artifact and evidence,
then verifies Authenticode and native provenance. The Build workflow publishes
and is not a canary.

Central policy must authorize owner ID `1725068`, repository ID `1484596653`,
caller `miyako/docling-4d/.github/workflows/ci.yml@refs/heads/main`, ref
`refs/heads/main`, event `workflow_dispatch`, and exact artifact paths
`docling.exe` and `engine/docling-rs.exe`. The expected immutable subject
`repo:miyako@1725068/docling-4d@1484596653:ref:refs/heads/main` must be
confirmed by the probe before enrollment activation. The owner-scoped flexible
FIC must cover that subject and the exact central workflow ref. The future
release caller also requires the exact `build.yml@refs/heads/main` policy ref.
