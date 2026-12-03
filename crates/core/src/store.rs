//! `.chemproj` storage: ZIP (manifest.json, document.json, sources/), exclusive
//! lock on `<file>.lock`, revision check, temp file + fsync + atomic rename.

use std::collections::HashSet;
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use fs2::FileExt;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use zip::ZipArchive;

use crate::{CoreError, PatchOp, Result};

const SCHEMA_VERSION: &str = "1.0";
const MAX_ENTRIES: usize = 10_000;
const MAX_JSON_BYTES: u64 = 64 << 20; // manifest.json / document.json, decompressed
const MAX_ENTRY_BYTES: u64 = 256 << 20; // one archived source file
const MAX_TOTAL_BYTES: u64 = 1 << 30; // all entries, decompressed
const REQUEST_LOG: usize = 256; // ponytail: FIFO of recent request ids, persistent table if replay windows must be longer

/// One SDF data item; a list keeps file order and repeated names.
#[derive(Serialize, Deserialize, Clone, PartialEq, Debug)]
pub struct Property {
    pub name: String,
    pub value: String,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Molecule {
    pub id: String,
    #[serde(default)]
    pub name: String,
    pub graph_revision: u64,
    pub ket: Value,
    pub conformers_3d: Vec<Value>,
    pub properties: Vec<Property>,
    pub source: Value,
    /// Undo records of explicit transformations (molecule_standardize), newest last.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub history: Vec<Value>,
}

/// Text lines drawn above and below a reaction arrow.
#[derive(Serialize, Deserialize, JsonSchema, Clone, Debug, Default, PartialEq)]
pub struct Conditions {
    #[serde(default)]
    pub above: Vec<String>,
    #[serde(default)]
    pub below: Vec<String>,
}

/// A reaction: component structures as KET (2D), each side in order.
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Reaction {
    pub id: String,
    #[serde(default)]
    pub name: String,
    pub reactants: Vec<Value>,
    #[serde(default)]
    pub agents: Vec<Value>,
    pub products: Vec<Value>,
    #[serde(default)]
    pub conditions: Conditions,
    pub source: Value,
}

#[derive(Serialize, Deserialize, Debug)]
pub struct Document {
    pub schema_version: String,
    pub document_id: String,
    pub revision: u64,
    pub style_id: String,
    pub molecules: Vec<Molecule>,
    #[serde(default)]
    pub reactions: Vec<Reaction>,
    pub pages: Vec<Value>,
    /// Recent (request_id, result) pairs for idempotent replays.
    #[serde(default)]
    pub requests: Vec<(String, Value)>,
}

/// A file stored under `sources/` by the next write: (entry name, bytes).
pub type Source = (String, Vec<u8>);

impl Document {
    pub fn molecule(&self, id: &str) -> Result<&Molecule> {
        self.molecules.iter().find(|m| m.id == id).ok_or_else(|| not_found(id))
    }
    pub fn molecule_mut(&mut self, id: &str) -> Result<&mut Molecule> {
        self.molecules.iter_mut().find(|m| m.id == id).ok_or_else(|| not_found(id))
    }
    pub fn reaction(&self, id: &str) -> Result<&Reaction> {
        self.reactions.iter().find(|r| r.id == id).ok_or_else(|| not_found(id))
    }
    pub fn reaction_mut(&mut self, id: &str) -> Result<&mut Reaction> {
        self.reactions.iter_mut().find(|r| r.id == id).ok_or_else(|| not_found(id))
    }
}

fn not_found(what: &str) -> CoreError {
    CoreError::new("NOT_FOUND", format!("{what} not found"))
}

fn io(e: impl std::fmt::Display) -> CoreError {
    CoreError::new("IO_ERROR", e.to_string())
}

fn invalid_doc(path: &Path, e: impl std::fmt::Display) -> CoreError {
    CoreError::new("INVALID_DOCUMENT", format!("{}: {e}", path.display()))
}

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// A Windows-safe file stem: no separators, reserved characters or device names.
fn valid_id(id: &str) -> bool {
    let stem = id.split('.').next().unwrap_or("").trim_end().to_ascii_uppercase();
    let device = ["CON", "PRN", "AUX", "NUL"].contains(&stem.as_str())
        || (stem.len() == 4 && (stem.starts_with("COM") || stem.starts_with("LPT")) && stem.as_bytes()[3].is_ascii_digit());
    (1..=128).contains(&id.chars().count())
        && !id.chars().any(|c| c.is_control() || "<>:\"/\\|?*".contains(c))
        && !id.starts_with(' ')
        && !id.ends_with(['.', ' '])
        && !device
}

/// `<workspace>/<id>.chemproj`; the id rules rule out path traversal.
pub fn doc_path(workspace: &Path, id: &str) -> Result<PathBuf> {
    if !valid_id(id) {
        return Err(CoreError::new("INVALID_ARGUMENT", format!("bad document id {id:?}")));
    }
    Ok(workspace.join(format!("{id}.chemproj")))
}

/// Document id of a `.chemproj` path (its file stem).
pub fn document_id_of(path: &Path) -> Result<String> {
    let bad = || CoreError::new("INVALID_ARGUMENT", format!("{} is not a usable .chemproj path", path.display()));
    if path.extension().is_none_or(|e| !e.eq_ignore_ascii_case("chemproj")) {
        return Err(bad());
    }
    let id = path.file_stem().and_then(|s| s.to_str()).ok_or_else(bad)?;
    if valid_id(id) { Ok(id.to_string()) } else { Err(bad()) }
}

/// Exclusive lock for the whole read-check-write; also removes temp files left
/// by a writer that died mid-write (nobody else can be writing while we hold it).
fn lock(path: &Path) -> Result<File> {
    let mut lock_path = path.as_os_str().to_owned();
    lock_path.push(".lock");
    let f = OpenOptions::new().create(true).truncate(false).write(true).open(lock_path).map_err(io)?;
    f.lock_exclusive().map_err(io)?;
    if let (Some(dir), Some(name)) = (path.parent(), path.file_name()) {
        let prefix = format!("{}.tmp", name.to_string_lossy());
        for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
            if entry.file_name().to_string_lossy().starts_with(&prefix) {
                let _ = std::fs::remove_file(entry.path());
            }
        }
    }
    Ok(f) // released on drop
}

