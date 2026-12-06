//! Request file schema (protocol 1): strict validation that names the
//! offending field, then mapping onto the exact pinned docling-rs flags.

use crate::protocol::Failure;
use serde_json::{Map, Value};
use std::collections::{BTreeSet, HashMap};
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub const FORMATS: [&str; 4] = ["md", "json", "chunks", "dclx"];
pub const DEFAULT_TIMEOUT_MS: u64 = 600_000;
const MAX_TIMEOUT_MS: u64 = 86_400_000;
const MAX_BATCH: usize = 10_000;

/// Input extensions the v1 capability policy refuses although the engine
/// lists them: video needs an external FFmpeg runtime that is not bundled;
/// `zip` expands into several documents (ambiguous single-output mapping);
/// `sdc` only routes to an upstream "save as .ods" error.
pub const EXCLUDED_EXTENSIONS: [&str; 9] = ["mp4", "avi", "mov", "mkv", "webm", "mpeg", "mpg", "zip", "sdc"];

#[derive(Debug, Clone, PartialEq)]
pub enum Source {
    File(PathBuf),
    Stdin,
    Files(Vec<PathBuf>),
    Folder(PathBuf),
}

#[derive(Debug, Clone)]
pub struct Options {
    pub pages: Option<String>,
    pub ocr: bool,
    pub text_layer_only: bool,
    pub table_former: bool,
    pub ocr_lang: Option<String>,
    pub images: String,
    pub strict: bool,
    pub chunker: Option<String>,
    pub chunk_max_tokens: Option<u64>,
}

#[derive(Debug, Clone)]
pub struct Request {
    pub source: Source,
    pub filename: Option<String>,
    pub from: Option<String>,
    pub mime_type: Option<String>,
    pub format: String,
    /// Output file (convert) or output directory (batch).
    pub output: PathBuf,
    pub options: Options,
    pub timeout: Duration,
    pub cancel: Option<PathBuf>,
}

impl Request {
    pub fn is_batch(&self) -> bool {
        matches!(self.source, Source::Files(_) | Source::Folder(_))
    }
}

fn object<'a>(value: &'a Value, field: &str) -> Result<&'a Map<String, Value>, Failure> {
    value.as_object().ok_or_else(|| Failure::field("invalid_request", field, value, "must be an object"))
}

fn only(map: &Map<String, Value>, prefix: &str, allowed: &[&str]) -> Result<(), Failure> {
    for (key, value) in map {
        if !allowed.contains(&key.as_str()) {
            let field = if prefix.is_empty() { key.clone() } else { format!("{prefix}.{key}") };
            let code = if prefix == "options" { "invalid_options" } else { "invalid_request" };
            return Err(Failure::field(code, &field, value, "unknown property"));
        }
    }
    Ok(())
}

fn present<'a>(map: &'a Map<String, Value>, key: &str) -> Option<&'a Value> {
    map.get(key).filter(|value| !value.is_null())
}

fn text(map: &Map<String, Value>, key: &str, field: &str, code: &'static str) -> Result<Option<String>, Failure> {
    match present(map, key) {
        None => Ok(None),
        Some(Value::String(value)) => {
            if value.contains('\0') {
                return Err(Failure::field(code, field, &Value::from(value.replace('\0', "\\0")), "NUL is not permitted"));
            }
            Ok(Some(value.clone()))
        }
        Some(other) => Err(Failure::field(code, field, other, "must be a string")),
    }
}

fn boolean(map: &Map<String, Value>, key: &str, default: bool) -> Result<bool, Failure> {
    match present(map, key) {
        None => Ok(default),
        Some(Value::Bool(value)) => Ok(*value),
        Some(other) => Err(Failure::field("invalid_options", &format!("options.{key}"), other, "must be a boolean")),
    }
}

fn absolute(value: Option<String>, field: &str, code: &'static str) -> Result<PathBuf, Failure> {
    let value = value.ok_or_else(|| Failure::field(code, field, &Value::Null, "is required"))?;
    if value.is_empty() || !Path::new(&value).is_absolute() {
        return Err(Failure::field(code, field, &Value::from(value), "must be an absolute local path"));
    }
    if value.contains("://") || value.starts_with("data:") || value.starts_with("file:") {
        return Err(Failure::field(code, field, &Value::from(value), "URLs are not accepted (local paths only)"));
    }
    Ok(PathBuf::from(value))
}

fn bare_filename(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 255
        && value != "."
        && value != ".."
        && !value.contains(['/', '\\', '\0'])
        && !value.chars().any(char::is_control)
}

fn page_range(value: &str) -> bool {
    let number = |s: &str| -> Option<u64> {
        if s.is_empty() || s.len() > 6 || !s.bytes().all(|b| b.is_ascii_digit()) || s.starts_with('0') {
            return None;
        }
        s.parse().ok()
    };
    match value.split_once('-') {
        None => number(value).is_some(),
        Some((start, end)) => matches!((number(start), number(end)), (Some(a), Some(b)) if a <= b),
    }
}

