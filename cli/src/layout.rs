//! Locate the sibling engine, the model bundle and (Intel macOS) the ONNX
//! Runtime library from the adapter's own installed location. Nothing is
//! looked up through PATH, the working directory or caller-supplied variables.
//!
//! Component layout:
//!   Resources/bin/<platform>/docling[.exe]       this adapter
//!   Resources/bin/<platform>/docling-rs[.exe]    upstream engine
//!   Resources/bin/macOS/libonnxruntime.dylib     Intel slice runtime
//!   Resources/models/                             pinned model bundle

use crate::protocol::Failure;
use std::path::{Path, PathBuf};

pub const ENGINE: &str = if cfg!(windows) { "docling-rs.exe" } else { "docling-rs" };

/// Runtime library the engine dlopens in an `ort-load-dynamic` build.
const RUNTIME: Option<&str> = if cfg!(target_os = "macos") {
    Some("libonnxruntime.dylib")
} else if cfg!(target_os = "linux") {
    Some("libonnxruntime.so")
} else {
    None
};

/// The Intel macOS engine is built with `ort-load-dynamic`: its runtime is
/// mandatory. Elsewhere a runtime beside the engine is used when present
/// (development builds), and the statically linked one otherwise.
pub const RUNTIME_REQUIRED: bool = cfg!(all(target_os = "macos", target_arch = "x86_64"));

pub struct Layout {
    pub engine: PathBuf,
    pub models: PathBuf,
    pub runtime: Option<PathBuf>,
}

fn strip_verbatim(path: PathBuf) -> PathBuf {
    if cfg!(windows) {
        let text = path.to_string_lossy();
        if let Some(rest) = text.strip_prefix(r"\\?\") {
            if rest.as_bytes().get(1) == Some(&b':') {
                return PathBuf::from(rest.to_string());
            }
        }
    }
    path
}

impl Layout {
    pub fn discover() -> Result<Layout, Failure> {
        let exe = std::env::current_exe()
            .and_then(|path| path.canonicalize())
            .map(strip_verbatim)
            .map_err(|e| Failure::runtime("missing_binary", format!("cannot locate the adapter executable: {e}")))?;
        let bin = exe
            .parent()
            .map(Path::to_path_buf)
            .ok_or_else(|| Failure::runtime("missing_binary", "adapter executable has no parent directory"))?;
        let resources = bin.parent().and_then(Path::parent).map(Path::to_path_buf).ok_or_else(|| {
            Failure::runtime("missing_binary", "adapter is not installed under Resources/bin/<platform>")
        })?;
        let runtime = RUNTIME.map(|name| bin.join(name));
        Ok(Layout { engine: bin.join(ENGINE), models: resources.join("models"), runtime })
    }

    pub fn require_engine(&self) -> Result<(), Failure> {
        if self.engine.is_file() {
            Ok(())
        } else {
            Err(Failure::runtime("missing_binary", "the upstream docling-rs engine is missing")
                .with("path", self.engine.to_string_lossy().into_owned()))
        }
    }

    /// The runtime library to hand the engine through ORT_DYLIB_PATH.
    pub fn runtime_library(&self) -> Result<Option<PathBuf>, Failure> {
        match &self.runtime {
            Some(path) if path.is_file() => Ok(Some(path.clone())),
            Some(path) if RUNTIME_REQUIRED => Err(Failure::runtime(
                "missing_onnxruntime",
                "the bundled x86_64 ONNX Runtime library is missing",
            )
            .with("path", path.to_string_lossy().into_owned())),
            _ => Ok(None),
        }
    }

    pub fn tokenizer(&self) -> PathBuf {
        self.models.join("chunk").join("tokenizer.json")
    }

    pub fn fonts(&self) -> PathBuf {
        self.models.join("fonts")
    }
}
