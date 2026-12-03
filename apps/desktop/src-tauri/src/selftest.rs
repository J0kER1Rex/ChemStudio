//! Scripted end-to-end self-test (cargo feature `selftest` only).
//! `--selftest-in <input.json> --selftest-out <report.json>`; at a checkpoint the
//! app writes `<report>.checkpoint` and waits for the harness to write `<report>.ack`.

use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tauri::{AppHandle, State, Wry};

pub struct SelfTest {
    input: Option<PathBuf>,
    output: PathBuf,
}

fn arg_after(args: &[String], flag: &str) -> Option<PathBuf> {
    args.iter().position(|a| a == flag).and_then(|i| args.get(i + 1)).map(PathBuf::from)
}

fn sibling(path: &std::path::Path, ext: &str) -> PathBuf {
    let mut p = path.as_os_str().to_owned();
    p.push(ext);
    PathBuf::from(p)
}

pub fn install(builder: tauri::Builder<Wry>) -> tauri::Builder<Wry> {
    let args: Vec<String> = std::env::args().collect();
    let st = arg_after(&args, "--selftest-out").map(|output| SelfTest { output, input: arg_after(&args, "--selftest-in") });
    builder.manage(st)
}

#[tauri::command]
pub fn selftest_input(state: State<Option<SelfTest>>) -> Result<Option<Value>, String> {
    let Some(t) = state.inner() else { return Ok(None) };
    match &t.input {
        Some(p) => {
            let text = std::fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()))?;
            serde_json::from_str(&text).map(Some).map_err(|e| format!("{}: {e}", p.display()))
        }
        None => Ok(Some(json!({}))),
    }
}

#[tauri::command]
pub async fn selftest_checkpoint(state: State<'_, Option<SelfTest>>, name: String, data: Value) -> Result<Value, String> {
    let t = state.inner().as_ref().ok_or("not in self-test mode")?;
    let ack = sibling(&t.output, ".ack");
    let _ = std::fs::remove_file(&ack);
    std::fs::write(sibling(&t.output, ".checkpoint"), json!({ "name": name, "data": data }).to_string())
        .map_err(|e| e.to_string())?;
    let deadline = Instant::now() + Duration::from_secs(120);
    while Instant::now() < deadline {
        if let Ok(text) = std::fs::read_to_string(&ack) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                if v["name"] == json!(name) {
                    return Ok(v["data"].clone());
                }
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Err(format!("no ack for checkpoint {name}"))
}

#[tauri::command]
pub async fn selftest_worker_pid(app: State<'_, crate::App>) -> Result<Option<u32>, String> {
    Ok(crate::lock(&app).as_ref().and_then(|s| s.core.worker_pid()))
}

#[tauri::command]
pub fn selftest_finish(app: AppHandle, state: State<Option<SelfTest>>, report: String) -> Result<(), String> {
    let t = state.inner().as_ref().ok_or("not in self-test mode")?;
    std::fs::write(&t.output, report).map_err(|e| e.to_string())?;
    app.exit(0);
    Ok(())
}
