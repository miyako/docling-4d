# Docling

`cs.docling.Docling` converts local documents with the bundled
[docling.rs](https://github.com/docling-project/docling.rs) v2.94.2 engine and
CPU models. It returns Markdown, DoclingDocument JSON, chunks or DCLX archives.
Nothing is downloaded at runtime. Inside the component the class is `cs.Docling`.
Underscore-prefixed classes and members are internal.

## Construction

```4d
var $docling : cs.docling.Docling
$docling:=cs.docling.Docling.new()                  // auto-detected target
$docling:=cs.docling.Docling.new("macOS-universal")  // explicit (tests)
$docling:=cs.docling.Docling.new("Windows-x64")
```

Only `macOS-universal` and `Windows-x64` exist. Any other target, including
Windows ARM64, makes every call fail with `unsupported_platform` before
anything is launched.

## Methods

| Method | Source | Notes |
|---|---|---|
| `convertFile(file : 4D.File; options : Object) : Object` | one local file | The file must exist. A Text path is rejected (`invalid_input`). |
| `convertBlob(blob : Blob; filename : Text; options : Object) : Object` | bytes sent over stdin | `filename` is required: a bare original name such as `"report.pdf"`, not a path. |
| `convertText(text : Text; filename : Text; options : Object) : Object` | UTF-8 text sent over stdin | `filename` (e.g. `"notes.md"`, `"page.html"`) gives the format. |
| `convertBatch(files : Collection; options : Object) : Object` | nonempty Collection of `4D.File` | One engine process (`--jobs 1 --abort-on-error`). Output is always files. |
| `convertFolder(folder : 4D.Folder; options : Object) : Object` | a folder, recursively | Upstream `--input DIR --output DIR`. The relative tree is preserved. Output is always files. |
| `convertAsync(source; options : Object; callback : 4D.Function) : Object` | any of the above | Returns `{ok:True; jobId; status:"queued"}` immediately. For Blob/Text sources, pass `options.filename`. |
| `cancel(jobId : Text) : Boolean` | | `True` when a known queued or running job was cancelled. |
| `jobs() : Collection` | | This instance's jobs: `{jobId; status; createdAt; startedAt?; finishedAt?}`. |
| `terminate(waitMs : Integer) : Object` | | Stops every job of every instance in the process. Works on a **fresh** instance, for example in `On Exit`. Waits at most `waitMs` (default 15000). Succeeds when nothing is running. |
| `version() : Object` | | `value` = `{"protocol":1,"version":"0.1.15"}`, the adapter/component version. |
| `capabilities() : Object` | | `value` holds `componentVersion`, `upstreamVersion`, `inputFormats`, `excludedInputFormats`, `outputFormats`, `features`, `resources` (engine, model snapshot completeness, tokenizer, ONNX Runtime) and `platform`. It neither converts nor downloads anything. |

Every source passed as a Text is treated as content (`convertText`), never as a
path. URLs (`http(s):`, `file:`, `data:`) are never fetched.

## Options

Pass one Object. Options are validated in 4D before launch and again by the
adapter. Unknown keys and wrong types return `invalid_options`, and the error
names the field and the value.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `to` | Text | `"md"` | Output format: `md`, `json`, `chunks` or `dclx`. Anything else returns `unsupported_output`. |
| `output` | Text | `"value"` (`"file"` for batch, folder or a `destination`) | `value` or `file`. |
| `destination` | File (Folder for batch/folder) | none | Where to write. Implies `output:"file"`. The parent folder must exist. |
| `overwrite` | Boolean | `False` | Allow replacing an existing destination. |
| `filename` | Text | none | Blob/Text only: bare original name. It must equal the `filename` argument when both are given. |
| `from` | Text | none | Upstream input-format id (e.g. `"docx"`), for ambiguous names. |
| `mimeType` | Text | none | Media type for extensionless stdin input. `video/*` is refused. |
| `pages` | Text | none | `"3"` or `"1-5"` (1-based, start ≤ end). |
| `ocr` | Boolean | `True` | `False` disables OCR. |
| `textLayerOnly` | Boolean | `False` | Uses only the PDF text layer and skips layout/OCR models. This is **not** equivalent to a full conversion. |
| `tableFormer` | Boolean | `True` | `False` disables table structure recognition. |
| `ocrLang` | Text | none | OCR language code such as `"en"`. |
| `images` | Text | `"placeholder"` | `placeholder` or `embedded`. |
| `strict` | Boolean | `False` | Markdown only. |
| `chunker` | Text | upstream default | `to:"chunks"` only: `hierarchical` or `hybrid`. |
| `chunkMaxTokens` | Integer | 256 (upstream) | `to:"chunks"` with hybrid chunking only. Positive integer. |
| `timeoutMs` | Integer | `600000` | Wall-clock limit for the conversion. The process gets 30 s more to report it. |
| `keepTemp` | Boolean | `False` | Keep the per-job temporary folder after a failure, for diagnostics. |

## Output typing

| `to` | `output:"value"` | `output:"file"` |
|---|---|---|
| `md` | Text (UTF-8 Markdown) | `4D.File` |
| `json` | Object (DoclingDocument) | `4D.File` |
| `chunks` | Object (`hierarchical` and/or `hybrid` records with `text`, `headings`, `doc_items`, `contextualize`) | `4D.File` |
| `dclx` | `4D.Blob` (ZIP/OPC, starts with `PK`) | `4D.File` |

Batch and folder results return a Collection of `{input : 4D.File; output : 4D.File}`
in `value`. Outputs land in `destination`, or in a temporary folder that the
caller then owns. A batch either fully succeeds or returns `batch_failed` or
`conversion_failed`, never a partial success. An existing destination file is
not replaced unless `overwrite` is true. That check runs before anything is copied.

The file-output paths behave as follows:

* With `output:"file"` and no destination, the caller owns the returned
  temporary file.
* With a destination, the file is written there.
* Value outputs are read, then their temporary files are removed.

DCLX is a reusable cache. Convert once with `to:"dclx"`, then pass the `.dclx`
file to `convertFile` with `to:"md"`, `"json"` or `"chunks"` to skip the
original layout and OCR work. Output is not promised to be byte-identical to a
direct conversion.

## Results

Synchronous results and async callback results use the same schema.

```4d
// success
{ok:True; exitCode:0; stdout:"<adapter JSON line>"; stderr:"<engine diagnostics>";
 value:<Text|Object|Blob|File|Collection>;
 meta:{format:"md"; upstreamVersion:"2.94.2"; sourceName:"report.pdf"; durationMs:1234}}
// failure
{ok:False; stdout:""; stderr:"..."; exitCode:1;   // exitCode only when the process really exited
 error:{code:"conversion_failed"; message:"Docling conversion failed";
        details:{adapterError:{...}; upstreamExitCode:1; process:{...}}}}
```

| Code | Meaning |
|---|---|
| `unsupported_platform` | No binary for this target. |
| `missing_binary` | Adapter or engine missing from `Resources/bin`. |
| `missing_onnxruntime` | Intel macOS runtime library missing or not loadable. |
| `missing_models` / `models_corrupt` | A model, the tokenizer or the fonts are missing, or fail their SHA-256 check. |
| `invalid_input` | Wrong source type, missing file or filename, or a path given as a filename. |
| `unsupported_input` | A format outside the v1 policy (video, archives). |
| `unsupported_output` | `to` is not one of the four formats. |
| `invalid_options` | Unknown or malformed option, or an option used in the wrong combination. |
| `invalid_path` | Missing destination folder, existing destination, or destination equal to the input. |
| `conversion_failed` | The engine failed. Its exit code and stderr are in `details`. |
| `batch_failed` | A batch input failed, or the outputs did not match the inputs. |
| `timeout` | `timeoutMs` exceeded. The process was stopped and temporary files removed. |
| `cancelled` | `cancel()` or `terminate()` stopped the job. |
| `malformed_protocol` | Adapter output was not valid protocol v1. |
| `io_error` | Temporary or output file read/write failure. |
| `launch_failed` | The adapter process could not be started. |

## Asynchronous semantics

* Each job runs in its own `CALL WORKER` worker with its own `SystemWorker`.
  Job state lives in the shared `Storage.docling_4d` registry, not in a PID map.
* One instance runs one conversion at a time, and later jobs wait their turn
  (FIFO). Separate instances do not wait for each other.
* The callback runs in the job's worker. It is called **exactly once** with the
  final result: success, failure, timeout or cancellation (`error.code:"cancelled"`).
  The callback does not run in the caller's process: send results back with
  `CALL FORM`, `CALL WORKER` or `Storage`.
* Cancellation is delivered as follows:
  * The adapter gets a marker file and stops the engine.
  * If the adapter has not exited after 5 seconds, `SystemWorker.terminate()`
    is used.
  * Temporary files are removed unless `keepTemp` is set.
* A validation failure in `convertAsync` is also delivered through the callback,
  after the handle has been returned.

The host must drain outstanding jobs in its `On Exit` database method before
4D shuts down. Without this cleanup, shutdown can abort workers before their
callbacks run.

```4d
// On Exit
cs.docling.Docling.new().terminate(10000)
```

## Example

```4d
var $docling : cs.docling.Docling
var $result : Object
$docling:=cs.docling.Docling.new()
$result:=$docling.convertFile(File("/RESOURCES/report.pdf"); New object("to"; "json"))
If ($result.ok)
	// $result.value is an Object (DoclingDocument)
Else
	ALERT($result.error.code+": "+$result.error.message)
End if
```
