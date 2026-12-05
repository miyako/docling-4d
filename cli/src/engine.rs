//! Launch and supervise the upstream docling-rs engine: argument vector only
//! (never a shell), controlled environment, finite timeout and cooperative
//! cancellation through a marker file.

use crate::layout::Layout;
use crate::protocol::Failure;
use std::ffi::OsString;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

pub struct Outcome {
    pub status: ExitStatus,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

pub enum Stdin {
    Null,
    /// The adapter's own stdin (the 4D Blob/Text stream) is handed to the
    /// engine directly: bytes flow pipe to pipe, never buffered here.
    Inherit,
}

pub struct Supervision {
    pub timeout: Duration,
    pub cancel: Option<PathBuf>,
}

fn controlled(name: &OsString) -> bool {
    let upper = name.to_string_lossy().to_ascii_uppercase();
    upper.starts_with("DOCLING_") || upper.starts_with("ORT_") || upper == "RUST_LOG"
}

/// The engine command with the controlled runtime environment. Inherited
/// DOCLING_*/ORT_* variables are removed so a host setting can neither
/// redirect models nor enable downloads, GPUs or remote endpoints.
pub fn command(layout: &Layout, args: &[OsString], cwd: &Path, with_models: bool) -> Result<Command, Failure> {
    let mut command = Command::new(&layout.engine);
    command.args(args).current_dir(cwd);
    for (name, _) in std::env::vars_os() {
        if controlled(&name) {
            command.env_remove(&name);
        }
    }
    command.env("DOCLING_RS_EP", "cpu");
    // ONNX Runtime >= 1.29 on macOS/Linux ships an active usage-telemetry
    // client (core/platform/posix/telemetry.cc: OneCollector uploads of model
    // names/hashes and hardware facts, plus a persisted device id). It is off
    // only under CI variables or with ORT_DISABLE_TELEMETRY; the component is
    // offline, so it is always disabled here (inherited ORT_* were removed).
    command.env("ORT_DISABLE_TELEMETRY", "1");
    command.env("DOCLING_RS_MODELS_VERIFY", "require");
    command.env("DOCLING_RS_SYSTEM_FONTS", "0");
    if with_models {
        command.env("DOCLING_RS_MODELS_DIR", &layout.models);
        command.env("DOCLING_CHUNK_TOKENIZER", layout.tokenizer());
        command.env("DOCLING_RS_FONT_DIRS", layout.fonts());
    }
    if let Some(runtime) = layout.runtime_library()? {
        command.env("ORT_DYLIB_PATH", runtime);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    Ok(command)
}

/// Run a short engine query (`--version`, `--list-*-formats`).
pub fn query(layout: &Layout, args: &[&str]) -> Result<String, Failure> {
    layout.require_engine()?;
    let args: Vec<OsString> = args.iter().map(OsString::from).collect();
    let cwd = std::env::temp_dir();
    let mut command = command(layout, &args, &cwd, false)?;
    command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let outcome = supervise(command, Stdin::Null, &Supervision { timeout: Duration::from_secs(60), cancel: None })?;
    if !outcome.status.success() {
        return Err(Failure::runtime("missing_binary", "the upstream engine did not answer a query")
            .with("arguments", args.iter().map(|a| a.to_string_lossy().into_owned()).collect::<Vec<_>>())
            .with("upstreamExitCode", outcome.status.code())
            .with("upstreamStderr", String::from_utf8_lossy(&outcome.stderr).into_owned()));
    }
    String::from_utf8(outcome.stdout).map_err(|_| Failure::runtime("missing_binary", "engine output is not UTF-8"))
}

#[cfg(windows)]
mod job {
    //! Kill-on-close job object: if the adapter is terminated, Windows ends
    //! the engine with it instead of leaving an orphaned conversion running.
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    pub struct Job(HANDLE);

    impl Job {
        pub fn attach(child: &std::process::Child) -> Option<Job> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return None;
                }
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok = SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const core::ffi::c_void,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if ok == 0 || AssignProcessToJobObject(handle, child.as_raw_handle() as HANDLE) == 0 {
                    CloseHandle(handle);
                    return None;
                }
                Some(Job(handle))
            }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

fn reader(mut stream: impl Read + Send + 'static) -> std::sync::mpsc::Receiver<Vec<u8>> {
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut buffer = Vec::new();
        let _ = stream.read_to_end(&mut buffer);
        let _ = sender.send(buffer);
    });
    receiver
}

/// After the engine exited, collect what its pipes carried. A process it
/// spawned could keep a pipe open; the wait is bounded instead of joining.
fn drain(receiver: &std::sync::mpsc::Receiver<Vec<u8>>, deadline: Instant) -> Vec<u8> {
    receiver.recv_timeout(deadline.saturating_duration_since(Instant::now())).unwrap_or_default()
}

