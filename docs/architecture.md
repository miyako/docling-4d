# Architecture

```
4D host process
 └─ cs.docling.Docling            (component class, public API, option validation)
     ├─ cs._DoclingJobs           (Storage.docling_4d shared registry: async jobs, FIFO, cancel)
     └─ cs._CLI → cs._Process     (generic: resolve Resources/bin, quote argv, SystemWorker)
          └─ Resources/bin/<OS>/docling          adapter (Rust, this repository's cli/)
               └─ Resources/bin/<OS>/docling-rs  engine (docling.rs v2.94.2, unmodified)
                    ├─ Resources/models/          ONNX models, tokenizer, fonts
                    └─ libonnxruntime.dylib       (Intel macOS only, via ORT_DYLIB_PATH)
```

## Boundaries

* **4D layer** (`Docling.4dm`):
  * Validates the source type, options (§9 of the spec), filenames and
    destinations before launch.
  * Writes a request file into a per-job temporary folder
    (`Temporary folder/docling-4d-<uuid>/`).
  * Runs the adapter with `SystemWorker` and turns the adapter's output into
    4D values (Text, Object, `4D.Blob`, `File`, or a Collection of mappings).
  * The generic `_CLI`, `_Process` and `_CaptureError` classes know nothing
    about Docling. `_Process.run()` adds a finite timeout, stdin (Blob or
    Text), polling cancellation and a grace period before
    `SystemWorker.terminate()`.
* **Adapter** (`cli/`):
  * Accepts exactly `--version`, `--capabilities` and `--request <file>`.
  * Validates the request again, with errors that name the field and value.
  * Locates the engine, models and runtime relative to its own executable.
  * Checks the model bundle against the embedded `cli/models-manifest.json`
    (sizes and SHA-256).
  * Builds a fixed engine argument list, always including `--no-progress` and
    `--no-url-fetch`. There is no raw-argument passthrough.
  * Forwards stdin for Blob/Text input.
  * Enforces the timeout, and watches the cancel marker file to stop the engine.
  * Verifies that every output stays inside the requested path or directory.
* **Engine**: unmodified upstream `docling-cli` binary (`docling-rs`), built
  from the pinned submodule with `cargo build --locked`.

The adapter controls the engine's environment:

* It removes every inherited `DOCLING_*`, `ORT_*` and `RUST_LOG` variable.
* It then sets:
  * `DOCLING_RS_EP=cpu`
  * `ORT_DISABLE_TELEMETRY=1`: ONNX Runtime ≥ 1.29 has active usage telemetry
    on macOS and Linux, which would upload to Microsoft's OneCollector and persist a device ID
  * `DOCLING_RS_MODELS_VERIFY=require`
  * `DOCLING_RS_SYSTEM_FONTS=0`
  * `DOCLING_RS_MODELS_DIR`
  * `DOCLING_CHUNK_TOKENIZER`
  * `DOCLING_RS_FONT_DIRS`
  * on Intel macOS only, `ORT_DYLIB_PATH`
* Its working directory is the system temporary directory.

## Protocol v1

Every adapter response is one compact UTF-8 JSON object followed by one LF.
Success goes to stdout with exit 0. Failure goes to stderr with empty stdout:
exit 2 for an invalid request, exit 1 for a runtime failure.

```json
{"protocol":1,"version":"0.1.0"}
{"protocol":1,"value":{...}}
{"protocol":1,"error":{"code":"invalid_options","message":"options.strict: is only valid with output format md","details":{"field":"options.strict","value":true}}}
```

### Request file (`--request <file>`)

```json
{
  "protocol": 1,
  "operation": "convert",
  "input":   {"kind": "file", "path": "/abs/report.pdf"},
  "output":  {"format": "md", "path": "/abs/tmp/out/report.md"},
  "options": {"pages": "1-5", "ocr": true, "textLayerOnly": false, "tableFormer": true,
              "ocrLang": "en", "images": "placeholder", "strict": false,
              "chunker": "hybrid", "chunkMaxTokens": 256},
  "control": {"timeoutMs": 600000, "cancelPath": "/abs/tmp/cancel"}
}
```

| `operation` | `input.kind` | input fields | output field |
|---|---|---|---|
| `convert` | `file` | `path` | `path` |
| `convert` | `stdin` | `filename` (required), `from`, `mimeType`; bytes on stdin | `path` |
| `batch` | `files` | `paths` (nonempty array) | `directory` |
| `batch` | `folder` | `path` | `directory` |

Request rules:

* Unknown properties are rejected at every level.
* All paths must be absolute and local. URL grammar (`://`, `data:`, `file:`)
  is refused.
* `format` must be one of `md`, `json`, `chunks`, `dclx`.
* Video formats and `video/*` media types return `unsupported_input`.

### Responses

| Operation | `value` |
|---|---|
| `--capabilities` | `{componentVersion, upstreamVersion, upstreamFeatures, inputFormats, excludedInputFormats, outputFormats, features, resources:{engine, models:{snapshot, complete, missing}, tokenizer, onnxRuntime:{required, present}}, platform}` |
| `convert` | `{format, outputPath, upstreamVersion}` |
| `batch` | `{format, outputs:[{inputPath, outputPath}], upstreamVersion}` |

The adapter checks a convert result before reporting success:

* JSON and chunks outputs must parse as a JSON object.
* DCLX outputs must start with the ZIP magic.

Batch outputs are matched one-to-one with the inputs. Each output path is
derived the way upstream derives it, and must lie inside `output.directory`.

### Error codes

Adapter codes:

* `invalid_arguments`
* `invalid_request`
* `invalid_input`
* `invalid_options`
* `invalid_path`
* `unsupported_input`
* `unsupported_output`
* `missing_binary`
* `missing_onnxruntime`
* `missing_models`
* `models_corrupt`
* `conversion_failed`
* `batch_failed`
* `timeout`
* `cancelled`
* `io_error`

The 4D layer passes these codes through. It adds `launch_failed`,
`unsupported_platform` and `malformed_protocol`, and maps process outcomes
(missing adapter, killed after timeout, cancel) onto the stable codes. See
[Docling.md](../component/docling-4d/Documentation/Classes/Docling.md#results).

## Async jobs

`convertAsync` works as follows:

1. It registers the job in `Storage.docling_4d.jobs` (shared object, `Use`/`End use`).
2. It calls `CALL WORKER("docling_job_<id>"; Formula(...))`.
3. It returns `{ok:True; jobId; status:"queued"}`.

The worker then runs the job:

1. It creates a fresh `Docling` instance and waits its turn: one active job per
   owning instance, in FIFO order.
2. It runs the same `_convert` path as the synchronous API.
3. It calls the callback exactly once, under local error capture.
4. It removes the job and kills its own worker.

Cancellation and termination:

* `cancel` marks the job and writes the cancel marker, which the adapter polls.
  `_Process` also stops the `SystemWorker` after a 5 s grace period.
* `terminate` cancels every registered job, waits up to the given time, then
  calls `KILL WORKER` on any worker still alive and removes the temporary folders.
