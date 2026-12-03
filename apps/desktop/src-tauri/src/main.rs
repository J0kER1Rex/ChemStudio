// chemstudio-desktop.exe: Windows GUI subsystem, Ketcher front end over crates/core.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod dialog;
#[cfg(feature = "selftest")]
mod selftest;

use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::Mutex;
use std::time::Duration;

use chemstudio_core::{Core, CoreError, Format, ImageFormat, Target};
use notify::{RecursiveMode, Watcher};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State};

/// The open document. Every command runs under the `App` mutex, so `revision`
/// is always the last revision this window wrote or loaded.
struct Session {
    core: Core,
    path: PathBuf,
    document_id: String,
    revision: u64,
    _watcher: notify::RecommendedWatcher,
}

struct App {
    session: Mutex<Option<Session>>,
    /// Watcher callbacks only send here; one checker thread compares revisions.
    changed: Sender<PathBuf>,
}

type Reply = Result<Value, Value>;

fn fail(e: CoreError) -> Value {
    serde_json::to_value(e).unwrap_or_default()
}

fn no_document() -> Value {
    fail(CoreError::new("NOT_FOUND", "no document is open"))
}

fn lock(app: &App) -> std::sync::MutexGuard<'_, Option<Session>> {
    app.session.lock().unwrap_or_else(|e| e.into_inner())
}

fn request_id() -> String {
    format!("gui-{}", uuid::Uuid::new_v4())
}

fn summary(s: &mut Session) -> Reply {
    s.core.call("document_inspect", json!({ "document_id": s.document_id })).map_err(fail)
}

fn open_session(app: &App, path: &Path) -> Result<Session, CoreError> {
    let path = path
        .canonicalize()
        .map(chemstudio_core::simplify_path)
        .map_err(|e| CoreError::new("NOT_FOUND", format!("{}: {e}", path.display())))?;
    let document_id = chemstudio_core::document_id_of(&path)?;
    let dir = path.parent().ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "no parent directory"))?;
    let core = Core::open(dir)?;
    let revision = chemstudio_core::document_revision(&path)?;
    let tx = app.changed.clone();
    // Windows file names compare case-insensitively.
    let key = |p: &Path| p.file_name().map(|n| n.to_string_lossy().to_lowercase());
    let name = key(&path);
    let target = path.clone();
    let mut watcher = notify::recommended_watcher(move |ev: notify::Result<notify::Event>| {
        if ev.is_ok_and(|ev| ev.paths.iter().any(|p| key(p) == name)) {
            let _ = tx.send(target.clone());
        }
    })
    .map_err(|e| CoreError::new("IO_ERROR", format!("watch: {e}")))?;
    // Watch the directory: an atomic replace swaps the file itself.
    watcher
        .watch(dir, RecursiveMode::NonRecursive)
        .map_err(|e| CoreError::new("IO_ERROR", format!("watch: {e}")))?;
    Ok(Session { core, path, document_id, revision, _watcher: watcher })
}

/// Tell the window when the open file reaches a revision it did not write itself.
fn check_changes(handle: AppHandle, rx: Receiver<PathBuf>) {
    while let Ok(mut path) = rx.recv() {
        std::thread::sleep(Duration::from_millis(150)); // coalesce the burst of events of one write
        while let Ok(p) = rx.try_recv() {
            path = p;
        }
        let app = handle.state::<App>();
        let guard = lock(&app);
        let Some(s) = guard.as_ref().filter(|s| s.path == path) else { continue };
        if let Ok(disk) = chemstudio_core::document_revision(&path) {
            if disk != s.revision {
                let _ = handle.emit("document-changed", json!({ "disk_revision": disk, "revision": s.revision }));
            }
        }
    }
}

fn start(app: &App, path: &Path) -> Reply {
    let mut s = open_session(app, path).map_err(fail)?;
    let out = summary(&mut s)?;
    *lock(app) = Some(s);
    Ok(out)
}

#[tauri::command]
async fn project_new(app: State<'_, App>, path: String) -> Reply {
    let path = PathBuf::from(path);
    let id = chemstudio_core::document_id_of(&path).map_err(fail)?;
    let dir = path.parent().filter(|d| d.is_dir()).ok_or_else(|| fail(CoreError::new("NOT_FOUND", "folder does not exist")))?;
    let mut core = Core::open(dir).map_err(fail)?;
    core.call("document_create", json!({ "request_id": request_id(), "document_id": id })).map_err(fail)?;
    drop(core);
    start(&app, &path)
}

#[tauri::command]
async fn project_open(app: State<'_, App>, path: String) -> Reply {
    start(&app, Path::new(&path))
}

/// Take the version on disk (discarding nothing on disk; the window drops its draft).
#[tauri::command]
async fn project_reload(app: State<'_, App>) -> Reply {
    let mut guard = lock(&app);
    let s = guard.as_mut().ok_or_else(no_document)?;
    s.revision = chemstudio_core::document_revision(&s.path).map_err(fail)?;
    summary(s)
}

