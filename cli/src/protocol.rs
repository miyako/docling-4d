//! Protocol v1 framing: one compact UTF-8 JSON object plus exactly one LF.
//! Success goes to stdout; failure goes to stderr with an empty stdout.

use serde_json::{json, Map, Value};
use std::io::Write;

pub const PROTOCOL: u64 = 1;
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
/// The pinned upstream engine version (see upstream.json).
pub const UPSTREAM_VERSION: &str = "2.94.2";

/// Exit codes of the adapter.
pub const EXIT_RUNTIME: i32 = 1;
pub const EXIT_INVALID: i32 = 2;

/// A structured adapter failure: stable `code`, human message, details object
/// and the adapter exit code it maps to (1 runtime, 2 invalid request).
#[derive(Debug)]
pub struct Failure {
    pub code: &'static str,
    pub message: String,
    pub details: Map<String, Value>,
    pub exit: i32,
}

impl Failure {
    pub fn invalid(code: &'static str, message: impl Into<String>) -> Self {
        Failure { code, message: message.into(), details: Map::new(), exit: EXIT_INVALID }
    }

    pub fn runtime(code: &'static str, message: impl Into<String>) -> Self {
        Failure { code, message: message.into(), details: Map::new(), exit: EXIT_RUNTIME }
    }

    pub fn with(mut self, key: &str, value: impl Into<Value>) -> Self {
        self.details.insert(key.to_string(), value.into());
        self
    }

    /// Name the offending request field and the rejected value.
    pub fn field(code: &'static str, field: &str, value: &Value, why: &str) -> Self {
        let shown = match value {
            Value::String(text) if text.chars().count() > 200 => {
                Value::String(text.chars().take(200).collect::<String>() + "…")
            }
            other => other.clone(),
        };
        Failure::invalid(code, format!("{field}: {why}"))
            .with("field", field)
            .with("value", shown)
    }

    pub fn to_json(&self) -> Value {
        let mut error = Map::new();
        error.insert("code".into(), Value::from(self.code));
        error.insert("message".into(), Value::from(self.message.clone()));
        if !self.details.is_empty() {
            error.insert("details".into(), Value::Object(self.details.clone()));
        }
        json!({"protocol": PROTOCOL, "error": Value::Object(error)})
    }
}

pub fn line(value: &Value) -> String {
    let mut text = serde_json::to_string(value).expect("serializable protocol value");
    text.push('\n');
    text
}

pub fn emit_success(value: Value) -> i32 {
    let text = line(&json!({"protocol": PROTOCOL, "value": value}));
    let mut out = std::io::stdout().lock();
    if out.write_all(text.as_bytes()).and_then(|_| out.flush()).is_err() {
        return EXIT_RUNTIME;
    }
    0
}

pub fn emit_failure(failure: &Failure) -> i32 {
    let text = line(&failure.to_json());
    let mut err = std::io::stderr().lock();
    let _ = err.write_all(text.as_bytes());
    let _ = err.flush();
    failure.exit
}

pub fn version_json() -> Value {
    json!({"protocol": PROTOCOL, "version": VERSION})
}