fn identifier(value: &str) -> bool {
    !value.is_empty() && value.len() <= 32 && value.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn language(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 35
        && value.bytes().next().is_some_and(|b| b.is_ascii_alphabetic())
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_' || b == b'+')
}

fn media_type(value: &str) -> bool {
    let valid = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"+-._".contains(&b));
    matches!(value.split_once('/'), Some((kind, sub)) if valid(kind) && valid(sub)) && value.len() <= 127
}

fn parse_options(value: Option<&Value>, format: &str) -> Result<Options, Failure> {
    let empty = Map::new();
    let map = match value {
        None | Some(Value::Null) => &empty,
        Some(other) => other
            .as_object()
            .ok_or_else(|| Failure::field("invalid_options", "options", other, "must be an object"))?,
    };
    only(map, "options", &["pages", "ocr", "textLayerOnly", "tableFormer", "ocrLang", "images", "strict", "chunker", "chunkMaxTokens"])?;
    let pages = text(map, "pages", "options.pages", "invalid_options")?;
    if let Some(pages) = &pages {
        if !page_range(pages) {
            return Err(Failure::field("invalid_options", "options.pages", &Value::from(pages.clone()), "must be a 1-based page or range such as \"3\" or \"1-5\""));
        }
    }
    let ocr_lang = text(map, "ocrLang", "options.ocrLang", "invalid_options")?;
    if let Some(lang) = &ocr_lang {
        if !language(lang) {
            return Err(Failure::field("invalid_options", "options.ocrLang", &Value::from(lang.clone()), "must be a nonempty language code such as \"en\""));
        }
    }
    let images = text(map, "images", "options.images", "invalid_options")?.unwrap_or_else(|| "placeholder".into());
    if images != "placeholder" && images != "embedded" {
        return Err(Failure::field("invalid_options", "options.images", &Value::from(images), "must be \"placeholder\" or \"embedded\""));
    }
    let strict = boolean(map, "strict", false)?;
    if strict && format != "md" {
        return Err(Failure::field("invalid_options", "options.strict", &Value::Bool(true), "is only valid with output format md"));
    }
    let chunker = text(map, "chunker", "options.chunker", "invalid_options")?;
    if let Some(kind) = &chunker {
        if format != "chunks" {
            return Err(Failure::field("invalid_options", "options.chunker", &Value::from(kind.clone()), "is only valid with output format chunks"));
        }
        if kind != "hierarchical" && kind != "hybrid" {
            return Err(Failure::field("invalid_options", "options.chunker", &Value::from(kind.clone()), "must be \"hierarchical\" or \"hybrid\""));
        }
    }
    let chunk_max_tokens = match present(map, "chunkMaxTokens") {
        None => None,
        Some(value) => {
            let tokens = value.as_u64().filter(|n| (1..=1_000_000).contains(n)).ok_or_else(|| {
                Failure::field("invalid_options", "options.chunkMaxTokens", value, "must be a positive integer (at most 1000000)")
            })?;
            if format != "chunks" {
                return Err(Failure::field("invalid_options", "options.chunkMaxTokens", value, "is only valid with output format chunks"));
            }
            if chunker.as_deref() == Some("hierarchical") {
                return Err(Failure::field("invalid_options", "options.chunkMaxTokens", value, "is only valid for hybrid chunking"));
            }
            Some(tokens)
        }
    };
    Ok(Options {
        pages,
        ocr: boolean(map, "ocr", true)?,
        text_layer_only: boolean(map, "textLayerOnly", false)?,
        table_former: boolean(map, "tableFormer", true)?,
        ocr_lang,
        images,
        strict,
        chunker,
        chunk_max_tokens,
    })
}