/// Copy the document (plus an optional uncommitted draft `{molecule_id, ket}`) to
/// `path` and continue there; the original file is not modified.
#[tauri::command]
async fn project_save_as(app: State<'_, App>, path: String, draft: Option<Value>, force: bool) -> Reply {
    let dst = PathBuf::from(path);
    {
        let mut guard = lock(&app);
        let s = guard.as_mut().ok_or_else(no_document)?;
        let draft = draft.map(|d| (d["molecule_id"].as_str().unwrap_or_default().to_string(), d["ket"].clone()));
        let id = s.document_id.clone();
        s.core.save_as(&id, &dst, force, draft).map_err(fail)?;
    }
    start(&app, &dst)
}

#[tauri::command]
async fn import_file(app: State<'_, App>, path: String, format: Option<Format>) -> Reply {
    let mut guard = lock(&app);
    let s = guard.as_mut().ok_or_else(no_document)?;
    let id = s.document_id.clone();
    let out = s.core.import_external(&id, s.revision, &request_id(), format, Path::new(&path)).map_err(fail)?;
    s.revision = out["revision"].as_u64().unwrap_or(s.revision);
    Ok(out)
}

/// Export a molecule, reaction or page through the publication pipeline (same render as
/// preview, CLI and MCP) to a file the user picked; PNG at 600 ppi.
#[tauri::command]
async fn export_file(
    app: State<'_, App>,
    molecule_id: Option<String>,
    reaction_id: Option<String>,
    page_id: Option<String>,
    path: String,
    format: Option<ImageFormat>,
) -> Reply {
    let path = PathBuf::from(path);
    let format = format
        .or_else(|| ImageFormat::from_path(&path))
        .ok_or_else(|| fail(CoreError::new("INVALID_ARGUMENT", "choose .svg, .pdf or .png")))?;
    let target = match (molecule_id, reaction_id, page_id) {
        (Some(m), None, None) => Target::Molecule(m),
        (None, Some(r), None) => Target::Reaction(r),
        (None, None, Some(p)) => Target::Page(p),
        _ => return Err(fail(CoreError::new("INVALID_ARGUMENT", "export one molecule, reaction or page"))),
    };
    let mut guard = lock(&app);
    let s = guard.as_mut().ok_or_else(no_document)?;
    let id = s.document_id.clone();
    s.core.export_external(&id, &target, format, &path).map_err(fail)
}

/// Any core command on the open document. Writes get the window's revision as
/// `expected_revision`, so a file changed elsewhere yields REVISION_CONFLICT
/// instead of being overwritten.
#[tauri::command]
async fn core_call(app: State<'_, App>, name: String, mut args: Value) -> Reply {
    let mut guard = lock(&app);
    let s = guard.as_mut().ok_or_else(no_document)?;
    let write = chemstudio_core::WRITE_COMMANDS.contains(&name.as_str());
    if let Some(obj) = args.as_object_mut() {
        if name != "style_list" {
            obj.insert("document_id".into(), json!(s.document_id));
        }
        if write {
            obj.insert("expected_revision".into(), json!(s.revision));
            obj.entry("request_id").or_insert_with(|| json!(request_id()));
        }
    }
    let out = s.core.call(&name, args).map_err(fail)?;
    if write && out["dry_run"] != json!(true) {
        s.revision = out["revision"].as_u64().unwrap_or(s.revision);
    }
    Ok(out)
}

fn owner(window: &tauri::WebviewWindow) -> *mut std::ffi::c_void {
    window.hwnd().map(|h| h.0).unwrap_or(std::ptr::null_mut())
}

#[tauri::command]
fn dialog_open(window: tauri::WebviewWindow, kind: String) -> Option<String> {
    let filter = if kind == "project" { dialog::PROJECT_FILTER } else { dialog::IMPORT_FILTER };
    dialog::pick(owner(&window), false, filter, "").map(|p| p.display().to_string())
}

#[tauri::command]
fn dialog_save(window: tauri::WebviewWindow, kind: Option<String>) -> Option<String> {
    let (filter, ext) = match kind.as_deref() {
        Some("image") => (dialog::IMAGE_FILTER, "pdf"),
        _ => (dialog::PROJECT_FILTER, "chemproj"),
    };
    dialog::pick(owner(&window), true, filter, ext).map(|p| p.display().to_string())
}

fn main() {
    let (changed, rx) = mpsc::channel();
    let builder = tauri::Builder::default()
        .manage(App { session: Mutex::new(None), changed })
        .setup(move |app| {
            let handle = app.handle().clone();
            std::thread::spawn(move || check_changes(handle, rx));
            Ok(())
        });
    #[cfg(not(feature = "selftest"))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        project_new, project_open, project_reload, project_save_as, import_file, export_file, core_call, dialog_open, dialog_save
    ]);
    #[cfg(feature = "selftest")]
    let builder = selftest::install(builder).invoke_handler(tauri::generate_handler![
        project_new, project_open, project_reload, project_save_as, import_file, export_file, core_call, dialog_open, dialog_save,
        selftest::selftest_input, selftest::selftest_checkpoint, selftest::selftest_worker_pid, selftest::selftest_finish
    ]);
    builder.run(tauri::generate_context!()).expect("error while running ChemStudio");
}