static TEMP_SEQ: AtomicU64 = AtomicU64::new(0);

/// `<path>.tmp<pid>-<n>`: unique per process and per call.
pub fn temp_path(path: &Path) -> PathBuf {
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(format!(".tmp{}-{}", std::process::id(), TEMP_SEQ.fetch_add(1, Ordering::Relaxed)));
    PathBuf::from(tmp)
}

/// Fill a fresh temp file, fsync, then rename over `path`. On any failure the
/// temp file is removed and `path` keeps its previous content.
fn replace_atomic(path: &Path, fill: impl FnOnce(&mut File) -> std::io::Result<()>) -> Result<()> {
    let tmp = temp_path(path);
    let res = (|| {
        let mut f = OpenOptions::new().write(true).create_new(true).open(&tmp)?;
        fill(&mut f)?;
        f.sync_all()?;
        drop(f);
        std::fs::rename(&tmp, path) // MoveFileEx(REPLACE_EXISTING) on Windows
    })();
    if res.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    res.map_err(io)
}

pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    replace_atomic(path, |f| f.write_all(bytes))
}

/// Open a `.chemproj` and reject archives that are unsafe or too large to read.
fn open_zip(path: &Path) -> Result<ZipArchive<File>> {
    let file = File::open(path).map_err(|_| not_found(&path.display().to_string()))?;
    let mut zip = ZipArchive::new(file).map_err(|e| invalid_doc(path, e))?;
    if zip.len() > MAX_ENTRIES {
        return Err(invalid_doc(path, format!("{} entries (limit {MAX_ENTRIES})", zip.len())));
    }
    let mut total = 0u64;
    for i in 0..zip.len() {
        let entry = zip.by_index_raw(i).map_err(|e| invalid_doc(path, e))?;
        let name = entry.name().map_err(|e| invalid_doc(path, e))?.into_owned();
        if entry.enclosed_name().is_none() || name.contains('\\') || name.contains(':') {
            return Err(invalid_doc(path, format!("unsafe entry name {name:?}")));
        }
        if entry.size() > MAX_ENTRY_BYTES {
            return Err(invalid_doc(path, format!("{name} declares {} bytes", entry.size())));
        }
        total += entry.size();
    }
    if total > MAX_TOTAL_BYTES {
        return Err(invalid_doc(path, format!("{total} bytes uncompressed (limit {MAX_TOTAL_BYTES})")));
    }
    Ok(zip)
}