/// Structural validation, independent of the engine and the file system's
/// contents except for the output destination rules.
pub fn parse(text_body: &str) -> Result<Request, Failure> {
    let root: Value = serde_json::from_str(text_body)
        .map_err(|e| Failure::invalid("invalid_request", format!("request is not valid JSON: {e}")))?;
    let map = object(&root, "request")?;
    only(map, "", &["protocol", "operation", "input", "output", "options", "control"])?;
    match map.get("protocol") {
        Some(Value::Number(n)) if n.as_u64() == Some(1) => {}
        other => return Err(Failure::field("invalid_request", "protocol", other.unwrap_or(&Value::Null), "must be 1")),
    }
    let operation = text(map, "operation", "operation", "invalid_request")?.unwrap_or_default();
    if operation != "convert" && operation != "batch" {
        return Err(Failure::field("invalid_request", "operation", &Value::from(operation), "must be \"convert\" or \"batch\""));
    }
    let input = object(map.get("input").unwrap_or(&Value::Null), "input")?;
    only(input, "input", &["kind", "path", "paths", "filename", "from", "mimeType"])?;
    let output = object(map.get("output").unwrap_or(&Value::Null), "output")?;
    only(output, "output", &["format", "path", "directory"])?;

    let format = text(output, "format", "output.format", "unsupported_output")?.unwrap_or_default();
    if !FORMATS.contains(&format.as_str()) {
        return Err(Failure::field("unsupported_output", "output.format", &Value::from(format), "must be one of md, json, chunks, dclx"));
    }
    let kind = text(input, "kind", "input.kind", "invalid_input")?.unwrap_or_default();
    let filename = text(input, "filename", "input.filename", "invalid_input")?;
    if let Some(name) = &filename {
        if !bare_filename(name) {
            return Err(Failure::field("invalid_input", "input.filename", &Value::from(name.clone()), "must be a file name, not a path"));
        }
    }
    let from = text(input, "from", "input.from", "invalid_options")?.map(|f| f.trim().trim_start_matches('.').to_ascii_lowercase());
    if let Some(value) = &from {
        if !identifier(value) {
            return Err(Failure::field("invalid_options", "input.from", &Value::from(value.clone()), "must be an input-format identifier such as \"pdf\""));
        }
    }
    let mime_type = text(input, "mimeType", "input.mimeType", "invalid_options")?.map(|m| m.trim().to_ascii_lowercase());
    if let Some(value) = &mime_type {
        if !media_type(value) {
            return Err(Failure::field("invalid_options", "input.mimeType", &Value::from(value.clone()), "must be a media type such as application/pdf"));
        }
        if value.starts_with("video/") {
            return Err(Failure::field("unsupported_input", "input.mimeType", &Value::from(value.clone()), "video input is not supported in v1"));
        }
    }
    let reject = |key: &str| -> Result<(), Failure> {
        match present(input, key) {
            Some(value) => Err(Failure::field("invalid_request", &format!("input.{key}"), value, &format!("is not valid for input.kind {kind:?}"))),
            None => Ok(()),
        }
    };
    let source = match (operation.as_str(), kind.as_str()) {
        ("convert", "file") => {
            reject("paths")?;
            Source::File(absolute(text(input, "path", "input.path", "invalid_input")?, "input.path", "invalid_input")?)
        }
        ("convert", "stdin") => {
            reject("paths")?;
            reject("path")?;
            if filename.is_none() {
                return Err(Failure::field("invalid_input", "input.filename", &Value::Null, "is required for stdin input"));
            }
            Source::Stdin
        }
        ("batch", "files") => {
            for key in ["path", "filename", "from", "mimeType"] {
                reject(key)?;
            }
            let items = present(input, "paths")
                .and_then(Value::as_array)
                .filter(|items| !items.is_empty() && items.len() <= MAX_BATCH)
                .ok_or_else(|| Failure::field("invalid_input", "input.paths", input.get("paths").unwrap_or(&Value::Null), "must be a nonempty array of absolute paths"))?;
            let mut paths = Vec::with_capacity(items.len());
            for (index, item) in items.iter().enumerate() {
                let field = format!("input.paths[{index}]");
                let value = match item {
                    Value::String(s) if !s.contains('\0') => Some(s.clone()),
                    other => return Err(Failure::field("invalid_input", &field, other, "must be a string without NUL")),
                };
                paths.push(absolute(value, &field, "invalid_input")?);
            }
            Source::Files(paths)
        }
        ("batch", "folder") => {
            for key in ["paths", "filename", "from", "mimeType"] {
                reject(key)?;
            }
            Source::Folder(absolute(text(input, "path", "input.path", "invalid_input")?, "input.path", "invalid_input")?)
        }
        _ => {
            return Err(Failure::field("invalid_input", "input.kind", &Value::from(kind.clone()), &format!("is not valid for operation {operation:?} (convert: file|stdin, batch: files|folder)")))
        }
    };
    let output_path = if operation == "convert" {
        if let Some(value) = present(output, "directory") {
            return Err(Failure::field("invalid_request", "output.directory", value, "is only valid for batch"));
        }
        absolute(text(output, "path", "output.path", "invalid_path")?, "output.path", "invalid_path")?
    } else {
        if let Some(value) = present(output, "path") {
            return Err(Failure::field("invalid_request", "output.path", value, "is not valid for batch (use output.directory)"));
        }
        absolute(text(output, "directory", "output.directory", "invalid_path")?, "output.directory", "invalid_path")?
    };
    let options = parse_options(map.get("options"), &format)?;
    if !matches!(map.get("control"), None | Some(Value::Null)) {
        object(&map["control"], "control")?;
    }
    let empty = Map::new();
    let control = map.get("control").and_then(Value::as_object).unwrap_or(&empty);
    only(control, "control", &["timeoutMs", "cancelPath"])?;
    let timeout = match present(control, "timeoutMs") {
        None => DEFAULT_TIMEOUT_MS,
        Some(value) => value
            .as_u64()
            .filter(|n| (1..=MAX_TIMEOUT_MS).contains(n))
            .ok_or_else(|| Failure::field("invalid_options", "control.timeoutMs", value, "must be a positive integer of milliseconds (at most 86400000)"))?,
    };
    let cancel = match text(control, "cancelPath", "control.cancelPath", "invalid_request")? {
        None => None,
        some => Some(absolute(some, "control.cancelPath", "invalid_request")?),
    };
    Ok(Request {
        source,
        filename,
        from,
        mime_type,
        format,
        output: output_path,
        options,
        timeout: Duration::from_millis(timeout),
        cancel,
    })
}

