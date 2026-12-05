//! docling — the template-facing protocol adapter of the docling-4d component.
//!
//! It validates one versioned JSON request, maps it onto the exact flags of the
//! pinned upstream `docling-rs` engine, launches that sibling executable with an
//! argument vector and a controlled environment, and normalizes the result. It
//! contains no document-processing logic: parsing, OCR, layout, tables,
//! chunking and serialization are upstream Docling's.
//!
//!   docling --version
//!   docling --capabilities
//!   docling --request <request-file>

mod engine;
mod layout;
mod models;
mod protocol;
mod request;

use layout::Layout;
use protocol::{Failure, UPSTREAM_VERSION};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::path::Path;

/// Component version: the adapter is versioned with the component (Bump
/// version updates Cargo.toml and the contracts together).
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

const MAX_REQUEST_BYTES: u64 = 4 << 20;

fn invalid_arguments() -> Failure {
    Failure::invalid(
        "invalid_arguments",
        "expected --version, --capabilities or --request <request-file>",
    )
}

fn upstream_version(layout: &Layout) -> Result<(String, Vec<String>), Failure> {
    // "docling-rs 2.94.2 (chunking, mcp, heif)" — a dynamically loaded
    // runtime appends "; ONNX Runtime 1.31".
    let line = engine::query(layout, &["--version"])?;
    let line = line.lines().next().unwrap_or_default().trim().to_string();
    let rest = line.strip_prefix("docling-rs ").unwrap_or_default();
    let version = rest.split_whitespace().next().unwrap_or_default().to_string();
    let features = rest
        .split_once('(')
        .and_then(|(_, f)| f.split_once(')').map(|(inside, _)| inside))
        .map(|f| f.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect())
        .unwrap_or_default();
    if version != UPSTREAM_VERSION {
        return Err(Failure::runtime("missing_binary", "the bundled engine is not the pinned upstream version")
            .with("expected", UPSTREAM_VERSION)
            .with("reported", line));
    }
    Ok((version, features))
}

fn capabilities() -> Result<Value, Failure> {
    let layout = Layout::discover()?;
    let (version, upstream_features) = upstream_version(&layout)?;
    let formats = request::Formats::from_listing(&engine::query(&layout, &["--list-input-formats"])?);
    let outputs: Vec<String> = engine::query(&layout, &["--list-output-formats"])?
        .lines()
        .map(|l| l.trim().to_string())
        .collect();
    let v1_outputs: Vec<&str> = request::FORMATS.iter().copied().filter(|f| outputs.iter().any(|o| o == f)).collect();
    let presence = models::presence(&layout.models);
    let tokenizer = layout.tokenizer().is_file() && models::present(&layout.models, "chunk/");
    let runtime_present = layout.runtime.as_ref().is_some_and(|p| p.is_file());
    let runtime_ok = !layout::RUNTIME_REQUIRED || runtime_present;
    let ocr = models::present(&layout.models, "ocr_") && models::present(&layout.models, "layout_heron");
    let asr = models::present(&layout.models, "asr/");
    let audio = asr && formats.allowed.contains("wav");
    Ok(json!({
        "componentVersion": VERSION,
        "upstreamVersion": version,
        "upstreamFeatures": upstream_features,
        "inputFormats": formats.allowed.iter().collect::<Vec<_>>(),
        "excludedInputFormats": formats.excluded.iter().collect::<Vec<_>>(),
        "outputFormats": v1_outputs,
        "features": {
            "cpu": true,
            "ocr": ocr && runtime_ok,
            "chunking": v1_outputs.contains(&"chunks") && upstream_features.iter().any(|f| f == "chunking") && tokenizer,
            "audio": audio && runtime_ok,
            "batch": true
        },
        "resources": {
            "engine": true,
            "models": {
                "snapshot": models::snapshot(),
                "complete": presence.complete,
                "missing": presence.missing
            },
            "tokenizer": tokenizer,
            "onnxRuntime": {"required": layout::RUNTIME_REQUIRED, "present": runtime_present}
        },
        "platform": {"os": std::env::consts::OS, "arch": std::env::consts::ARCH}
    }))
}