/// Read at most `limit` bytes; more than that (whatever the header declared) is an error.
fn read_limited(mut r: impl Read, limit: u64) -> std::io::Result<Vec<u8>> {
    let mut buf = Vec::new();
    r.by_ref().take(limit + 1).read_to_end(&mut buf)?;
    if buf.len() as u64 > limit {
        return Err(std::io::Error::other(format!("entry exceeds {limit} bytes")));
    }
    Ok(buf)
}

fn read_json(zip: &mut ZipArchive<File>, path: &Path, name: &str) -> Result<Value> {
    let entry = zip.by_name(name).map_err(|e| invalid_doc(path, format!("{name}: {e}")))?;
    let bytes = read_limited(entry, MAX_JSON_BYTES).map_err(|e| invalid_doc(path, format!("{name}: {e}")))?;
    serde_json::from_slice(&bytes).map_err(|e| invalid_doc(path, format!("{name}: {e}")))
}

fn read_path(path: &Path) -> Result<(Document, u64)> {
    let mut zip = open_zip(path)?;
    let doc = serde_json::from_value(read_json(&mut zip, path, "document.json")?).map_err(|e| invalid_doc(path, e))?;
    let created = read_json(&mut zip, path, "manifest.json")?["created_at"].as_u64().unwrap_or(0);
    Ok((doc, created))
}

pub fn read(path: &Path) -> Result<Document> {
    read_path(path).map(|(d, _)| d)
}

/// Current revision from manifest.json only.
pub fn revision(path: &Path) -> Result<u64> {
    let mut zip = open_zip(path)?;
    read_json(&mut zip, path, "manifest.json")?["revision"]
        .as_u64()
        .ok_or_else(|| invalid_doc(path, "manifest.json has no revision"))
}

/// Names of the archived source files.
pub fn source_names(path: &Path) -> Result<Vec<String>> {
    let zip = open_zip(path)?;
    Ok(zip.file_names().filter_map(|n| n.ok()).filter(|n| n.starts_with("sources/")).map(|n| n.into_owned()).collect())
}

/// Write manifest + document + `sources`, then every `sources/` entry of `carry`
/// (the previous file) not replaced, copied without recompression.
fn write_doc(path: &Path, doc: &Document, created: u64, carry: Option<&Path>, sources: &[Source]) -> Result<()> {
    let manifest = json!({
        "schema_version": SCHEMA_VERSION, "app_version": env!("CARGO_PKG_VERSION"),
        "created_at": created, "updated_at": now(), "revision": doc.revision,
    });
    let doc_json = serde_json::to_vec_pretty(doc).map_err(io)?;
    let mut old = match carry {
        Some(p) if p.exists() => Some(open_zip(p)?),
        _ => None,
    };
    // `move`: the closure owns the source archive and closes it before the rename.
    replace_atomic(path, move |f| {
        let mut zip = zip::ZipWriter::new(f);
        let opts = zip::write::SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);
        zip.start_file("manifest.json", opts)?;
        zip.write_all(&serde_json::to_vec_pretty(&manifest)?)?;
        zip.start_file("document.json", opts)?;
        zip.write_all(&doc_json)?;
        let mut seen = HashSet::new();
        for (name, bytes) in sources {
            if seen.insert(name.clone()) {
                zip.start_file(name, opts)?;
                zip.write_all(bytes)?;
            }
        }
        if let Some(old) = old.as_mut() {
            for i in 0..old.len() {
                let entry = old.by_index_raw(i)?;
                let name = entry.name()?.into_owned();
                if name.starts_with("sources/") && seen.insert(name) {
                    zip.raw_copy_file(entry)?;
                }
            }
        }
        zip.finish()?;
        drop(old); // release the handle on the file about to be replaced
        Ok(())
    })
}