/// The engine's input-format identifiers minus the v1 exclusions.
pub struct Formats {
    pub allowed: BTreeSet<String>,
    pub excluded: BTreeSet<String>,
}

impl Formats {
    pub fn from_listing(listing: &str) -> Formats {
        let mut allowed = BTreeSet::new();
        let mut excluded = BTreeSet::new();
        for line in listing.lines().map(str::trim).filter(|l| !l.is_empty()) {
            if EXCLUDED_EXTENSIONS.contains(&line) {
                excluded.insert(line.to_string());
            } else {
                allowed.insert(line.to_string());
            }
        }
        for extra in EXCLUDED_EXTENSIONS {
            excluded.insert(extra.to_string());
        }
        Formats { allowed, excluded }
    }

    fn known(&self, ext: &str) -> bool {
        self.allowed.contains(ext) || self.excluded.contains(ext)
    }
}

fn extension(name: &Path) -> Option<String> {
    name.extension().map(|e| e.to_string_lossy().to_ascii_lowercase()).filter(|e| !e.is_empty())
}

fn display(path: &Path) -> Value {
    Value::from(path.to_string_lossy().into_owned())
}

/// Format hints for one source: `--from`/`--mime-type` arguments or a
/// policy failure. `name` is the original file name.
fn hints(request: &Request, name: &Path, field: &str, formats: &Formats, stdin: bool) -> Result<Vec<OsString>, Failure> {
    if let Some(from) = &request.from {
        if formats.excluded.contains(from) {
            return Err(Failure::field("unsupported_input", "input.from", &Value::from(from.clone()), "is excluded by the v1 capability policy"));
        }
        if !formats.allowed.contains(from) {
            return Err(Failure::field("invalid_options", "input.from", &Value::from(from.clone()), "is not an input format of the pinned engine"));
        }
        return Ok(vec!["--from".into(), from.into()]);
    }
    match extension(name) {
        Some(ext) if formats.allowed.contains(&ext) => {
            // The engine sees stdin as `-`: name the format explicitly.
            Ok(if stdin { vec!["--from".into(), ext.into()] } else { Vec::new() })
        }
        Some(ext) if formats.excluded.contains(&ext) || request.mime_type.is_none() => Err(Failure::field(
            "unsupported_input",
            field,
            &display(name),
            &format!("extension .{ext} is not a supported v1 input format"),
        )),
        None if request.mime_type.is_none() => Err(Failure::field(
            "invalid_input",
            field,
            &display(name),
            "has no extension: pass from or mimeType",
        )),
        _ => Ok(vec!["--mime-type".into(), request.mime_type.clone().unwrap_or_default().into()]),
    }
}

/// Upstream's batch output rule (docling-cli `batch_out_path`).
pub fn batch_out_path(file: &Path, base: &Path, output: &Path, format: &str) -> PathBuf {
    let rel = file
        .strip_prefix(base)
        .map(Path::to_path_buf)
        .unwrap_or_else(|_| PathBuf::from(file.file_name().unwrap_or_default()));
    let ext = match format {
        "json" => "json",
        "dclx" => "dclx",
        "chunks" => "chunks.json",
        _ => "md",
    };
    output.join(rel).with_extension(ext)
}

fn sweep(directory: &Path, formats: &Formats, out: &mut Vec<PathBuf>) -> std::io::Result<()> {
    for entry in std::fs::read_dir(directory)? {
        let path = entry?.path();
        if path.is_dir() {
            sweep(&path, formats, out)?;
        } else if extension(&path).is_some_and(|ext| formats.known(&ext)) {
            out.push(path);
        }
    }
    Ok(())
}

#[derive(Debug)]
pub struct Plan {
    pub args: Vec<OsString>,
    pub stdin: bool,
    /// (input, expected output) pairs for a batch.
    pub batch: Vec<(PathBuf, PathBuf)>,
}

fn check_output_file(request: &Request) -> Result<(), Failure> {
    let output = &request.output;
    if output.exists() {
        return Err(Failure::field("invalid_path", "output.path", &display(output), "already exists"));
    }
    match output.parent() {
        Some(parent) if parent.is_dir() => {}
        _ => return Err(Failure::field("invalid_path", "output.path", &display(output), "parent directory does not exist")),
    }
    if let Source::File(input) = &request.source {
        let same = input == output
            || matches!((input.canonicalize(), output.parent().and_then(|p| p.canonicalize().ok())), (Ok(i), Some(p)) if output.file_name().map(|n| p.join(n)).as_ref() == Some(&i));
        if same {
            return Err(Failure::field("invalid_path", "output.path", &display(output), "must not overwrite the input"));
        }
    }
    Ok(())
}

