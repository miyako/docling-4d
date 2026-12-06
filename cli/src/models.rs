//! Fail-closed verification of the packaged model bundle against the manifest
//! compiled into the adapter (cli/models-manifest.json).
//!
//! The upstream engine degrades silently when a model is missing (a PDF stage
//! warns and falls back), so the adapter checks the whole bundle before every
//! conversion: every manifest file must exist with the recorded size and
//! SHA-256, and nothing unexpected may be present. To avoid re-hashing ~1 GB
//! per call, a per-user cache in the OS temporary directory records the file
//! metadata observed at the last successful full hash; a file whose size,
//! modification time (and, on Unix, device/inode) changed is hashed again.

use crate::protocol::Failure;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

pub const MANIFEST_JSON: &str = include_str!("../models-manifest.json");

/// Desktop metadata files a file manager may drop into any folder; they are
/// never read by the engine.
const IGNORED: [&str; 3] = [".DS_Store", "Thumbs.db", "desktop.ini"];

pub struct Entry {
    pub path: String,
    pub size: u64,
    pub sha256: String,
}

pub fn manifest() -> Vec<Entry> {
    let value: Value = serde_json::from_str(MANIFEST_JSON).expect("embedded model manifest is valid JSON");
    value["files"]
        .as_array()
        .expect("manifest files array")
        .iter()
        .map(|item| Entry {
            path: item["path"].as_str().expect("path").to_string(),
            size: item["size"].as_u64().expect("size"),
            sha256: item["sha256"].as_str().expect("sha256").to_string(),
        })
        .collect()
}

pub fn snapshot() -> String {
    let value: Value = serde_json::from_str(MANIFEST_JSON).expect("embedded model manifest is valid JSON");
    value["snapshot"]["snapshot"].as_str().unwrap_or_default().to_string()
}

fn join(root: &Path, relative: &str) -> PathBuf {
    relative.split('/').fold(root.to_path_buf(), |path, part| path.join(part))
}

fn walk(root: &Path, base: &Path, out: &mut BTreeSet<String>) -> std::io::Result<()> {
    for entry in fs::read_dir(base)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        let path = entry.path();
        let name = entry.file_name();
        if kind.is_dir() {
            walk(root, &path, out)?;
        } else if IGNORED.iter().any(|ignored| name == *ignored) {
            continue;
        } else {
            let relative = path
                .strip_prefix(root)
                .map(|p| p.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect::<Vec<_>>().join("/"))
                .unwrap_or_default();
            out.insert(relative);
        }
    }
    Ok(())
}

/// Cheap presence check (existence and size only) used by `--capabilities`.
pub struct Presence {
    pub complete: bool,
    pub missing: Vec<String>,
}

pub fn presence(root: &Path) -> Presence {
    let missing: Vec<String> = manifest()
        .into_iter()
        .filter(|entry| fs::metadata(join(root, &entry.path)).map(|m| !m.is_file() || m.len() != entry.size).unwrap_or(true))
        .map(|entry| entry.path)
        .collect();
    Presence { complete: missing.is_empty(), missing }
}

pub fn present(root: &Path, prefix: &str) -> bool {
    manifest()
        .iter()
        .filter(|entry| entry.path.starts_with(prefix))
        .all(|entry| fs::metadata(join(root, &entry.path)).map(|m| m.is_file() && m.len() == entry.size).unwrap_or(false))
}

fn hash_file(path: &Path) -> std::io::Result<String> {
    let mut file = fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 1 << 20];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hasher.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

fn stamp(meta: &fs::Metadata) -> String {
    let modified = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        format!("{}:{}:{}:{}", meta.len(), modified, meta.dev(), meta.ino())
    }
    #[cfg(not(unix))]
    {
        format!("{}:{}", meta.len(), modified)
    }
}

fn cache_path(root: &Path) -> PathBuf {
    let mut hasher = Sha256::new();
    hasher.update(root.to_string_lossy().as_bytes());
    hasher.update([0]);
    hasher.update(MANIFEST_JSON.as_bytes());
    let key: String = hasher.finalize().iter().take(12).map(|b| format!("{b:02x}")).collect();
    std::env::temp_dir().join(format!("docling-4d-models-{key}.json"))
}

fn load_cache(path: &Path) -> BTreeMap<String, String> {
    fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .and_then(|value| value.get("verified").and_then(Value::as_object).cloned())
        .map(|map| map.into_iter().filter_map(|(k, v)| v.as_str().map(|s| (k, s.to_string()))).collect())
        .unwrap_or_default()
}

fn store_cache(path: &Path, verified: &BTreeMap<String, String>) {
    let body = json!({"schema": 1, "verified": verified});
    let temporary = path.with_extension(format!("{}.tmp", std::process::id()));
    if fs::write(&temporary, body.to_string()).is_ok() && fs::rename(&temporary, path).is_err() {
        let _ = fs::remove_file(&temporary);
    }
}

/// Full verification. `missing_models` for absent files or directory,
/// `models_corrupt` for size/hash mismatches and unexpected files.
pub fn verify(root: &Path) -> Result<(), Failure> {
    if !root.is_dir() {
        return Err(Failure::runtime("missing_models", "the model bundle directory is missing")
            .with("path", root.to_string_lossy().into_owned()));
    }
    let entries = manifest();
    let cache_file = cache_path(root);
    let cached = load_cache(&cache_file);
    let mut verified = BTreeMap::new();
    let mut missing = Vec::new();
    let mut corrupt = Vec::new();
    for entry in &entries {
        let path = join(root, &entry.path);
        let meta = match fs::metadata(&path) {
            Ok(meta) if meta.is_file() => meta,
            _ => {
                missing.push(entry.path.clone());
                continue;
            }
        };
        if meta.len() != entry.size {
            corrupt.push(entry.path.clone());
            continue;
        }
        let observed = stamp(&meta);
        if cached.get(&entry.path) == Some(&format!("{}:{}", observed, entry.sha256)) {
            verified.insert(entry.path.clone(), format!("{}:{}", observed, entry.sha256));
            continue;
        }
        match hash_file(&path) {
            Ok(digest) if digest == entry.sha256 => {
                verified.insert(entry.path.clone(), format!("{}:{}", observed, entry.sha256));
            }
            Ok(_) => corrupt.push(entry.path.clone()),
            Err(_) => missing.push(entry.path.clone()),
        }
    }
    let mut actual = BTreeSet::new();
    let _ = walk(root, root, &mut actual);
    let known: BTreeSet<String> = entries.iter().map(|e| e.path.clone()).collect();
    let unexpected: Vec<String> = actual.difference(&known).cloned().collect();
    if !missing.is_empty() {
        return Err(Failure::runtime("missing_models", "required model assets are missing")
            .with("models", root.to_string_lossy().into_owned())
            .with("missing", missing));
    }
    if !corrupt.is_empty() || !unexpected.is_empty() {
        return Err(Failure::runtime("models_corrupt", "the model bundle does not match its manifest")
            .with("models", root.to_string_lossy().into_owned())
            .with("mismatched", corrupt)
            .with("unexpected", unexpected));
    }
    if verified != cached {
        store_cache(&cache_file, &verified);
    }
    Ok(())
}
