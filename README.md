# docling-4d

A **4D component** that converts local documents with
[docling.rs](https://github.com/docling-project/docling.rs) **v2.94.2**. Supported
inputs include PDF, Office files, HTML, Markdown, images, audio and DCLX
archives. Outputs are Markdown, DoclingDocument JSON, RAG chunks or DCLX. It
runs entirely offline on the CPU: the engine, ONNX models, tokenizer and fonts
ship inside the component, and nothing is downloaded at runtime.

```4d
var $docling : cs.docling.Docling
var $result : Object
$docling:=cs.docling.Docling.new()
$result:=$docling.convertFile(File("/RESOURCES/report.pdf"))
If ($result.ok)
	// $result.value is the Markdown Text
End if
```

The component is a CLI-backed 4D component, not a 4D plug-in:

* 4D launches the bundled `docling` adapter with `4D.SystemWorker`.
* The adapter validates a versioned JSON request and runs the bundled
  `docling-rs` engine with a fixed argument list and environment.

See [docs/architecture.md](docs/architecture.md).

| Item | Value |
|---|---|
| Namespace / class | `cs.docling.Docling` (one public class) |
| Adapter | `docling` (Rust), protocol v1 |
| Engine | docling.rs v2.94.2 (`cf57df5a`), `chunking` feature, CPU only |
| Models | snapshot `models-v1-4bf6ab59c6bf`: 71 files, 923 MB (layout, TableFormer, OCR, picture classifier, ASR, chunk tokenizer, Liberation/DejaVu fonts) |
| Targets | macOS universal (arm64 + x86_64, macOS 13.4+), Windows x64 |
| ONNX Runtime | CPU only. 1.31.0 statically linked on arm64 and Windows. On Intel macOS, the maintainer's vendored, signed 1.29.0 build, bundled as `libonnxruntime.dylib` (the 1.31.0 source was removed from GitHub; see [docs/build.md](docs/build.md)) |

## Install

In the host's Dependency manager add the GitHub dependency
`miyako/docling-4d` and choose a released tag. The release asset is
`docling-4d.zip`. You can also declare it in `Project/Sources/dependencies.json`:

```json
{
  "version": 2100,
  "dependencies": {
    "docling-4d": {"github": "miyako/docling-4d", "tag": "0.1.0"}
  }
}
```

For a manual install, unzip `docling-4d.zip` and copy `docling-4d.4dbase` into
the host's `Components/` folder. The component is large (about 1 GB unpacked)
because it carries the models. No release has been published yet; see
[docs/testing.md](docs/testing.md) for what has been verified.

## Usage

The full reference is in
[Documentation/Classes/Docling.md](component/docling-4d/Documentation/Classes/Docling.md).

```4d
$docling.convertFile($file; New object("to"; "json"))                // Object
$docling.convertBlob($blob; "report.pdf"; New object("to"; "dclx"))  // 4D.Blob (ZIP)
$docling.convertText($markdown; "notes.md"; New object("to"; "chunks"; "chunker"; "hybrid"))
$docling.convertBatch(New collection($a; $b); New object("destination"; $folder))
$docling.convertFolder($folder)                                       // files in a temp folder
$job:=$docling.convertAsync($file; Null; Formula(onDone($1)))        // CALL WORKER, callback once
$docling.cancel($job.jobId)
cs.docling.Docling.new().terminate()                                 // e.g. in On Exit
```

* `md` returns Text, `json` and `chunks` return an Object, and `dclx` returns a
  `4D.Blob`. Any format can be written to a File instead.
* Errors use stable codes such as `invalid_options`, `conversion_failed`,
  `timeout` and `cancelled`.
* The default timeout is 10 minutes per conversion.
* PDF and image processing needs the bundled layout, OCR and TableFormer
  models. `textLayerOnly:true` skips them and is **not** equivalent to a full
  conversion.

### Supported formats

`capabilities()` reports the exact list of input formats the packaged engine
accepts. In v1, video inputs (`mp4`, `mov`, `mkv`, `avi`, `webm`, `mpeg`,
`mpg`) and archive inputs (`zip`, `sdc`) are excluded. Audio (`wav`, `mp3`,
…) is transcribed with the bundled ASR model.

### Offline behavior and exclusions

The adapter always passes `--no-url-fetch`. Remote images are never fetched and
the API does not accept URLs. The adapter also clears inherited
`DOCLING_*`/`ORT_*` variables and sets its own:

* CPU execution provider;
* ONNX Runtime usage telemetry off (`ORT_DISABLE_TELEMETRY=1`). Without it,
  ONNX Runtime ≥ 1.29 uploads model names, hashes and hardware facts to
  Microsoft and stores a device ID in the user's home folder;
* required model verification;
* bundled models, tokenizer and fonts only.

V1 excludes URL and YouTube fetching, remote image fetching, video/FFmpeg, VLM
endpoints, enrichment, embeddings, PII redaction and password-protected PDFs.

### Limitations

* Each instance runs one conversion at a time, and further async jobs are queued.
  Model memory use is substantial; measure before running many instances in parallel.
* DCLX round trips are not promised to be byte-identical to direct conversion.
* Native Intel macOS and Windows 4D loading have not been tested yet; see
  [docs/testing.md](docs/testing.md).

## Adapter CLI contract

The adapter writes UTF-8, exactly one JSON line and LF, using protocol version 1.
Success goes to stdout and failure to stderr.

| Command | Exit / stdout / stderr |
|---|---|
| `docling --version` | 0 / `{"protocol":1,"version":"21.0.1"}` + LF / empty |
| `docling --capabilities` | 0 / `{"protocol":1,"value":{...}}` + LF / empty |
| `docling --request <file>` | 0 / `{"protocol":1,"value":{"format":…,"outputPath":…}}` + LF / engine diagnostics |
| invalid request or option | 2 / empty / `{"protocol":1,"error":{"code":…,"message":…,"details":{"field":…,"value":…}}}` |
| conversion failure | 1 / empty / `{"protocol":1,"error":{"code":"conversion_failed",…}}` |

The request schema is in [docs/architecture.md](docs/architecture.md).

## Build and test

Read [docs/build.md](docs/build.md) and [docs/testing.md](docs/testing.md).
[AGENTS.md](AGENTS.md) is the template's general playbook. In short:

```sh
python3 -m unittest discover -s tests -v
python3 scripts/build_cli.py --root . --target macos-arm64
python3 scripts/build_engine.py --root . --target macos-arm64
python3 scripts/models.py fetch --dest build/models
python3 scripts/ci_config.py assemble --root .
```

The workflows are `ci.yml`, `build.yml` and `icons.yml`. Their shape
is pinned by `workflow-contract.json` and checked with
`scripts/workflow_contract.py`, after installing
`tooling/requirements-workflow.txt`. The native CI jobs work as follows:

* Every native job builds the adapter and the engine.
* The Intel macOS job also fetches the pinned vendored ONNX Runtime and runs
  real conversions against it.
* The assembly job fetches the pinned models and runs lipo to create the
  universal binaries.
* Hosted 4D acceptance runs only when the repository variable
  `FOURD_ENABLED=true` is set.

### Release versions and tags

Releases use **prefix-free** SemVer tags: `0.1.0`, never `v0.1.0`. The
Dependency manager resolves the tag. The
[Follow 4D version](https://blog.4d.com/follow-4d-version-a-smarter-way-to-manage-your-dependencies/)
scheme uses host-aligned tags such as `20.2.3` (LTS) or `20R3.2` (R releases).
It is a different, deliberate choice, and this component does not use it.

Use **Actions → Build** on main with `mode` patch/minor/major (default patch)
to bump and synchronize source metadata, then build, accept and publish the prepared commit. Neither runs without
explicit authorization. Apple signing and notarization are required for every
release by `release-policy.json`; Windows binaries are signed through the pinned
central Azure Artifact Signing workflow, after this repository is enrolled.
Apple credentials, when required by policy, are set up by the user with
`scripts/set-release-secrets.sh`; see
[AGENTS.md](AGENTS.md#user-owned-credential-setup-and-reuse).

## Licensing

The component code and adapter are MIT; see [LICENSE](LICENSE). The bundled
engine, Rust crates, ONNX Runtime, models and fonts carry their own licenses.
Their notices are in `Resources/licenses/`, with an index in
[licenses/README.md](component/docling-4d/Resources/licenses/README.md), and
`Resources/models/`. tool4d is not bundled.


## Component package layout and releases

The authoritative component version is stored in the root `Info.plist` and is
synchronized with `package.json`, `template.json`, CLI metadata, documentation
and host contracts. Release archives contain `<repository>.4dbase/Contents/`
with `Contents/Info.plist` and the component resources under `Contents/`.

For tool4d 20.8 host acceptance only, `scripts/test_4d.py` stages a temporary
exact-byte runtime view with the archived `.4DZ`, `Resources`, and `Libraries`
adjacent to one another. This view is test-only and is never substituted for the
strict `Contents/`-based release ZIP.

Run **Build** on `main` with the optional semantic `mode` input (patch is the
default). One dispatch bumps and synchronizes the plist and other version
surfaces, commits the prepared source, validates that exact commit, and uses
the bumped version as the prefix-free tag. The former standalone version-bump
workflow is no longer used. Existing tags, releases and signing policy entries
are not rewritten.
