# Building docling-4d

All three native targets must be built from the **same commit**. Assembly
refuses stale or mixed manifests. The adapter, engine and Intel runtime each
write a manifest that binds the commit, the inputs and the binary SHA-256.

| Target | Runner (CI) | Notes |
|---|---|---|
| `macos-arm64` | `macos-15` | engine statically links ORT 1.31.0 |
| `macos-x64` | `macos-15-intel` | ORT built from source first, engine uses `ort-load-dynamic` |
| `windows-x64` | `windows-2022` | MSVC, static CRT for the adapter |

Prerequisites:

* Python 3.12. CI uses Rust 1.99.1; upstream's minimum is 1.92.
* `git submodule update --init upstream/docling.rs`, at the pinned commit
  `cf57df5a`.
* On Intel macOS only: Xcode, CMake and Python, to build ONNX Runtime.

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

## 2. Intel macOS ONNX Runtime (native Intel macOS only)

```sh
python3 scripts/build_onnxruntime.py --root .
```

The script does the following:

1. Downloads GitHub's source archive of commit
   `402979ac1bef89dcd55add41eaa7277c407599eb` (tag `v1.31.0`). It verifies the
   commit id that GitHub embeds in the archive, then `VERSION_NUMBER`. An
   anonymous `git clone` prompted for credentials on the hosted Intel runner.
   A clean git checkout at that commit can be passed with `--source` instead.
3. Runs `build.sh` with the following flags:
   * `--config Release --build_shared_lib --parallel --skip_tests`
   * `--osx_arch x86_64 --apple_deploy_target 13.4`
   * CoreML, XNNPACK, KleidiAI and unit tests switched off; CPU EP only
   * `--no_telemetry` when the pinned source supports it
4. Gives the library the install name `@loader_path/libonnxruntime.dylib`
   and strips it.
5. Inspects it: x86_64 only, system dependencies only, `OrtGetApiBase`
   exported, no other execution providers.

Output in `build/macos-x64/onnxruntime/`:

* `libonnxruntime.dylib`
* `LICENSE`
* `ThirdPartyNotices.txt`
* `onnxruntime-manifest.json`

The script refuses to run anywhere except native Intel macOS (not Rosetta).
CI takes this from the `macos-15-intel` job. The build takes about an hour.
The exact `build.sh` flag names were taken from the upstream build scripts.
They could not be re-checked against the v1.31.0 source from the authoring
sandbox, so the first Intel CI run is their verification.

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
  * the Intel ORT build (Intel job only);
  * engine build.
  
  Each job uploads `cli-<target>` with the adapter, engine and manifests; the
  Intel job also includes the runtime.
* **assembly** (`macos-15`): model fetch, universal assembly, and optional
  hosted tool4d acceptance when `FOURD_ENABLED=true`.

`build.yml` reuses `ci.yml` and fetches the models again in its compile job.
It publishes only after compiled-host acceptance, and only when someone with
access dispatches it on main.
