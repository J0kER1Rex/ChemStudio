//! Python engine worker: started on demand, one JSON-RPC 2.0 request per line,
//! deadline per request, restarted after a crash or timeout.

use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::Duration;

use serde_json::{json, Value};

use crate::{CoreError, Result};

struct Proc {
    child: Child,
    stdin: ChildStdin,
    lines: Receiver<String>,
}

pub struct Worker {
    python: PathBuf,
    engine_src: PathBuf,
    proc: Option<Proc>,
    next_id: u64,
    pub timeout: Duration,
}

impl Worker {
    pub fn new(root: &Path) -> Worker {
        // Packaged builds ship python-build-standalone in engine/python; development uses the venv.
        let bundled = root.join("engine/python/python.exe");
        let python = std::env::var_os("CHEMSTUDIO_PYTHON").map(PathBuf::from).unwrap_or_else(|| {
            if bundled.is_file() { bundled } else { root.join("engine/.venv/Scripts/python.exe") }
        });
        Worker { python, engine_src: root.join("engine/src"), proc: None, next_id: 1, timeout: Duration::from_secs(60) }
    }

    fn spawn(&self) -> Result<Proc> {
        let mut cmd = Command::new(&self.python);
        cmd.args(["-X", "utf8", "-u", "-B", "-m", "chemstudio_engine.worker"])
            .env("PYTHONPATH", &self.engine_src)
            .env_remove("PYTHONHOME")
            .env("PYTHONNOUSERSITE", "1")
            // numpy (via RDKit) would reserve an OpenBLAS buffer per CPU thread; the engine does no BLAS work.
            .env("OPENBLAS_NUM_THREADS", "1")
            .env("OMP_NUM_THREADS", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| CoreError::new("WORKER_UNAVAILABLE", format!("{}: {e}", self.python.display())))?;
        let stdin = child.stdin.take().expect("piped stdin");
        let stdout = child.stdout.take().expect("piped stdout");
        let (tx, lines) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                if tx.send(line).is_err() {
                    break;
                }
            }
        });
        Ok(Proc { child, stdin, lines })
    }

    pub fn pid(&self) -> Option<u32> {
        self.proc.as_ref().map(|p| p.child.id())
    }

    fn kill(&mut self) {
        if let Some(mut p) = self.proc.take() {
            let _ = p.child.kill();
            let _ = p.child.wait();
        }
    }

    pub fn call(&mut self, method: &str, params: Value) -> Result<Value> {
        if let Some(p) = &mut self.proc {
            if !matches!(p.child.try_wait(), Ok(None)) {
                self.kill(); // exited since the last call: restart below
            }
        }
        if self.proc.is_none() {
            self.proc = Some(self.spawn()?);
        }
        let id = self.next_id;
        self.next_id += 1;
        let line = json!({ "jsonrpc": "2.0", "id": id, "method": method, "params": params }).to_string();
        let p = self.proc.as_mut().expect("spawned");
        if writeln!(p.stdin, "{line}").and_then(|_| p.stdin.flush()).is_err() {
            self.kill();
            return Err(CoreError::new("WORKER_UNAVAILABLE", "engine worker closed its input"));
        }
        let reply = match p.lines.recv_timeout(self.timeout) {
            Ok(reply) => reply,
            Err(RecvTimeoutError::Timeout) => {
                self.kill(); // cancels the request; the next call starts a fresh worker
                return Err(CoreError::new("TIMEOUT", format!("{method} exceeded {:?}", self.timeout)));
            }
            Err(RecvTimeoutError::Disconnected) => {
                self.kill();
                return Err(CoreError::new("WORKER_UNAVAILABLE", "engine worker exited"));
            }
        };
        let reply: Value = serde_json::from_str(&reply)
            .map_err(|e| CoreError::new("WORKER_UNAVAILABLE", format!("bad worker reply: {e}")))?;
        if reply["id"] != json!(id) {
            self.kill();
            return Err(CoreError::new("WORKER_UNAVAILABLE", "worker reply id mismatch"));
        }
        if let Some(err) = reply.get("error") {
            let code = match err["data"]["code"].as_str() {
                Some("INVALID_STRUCTURE") => "INVALID_STRUCTURE",
                Some("INVALID_ARGUMENT") => "INVALID_ARGUMENT",
                Some("UNSUPPORTED_FEATURE") => "UNSUPPORTED_FEATURE",
                Some("FORMAT_LOSS") => "FORMAT_LOSS",
                _ => "WORKER_ERROR",
            };
            return Err(CoreError::new(code, err["message"].as_str().unwrap_or("engine error")));
        }
        Ok(reply["result"].clone())
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        self.kill();
    }
}