/// Create a document. Returns the result recorded for `request_id`, with
/// `replayed: true` when the same request already created this file.
pub fn create(path: &Path, style_id: &str, request_id: &str) -> Result<Value> {
    let id = document_id_of(path)?;
    let _guard = lock(path)?;
    if path.exists() {
        let (doc, _) = read_path(path)?;
        if let Some((_, prev)) = doc.requests.iter().find(|(r, _)| r == request_id) {
            let mut prev = prev.clone();
            prev["replayed"] = json!(true);
            return Ok(prev);
        }
        return Err(CoreError::new("FILE_EXISTS", format!("{} exists", path.display())));
    }
    let result = json!({ "document_id": id, "revision": 1, "path": path });
    let doc = Document {
        schema_version: SCHEMA_VERSION.into(),
        document_id: id,
        revision: 1,
        style_id: style_id.into(),
        molecules: vec![],
        reactions: vec![],
        pages: vec![],
        requests: vec![(request_id.into(), result.clone())],
    };
    write_doc(path, &doc, now(), None, &[])?;
    Ok(result)
}

/// Locked read-check-modify-write. `f` edits the document and may queue files for
/// `sources/`; on error nothing is written.
pub fn transact(
    path: &Path,
    expected_revision: u64,
    request_id: &str,
    dry_run: bool,
    f: impl FnOnce(&mut Document, &mut Vec<Source>) -> Result<Value>,
) -> Result<Value> {
    let _guard = lock(path)?;
    let (mut doc, created) = read_path(path)?;
    if let Some((_, prev)) = doc.requests.iter().find(|(r, _)| r == request_id) {
        let mut prev = prev.clone();
        prev["replayed"] = json!(true);
        return Ok(prev);
    }
    if doc.revision != expected_revision {
        let mut e = CoreError::new(
            "REVISION_CONFLICT",
            format!("expected_revision {expected_revision} but document is at {}", doc.revision),
        );
        e.details = json!({ "current_revision": doc.revision });
        return Err(e);
    }
    let mut sources = Vec::new();
    let mut out = f(&mut doc, &mut sources)?;
    if dry_run {
        out["dry_run"] = json!(true);
        out["revision"] = json!(doc.revision);
        return Ok(out);
    }
    doc.revision += 1;
    out["revision"] = json!(doc.revision);
    doc.requests.push((request_id.into(), out.clone()));
    if doc.requests.len() > REQUEST_LOG {
        doc.requests.remove(0);
    }
    write_doc(path, &doc, created, Some(path), &sources)?;
    Ok(out)
}

/// Copy `src` (with its sources/) to a new document `dst`; `f` may change the copy
/// (returns whether it did, which counts as one more revision).
pub fn save_as(src: &Path, dst: &Path, force: bool, f: impl FnOnce(&mut Document) -> Result<bool>) -> Result<Value> {
    let id = document_id_of(dst)?;
    let src_real = src.canonicalize().map_err(|_| not_found(&src.display().to_string()))?;
    if dst.canonicalize().is_ok_and(|d| d == src_real) {
        return Err(CoreError::new("INVALID_ARGUMENT", "save-as target is the open document itself"));
    }
    // Lock in a fixed (path) order so two crossed save-as calls cannot deadlock.
    let key = |p: &Path| p.to_string_lossy().to_lowercase();
    let (first, second) = if key(src) <= key(dst) { (src, dst) } else { (dst, src) };
    let _first = lock(first)?;
    let _second = lock(second)?;
    if dst.exists() && !force {
        return Err(CoreError::new("FILE_EXISTS", format!("{} exists", dst.display())));
    }
    let (mut doc, _) = read_path(src)?;
    if f(&mut doc)? {
        doc.revision += 1;
    }
    doc.document_id = id;
    doc.requests.clear();
    write_doc(dst, &doc, now(), Some(src), &[])?;
    Ok(json!({ "document_id": doc.document_id, "revision": doc.revision, "path": dst }))
}