pub fn plan(request: &Request, formats: &Formats, tokenizer: &Path) -> Result<Plan, Failure> {
    let mut args: Vec<OsString> = vec!["--no-progress".into(), "--no-url-fetch".into(), "--to".into(), request.format.clone().into()];
    let options = &request.options;
    if let Some(pages) = &options.pages {
        args.extend(["--pages".into(), pages.into()]);
    }
    if !options.ocr {
        args.push("--no-ocr".into());
    }
    if options.text_layer_only {
        args.push("--text-layer-only".into());
    }
    if !options.table_former {
        args.push("--no-table-former".into());
    }
    if let Some(lang) = &options.ocr_lang {
        args.extend(["--ocr-lang".into(), lang.into()]);
    }
    args.extend(["--images".into(), options.images.clone().into()]);
    if options.strict {
        args.push("--strict".into());
    }
    if request.format == "chunks" {
        args.extend(["--chunk-tokenizer".into(), tokenizer.as_os_str().to_owned()]);
        if let Some(kind) = &options.chunker {
            args.extend(["--chunker".into(), kind.into()]);
        }
        if let Some(tokens) = options.chunk_max_tokens {
            args.extend(["--chunk-max-tokens".into(), tokens.to_string().into()]);
        }
    }
    let mut batch = Vec::new();
    let mut stdin = false;
    match &request.source {
        Source::File(path) => {
            if !path.is_file() {
                return Err(Failure::field("invalid_input", "input.path", &display(path), "is not a readable file"));
            }
            check_output_file(request)?;
            args.extend(hints(request, path, "input.path", formats, false)?);
            args.extend(["--output-file".into(), request.output.as_os_str().to_owned(), path.as_os_str().to_owned()]);
        }
        Source::Stdin => {
            check_output_file(request)?;
            let name = PathBuf::from(request.filename.clone().unwrap_or_default());
            args.extend(hints(request, &name, "input.filename", formats, true)?);
            args.extend(["--output-file".into(), request.output.as_os_str().to_owned(), "-".into()]);
            stdin = true;
        }
        Source::Files(_) | Source::Folder(_) => {
            let output = &request.output;
            if !output.is_dir() {
                return Err(Failure::field("invalid_path", "output.directory", &display(output), "is not an existing directory"));
            }
            if std::fs::read_dir(output).map(|mut d| d.next().is_some()).unwrap_or(true) {
                return Err(Failure::field("invalid_path", "output.directory", &display(output), "must be empty"));
            }
            args.extend(["--output".into(), output.as_os_str().to_owned(), "--jobs".into(), "1".into(), "--abort-on-error".into()]);
            let (files, base): (Vec<(PathBuf, PathBuf)>, Option<PathBuf>) = match &request.source {
                Source::Files(paths) => {
                    let mut pairs = Vec::new();
                    for (index, path) in paths.iter().enumerate() {
                        let field = format!("input.paths[{index}]");
                        if !path.is_file() {
                            return Err(Failure::field("invalid_input", &field, &display(path), "is not a readable file"));
                        }
                        match extension(path) {
                            Some(ext) if formats.allowed.contains(&ext) => {}
                            _ => return Err(Failure::field("unsupported_input", &field, &display(path), "is not a supported v1 input format (batch inputs need a supported extension)")),
                        }
                        pairs.push((path.clone(), path.parent().map(Path::to_path_buf).unwrap_or_default()));
                    }
                    (pairs, None)
                }
                Source::Folder(dir) => {
                    if !dir.is_dir() {
                        return Err(Failure::field("invalid_input", "input.path", &display(dir), "is not an existing folder"));
                    }
                    if output.starts_with(dir) {
                        return Err(Failure::field("invalid_path", "output.directory", &display(output), "must not be inside the input folder"));
                    }
                    let mut found = Vec::new();
                    sweep(dir, formats, &mut found)
                        .map_err(|e| Failure::field("invalid_input", "input.path", &display(dir), &format!("cannot be read: {e}")))?;
                    found.sort();
                    let refused: Vec<String> = found
                        .iter()
                        .filter(|p| extension(p).is_some_and(|ext| formats.excluded.contains(&ext)))
                        .map(|p| p.to_string_lossy().into_owned())
                        .collect();
                    if !refused.is_empty() {
                        return Err(Failure::invalid("unsupported_input", "the folder contains files excluded by the v1 capability policy")
                            .with("field", "input.path")
                            .with("files", refused));
                    }
                    if found.is_empty() {
                        return Err(Failure::field("invalid_input", "input.path", &display(dir), "contains no convertible files"));
                    }
                    (found.into_iter().map(|f| (f, dir.clone())).collect(), Some(dir.clone()))
                }
                _ => unreachable!(),
            };
            let mut seen: HashMap<PathBuf, PathBuf> = HashMap::new();
            for (file, file_base) in &files {
                let out = batch_out_path(file, file_base, output, &request.format);
                if let Some(first) = seen.insert(out.clone(), file.clone()) {
                    return Err(Failure::invalid("invalid_path", "two inputs would be written to the same output file")
                        .with("inputs", vec![first.to_string_lossy().into_owned(), file.to_string_lossy().into_owned()])
                        .with("output", out.to_string_lossy().into_owned()));
                }
                batch.push((file.clone(), out));
            }
            match base {
                Some(dir) => args.extend(["--input".into(), dir.into_os_string()]),
                None => args.extend(files.into_iter().map(|(file, _)| file.into_os_string())),
            }
        }
    }
    Ok(Plan { args, stdin, batch })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base() -> Value {
        serde_json::json!({
            "protocol": 1,
            "operation": "convert",
            "input": {"kind": "file", "path": if cfg!(windows) { "C:\\in\\a.pdf" } else { "/in/a.pdf" }},
            "output": {"format": "md", "path": if cfg!(windows) { "C:\\out\\a.md" } else { "/out/a.md" }}
        })
    }

    fn code(value: Value) -> &'static str {
        parse(&value.to_string()).err().map(|f| f.code).unwrap_or("ok")
    }

    #[test]
    fn accepts_minimal_request() {
        let request = parse(&base().to_string()).unwrap();
        assert_eq!(request.format, "md");
        assert_eq!(request.timeout, Duration::from_millis(DEFAULT_TIMEOUT_MS));
        assert!(request.options.ocr && request.options.table_former && !request.options.strict);
        assert_eq!(request.options.images, "placeholder");
    }

    #[test]
    fn rejects_unknown_properties_and_names_them() {
        let mut v = base();
        v["extra"] = Value::Bool(true);
        let failure = parse(&v.to_string()).unwrap_err();
        assert_eq!(failure.code, "invalid_request");
        assert_eq!(failure.details["field"], "extra");
        let mut v = base();
        v["options"] = serde_json::json!({"rawArgs": ["--fetch-images"]});
        let failure = parse(&v.to_string()).unwrap_err();
        assert_eq!(failure.code, "invalid_options");
        assert_eq!(failure.details["field"], "options.rawArgs");
    }

    #[test]
    fn rejects_wrong_protocol_and_operation() {
        let mut v = base();
        v["protocol"] = Value::from(2);
        assert_eq!(code(v), "invalid_request");
        let mut v = base();
        v["operation"] = Value::from("serve");
        assert_eq!(code(v), "invalid_request");
        assert_eq!(code(Value::from("text")), "invalid_request");
        assert!(parse("{not json").is_err());
    }

    #[test]
    fn option_rules() {
        let cases = [
            (serde_json::json!({"strict": true}), "md", "ok"),
            (serde_json::json!({"strict": true}), "json", "invalid_options"),
            (serde_json::json!({"chunker": "hybrid"}), "md", "invalid_options"),
            (serde_json::json!({"chunker": "hybrid"}), "chunks", "ok"),
            (serde_json::json!({"chunker": "semantic"}), "chunks", "invalid_options"),
            (serde_json::json!({"chunkMaxTokens": 128}), "chunks", "ok"),
            (serde_json::json!({"chunker": "hierarchical", "chunkMaxTokens": 128}), "chunks", "invalid_options"),
            (serde_json::json!({"chunkMaxTokens": 0}), "chunks", "invalid_options"),
            (serde_json::json!({"chunkMaxTokens": "12"}), "chunks", "invalid_options"),
            (serde_json::json!({"images": "referenced"}), "md", "invalid_options"),
            (serde_json::json!({"images": "embedded"}), "md", "ok"),
            (serde_json::json!({"pages": "1-5"}), "md", "ok"),
            (serde_json::json!({"pages": "7"}), "md", "ok"),
            (serde_json::json!({"pages": "5-1"}), "md", "invalid_options"),
            (serde_json::json!({"pages": "0"}), "md", "invalid_options"),
            (serde_json::json!({"pages": "1,3"}), "md", "invalid_options"),
            (serde_json::json!({"ocr": "yes"}), "md", "invalid_options"),
            (serde_json::json!({"ocrLang": ""}), "md", "invalid_options"),
            (serde_json::json!({"ocrLang": "de; rm"}), "md", "invalid_options"),
            (serde_json::json!({"ocrLang": "ch"}), "md", "ok"),
            (serde_json::json!({"ocr": null, "pages": null}), "md", "ok"),
        ];
        for (options, format, expected) in cases {
            let mut v = base();
            v["options"] = options.clone();
            v["output"]["format"] = Value::from(format);
            assert_eq!(code(v), expected, "{options} with {format}");
        }
    }

    #[test]
    fn input_rules() {
        let mut v = base();
        v["input"] = serde_json::json!({"kind": "stdin"});
        assert_eq!(code(v.clone()), "invalid_input");
        v["input"]["filename"] = Value::from("../x.pdf");
        assert_eq!(code(v.clone()), "invalid_input");
        v["input"]["filename"] = Value::from("report.pdf");
        assert_eq!(code(v.clone()), "ok");
        let mut v = base();
        v["input"]["path"] = Value::from("relative.pdf");
        assert_eq!(code(v), "invalid_input");
        let mut v = base();
        v["input"]["path"] = Value::from("https://example.com/a.pdf");
        assert_eq!(code(v), "invalid_input");
        let mut v = base();
        v["input"]["mimeType"] = Value::from("video/mp4");
        assert_eq!(code(v), "unsupported_input");
        let mut v = base();
        v["input"]["from"] = Value::from("PDF");
        assert_eq!(parse(&v.to_string()).unwrap().from.as_deref(), Some("pdf"));
        let mut v = base();
        v["output"]["format"] = Value::from("html");
        assert_eq!(code(v), "unsupported_output");
        let mut v = base();
        v["input"]["kind"] = Value::from("files");
        assert_eq!(code(v), "invalid_input");
    }

    #[test]
    fn batch_rules() {
        let root = if cfg!(windows) { "C:\\" } else { "/" };
        let mut v = base();
        v["operation"] = Value::from("batch");
        v["input"] = serde_json::json!({"kind": "files", "paths": []});
        v["output"] = serde_json::json!({"format": "md", "directory": format!("{root}out")});
        assert_eq!(code(v.clone()), "invalid_input");
        v["input"]["paths"] = serde_json::json!([format!("{root}a.pdf"), 3]);
        assert_eq!(code(v.clone()), "invalid_input");
        v["input"]["paths"] = serde_json::json!([format!("{root}a.pdf")]);
        assert_eq!(code(v.clone()), "ok");
        v["output"] = serde_json::json!({"format": "md", "path": format!("{root}out.md")});
        assert_eq!(code(v), "invalid_request");
    }

    #[test]
    fn upstream_batch_naming() {
        let out = Path::new("/out");
        assert_eq!(batch_out_path(Path::new("/in/sub/a.pdf"), Path::new("/in"), out, "md"), PathBuf::from("/out/sub/a.md"));
        assert_eq!(batch_out_path(Path::new("/in/a.docx"), Path::new("/in"), out, "chunks"), PathBuf::from("/out/a.chunks.json"));
        assert_eq!(batch_out_path(Path::new("/in/a.b.pdf"), Path::new("/in"), out, "dclx"), PathBuf::from("/out/a.b.dclx"));
    }

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("docling-4d-test-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn strings(args: &[OsString]) -> Vec<String> {
        args.iter().map(|a| a.to_string_lossy().into_owned()).collect()
    }

    #[test]
    fn maps_every_option_to_the_pinned_flags() {
        let dir = scratch("map");
        // Double quotes are invalid in Windows file names.
        let input = dir.join(if cfg!(windows) { "in put 'q' 日本.pdf" } else { "in put \"q\" 日本.pdf" });
        std::fs::write(&input, b"%PDF-1.4").unwrap();
        let output = dir.join("out.chunks.json");
        let v = serde_json::json!({
            "protocol": 1, "operation": "convert",
            "input": {"kind": "file", "path": input.to_string_lossy()},
            "output": {"format": "chunks", "path": output.to_string_lossy()},
            "options": {"pages": "2-3", "ocr": false, "textLayerOnly": true, "tableFormer": false,
                        "ocrLang": "ch", "images": "embedded", "chunker": "hybrid", "chunkMaxTokens": 64},
            "control": {"timeoutMs": 5000}
        });
        let request = parse(&v.to_string()).unwrap();
        let formats = Formats::from_listing("pdf\ndocx\n");
        let plan = plan(&request, &formats, Path::new("/m/chunk/tokenizer.json")).unwrap();
        assert!(!plan.stdin);
        assert_eq!(strings(&plan.args), vec![
            "--no-progress", "--no-url-fetch", "--to", "chunks", "--pages", "2-3", "--no-ocr",
            "--text-layer-only", "--no-table-former", "--ocr-lang", "ch", "--images", "embedded",
            "--chunk-tokenizer", "/m/chunk/tokenizer.json", "--chunker", "hybrid", "--chunk-max-tokens", "64",
            "--output-file", &output.to_string_lossy(), &input.to_string_lossy(),
        ]);
        assert_eq!(request.timeout, Duration::from_millis(5000));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn stdin_plan_and_output_guards() {
        let dir = scratch("stdin");
        let output = dir.join("o.md");
        let mut v = serde_json::json!({
            "protocol": 1, "operation": "convert",
            "input": {"kind": "stdin", "filename": "Report.DOCX"},
            "output": {"format": "md", "path": output.to_string_lossy()},
            "options": {"strict": true}
        });
        let formats = Formats::from_listing("pdf\ndocx\n");
        let plan_args = strings(&plan(&parse(&v.to_string()).unwrap(), &formats, Path::new("t")).unwrap().args);
        assert_eq!(plan_args, vec!["--no-progress", "--no-url-fetch", "--to", "md", "--images", "placeholder",
            "--strict", "--from", "docx", "--output-file", &output.to_string_lossy(), "-"]);
        std::fs::write(&output, b"x").unwrap();
        assert_eq!(plan(&parse(&v.to_string()).unwrap(), &formats, Path::new("t")).unwrap_err().code, "invalid_path");
        v["output"]["path"] = Value::from(dir.join("missing").join("o.md").to_string_lossy().into_owned());
        assert_eq!(plan(&parse(&v.to_string()).unwrap(), &formats, Path::new("t")).unwrap_err().code, "invalid_path");
        let input = dir.join("a.pdf");
        std::fs::write(&input, b"%PDF").unwrap();
        let same = serde_json::json!({"protocol": 1, "operation": "convert",
            "input": {"kind": "file", "path": input.to_string_lossy()},
            "output": {"format": "md", "path": input.to_string_lossy()}});
        assert_eq!(plan(&parse(&same.to_string()).unwrap(), &formats, Path::new("t")).unwrap_err().code, "invalid_path");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn batch_plans_preflight_collisions_and_policy() {
        let dir = scratch("batch");
        let out = dir.join("out");
        std::fs::create_dir_all(&out).unwrap();
        std::fs::create_dir_all(dir.join("x")).unwrap();
        std::fs::create_dir_all(dir.join("y")).unwrap();
        for name in ["x/a.pdf", "y/a.docx", "x/b.docx"] {
            std::fs::write(dir.join(name), b"x").unwrap();
        }
        let formats = Formats::from_listing("pdf\ndocx\nmp4\n");
        let request = |paths: Vec<PathBuf>| {
            let v = serde_json::json!({"protocol": 1, "operation": "batch",
                "input": {"kind": "files", "paths": paths.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>()},
                "output": {"format": "md", "directory": out.to_string_lossy()}});
            parse(&v.to_string()).unwrap()
        };
        let collide = plan(&request(vec![dir.join("x/a.pdf"), dir.join("y/a.docx")]), &formats, Path::new("t"));
        assert_eq!(collide.unwrap_err().code, "invalid_path");
        let ok = plan(&request(vec![dir.join("x/a.pdf"), dir.join("x/b.docx")]), &formats, Path::new("t")).unwrap();
        let args = strings(&ok.args);
        assert!(args.windows(5).any(|w| w == ["--output", &out.to_string_lossy(), "--jobs", "1", "--abort-on-error"]));
        assert_eq!(ok.batch[1].1, out.join("b.md"));
        let folder = serde_json::json!({"protocol": 1, "operation": "batch",
            "input": {"kind": "folder", "path": dir.to_string_lossy()},
            "output": {"format": "json", "directory": out.to_string_lossy()}});
        // The output folder lies inside the input folder.
        assert_eq!(plan(&parse(&folder.to_string()).unwrap(), &formats, Path::new("t")).unwrap_err().code, "invalid_path");
        let out2 = std::env::temp_dir().join(format!("docling-4d-test-{}-batch-out2", std::process::id()));
        let _ = std::fs::remove_dir_all(&out2);
        std::fs::create_dir_all(&out2).unwrap();
        let mut folder = folder.clone();
        folder["output"]["directory"] = Value::from(out2.to_string_lossy().into_owned());
        let p = plan(&parse(&folder.to_string()).unwrap(), &formats, Path::new("t")).unwrap();
        assert_eq!(p.batch.len(), 3);
        assert!(p.batch.iter().any(|(_, o)| *o == out2.join("y").join("a.json")));
        assert!(strings(&p.args).windows(2).any(|w| w == ["--input", &dir.to_string_lossy()]));
        std::fs::write(dir.join("y/clip.mp4"), b"x").unwrap();
        assert_eq!(plan(&parse(&folder.to_string()).unwrap(), &formats, Path::new("t")).unwrap_err().code, "unsupported_input");
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&out2);
    }

    #[test]
    fn format_policy() {
        let formats = Formats::from_listing("pdf\ndocx\nmp4\nzip\nmd\n");
        assert!(formats.allowed.contains("pdf") && !formats.allowed.contains("mp4") && !formats.allowed.contains("zip"));
        let mut v = base();
        v["input"] = serde_json::json!({"kind": "stdin", "filename": "notes"});
        let request = parse(&v.to_string()).unwrap();
        assert_eq!(hints(&request, Path::new("notes"), "input.filename", &formats, true).unwrap_err().code, "invalid_input");
        assert_eq!(hints(&request, Path::new("clip.mp4"), "input.filename", &formats, true).unwrap_err().code, "unsupported_input");
        assert_eq!(hints(&request, Path::new("a.xyz"), "input.filename", &formats, true).unwrap_err().code, "unsupported_input");
        assert_eq!(hints(&request, Path::new("a.PDF"), "input.filename", &formats, true).unwrap(), vec![OsString::from("--from"), OsString::from("pdf")]);
        assert!(hints(&request, Path::new("a.md"), "input.path", &formats, false).unwrap().is_empty());
        v["input"]["mimeType"] = Value::from("application/pdf");
        let request = parse(&v.to_string()).unwrap();
        assert_eq!(hints(&request, Path::new("notes"), "input.filename", &formats, true).unwrap(), vec![OsString::from("--mime-type"), OsString::from("application/pdf")]);
        v["input"]["from"] = Value::from("docx");
        let request = parse(&v.to_string()).unwrap();
        assert_eq!(hints(&request, Path::new("notes"), "input.filename", &formats, true).unwrap(), vec![OsString::from("--from"), OsString::from("docx")]);
        v["input"]["from"] = Value::from("mp4");
        let request = parse(&v.to_string()).unwrap();
        assert_eq!(hints(&request, Path::new("notes"), "input.filename", &formats, true).unwrap_err().code, "unsupported_input");
    }
}
