# Testing and evidence

`passed` means the check was executed successfully for the stated revision and
platform. `not_run` means there is no execution evidence: it is neither passed
nor waived. **No platform has completed acceptance yet. The component is not
release ready.**

## Test suites

| Suite | What it covers | Command |
|---|---|---|
| Python static and policy tests | template, workflow contract, release metadata, host-runner contract, engine/ORT build policy, assembly/packaging gates, bump surfaces | `TEST_CLI_LANGUAGE=none python3 -m unittest discover -s tests -v` |
| Adapter unit tests (Rust) | request parsing and §9 validation, argument planning (`--no-url-fetch`, no passthrough), batch path derivation, model manifest verification, protocol framing | `cd cli && cargo test --release --locked` |
| Adapter process tests | exact `--version`, invalid arguments, request file errors, missing engine | `TEST_CLI_LANGUAGE=rust python3 -m unittest tests.test_cli -v` |
| Real engine tests | PDF → md/json/chunks/dclx; DCLX re-import; hierarchical and hybrid chunkers; OCR and options; DOCX/HTML/MD/XLSX/PPTX/audio; Blob and Text stdin; batch files and folder; structured failures (corrupt, encrypted); model corruption fails closed; stderr warnings are not failure | add `DOCLING_4D_RESOURCES=<assembled Resources> DOCLING_4D_REQUIRE_ENGINE=1` |
| CLI contract vectors | `tests/cli-contract.json`: build stage (bare adapter) and component stage (assembled resources) | `build_cli.py` (build stage); `python3 scripts/test_contract.py --resources <Resources>` |
| 4D host (source and compiled) | `tests/host/Project/Sources/Methods/Smoke.4dm`: see below | `scripts/test_4d.py` (via `accept_local.py` / `accept_hosted.py`) |

The 4D host fixture checks the following, with the runner validating
`tests/host/contract.json`:

* **Feature cases (13):**
  * PDF → md
  * PDF → json
  * DOCX → hybrid chunks
  * scanned PDF with OCR
  * Blob input
  * Text input
  * PDF → dclx Blob
  * dclx written to a Unicode/quote-named destination File
  * dclx re-import
  * batch to a destination folder
  * recursive folder conversion
  * WAV transcription
  * an async conversion through `convertAsync`
* **Negative cases:**
  * invalid option combination
  * unknown option
  * unsupported output
  * corrupt PDF
  * missing filename
  * batch `output:"value"`
  * existing destination
  * Text passed where a File is expected
* **Async lifecycle:**
  * cancellation (callback `cancelled`)
  * cancel of an unknown job
  * `terminate()` from a fresh instance
  * exactly-once callback counts
  * no jobs left afterwards
  * idle terminate
* **Template generic checks:**
  * renamed executable
  * missing executable
  * unsupported target
  * launch failure
  * malformed protocol
  * nine unsupported argument types
  * leading/middle/trailing NUL
  * Null inputs
  * File/Folder argument round trips through real 4D paths

## Recorded evidence (2026-12-05)

The authoring environment was a Linux x86_64 container: Python 3.13.18,
rustc/cargo 1.97.0. It had no macOS, no Windows and no tool4d, because
resources-download.4d.com is not reachable from it.

The development engine was built with
`build_engine.py --target linux-x64`, a development-only target that is never
packaged:

* docling.rs v2.94.2 (`cf57df5a`), features `chunking` and `ort-load-dynamic`;
* reports `docling-rs 2.94.2 (chunking, mcp, heif); ONNX Runtime 1.31`;
* run with the PyPI `onnxruntime` 1.31.0 Linux library;
* models from snapshot `models-v1-4bf6ab59c6bf`.