/// Apply ops to a KET copy. Returns whether the chemical graph changed
/// (anything beyond atom `location` moves).
pub fn apply_patch(ket: &mut Value, ops: &[PatchOp]) -> Result<bool> {
    let bad = |m: String| CoreError::new("INVALID_STRUCTURE", m);
    let mut topology = false;
    for op in ops {
        let (node, key) = match op {
            PatchOp::ReplaceKet { ket: new } => {
                if !new.get("root").is_some_and(Value::is_object) {
                    return Err(bad("replace_ket needs a KET document with a root object".into()));
                }
                *ket = new.clone();
                topology = true;
                continue;
            }
            PatchOp::SetAtom { node, .. } | PatchOp::AddAtom { node, .. } => (node, "atoms"),
            PatchOp::SetBond { node, .. } | PatchOp::AddBond { node, .. } => (node, "bonds"),
        };
        let n_atoms = ket[node.as_str()]["atoms"].as_array().map_or(0, Vec::len);
        let list = ket
            .get_mut(node.as_str())
            .filter(|n| n["type"] == "molecule")
            .and_then(|n| n.as_object_mut())
            .ok_or_else(|| bad(format!("KET node {node} is not a molecule")))?
            .entry(key)
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or_else(|| bad(format!("{node}.{key} is not an array")))?;
        match op {
            PatchOp::SetAtom { index, set, .. } | PatchOp::SetBond { index, set, .. } => {
                let len = list.len();
                let item = list
                    .get_mut(*index)
                    .and_then(Value::as_object_mut)
                    .ok_or_else(|| bad(format!("{node}.{key}[{index}] out of range ({len})")))?;
                for (k, v) in set {
                    if k == "atoms" {
                        return Err(bad("bond endpoints cannot be changed; add a new bond".into()));
                    }
                    if v.is_null() { item.remove(k) } else { item.insert(k.clone(), v.clone()) };
                    topology |= k != "location";
                }
            }
            PatchOp::AddAtom { atom, .. } => {
                list.push(Value::Object(atom.clone()));
                topology = true;
            }
            PatchOp::AddBond { bond, .. } => {
                let raw = bond.get("atoms").and_then(Value::as_array);
                let invalid = || bad(format!("bond atoms {raw:?} must be two distinct indices < {n_atoms}"));
                let ends = raw
                    .filter(|a| a.len() == 2)
                    .ok_or_else(invalid)?
                    .iter()
                    .map(|v| v.as_u64().filter(|&i| i < n_atoms as u64).ok_or_else(invalid))
                    .collect::<Result<Vec<u64>>>()?;
                if ends[0] == ends[1] {
                    return Err(invalid());
                }
                list.push(Value::Object(bond.clone()));
                topology = true;
            }
            PatchOp::ReplaceKet { .. } => unreachable!("handled above"),
        }
    }
    Ok(topology)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ethanol() -> Value {
        json!({"root": {"nodes": [{"$ref": "mol0"}]}, "mol0": {"type": "molecule",
            "atoms": [{"label": "C", "location": [0, 0, 0]}, {"label": "C", "location": [1, 0, 0]}, {"label": "O", "location": [2, 0, 0]}],
            "bonds": [{"type": 1, "atoms": [0, 1]}, {"type": 1, "atoms": [1, 2]}]}})
    }

    fn ops(v: Value) -> Vec<PatchOp> {
        serde_json::from_value(v).unwrap()
    }

    fn scratch(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("chemstudio_{tag}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn patch_edits_and_classifies_topology() {
        let mut k = ethanol();
        assert!(!apply_patch(&mut k, &ops(json!([{"op": "set_atom", "index": 0, "set": {"location": [0, 1, 0]}}]))).unwrap());
        let t = apply_patch(&mut k, &ops(json!([
            {"op": "set_atom", "index": 2, "set": {"label": "N"}},
            {"op": "add_atom", "atom": {"label": "C", "location": [3, 0, 0]}},
            {"op": "add_bond", "bond": {"type": 1, "atoms": [2, 3]}}
        ]))).unwrap();
        assert!(t);
        assert_eq!(k["mol0"]["atoms"][2]["label"], "N");
        assert_eq!(k["mol0"]["bonds"].as_array().unwrap().len(), 3);
        assert!(apply_patch(&mut k, &ops(json!([{"op": "replace_ket", "ket": ethanol()}]))).unwrap());
        assert_eq!(k, ethanol());
    }

    #[test]
    fn patch_rejects_bad_indices() {
        let mut k = ethanol();
        for bad in [
            json!([{"op": "set_atom", "index": 9, "set": {"label": "N"}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, 7]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": null}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": "0,1"}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, -1, 1]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, -1]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, 1, 2]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [1]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [1, 1]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, 1.5]}}]),
            json!([{"op": "add_bond", "bond": {"type": 1, "atoms": ["0", 1]}}]),
            json!([{"op": "set_bond", "index": 0, "set": {"atoms": [0, 2]}}]),
            json!([{"op": "set_atom", "node": "mol9", "index": 0, "set": {}}]),
            json!([{"op": "replace_ket", "ket": {"mol0": {}}}]),
        ] {
            assert_eq!(apply_patch(&mut k, &ops(bad)).unwrap_err().code, "INVALID_STRUCTURE");
        }
        assert_eq!(k, ethanol(), "rejected ops must leave the KET untouched");
        assert!(apply_patch(&mut k, &ops(json!([{"op": "add_bond", "bond": {"type": 1, "atoms": [0, 2]}}]))).unwrap());
    }

    #[test]
    fn transaction_conflict_replay_and_rollback() {
        let ws = scratch("store");
        let p = doc_path(&ws, "d1").unwrap();
        create(&p, "acs_1996", "r0").unwrap();
        let add = |d: &mut Document, _: &mut Vec<Source>| {
            d.pages.push(json!({}));
            Ok(json!({}))
        };
        assert_eq!(transact(&p, 1, "r1", false, add).unwrap()["revision"], 2);
        assert_eq!(transact(&p, 1, "r1", false, add).unwrap()["replayed"], true);
        assert_eq!(transact(&p, 1, "r2", false, add).unwrap_err().code, "REVISION_CONFLICT");
        let fail = |d: &mut Document, _: &mut Vec<Source>| {
            d.pages.clear();
            Err(CoreError::new("INVALID_STRUCTURE", "x"))
        };
        assert!(transact(&p, 2, "r3", false, fail).is_err());
        let doc = read(&p).unwrap();
        assert_eq!((doc.revision, doc.pages.len()), (2, 1));
        assert_eq!(revision(&p).unwrap(), 2);
        assert_eq!(doc_path(&ws, "../x").unwrap_err().code, "INVALID_ARGUMENT");
        std::fs::remove_dir_all(&ws).unwrap();
    }

    #[test]
    fn create_is_idempotent_per_request_id() {
        let ws = scratch("create");
        let p = doc_path(&ws, "Project 1 (draft)").unwrap();
        let first = create(&p, "acs_1996", "c1").unwrap();
        assert!(first.get("replayed").is_none());
        let again = create(&p, "acs_1996", "c1").unwrap();
        assert_eq!((again["replayed"].clone(), again["revision"].clone()), (json!(true), json!(1)));
        assert_eq!(again["document_id"], "Project 1 (draft)");
        assert_eq!(create(&p, "acs_1996", "c2").unwrap_err().code, "FILE_EXISTS");
        std::fs::remove_dir_all(&ws).unwrap();
    }

    #[test]
    fn document_ids_reject_unsafe_names() {
        for bad in ["", "..", "a/b", "a\\b", "c:x", "NUL", "com1", "lpt9.txt", "x.", " x", "a\u{1}b", &"x".repeat(129)] {
            assert!(!valid_id(bad), "{bad:?}");
        }
        for ok in ["d1", "Project 1 (draft)", "苯环", "com10", "a.b"] {
            assert!(valid_id(ok), "{ok:?}");
        }
    }

    #[test]
    fn sources_survive_later_writes_and_save_as() {
        let ws = scratch("sources");
        let p = doc_path(&ws, "s").unwrap();
        create(&p, "acs_1996", "c").unwrap();
        transact(&p, 1, "i", false, |_, src| {
            src.push(("sources/abc.sdf".into(), b"raw sdf bytes".to_vec()));
            Ok(json!({}))
        })
        .unwrap();
        transact(&p, 2, "j", false, |d, _| {
            d.pages.push(json!({}));
            Ok(json!({}))
        })
        .unwrap();
        assert_eq!(source_names(&p).unwrap(), ["sources/abc.sdf"]);
        let copy = ws.join("copy.chemproj");
        let out = save_as(&p, &copy, false, |d| {
            d.pages.clear();
            Ok(true)
        })
        .unwrap();
        assert_eq!((out["document_id"].clone(), out["revision"].clone()), (json!("copy"), json!(4)));
        assert_eq!(source_names(&copy).unwrap(), ["sources/abc.sdf"]);
        let mut zip = open_zip(&copy).unwrap();
        let mut bytes = Vec::new();
        zip.by_name("sources/abc.sdf").unwrap().read_to_end(&mut bytes).unwrap();
        assert_eq!(bytes, b"raw sdf bytes");
        assert_eq!(read(&p).unwrap().pages.len(), 1, "save-as leaves the source document alone");
        assert_eq!(save_as(&p, &copy, false, |_| Ok(false)).unwrap_err().code, "FILE_EXISTS");
        assert_eq!(save_as(&p, &p, true, |_| Ok(false)).unwrap_err().code, "INVALID_ARGUMENT");
        std::fs::remove_dir_all(&ws).unwrap();
    }

    #[test]
    fn interrupted_write_keeps_original_and_stale_temps_are_cleaned() {
        let ws = scratch("interrupt");
        let p = doc_path(&ws, "d").unwrap();
        create(&p, "acs_1996", "c").unwrap();
        let before = std::fs::read(&p).unwrap();
        // A write that fails half-way (e.g. disk full) leaves the original and no temp file.
        let err = replace_atomic(&p, |f| {
            f.write_all(b"PK partial")?;
            Err(std::io::Error::other("interrupted"))
        });
        assert!(err.is_err());
        assert_eq!(std::fs::read(&p).unwrap(), before);
        // A writer killed after creating its temp file: the next locked transaction removes it.
        let stale = PathBuf::from(format!("{}.tmp99999-0", p.display()));
        std::fs::write(&stale, b"PK half").unwrap();
        transact(&p, 1, "t", false, |_, _| Ok(json!({}))).unwrap();
        assert!(!stale.exists());
        assert_eq!(read(&p).unwrap().revision, 2);
        let names: Vec<_> = std::fs::read_dir(&ws).unwrap().flatten().map(|e| e.file_name()).collect();
        assert_eq!(names.len(), 2, "only the document and its lock file: {names:?}");
        assert_ne!(temp_path(&p), temp_path(&p), "temp names are unique within one process");
        std::fs::remove_dir_all(&ws).unwrap();
    }

    #[test]
    fn unsafe_or_oversized_archives_are_rejected() {
        let ws = scratch("zip");
        let write_zip = |name: &str, entries: &[(&str, &[u8])]| {
            let p = ws.join(name);
            let mut zip = zip::ZipWriter::new(File::create(&p).unwrap());
            for (n, b) in entries {
                zip.start_file(*n, zip::write::SimpleFileOptions::default()).unwrap();
                zip.write_all(b).unwrap();
            }
            zip.finish().unwrap();
            p
        };
        let traversal = write_zip("t.chemproj", &[("document.json", b"{}"), ("../evil.txt", b"x")]);
        assert_eq!(read(&traversal).unwrap_err().code, "INVALID_DOCUMENT");
        let absolute = write_zip("a.chemproj", &[("document.json", b"{}"), ("C:/evil.txt", b"x")]);
        assert_eq!(read(&absolute).unwrap_err().code, "INVALID_DOCUMENT");
        let many: Vec<(String, &[u8])> = (0..=MAX_ENTRIES).map(|i| (format!("assets/{i}"), &b""[..])).collect();
        let many: Vec<(&str, &[u8])> = many.iter().map(|(n, b)| (n.as_str(), *b)).collect();
        assert_eq!(read(&write_zip("m.chemproj", &many)).unwrap_err().code, "INVALID_DOCUMENT");
        let garbage = ws.join("g.chemproj");
        std::fs::write(&garbage, b"not a zip").unwrap();
        assert_eq!(read(&garbage).unwrap_err().code, "INVALID_DOCUMENT");
        // The decompressed size is enforced on the bytes actually read, not the header.
        assert!(read_limited(&b"0123456789"[..], 10).is_ok());
        assert!(read_limited(&b"0123456789A"[..], 10).is_err());
        std::fs::remove_dir_all(&ws).unwrap();
    }
}