pub fn supervise(mut command: Command, stdin: Stdin, limits: &Supervision) -> Result<Outcome, Failure> {
    command.stdin(match stdin {
        Stdin::Null => Stdio::null(),
        Stdin::Inherit => Stdio::inherit(),
    });
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = command.spawn().map_err(|e| {
        Failure::runtime("missing_binary", format!("could not start the upstream engine: {e}"))
    })?;
    #[cfg(windows)]
    let _job = job::Job::attach(&child);
    let out = reader(child.stdout.take().expect("piped stdout"));
    let err = reader(child.stderr.take().expect("piped stderr"));
    let started = Instant::now();
    let mut stopped: Option<&'static str> = None;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {}
            Err(e) => {
                let _ = child.kill();
                return Err(Failure::runtime("conversion_failed", format!("waiting for the engine failed: {e}")));
            }
        }
        if stopped.is_none() {
            if started.elapsed() >= limits.timeout {
                stopped = Some("timeout");
            } else if limits.cancel.as_ref().is_some_and(|marker| marker.exists()) {
                stopped = Some("cancelled");
            }
            if stopped.is_some() {
                let _ = child.kill();
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    };
    let deadline = Instant::now() + Duration::from_secs(if stopped.is_some() { 2 } else { 30 });
    let stdout = drain(&out, deadline);
    let stderr = drain(&err, deadline);
    match stopped {
        Some("timeout") => Err(Failure::runtime("timeout", "the conversion exceeded its time limit")
            .with("timeoutMs", limits.timeout.as_millis() as u64)
            .with("upstreamStderr", String::from_utf8_lossy(&stderr).into_owned())),
        Some(_) => Err(Failure::runtime("cancelled", "the conversion was cancelled")
            .with("upstreamStderr", String::from_utf8_lossy(&stderr).into_owned())),
        None => Ok(Outcome { status, stdout, stderr }),
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    fn sleeper() -> Command {
        let mut command = Command::new("sh");
        command.args(["-c", "echo warn >&2; sleep 5; echo late"]);
        command
    }

    #[test]
    fn timeout_kills_the_engine() {
        let started = Instant::now();
        let failure = supervise(sleeper(), Stdin::Null, &Supervision { timeout: Duration::from_millis(300), cancel: None })
            .err()
            .expect("timeout");
        assert_eq!(failure.code, "timeout");
        assert!(started.elapsed() < Duration::from_secs(4));
    }

    #[test]
    fn cancel_marker_stops_the_engine() {
        let marker = std::env::temp_dir().join(format!("docling-4d-cancel-{}", std::process::id()));
        std::fs::write(&marker, b"").unwrap();
        let failure = supervise(sleeper(), Stdin::Null, &Supervision { timeout: Duration::from_secs(30), cancel: Some(marker.clone()) })
            .err()
            .expect("cancelled");
        assert_eq!(failure.code, "cancelled");
        let _ = std::fs::remove_file(marker);
    }

    #[test]
    fn engine_environment_is_controlled_and_telemetry_free() {
        let layout = crate::layout::Layout {
            engine: PathBuf::from("/nonexistent/docling-rs"),
            models: PathBuf::from("/m"),
            runtime: None,
        };
        std::env::set_var("ORT_DISABLE_TELEMETRY_SPOOF", "x");
        let command = command(&layout, &[], Path::new("/"), true).unwrap();
        let envs: std::collections::HashMap<_, _> = command
            .get_envs()
            .map(|(k, v)| (k.to_string_lossy().into_owned(), v.map(|v| v.to_string_lossy().into_owned())))
            .collect();
        std::env::remove_var("ORT_DISABLE_TELEMETRY_SPOOF");
        assert_eq!(envs["ORT_DISABLE_TELEMETRY"].as_deref(), Some("1"));
        assert_eq!(envs["DOCLING_RS_EP"].as_deref(), Some("cpu"));
        assert_eq!(envs["DOCLING_RS_MODELS_VERIFY"].as_deref(), Some("require"));
        assert_eq!(envs["ORT_DISABLE_TELEMETRY_SPOOF"], None, "inherited ORT_* variables are removed");
    }

    #[test]
    fn captures_streams_and_status() {
        let mut command = Command::new("sh");
        command.args(["-c", "echo out; echo err >&2; exit 3"]);
        let outcome = supervise(command, Stdin::Null, &Supervision { timeout: Duration::from_secs(10), cancel: None }).unwrap();
        assert_eq!(outcome.status.code(), Some(3));
        assert_eq!(outcome.stdout, b"out\n");
        assert_eq!(outcome.stderr, b"err\n");
    }
}