| Check | Status | Evidence / reason |
|---|---|---|
| Python static and policy tests | passed | 267 tests on Python 3.12 and 3.13, 79 skipped (template-only fixtures and toolchain-gated suites) |
| Workflow contract | passed | `scripts/workflow_contract.py` → `status: passed` |
| Adapter Rust unit tests | passed | 14 passed (linux-x64) |
| Adapter process tests | passed | 4 passed (linux-x64) |
| Real engine tests | passed | 11 passed (linux-x64 development engine); with the 4 process tests, 15 in 82 s |
| Real engine tests on ONNX Runtime 1.29.0 | passed | same 11 tests with the PyPI 1.29.0 Linux library, the version of the vendored Intel runtime (Linux, not Intel macOS) |
| ONNX Runtime telemetry disabled | passed | Linux, no CI variables. Positive control: runs before the fix had created `~/.cache/Microsoft/DeveloperTools/.onnxruntime/{deviceid,onnxruntime.db}`. After the fix, those files were removed and the full engine suite was rerun on 1.29.0 and on 1.31.0: no device ID or event store was recreated. Intel macOS: passed in CI run 47543037161 (CI variables removed, no device ID written) |
| CLI contract vectors, both stages | passed | `test_contract.py` against staged linux-x64 resources |
| Rust notices (`licenses.py check`) | passed | 404 crates across the three release triples |
| Native adapter and engine build, macOS arm64 | passed | CI run 47543037161 (`bd70fcf`), native job on `macos-15` |
| Native adapter and engine build, macOS x64 | passed | CI run 47543037161 (`bd70fcf`), native job on `macos-15-intel` |
| Intel ONNX Runtime (vendored 1.29.0) | passed | CI run 47543037161: macOS inspection (lipo/otool/nm/`codesign --verify --strict`) passed, and the real engine test suite ran natively on Intel against it |
| Native adapter and engine build, Windows x64 | passed | CI run 47543037161, native job on `windows-2022` (build and adapter tests; DLL review below is separate) |
| Model fetch through the pinned downloader | passed | CI run 47543037161: all 71 files verified, on the Intel job and in assembly (run 47539330083 had first failed on the 12 Liberation fonts, which were then pinned to Debian's digests) |
| Universal lipo assembly | passed | CI run 47543037161, assembly job on `macos-15` |
| Component-stage contract vectors on assembled arm64 resources | passed | CI run 47546896042 (`e0acb75`); run 47543037161 had failed on a `Resources/bin/bin` path, fixed in `a1a42f0` |
| 4D source host test | failed, then fixed | CI run 47546896042, tool4d on macOS arm64: Smoke finished with `success:true`, all 13 feature cases and every feature assertion (negative, async, terminate) passed. The runner then rejected `/fileArgument/stderr`, which the contract expected empty although the engine writes `start:`/`ok:` progress lines there. Fixed in `a968542`; the remaining execution assertions are re-checked in the next run |
| 4D compilation (`x86_64_generic`, `arm64_macOS_lib`) | not_run | no tool4d |
| ZIP/package integrity | not_run | needs assembled resources |
| Compiled 4D host test (unpacked ZIP) | not_run | no tool4d |
| Native Intel macOS 4D loading | not_run | no Intel 4D runtime in CI |
| Windows 4D loading | not_run | no Windows 4D runtime in CI |
| Windows engine DLL/CRT dependency review | not_run | needs native Windows inspection (`dumpbin /dependents`) |
| Dependency manager installation | not_run | nothing published |
| Signing and notarization | not_run | optional, and not configured |

The 4D code first ran in real 4D (interpreted, tool4d on macOS arm64) in CI
run 47546896042. It has not yet been through the 4D compiler.

## Next evidence to collect

1. Run CI on this branch. Its native jobs build and test all three adapter
   and engine artifacts, plus the Intel runtime. Its assembly job fetches the
   models, builds the universal binaries and runs every contract vector on
   arm64.
2. Set `FOURD_ENABLED=true` to run hosted tool4d source, compile, package and
   compiled-host acceptance on macOS arm64.
3. Then review the Windows engine's dependencies natively, and record Intel
   and Windows 4D loading when those runtimes are available.