fn read_request(path: &Path) -> Result<String, Failure> {
    let meta = std::fs::metadata(path).map_err(|e| {
        Failure::invalid("invalid_request", format!("cannot read the request file: {e}"))
            .with("path", path.to_string_lossy().into_owned())
    })?;
    if !meta.is_file() || meta.len() > MAX_REQUEST_BYTES {
        return Err(Failure::invalid("invalid_request", "the request file must be a regular file of at most 4 MiB")
            .with("path", path.to_string_lossy().into_owned()));
    }
    let mut body = String::new();
    std::fs::File::open(path)
        .and_then(|mut f| f.read_to_string(&mut body))
        .map_err(|e| Failure::invalid("invalid_request", format!("the request file is not readable UTF-8: {e}")))?;
    Ok(body)
}

/// Check that a produced file is a well-formed instance of its format.
fn validate_output(path: &Path, format: &str) -> Result<(), String> {
    let bytes = std::fs::read(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    match format {
        "md" => std::str::from_utf8(&bytes).map(|_| ()).map_err(|_| "Markdown output is not UTF-8".into()),
        "json" | "chunks" => {
            let value: Value = serde_json::from_slice(&bytes).map_err(|e| format!("{format} output is not JSON: {e}"))?;
            let object = value.as_object().ok_or_else(|| format!("{format} output is not a JSON object"))?;
            if format == "chunks" && !object.values().any(Value::is_array) {
                return Err("chunks output has no chunk record arrays".into());
            }
            Ok(())
        }
        "dclx" => {
            let tail = &bytes[bytes.len().saturating_sub(65_557)..];
            let eocd = tail.windows(4).any(|w| w == b"PK\x05\x06");
            if bytes.starts_with(b"PK\x03\x04") && eocd {
                Ok(())
            } else {
                Err("DCLX output is not a ZIP/OPC archive".into())
            }
        }
        _ => Err(format!("unknown format {format}")),
    }
}

fn stderr_text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

fn upstream_failure(outcome: &engine::Outcome, batch: bool) -> Failure {
    let stderr = stderr_text(&outcome.stderr);
    let code = outcome.status.code();
    let mut failure = if stderr.contains("ONNX Runtime library unavailable") {
        Failure::runtime("missing_onnxruntime", "the engine could not load ONNX Runtime")
    } else if stderr.contains("model not found at") {
        Failure::runtime("missing_models", "the engine could not find a required model")
    } else if code == Some(2) {
        Failure::invalid("invalid_options", "the engine rejected the request as a usage error")
    } else if batch {
        Failure::runtime("batch_failed", "at least one input of the batch failed")
    } else {
        Failure::runtime("conversion_failed", "Docling conversion failed")
    };
    if batch {
        let failures: Vec<String> = stderr
            .lines()
            .filter(|l| l.starts_with("error: "))
            .map(|l| l["error: ".len()..].to_string())
            .collect();
        failure = failure.with("failures", failures);
    }
    failure
        .with("upstreamExitCode", code)
        .with("upstreamStderr", stderr)
        .with("upstreamStdout", stderr_text(&outcome.stdout))
}

fn convert(request_path: &Path) -> Result<(Value, Vec<u8>), Failure> {
    let request = request::parse(&read_request(request_path)?)?;
    let layout = Layout::discover()?;
    layout.require_engine()?;
    layout.runtime_library()?;
    let listing = engine::query(&layout, &["--list-input-formats"])?;
    let formats = request::Formats::from_listing(&listing);
    let plan = request::plan(&request, &formats, &layout.tokenizer())?;
    models::verify(&layout.models)?;
    if request.cancel.as_ref().is_some_and(|marker| marker.exists()) {
        return Err(Failure::runtime("cancelled", "the conversion was cancelled before it started"));
    }
    let cwd = if request.is_batch() {
        request.output.clone()
    } else {
        request.output.parent().map(Path::to_path_buf).unwrap_or_else(std::env::temp_dir)
    };
    let command = engine::command(&layout, &plan.args, &cwd, true)?;
    let stdin = if plan.stdin { engine::Stdin::Inherit } else { engine::Stdin::Null };
    let outcome = engine::supervise(command, stdin, &engine::Supervision { timeout: request.timeout, cancel: request.cancel.clone() })?;
    if !outcome.status.success() {
        return Err(upstream_failure(&outcome, request.is_batch()));
    }
    if !request.is_batch() {
        if !request.output.is_file() {
            return Err(Failure::runtime("conversion_failed", "the engine reported success but wrote no output file")
                .with("outputPath", request.output.to_string_lossy().into_owned())
                .with("upstreamStderr", stderr_text(&outcome.stderr)));
        }
        validate_output(&request.output, &request.format).map_err(|reason| {
            Failure::runtime("conversion_failed", "the engine output is malformed")
                .with("reason", reason)
                .with("upstreamStderr", stderr_text(&outcome.stderr))
        })?;
        let value = json!({
            "format": request.format,
            "outputPath": request.output.to_string_lossy(),
            "upstreamVersion": UPSTREAM_VERSION
        });
        return Ok((value, outcome.stderr));
    }
    // Batch: every expected path must be reported by the engine, exist inside
    // the requested output directory and be a valid instance of the format.
    let reported: std::collections::BTreeSet<String> = stderr_text(&outcome.stdout)
        .lines()
        .map(|l| l.trim_end_matches('\r').to_string())
        .filter(|l| !l.is_empty())
        .collect();
    let expected: std::collections::BTreeSet<String> =
        plan.batch.iter().map(|(_, out)| out.to_string_lossy().into_owned()).collect();
    if reported != expected {
        return Err(Failure::runtime("batch_failed", "the engine's reported outputs do not match the batch inputs")
            .with("expected", expected.into_iter().collect::<Vec<_>>())
            .with("reported", reported.into_iter().collect::<Vec<_>>())
            .with("upstreamStderr", stderr_text(&outcome.stderr)));
    }
    let mut outputs = Vec::with_capacity(plan.batch.len());
    for (input, output) in &plan.batch {
        let inside = output.starts_with(&request.output)
            && !output.components().any(|c| matches!(c, std::path::Component::ParentDir));
        if !inside || !output.is_file() {
            return Err(Failure::runtime("batch_failed", "a batch output is missing or outside the output directory")
                .with("outputPath", output.to_string_lossy().into_owned()));
        }
        validate_output(output, &request.format).map_err(|reason| {
            Failure::runtime("batch_failed", "a batch output is malformed")
                .with("outputPath", output.to_string_lossy().into_owned())
                .with("reason", reason)
        })?;
        outputs.push(json!({"inputPath": input.to_string_lossy(), "outputPath": output.to_string_lossy()}));
    }
    let value = json!({"format": request.format, "outputs": outputs, "upstreamVersion": UPSTREAM_VERSION});
    Ok((value, outcome.stderr))
}

fn run() -> i32 {
    let args: Vec<String> = match std::env::args_os().skip(1).map(|a| a.into_string()).collect() {
        Ok(args) => args,
        Err(_) => return protocol::emit_failure(&invalid_arguments()),
    };
    match args.iter().map(String::as_str).collect::<Vec<_>>().as_slice() {
        ["--version"] => {
            print!("{}", protocol::line(&protocol::version_json()));
            let _ = std::io::stdout().flush();
            0
        }
        ["--capabilities"] => match capabilities() {
            Ok(value) => protocol::emit_success(value),
            Err(failure) => protocol::emit_failure(&failure),
        },
        ["--request", path] if !path.is_empty() => match convert(Path::new(path)) {
            Ok((value, diagnostics)) => {
                // Upstream warnings are diagnostics, not failure: forward them.
                if !diagnostics.is_empty() {
                    let mut err = std::io::stderr().lock();
                    let _ = err.write_all(&diagnostics);
                    let _ = err.flush();
                }
                protocol::emit_success(value)
            }
            Err(failure) => protocol::emit_failure(&failure),
        },
        _ => protocol::emit_failure(&invalid_arguments()),
    }
}

fn main() {
    std::process::exit(run());
}
