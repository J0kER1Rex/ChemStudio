//! ChemStudio core: the only writer of `.chemproj` documents, the owner of the
//! Python engine worker, and the shared command dispatch for GUI, CLI and MCP.

mod canvas;
mod compose;
mod store;
mod worker;

use std::path::{Component, Path, PathBuf};

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

pub use canvas::{Content, Object, Page, Transform};
pub use compose::{ArrowKind, Cell, Text};
pub use store::{document_id_of, Conditions, Document, Molecule, Property, Reaction};
pub use worker::Worker;

#[derive(Debug, Clone, Serialize)]
pub struct CoreError {
    pub code: &'static str,
    pub message: String,
    #[serde(skip_serializing_if = "Value::is_null")]
    pub details: Value,
}

impl CoreError {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self { code, message: message.into(), details: Value::Null }
    }
}

pub type Result<T> = std::result::Result<T, CoreError>;

const MAX_IMPORT_BYTES: u64 = 256 << 20;
pub const DEFAULT_DPI: f32 = 600.0;

// ---- formats ----

/// Structure file formats. CDX/CDXML are best effort through Indigo with a loss report;
/// InChI is read and written one per line; an InChIKey is export only (a hash).
#[derive(Serialize, Deserialize, JsonSchema, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum Format {
    Smiles,
    Sdf,
    Mol,
    Ket,
    Cdxml,
    Cdx,
    Inchi,
    Inchikey,
}

impl Format {
    /// From a file extension: .smi/.smiles/.txt, .sdf/.sd, .mol, .ket, .cdxml, .cdx, .inchi, .inchikey.
    pub fn from_path(p: &Path) -> Option<Format> {
        let ext = p.extension()?.to_string_lossy().to_ascii_lowercase();
        Some(match ext.as_str() {
            "smi" | "smiles" | "txt" => Format::Smiles,
            "sdf" | "sd" => Format::Sdf,
            "mol" => Format::Mol,
            "ket" => Format::Ket,
            "cdxml" => Format::Cdxml,
            "cdx" => Format::Cdx,
            "inchi" => Format::Inchi,
            "inchikey" => Format::Inchikey,
            _ => return None,
        })
    }

    fn name(self) -> &'static str {
        match self {
            Format::Smiles => "smiles",
            Format::Sdf => "sdf",
            Format::Mol => "mol",
            Format::Ket => "ket",
            Format::Cdxml => "cdxml",
            Format::Cdx => "cdx",
            Format::Inchi => "inchi",
            Format::Inchikey => "inchikey",
        }
    }
}

/// Reaction formats: MDL RXN, or reaction SMILES (one per line, `reactants>agents>products name`).
#[derive(Serialize, Deserialize, JsonSchema, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum ReactionFormat {
    Rxn,
    Smiles,
}

impl ReactionFormat {
    /// .rxn, or .rsmi (and .smi/.smiles/.txt) for reaction SMILES.
    pub fn from_path(p: &Path) -> Option<ReactionFormat> {
        match p.extension()?.to_string_lossy().to_ascii_lowercase().as_str() {
            "rxn" => Some(ReactionFormat::Rxn),
            "rsmi" | "smi" | "smiles" | "txt" => Some(ReactionFormat::Smiles),
            _ => None,
        }
    }

    fn name(self) -> &'static str {
        match self {
            ReactionFormat::Rxn => "rxn",
            ReactionFormat::Smiles => "rsmi",
        }
    }
}

#[derive(Serialize, Deserialize, JsonSchema, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum ImageFormat {
    Svg,
    Pdf,
    Png,
}

impl ImageFormat {
    pub fn from_path(p: &Path) -> Option<ImageFormat> {
        match p.extension()?.to_string_lossy().to_ascii_lowercase().as_str() {
            "svg" => Some(ImageFormat::Svg),
            "pdf" => Some(ImageFormat::Pdf),
            "png" => Some(ImageFormat::Png),
            _ => None,
        }
    }
}

#[derive(Deserialize, JsonSchema, Clone, Copy, Default, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum ConvertMode {
    /// Write the structure from the stored KET, with a loss report.
    #[default]
    Convert,
    /// Return the imported record unchanged (same format, structure never edited).
    PreserveSource,
}

// ---- command arguments (JSON Schema exported for MCP tools) ----

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct NoArgs {}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DocumentCreate {
    /// Idempotency key.
    pub request_id: String,
    /// Optional document id (a Windows-safe file stem, at most 128 characters); the file is
    /// `<workspace>/<id>.chemproj`. Derived from request_id when omitted.
    pub document_id: Option<String>,
    /// Style preset id, default `acs_1996`.
    pub style_id: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DocumentOpen {
    /// A `.chemproj` file in the workspace root; it is checked and summarised.
    pub path: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DocumentInspect {
    pub document_id: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct DocumentSave {
    pub document_id: String,
    /// Save a copy as this `.chemproj` (in the workspace). Without it, confirms the
    /// document is stored (every committed change is already written atomically).
    pub path: Option<String>,
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeImport {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    /// Format; inferred from the file extension when `path` is given.
    pub format: Option<Format>,
    /// Inline text (one SMILES per line, SDF/MOL text, KET JSON or CDXML).
    pub data: Option<String>,
    /// File inside the workspace, instead of `data` (required for binary CDX).
    pub path: Option<String>,
    /// Original file name of inline `data`, kept as provenance.
    pub source_name: Option<String>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeInspect {
    pub document_id: String,
    pub molecule_id: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeValidate {
    pub document_id: String,
    /// Stored molecule to check (ignored when `ket` is given).
    pub molecule_id: Option<String>,
    /// Unsaved KET to check instead, e.g. an editor draft.
    pub ket: Option<Value>,
}

fn mol0() -> String {
    "mol0".into()
}

/// One edit of the KET payload. Atom and bond indices are 0-based within the KET
/// node (`mol0` by default) and are valid only for the `expected_revision` given.
#[derive(Deserialize, JsonSchema, Clone)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum PatchOp {
    /// Merge fields into an atom (`label`, `charge`, `isotope`, `location`, ...); `null` removes a field.
    SetAtom { #[serde(default = "mol0")] node: String, index: usize, set: Map<String, Value> },
    /// Append an atom, e.g. `{"label": "N", "location": [x, y, 0]}`.
    AddAtom { #[serde(default = "mol0")] node: String, atom: Map<String, Value> },
    /// Merge fields into a bond (`type`, `stereo`, ...); `null` removes a field.
    SetBond { #[serde(default = "mol0")] node: String, index: usize, set: Map<String, Value> },
    /// Append a bond, e.g. `{"type": 1, "atoms": [0, 5]}`.
    AddBond { #[serde(default = "mol0")] node: String, bond: Map<String, Value> },
    /// Replace the whole KET (an editor commit).
    ReplaceKet { ket: Value },
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculePatch {
    pub document_id: String,
    pub molecule_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    pub ops: Vec<PatchOp>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeClean2d {
    pub document_id: String,
    pub molecule_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeConvert {
    pub document_id: String,
    pub molecule_id: String,
    pub format: Format,
    #[serde(default)]
    pub mode: ConvertMode,
    /// Write to this workspace file instead of returning the text (CDX comes back base64).
    pub output: Option<String>,
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BatchConvert {
    /// Workspace file, read record by record.
    pub input: String,
    /// Workspace file to write (SMILES or SDF for many records).
    pub output: String,
    pub from: Option<Format>,
    pub to: Option<Format>,
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct BatchRender {
    /// Structure file in the workspace (all records), or use `document_id`.
    pub input: Option<String>,
    pub document_id: Option<String>,
    /// Molecules of `document_id` to draw (default: all, in document order).
    pub molecule_ids: Option<Vec<String>>,
    pub output: String,
    /// svg, pdf or png; inferred from `output` when omitted.
    pub format: Option<ImageFormat>,
    pub style_id: Option<String>,
    /// Molecules per row (default 4).
    pub columns: Option<usize>,
    /// PNG resolution in pixels per inch (default 600).
    pub dpi: Option<f32>,
    /// Caption under each drawing: its bold 1-based number ...
    #[serde(default)]
    pub label_index: bool,
    /// ... its name (SDF title line / SMILES name) ...
    #[serde(default)]
    pub label_name: bool,
    /// ... and these SDF properties as "name: value" lines (e.g. ["IC50"]).
    #[serde(default)]
    pub label_properties: Vec<String>,
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct SubstructureSearch {
    /// SMARTS query (parsed as a query, never sanitized as a molecule).
    pub smarts: String,
    /// Search the molecules of this document ...
    pub document_id: Option<String>,
    /// ... or a structure file in the workspace, streamed.
    pub input: Option<String>,
    pub format: Option<Format>,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct StyleGet {
    pub style_id: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct StyleApply {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    pub style_id: String,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RenderPreview {
    pub document_id: String,
    /// The molecule to draw, or give `reaction_id`.
    pub molecule_id: Option<String>,
    pub reaction_id: Option<String>,
    /// Style preset id; defaults to the document style.
    pub style_id: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct RenderExport {
    pub document_id: String,
    /// The molecule to draw, or give `reaction_id` for a reaction scheme.
    pub molecule_id: Option<String>,
    pub reaction_id: Option<String>,
    /// svg, pdf or png; inferred from `output` when omitted.
    pub format: Option<ImageFormat>,
    /// Output file inside the workspace.
    pub output: String,
    /// Style preset id; defaults to the document style.
    pub style_id: Option<String>,
    /// PNG resolution in pixels per inch (default 600).
    pub dpi: Option<f32>,
    /// Overwrite an existing output file.
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ReactionImport {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    /// rxn or smiles (reaction SMILES); inferred from the extension of `path` (.rxn, .rsmi).
    pub format: Option<ReactionFormat>,
    /// Inline RXN text or reaction SMILES lines.
    pub data: Option<String>,
    /// File inside the workspace, instead of `data`.
    pub path: Option<String>,
    pub source_name: Option<String>,
    /// Text lines above / below the arrow (applied to every imported reaction).
    pub conditions: Option<Conditions>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ReactionUpdate {
    pub document_id: String,
    pub reaction_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    pub name: Option<String>,
    /// Replaces the condition lines above / below the arrow.
    pub conditions: Option<Conditions>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct ReactionConvert {
    pub document_id: String,
    pub reaction_id: String,
    pub format: ReactionFormat,
    /// Write to this workspace file instead of returning the text.
    pub output: Option<String>,
    #[serde(default)]
    pub force: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeAlign {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    /// Molecules to align (the reference may be among them).
    pub molecule_ids: Vec<String>,
    /// Molecule whose current 2D coordinates are kept and copied; default the first of `molecule_ids`.
    pub reference_id: Option<String>,
    /// Common core as SMARTS; default the maximum common substructure (RDKit FMCS, complete rings).
    pub core_smarts: Option<String>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Serialize, Deserialize, JsonSchema, Clone, Copy, Debug)]
#[serde(rename_all = "snake_case")]
pub enum StandardizeOp {
    /// Keep the largest organic fragment (desalt).
    LargestFragment,
    /// Neutralize charges where a neutral form exists.
    Neutralize,
    /// RDKit canonical tautomer.
    CanonicalTautomer,
    /// Functional-group normalization (e.g. charge-separated nitro).
    Normalize,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct MoleculeStandardize {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    pub molecule_ids: Vec<String>,
    /// Applied in order. Nothing is standardized implicitly (imports never are).
    #[serde(default)]
    pub operations: Vec<StandardizeOp>,
    /// Undo the latest standardization of each molecule instead (refused if it was edited since).
    #[serde(default)]
    pub undo: bool,
    /// Preview: report before/after SMILES and formula without writing.
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CanvasCreate {
    pub document_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    /// Default: a new UUID.
    pub page_id: Option<String>,
    /// Fixed page size in pt; omit both to fit the content.
    pub width_pt: Option<f64>,
    pub height_pt: Option<f64>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum CanvasOp {
    /// Add an object (`{"type": "molecule" | "reaction" | "text" | "arrow" | "icon", ..., "transform": {...}}`).
    Add { object: Object },
    /// Replace an object's transform and/or content.
    Update { object_id: String, transform: Option<Transform>, content: Option<Content> },
    Remove { object_id: String },
    /// Page size in pt; null fits the content.
    Resize { width_pt: Option<f64>, height_pt: Option<f64> },
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CanvasPatch {
    pub document_id: String,
    pub page_id: String,
    pub expected_revision: u64,
    pub request_id: String,
    pub ops: Vec<CanvasOp>,
    #[serde(default)]
    pub dry_run: bool,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CanvasInspect {
    pub document_id: String,
    pub page_id: String,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct CanvasExport {
    pub document_id: String,
    pub page_id: String,
    /// Output file inside the workspace.
    pub output: String,
    /// svg, pdf or png; inferred from `output` when omitted.
    pub format: Option<ImageFormat>,
    /// PNG resolution in pixels per inch (default 600).
    pub dpi: Option<f32>,
    #[serde(default)]
    pub force: bool,
}

/// MCP tool list (v0.2 section 7.2, P0 + S3 P1): (name, description, input JSON Schema).
/// `render_preview` and `canvas_preview` are the GUI's in-memory twins of the exports and are not listed.
pub fn tools() -> Vec<(&'static str, &'static str, Value)> {
    fn schema<T: JsonSchema>() -> Value {
        serde_json::to_value(schemars::schema_for!(T)).expect("schema serializes")
    }
    vec![
        ("document_create", "Create an empty .chemproj document in the workspace.", schema::<DocumentCreate>()),
        ("document_open", "Check a .chemproj in the workspace root and summarise it.", schema::<DocumentOpen>()),
        ("document_inspect", "Summarise a document: revision, style, molecules, archived sources.", schema::<DocumentInspect>()),
        ("document_save", "Confirm the document is stored, or save a copy as another .chemproj.", schema::<DocumentSave>()),
        ("molecule_import", "Import SMILES / SDF / MOL / KET / CDXML / CDX / InChI records (3D conformers and SDF properties kept apart from the 2D KET; CDX/CDXML page-object loss reported).", schema::<MoleculeImport>()),
        ("molecule_inspect", "Return a molecule (KET, properties, conformers, source) and the document revision.", schema::<MoleculeInspect>()),
        ("molecule_patch", "Apply KET atom/bond edits under optimistic locking (expected_revision).", schema::<MoleculePatch>()),
        ("molecule_validate", "Valence and aromaticity check of a stored molecule or a given KET.", schema::<MoleculeValidate>()),
        ("molecule_describe", "Formula, MW, exact mass, LogP, TPSA, HBD/HBA of a molecule.", schema::<MoleculeInspect>()),
        ("molecule_clean_2d", "Recompute 2D coordinates (CoordGen); 3D conformers are left untouched.", schema::<MoleculeClean2d>()),
        ("molecule_convert", "Export a molecule as SMILES / MOL / SDF / KET / CDXML / CDX / InChI / InChIKey with a structure, stereo and property loss report.", schema::<MoleculeConvert>()),
        ("molecule_align", "Align 2D layouts on a common core (reference molecule or MCS): only coordinates change; topology, stereo and 3D conformers are kept. Reports the core RMSD.", schema::<MoleculeAlign>()),
        ("molecule_standardize", "Explicit, undoable standardization (largest fragment, neutralize, canonical tautomer, normalize); dry_run previews the before/after.", schema::<MoleculeStandardize>()),
        ("reaction_import", "Import RXN or reaction SMILES as reactions (reactants, agents, products) with optional condition text.", schema::<ReactionImport>()),
        ("reaction_update", "Set a reaction's name or the condition lines above / below its arrow.", schema::<ReactionUpdate>()),
        ("reaction_convert", "Export a reaction as RXN or reaction SMILES with a loss report.", schema::<ReactionConvert>()),
        ("batch_convert", "Convert a structure file record by record (streamed); every failed record is reported with its line.", schema::<BatchConvert>()),
        ("batch_render", "Draw a file or document as a fixed-bond-length grid with optional number / name / SDF-property captions: vector SVG, vector PDF or lossless PNG.", schema::<BatchRender>()),
        ("substructure_search", "SMARTS search over a document or a structure file (streamed).", schema::<SubstructureSearch>()),
        ("style_list", "List the journal style presets.", schema::<NoArgs>()),
        ("style_get", "Return one style preset.", schema::<StyleGet>()),
        ("style_apply", "Set the document style preset (optimistic locking).", schema::<StyleApply>()),
        ("render_export", "Export a molecule or a reaction scheme as publication SVG, vector PDF or lossless PNG (default 600 ppi).", schema::<RenderExport>()),
        ("canvas_create", "Add a figure page to the document (fixed size in pt, or fit to content).", schema::<CanvasCreate>()),
        ("canvas_patch", "Add, move, update or remove page objects: molecules, reactions, text, arrows, CC-0 icons.", schema::<CanvasPatch>()),
        ("canvas_inspect", "Page objects with their boxes in pt, overlapping pairs and objects outside the page.", schema::<CanvasInspect>()),
        ("canvas_export", "Export a page as vector SVG, vector PDF or lossless PNG; refused if any object would be clipped.", schema::<CanvasExport>()),
        ("system_health", "Check the engine worker, styles and fonts.", schema::<NoArgs>()),
        ("system_versions", "Versions of ChemStudio, the Python engine, RDKit and Indigo.", schema::<NoArgs>()),
    ]
}

/// Commands that write the document (and return the new `revision`).
pub const WRITE_COMMANDS: &[&str] = &[
    "molecule_import", "molecule_patch", "molecule_clean_2d", "molecule_align", "molecule_standardize", "style_apply",
    "reaction_import", "reaction_update", "canvas_create", "canvas_patch",
];

// ---- core context ----

pub struct Core {
    workspace: PathBuf,
    root: PathBuf,
    worker: Worker,
    fonts: compose::Fonts,
}

/// Directory that holds `engine/` and `resources/` (CHEMSTUDIO_ROOT, else an ancestor of the executable).
pub fn find_root() -> Result<PathBuf> {
    if let Some(root) = std::env::var_os("CHEMSTUDIO_ROOT") {
        return Ok(PathBuf::from(root));
    }
    let exe = std::env::current_exe().map_err(|e| CoreError::new("WORKER_UNAVAILABLE", e.to_string()))?;
    exe.ancestors()
        .find(|d| d.join("engine/src/chemstudio_engine").is_dir() && d.join("resources/styles").is_dir())
        .map(Path::to_path_buf)
        .ok_or_else(|| CoreError::new("WORKER_UNAVAILABLE", "ChemStudio root (engine/, resources/) not found; set CHEMSTUDIO_ROOT"))
}

/// Revision recorded in a `.chemproj` manifest.
pub fn document_revision(path: &Path) -> Result<u64> {
    store::revision(path)
}

fn mark_graph_changed(mol: &mut Molecule) {
    mol.graph_revision += 1;
    for c in &mut mol.conformers_3d {
        c["valid"] = json!(false); // stale, never deleted
    }
}

/// `\\?\C:\x` -> `C:\x` (canonicalize returns verbatim paths on Windows); UNC and others unchanged.
pub fn simplify_path(p: PathBuf) -> PathBuf {
    match p.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
        Some(rest) if rest.as_bytes().get(1) == Some(&b':') => PathBuf::from(rest),
        _ => p,
    }
}

fn io(e: impl std::fmt::Display) -> CoreError {
    CoreError::new("IO_ERROR", e.to_string())
}

fn read_import(path: &Path) -> Result<Vec<u8>> {
    let len = std::fs::metadata(path).map_err(|e| CoreError::new("NOT_FOUND", format!("{}: {e}", path.display())))?.len();
    if len > MAX_IMPORT_BYTES {
        return Err(CoreError::new("INVALID_ARGUMENT", format!("{}: {len} bytes (limit {MAX_IMPORT_BYTES})", path.display())));
    }
    std::fs::read(path).map_err(|e| CoreError::new("IO_ERROR", format!("{}: {e}", path.display())))
}

fn dpi(d: Option<f32>) -> Result<f32> {
    let d = d.unwrap_or(DEFAULT_DPI);
    if (72.0..=2400.0).contains(&d) { Ok(d) } else { Err(CoreError::new("INVALID_ARGUMENT", format!("dpi {d} outside 72-2400"))) }
}

fn infer<T>(given: Option<T>, path: &Path, from_path: fn(&Path) -> Option<T>, what: &str) -> Result<T> {
    given.or_else(|| from_path(path)).ok_or_else(|| {
        CoreError::new("INVALID_ARGUMENT", format!("cannot tell the {what} of {}; pass it explicitly", path.display()))
    })
}

impl Core {
    pub fn open(workspace: &Path) -> Result<Core> {
        let workspace = workspace
            .canonicalize()
            .map(simplify_path)
            .map_err(|e| CoreError::new("PATH_NOT_ALLOWED", format!("workspace {}: {e}", workspace.display())))?;
        if !workspace.is_dir() {
            return Err(CoreError::new("PATH_NOT_ALLOWED", "workspace is not a directory"));
        }
        let root = find_root()?;
        let worker = Worker::new(&root);
        let fonts = compose::Fonts::load(&root);
        Ok(Core { workspace, root, worker, fonts })
    }

    pub fn workspace(&self) -> &Path {
        &self.workspace
    }

    pub fn document_path(&self, document_id: &str) -> Result<PathBuf> {
        store::doc_path(&self.workspace, document_id)
    }

    /// Process id of the running engine worker, if started.
    pub fn worker_pid(&self) -> Option<u32> {
        self.worker.pid()
    }

    /// Dispatch one command by tool name with JSON arguments.
    pub fn call(&mut self, name: &str, args: Value) -> Result<Value> {
        fn parse<T: for<'de> Deserialize<'de>>(args: Value) -> Result<T> {
            serde_json::from_value(args).map_err(|e| CoreError::new("INVALID_ARGUMENT", e.to_string()))
        }
        match name {
            "document_create" => self.document_create(parse(args)?),
            "document_open" => self.document_open(parse(args)?),
            "document_inspect" => self.document_inspect(parse(args)?),
            "document_save" => self.document_save(parse(args)?),
            "molecule_import" => self.molecule_import(parse(args)?),
            "molecule_inspect" => self.molecule_inspect(parse(args)?),
            "molecule_describe" => self.molecule_describe(parse(args)?),
            "molecule_validate" => self.molecule_validate(parse(args)?),
            "molecule_patch" => self.molecule_patch(parse(args)?),
            "molecule_clean_2d" => self.molecule_clean_2d(parse(args)?),
            "molecule_convert" => self.molecule_convert(parse(args)?),
            "molecule_align" => self.molecule_align(parse(args)?),
            "molecule_standardize" => self.molecule_standardize(parse(args)?),
            "reaction_import" => self.reaction_import(parse(args)?),
            "reaction_update" => self.reaction_update(parse(args)?),
            "reaction_convert" => self.reaction_convert(parse(args)?),
            "canvas_create" => self.canvas_create(parse(args)?),
            "canvas_patch" => self.canvas_patch(parse(args)?),
            "canvas_inspect" => self.canvas_inspect(parse(args)?).map(|(info, _)| info),
            "canvas_preview" => self.canvas_inspect(parse(args)?).map(|(mut info, svg)| {
                info["svg"] = json!(svg);
                info
            }),
            "canvas_export" => self.canvas_export(parse(args)?),
            "batch_convert" => self.batch_convert(parse(args)?),
            "batch_render" => self.batch_render(parse(args)?),
            "substructure_search" => self.substructure_search(parse(args)?),
            "style_list" => parse::<NoArgs>(args).and_then(|_| self.style_list()),
            "style_get" => self.style(&parse::<StyleGet>(args)?.style_id),
            "style_apply" => self.style_apply(parse(args)?),
            "render_preview" => self.render_preview(parse(args)?),
            "render_export" => self.render_export(parse(args)?),
            "system_health" => parse::<NoArgs>(args).and_then(|_| self.system_health()),
            "system_versions" => parse::<NoArgs>(args).and_then(|_| self.system_versions()),
            _ => Err(CoreError::new("UNSUPPORTED_FEATURE", format!("unknown command {name}"))),
        }
    }

    // ---- documents ----

    fn document_create(&mut self, a: DocumentCreate) -> Result<Value> {
        let id = a.document_id.unwrap_or_else(|| derived_document_id(&a.request_id));
        let style_id = a.style_id.unwrap_or_else(|| "acs_1996".into());
        self.style(&style_id)?;
        store::create(&self.document_path(&id)?, &style_id, &a.request_id)
    }

    fn document_open(&mut self, a: DocumentOpen) -> Result<Value> {
        let path = self.resolve(&a.path, true)?;
        if path.parent() != Some(self.workspace.as_path()) {
            return Err(CoreError::new("PATH_NOT_ALLOWED", "documents are opened from the workspace root"));
        }
        let id = document_id_of(&path)?;
        store::read(&path)?; // archive checks + parse
        self.document_inspect(DocumentInspect { document_id: id })
    }

    fn document_inspect(&mut self, a: DocumentInspect) -> Result<Value> {
        let path = self.document_path(&a.document_id)?;
        let doc = store::read(&path)?;
        let molecules: Vec<Value> = doc
            .molecules
            .iter()
            .map(|m| {
                let atoms: usize = m.ket["root"]["nodes"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|n| n["$ref"].as_str())
                    .map(|r| m.ket[r]["atoms"].as_array().map_or(0, Vec::len))
                    .sum();
                json!({
                    "id": m.id, "name": m.name, "graph_revision": m.graph_revision, "atoms": atoms,
                    "properties": m.properties.len(), "conformers": m.conformers_3d.len(),
                    "format": m.source["format"],
                })
            })
            .collect();
        let reactions: Vec<Value> = doc
            .reactions
            .iter()
            .map(|r| {
                json!({
                    "id": r.id, "name": r.name, "reactants": r.reactants.len(), "agents": r.agents.len(),
                    "products": r.products.len(), "conditions": r.conditions, "format": r.source["format"],
                })
            })
            .collect();
        let pages: Vec<Value> = doc
            .pages
            .iter()
            .map(|p| json!({ "id": p["id"], "width_pt": p["width_pt"], "height_pt": p["height_pt"], "objects": p["objects"].as_array().map_or(0, Vec::len) }))
            .collect();
        Ok(json!({
            "document_id": doc.document_id, "revision": doc.revision, "style_id": doc.style_id,
            "path": path, "sources": store::source_names(&path)?, "molecules": molecules,
            "reactions": reactions, "pages": pages,
        }))
    }

    fn document_save(&mut self, a: DocumentSave) -> Result<Value> {
        let src = self.document_path(&a.document_id)?;
        match a.path {
            None => {
                let revision = store::revision(&src)?;
                Ok(json!({ "document_id": a.document_id, "revision": revision, "path": src, "saved": true }))
            }
            Some(p) => {
                let dst = self.resolve(&p, false)?;
                if dst.parent() != Some(self.workspace.as_path()) {
                    return Err(CoreError::new("PATH_NOT_ALLOWED", "documents are saved in the workspace root"));
                }
                store::save_as(&src, &dst, a.force, |_| Ok(false))
            }
        }
    }

    // ---- molecules ----

    fn molecule_import(&mut self, a: MoleculeImport) -> Result<Value> {
        match (&a.path, &a.data) {
            (Some(p), None) => {
                let path = self.resolve(p, true)?;
                self.import_file(a, &path)
            }
            (None, Some(d)) => {
                let format = a.format.ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "format is required with data"))?;
                let bytes = d.clone().into_bytes();
                let out = self.worker.call("molecule.import", json!({ "format": format, "data": d }))?;
                self.store_import(a, format, out, bytes, None)
            }
            _ => Err(CoreError::new("INVALID_ARGUMENT", "give exactly one of data or path")),
        }
    }

    fn import_file(&mut self, a: MoleculeImport, path: &Path) -> Result<Value> {
        let format = infer(a.format, path, Format::from_path, "format")?;
        let bytes = read_import(path)?;
        let out = self.worker.call("molecule.import", json!({ "format": format, "path": path }))?;
        self.store_import(a, format, out, bytes, Some(path.to_path_buf()))
    }

    /// GUI import of a file the user picked (anywhere on disk, not workspace-bound);
    /// .rxn and .rsmi files are reactions.
    pub fn import_external(&mut self, document_id: &str, expected_revision: u64, request_id: &str, format: Option<Format>, path: &Path) -> Result<Value> {
        let ext = path.extension().map(|e| e.to_string_lossy().to_ascii_lowercase());
        if format.is_none() && matches!(ext.as_deref(), Some("rxn" | "rsmi")) {
            let a = ReactionImport {
                document_id: document_id.into(),
                expected_revision,
                request_id: request_id.into(),
                format: None,
                data: None,
                path: None,
                source_name: None,
                conditions: None,
                dry_run: false,
            };
            return self.reaction_import_file(a, path);
        }
        let a = MoleculeImport {
            document_id: document_id.into(),
            expected_revision,
            request_id: request_id.into(),
            format,
            data: None,
            path: None,
            source_name: None,
            dry_run: false,
        };
        self.import_file(a, path)
    }

    fn store_import(&mut self, a: MoleculeImport, format: Format, out: Value, bytes: Vec<u8>, file_path: Option<PathBuf>) -> Result<Value> {
        let doc_path = self.document_path(&a.document_id)?;
        let file_name = a.source_name.clone().or_else(|| {
            file_path.as_ref().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned())
        });
        let records = out["records"].as_array().cloned().unwrap_or_default();
        if records.is_empty() {
            let mut e = CoreError::new("INVALID_STRUCTURE", "no record could be read");
            e.details = json!({ "errors": out["errors"] });
            return Err(e);
        }
        let archive = format!("sources/{}.{}", out["input_sha256"].as_str().unwrap_or("unknown"), format.name());
        store::transact(&doc_path, a.expected_revision, &a.request_id, a.dry_run, |doc, sources| {
            sources.push((archive.clone(), bytes));
            let mut ids = Vec::new();
            for rec in &records {
                let id = uuid::Uuid::new_v4().to_string();
                let conformers = match &rec["conformer_3d"] {
                    Value::Null => vec![],
                    coords => vec![json!({ "id": uuid::Uuid::new_v4().to_string(), "graph_revision": 1, "valid": true, "units": "angstrom", "coords": coords })],
                };
                let mut source = rec["source"].clone();
                source["archive"] = json!(archive);
                source["file_name"] = json!(file_name);
                if let Some(p) = &file_path {
                    source["path"] = json!(p);
                }
                let properties = serde_json::from_value(rec["properties"].clone())
                    .map_err(|e| CoreError::new("WORKER_ERROR", format!("properties: {e}")))?;
                doc.molecules.push(Molecule {
                    id: id.clone(),
                    name: rec["name"].as_str().unwrap_or_default().to_string(),
                    graph_revision: 1,
                    ket: rec["ket"].clone(),
                    conformers_3d: conformers,
                    properties,
                    source,
                    history: vec![],
                });
                ids.push(id);
            }
            Ok(json!({ "molecule_ids": ids, "errors": out["errors"], "loss": out["loss"], "archive": archive }))
        })
    }

    fn molecule_inspect(&mut self, a: MoleculeInspect) -> Result<Value> {
        let doc = store::read(&self.document_path(&a.document_id)?)?;
        let mol = doc.molecule(&a.molecule_id)?;
        Ok(json!({ "document_id": doc.document_id, "revision": doc.revision, "molecule": mol }))
    }

    fn molecule_describe(&mut self, a: MoleculeInspect) -> Result<Value> {
        let doc = store::read(&self.document_path(&a.document_id)?)?;
        let mut out = self.worker.call("molecule.describe", json!({ "ket": doc.molecule(&a.molecule_id)?.ket }))?;
        out["molecule_id"] = json!(a.molecule_id);
        out["revision"] = json!(doc.revision);
        Ok(out)
    }

    fn molecule_validate(&mut self, a: MoleculeValidate) -> Result<Value> {
        let ket = match (a.ket, &a.molecule_id) {
            (Some(ket), _) => ket,
            (None, Some(id)) => store::read(&self.document_path(&a.document_id)?)?.molecule(id)?.ket.clone(),
            (None, None) => return Err(CoreError::new("INVALID_ARGUMENT", "give molecule_id or ket")),
        };
        self.worker.call("molecule.validate", json!({ "ket": ket }))
    }

    /// Engine check that must pass before a KET is stored.
    fn require_valid(worker: &mut Worker, ket: &Value) -> Result<Value> {
        let check = worker.call("molecule.validate", json!({ "ket": ket }))?;
        if check["valid"] != json!(true) {
            let mut e = CoreError::new("INVALID_STRUCTURE", "structure fails valence/aromaticity checks");
            e.details = json!({ "problems": check["problems"] });
            return Err(e);
        }
        Ok(check)
    }

    fn molecule_patch(&mut self, a: MoleculePatch) -> Result<Value> {
        let path = self.document_path(&a.document_id)?;
        let worker = &mut self.worker;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let mol = doc.molecule_mut(&a.molecule_id)?;
            let mut ket = mol.ket.clone();
            let topology = store::apply_patch(&mut ket, &a.ops)?;
            let check = Self::require_valid(worker, &ket)?;
            mol.ket = ket;
            if topology {
                mark_graph_changed(mol);
            }
            Ok(json!({ "molecule_id": mol.id, "graph_revision": mol.graph_revision, "smiles": check["smiles"] }))
        })
    }

    /// New 2D coordinates only: the graph, graph_revision and 3D conformers stay as they are.
    fn molecule_clean_2d(&mut self, a: MoleculeClean2d) -> Result<Value> {
        let path = self.document_path(&a.document_id)?;
        let worker = &mut self.worker;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let mol = doc.molecule_mut(&a.molecule_id)?;
            let before = Self::require_valid(worker, &mol.ket)?;
            let ket = worker.call("molecule.clean_2d", json!({ "ket": mol.ket }))?["ket"].clone();
            let after = Self::require_valid(worker, &ket)?;
            if before["smiles"] != after["smiles"] {
                return Err(CoreError::new("INVALID_STRUCTURE", format!("layout changed the structure: {} -> {}", before["smiles"], after["smiles"])));
            }
            mol.ket = ket;
            Ok(json!({ "molecule_id": mol.id, "graph_revision": mol.graph_revision, "smiles": after["smiles"] }))
        })
    }

    fn molecule_convert(&mut self, a: MoleculeConvert) -> Result<Value> {
        let out_path = a.output.as_deref().map(|p| self.output_path(p, a.force)).transpose()?;
        let doc = store::read(&self.document_path(&a.document_id)?)?;
        let mol = doc.molecule(&a.molecule_id)?;
        let mut out = match a.mode {
            ConvertMode::PreserveSource => {
                let raw = mol.source["raw"].as_str();
                if mol.source["format"] != json!(a.format.name()) || mol.graph_revision != 1 || raw.is_none() {
                    return Err(CoreError::new(
                        "FORMAT_LOSS",
                        "preserve_source needs the import format and an unedited structure; use mode convert",
                    ));
                }
                json!({ "text": raw, "loss": [] })
            }
            ConvertMode::Convert => self.worker.call(
                "molecule.convert",
                json!({ "ket": mol.ket, "format": a.format, "properties": mol.properties }),
            )?,
        };
        if !mol.conformers_3d.is_empty() && a.mode == ConvertMode::Convert {
            out["loss"].as_array_mut().into_iter().for_each(|l| {
                l.push(json!({ "kind": "conformer_3d", "detail": "the stored 3D conformer is not exported (2D drawing coordinates)" }))
            });
        }
        if let Some(p) = out_path {
            let bytes = match (out["text"].as_str(), out["base64"].as_str()) {
                (Some(t), _) => t.as_bytes().to_vec(),
                (None, Some(b)) => base64_decode(b)?,
                _ => return Err(CoreError::new("WORKER_ERROR", "engine returned no output")),
            };
            store::write_atomic(&p, &bytes)?;
            out = json!({ "output": p, "bytes": bytes.len(), "loss": out["loss"] });
        }
        out["format"] = json!(a.format.name());
        out["mode"] = json!(if a.mode == ConvertMode::Convert { "convert" } else { "preserve_source" });
        Ok(out)
    }

    /// New 2D coordinates only (like clean_2d): graph, stereo, graph_revision and 3D conformers stay.
    fn molecule_align(&mut self, a: MoleculeAlign) -> Result<Value> {
        let reference_id = a
            .reference_id
            .clone()
            .or_else(|| a.molecule_ids.first().cloned())
            .ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "molecule_ids is empty"))?;
        let targets: Vec<String> = a.molecule_ids.iter().filter(|id| **id != reference_id).cloned().collect();
        if targets.is_empty() {
            return Err(CoreError::new("INVALID_ARGUMENT", "give molecules to align besides the reference"));
        }
        let path = self.document_path(&a.document_id)?;
        let worker = &mut self.worker;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let reference = doc.molecule(&reference_id)?.ket.clone();
            let kets = targets.iter().map(|id| doc.molecule(id).map(|m| m.ket.clone())).collect::<Result<Vec<_>>>()?;
            let out = worker.call("molecule.align", json!({ "reference": reference, "targets": kets, "core_smarts": a.core_smarts }))?;
            let mut results = Vec::new();
            for (id, r) in targets.iter().zip(out["results"].as_array().into_iter().flatten()) {
                let mol = doc.molecule_mut(id)?;
                if r["matched"] == json!(true) {
                    let before = Self::require_valid(worker, &mol.ket)?;
                    let after = Self::require_valid(worker, &r["ket"])?;
                    if before["smiles"] != after["smiles"] {
                        return Err(CoreError::new("INVALID_STRUCTURE", format!("alignment changed {id}: {} -> {}", before["smiles"], after["smiles"])));
                    }
                    mol.ket = r["ket"].clone();
                }
                results.push(json!({
                    "molecule_id": id, "matched": r["matched"], "core_atoms": r["core_atoms"],
                    "core_rmsd_bond_lengths": r["core_rmsd"], "graph_revision": mol.graph_revision,
                }));
            }
            Ok(json!({ "reference_id": reference_id, "core_smarts": out["core_smarts"], "results": results }))
        })
    }

    fn molecule_standardize(&mut self, a: MoleculeStandardize) -> Result<Value> {
        if a.undo == !a.operations.is_empty() || a.molecule_ids.is_empty() {
            return Err(CoreError::new("INVALID_ARGUMENT", "give molecule_ids and either operations or undo: true"));
        }
        let ops = serde_json::to_value(&a.operations).map_err(io)?;
        let path = self.document_path(&a.document_id)?;
        let worker = &mut self.worker;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let next_revision = doc.revision + 1;
            let mut results = Vec::new();
            for id in &a.molecule_ids {
                let mol = doc.molecule_mut(id)?;
                if a.undo {
                    let entry = mol
                        .history
                        .last()
                        .filter(|h| h["op"] == "standardize")
                        .cloned()
                        .ok_or_else(|| CoreError::new("NOT_FOUND", format!("{id}: no standardization to undo")))?;
                    if entry["after_hash"] != json!(fnv_hex(&mol.ket.to_string())) {
                        return Err(CoreError::new("INVALID_ARGUMENT", format!("{id} was edited after its standardization; nothing undone")));
                    }
                    let check = Self::require_valid(worker, &entry["ket"])?;
                    mol.history.pop();
                    mol.ket = entry["ket"].clone();
                    mol.graph_revision = entry["graph_revision"].as_u64().unwrap_or(mol.graph_revision);
                    for (c, v) in mol.conformers_3d.iter_mut().zip(entry["conformers_valid"].as_array().into_iter().flatten()) {
                        c["valid"] = v.clone();
                    }
                    results.push(json!({ "molecule_id": id, "undone": entry["operations"], "smiles": check["smiles"], "graph_revision": mol.graph_revision }));
                    continue;
                }
                let out = worker.call("molecule.standardize", json!({ "ket": mol.ket, "operations": ops }))?;
                let mut r = json!({
                    "molecule_id": id, "changed": out["changed"], "before": out["before"], "after": out["after"],
                    "changes": out["changes"], "formula_before": out["formula_before"], "formula_after": out["formula_after"],
                });
                if out["changed"] == json!(true) {
                    let ket = out["ket"].clone();
                    Self::require_valid(worker, &ket)?;
                    let valid: Vec<Value> = mol.conformers_3d.iter().map(|c| c["valid"].clone()).collect();
                    mol.history.push(json!({
                        "op": "standardize", "revision": next_revision, "operations": ops, "ket": mol.ket,
                        "graph_revision": mol.graph_revision, "conformers_valid": valid, "after_hash": fnv_hex(&ket.to_string()),
                    }));
                    mol.ket = ket;
                    mark_graph_changed(mol);
                }
                r["graph_revision"] = json!(mol.graph_revision);
                results.push(r);
            }
            Ok(json!({ "results": results }))
        })
    }

    // ---- reactions ----

    fn reaction_import(&mut self, a: ReactionImport) -> Result<Value> {
        match (&a.path, &a.data) {
            (Some(p), None) => {
                let path = self.resolve(p, true)?;
                self.reaction_import_file(a, &path)
            }
            (None, Some(d)) => {
                let format = a.format.ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "format is required with data"))?;
                let bytes = d.clone().into_bytes();
                let out = self.worker.call("reaction.import", json!({ "format": format, "data": d }))?;
                self.store_reactions(a, format, out, bytes, None)
            }
            _ => Err(CoreError::new("INVALID_ARGUMENT", "give exactly one of data or path")),
        }
    }

    fn reaction_import_file(&mut self, a: ReactionImport, path: &Path) -> Result<Value> {
        let format = infer(a.format, path, ReactionFormat::from_path, "reaction format")?;
        let bytes = read_import(path)?;
        let out = self.worker.call("reaction.import", json!({ "format": format, "path": path }))?;
        self.store_reactions(a, format, out, bytes, Some(path.to_path_buf()))
    }

    fn store_reactions(&mut self, a: ReactionImport, format: ReactionFormat, out: Value, bytes: Vec<u8>, file_path: Option<PathBuf>) -> Result<Value> {
        let records = out["records"].as_array().cloned().unwrap_or_default();
        if records.is_empty() {
            let mut e = CoreError::new("INVALID_STRUCTURE", "no reaction could be read");
            e.details = json!({ "errors": out["errors"] });
            return Err(e);
        }
        let archive = format!("sources/{}.{}", out["input_sha256"].as_str().unwrap_or("unknown"), format.name());
        let file_name = a.source_name.clone().or_else(|| file_path.as_ref().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned()));
        let doc_path = self.document_path(&a.document_id)?;
        store::transact(&doc_path, a.expected_revision, &a.request_id, a.dry_run, |doc, sources| {
            sources.push((archive.clone(), bytes));
            let mut ids = Vec::new();
            for rec in &records {
                let side = |k: &str| rec[k].as_array().cloned().unwrap_or_default();
                let mut source = rec["source"].clone();
                source["archive"] = json!(archive);
                source["file_name"] = json!(file_name);
                if let Some(p) = &file_path {
                    source["path"] = json!(p);
                }
                let id = uuid::Uuid::new_v4().to_string();
                doc.reactions.push(Reaction {
                    id: id.clone(),
                    name: rec["name"].as_str().unwrap_or_default().to_string(),
                    reactants: side("reactants"),
                    agents: side("agents"),
                    products: side("products"),
                    conditions: a.conditions.clone().unwrap_or_default(),
                    source,
                });
                ids.push(id);
            }
            Ok(json!({ "reaction_ids": ids, "errors": out["errors"], "loss": out["loss"], "archive": archive }))
        })
    }

    fn reaction_update(&mut self, a: ReactionUpdate) -> Result<Value> {
        let path = self.document_path(&a.document_id)?;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let r = doc.reaction_mut(&a.reaction_id)?;
            if let Some(n) = &a.name {
                r.name = n.clone();
            }
            if let Some(c) = &a.conditions {
                r.conditions = c.clone();
            }
            Ok(json!({ "reaction_id": r.id, "name": r.name, "conditions": r.conditions }))
        })
    }

    fn reaction_convert(&mut self, a: ReactionConvert) -> Result<Value> {
        let out_path = a.output.as_deref().map(|p| self.output_path(p, a.force)).transpose()?;
        let doc = store::read(&self.document_path(&a.document_id)?)?;
        let r = doc.reaction(&a.reaction_id)?;
        let reaction = json!({ "reactants": r.reactants, "agents": r.agents, "products": r.products, "name": r.name });
        let mut out = self.worker.call("reaction.convert", json!({ "reaction": reaction, "format": a.format }))?;
        if let Some(p) = out_path {
            let text = out["text"].as_str().unwrap_or_default().to_string();
            store::write_atomic(&p, text.as_bytes())?;
            out = json!({ "output": p, "bytes": text.len(), "loss": out["loss"] });
        }
        out["format"] = json!(a.format);
        Ok(out)
    }

    /// Reaction scheme with the style's fixed bond length: structures, arrow, condition text.
    fn reaction_svg(&mut self, r: &Reaction, style: &Value) -> Result<(String, f64, f64)> {
        let mut sides = Vec::new();
        for kets in [&r.reactants, &r.agents, &r.products] {
            let mut cells = Vec::new();
            for ket in kets {
                cells.push(cell_of(&self.render_ket(ket, style)?, vec![]));
            }
            sides.push(cells);
        }
        let size = caption_size(style);
        let lines = |v: &[String]| v.iter().map(|l| Text { formula: true, ..Text::plain(l.clone(), size) }).collect::<Vec<_>>();
        let (above, below) = (lines(&r.conditions.above), lines(&r.conditions.below));
        let s = compose::Scheme { reactants: &sides[0], agents: &sides[1], products: &sides[2], above: &above, below: &below };
        let bond = &style["bond"];
        let fonts = &self.fonts;
        compose::scheme(&s, bond["length"].as_f64().unwrap_or(14.4), bond["line_width"].as_f64().unwrap_or(0.6), &|t| fonts.text_width(t))
    }

    // ---- figure pages ----

    fn canvas_create(&mut self, a: CanvasCreate) -> Result<Value> {
        positive_sizes(a.width_pt, a.height_pt)?;
        let id = a.page_id.clone().unwrap_or_else(|| uuid::Uuid::new_v4().to_string());
        if id.trim().is_empty() {
            return Err(CoreError::new("INVALID_ARGUMENT", "empty page_id"));
        }
        let path = self.document_path(&a.document_id)?;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            if doc.pages.iter().any(|p| p["id"] == json!(id)) {
                return Err(CoreError::new("INVALID_ARGUMENT", format!("page {id} exists")));
            }
            let page = Page { id: id.clone(), width_pt: a.width_pt, height_pt: a.height_pt, objects: vec![] };
            doc.pages.push(serde_json::to_value(&page).map_err(io)?);
            Ok(json!({ "page_id": id }))
        })
    }

    fn canvas_patch(&mut self, a: CanvasPatch) -> Result<Value> {
        let path = self.document_path(&a.document_id)?;
        let core = &*self;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            let (idx, mut page) = page_of(doc, &a.page_id)?;
            let mut added = Vec::new();
            for op in &a.ops {
                match op {
                    CanvasOp::Add { object } => {
                        let mut o = object.clone();
                        if o.id.is_empty() {
                            o.id = uuid::Uuid::new_v4().to_string();
                        } else if page.objects.iter().any(|x| x.id == o.id) {
                            return Err(CoreError::new("INVALID_ARGUMENT", format!("object {} exists", o.id)));
                        }
                        core.check_object(doc, &o)?;
                        added.push(o.id.clone());
                        page.objects.push(o);
                    }
                    CanvasOp::Update { object_id, transform, content } => {
                        let o = page.objects.iter_mut().find(|x| &x.id == object_id).ok_or_else(|| not_found(object_id))?;
                        if let Some(t) = transform {
                            o.transform = t.clone();
                        }
                        if let Some(c) = content {
                            o.content = c.clone();
                        }
                        core.check_object(doc, o)?;
                    }
                    CanvasOp::Remove { object_id } => {
                        let n = page.objects.len();
                        page.objects.retain(|x| &x.id != object_id);
                        if page.objects.len() == n {
                            return Err(not_found(object_id));
                        }
                    }
                    CanvasOp::Resize { width_pt, height_pt } => {
                        positive_sizes(*width_pt, *height_pt)?;
                        (page.width_pt, page.height_pt) = (*width_pt, *height_pt);
                    }
                }
            }
            let objects = page.objects.len();
            doc.pages[idx] = serde_json::to_value(&page).map_err(io)?;
            Ok(json!({ "page_id": a.page_id, "added": added, "objects": objects }))
        })
    }

    /// References exist, numbers are finite and positive where they must be, icons are bundled files.
    fn check_object(&self, doc: &Document, o: &Object) -> Result<()> {
        let bad = |m: &str| Err(CoreError::new("INVALID_ARGUMENT", format!("object {}: {m}", o.id)));
        let t = &o.transform;
        if ![t.x_pt, t.y_pt, t.rotation_deg].iter().all(|v| v.is_finite()) || !(t.scale.is_finite() && t.scale > 0.0) {
            return bad("transform needs finite numbers and a positive scale");
        }
        let positive = |v: f64| v.is_finite() && v > 0.0;
        match &o.content {
            Content::Molecule { molecule_id } => doc.molecule(molecule_id).map(|_| ()),
            Content::Reaction { reaction_id } => doc.reaction(reaction_id).map(|_| ()),
            Content::Text { text, size_pt, .. } if text.trim().is_empty() || size_pt.is_some_and(|s| !positive(s)) => {
                bad("text must be non-empty with a positive size_pt")
            }
            Content::Arrow { length_pt, .. } if !positive(*length_pt) => bad("length_pt must be positive"),
            Content::Icon { width_pt, .. } if !positive(*width_pt) => bad("width_pt must be positive"),
            Content::Icon { icon, .. } => self.icon_path(icon).map(|_| ()),
            _ => Ok(()),
        }
    }

    /// A bundled CC-0 icon: a relative .svg path that stays inside resources/icons/bioicons-cc0.
    fn icon_path(&self, icon: &str) -> Result<PathBuf> {
        let bad = || CoreError::new("PATH_NOT_ALLOWED", format!("icon {icon:?} is not an SVG under resources/icons/bioicons-cc0"));
        let rel = Path::new(icon);
        if !icon.to_ascii_lowercase().ends_with(".svg") || !rel.components().all(|c| matches!(c, Component::Normal(_))) {
            return Err(bad());
        }
        let base = self.root.join("resources/icons/bioicons-cc0").canonicalize().map_err(|_| bad())?;
        let p = base.join(rel).canonicalize().map_err(|_| bad())?;
        if p.starts_with(&base) { Ok(p) } else { Err(bad()) }
    }

    /// One object drawn at the origin (before its transform).
    fn draw_object(&mut self, doc: &Document, style: &Value, c: &Content) -> Result<canvas::Drawn> {
        let (bond, lw) = (style["bond"]["length"].as_f64().unwrap_or(14.4), style["bond"]["line_width"].as_f64().unwrap_or(0.6));
        Ok(match c {
            Content::Molecule { molecule_id } => {
                let r = self.render_ket(&doc.molecule(molecule_id)?.ket, style)?;
                let cell = cell_of(&r, vec![]);
                canvas::Drawn { svg: compose::nest(&cell.svg, 0.0, 0.0)?, width: cell.width, height: cell.height }
            }
            Content::Reaction { reaction_id } => {
                let (svg, width, height) = self.reaction_svg(doc.reaction(reaction_id)?, style)?;
                canvas::Drawn { svg: compose::nest(&svg, 0.0, 0.0)?, width, height }
            }
            Content::Text { text, size_pt, bold, italic, formula } => {
                let size = size_pt.unwrap_or_else(|| caption_size(style));
                let lines: Vec<Text> =
                    text.split('\n').map(|l| Text { bold: *bold, italic: *italic, formula: *formula, ..Text::plain(l, size) }).collect();
                let width = lines.iter().map(|t| self.fonts.text_width(t)).fold(0.0, f64::max);
                let svg = lines
                    .iter()
                    .enumerate()
                    .map(|(i, t)| compose::text_el(0.0, (compose::ASCENT + i as f64 * compose::LINE) * size, t, "start"))
                    .collect();
                let height = ((lines.len() - 1) as f64 * compose::LINE + compose::ASCENT + compose::DESCENT) * size;
                canvas::Drawn { svg, width, height }
            }
            Content::Arrow { length_pt, kind } => {
                let (svg, half) = compose::arrow(0.0, 0.0, *length_pt, *kind, bond, lw);
                canvas::Drawn { svg: format!("<g transform='translate(0 {half:.3})'>\n{svg}</g>\n"), width: *length_pt, height: 2.0 * half }
            }
            Content::Icon { icon, width_pt } => {
                let text = std::fs::read_to_string(self.icon_path(icon)?).map_err(io)?;
                let (w, h) = self.fonts.svg_size(&text)?;
                if !(w > 0.0 && h > 0.0) {
                    return Err(CoreError::new("INVALID_STRUCTURE", format!("icon {icon} has no positive size ({w} x {h})")));
                }
                let height = width_pt * h / w;
                let svg = format!(
                    "<image x='0' y='0' width='{width_pt:.3}' height='{height:.3}' preserveAspectRatio='none' href='data:image/svg+xml;base64,{}' />\n",
                    base64_encode(text.as_bytes())
                );
                canvas::Drawn { svg, width: *width_pt, height }
            }
        })
    }

    fn canvas_inspect(&mut self, a: CanvasInspect) -> Result<(Value, String)> {
        self.page(&a.document_id, &a.page_id, false)
    }

    fn canvas_export(&mut self, a: CanvasExport) -> Result<Value> {
        let out = self.output_path(&a.output, a.force)?;
        let format = infer(a.format, &out, ImageFormat::from_path, "image format")?;
        self.export(&a.document_id, &Target::Page(a.page_id), None, format, dpi(a.dpi)?, &out)
    }

    /// Lay out a page with the document style: (object boxes, overlaps, objects outside; page SVG).
    /// `strict` (exports) refuses an empty page or any object that would be clipped.
    fn page(&mut self, document_id: &str, page_id: &str, strict: bool) -> Result<(Value, String)> {
        let doc = store::read(&self.document_path(document_id)?)?;
        let (_, page) = page_of(&doc, page_id)?;
        let style = self.style(&doc.style_id)?;
        let (mut placed, mut body) = (Vec::new(), String::new());
        for o in &page.objects {
            let d = self.draw_object(&doc, &style, &o.content)?;
            let (svg, bbox) = canvas::place(&d, &o.transform);
            body.push_str(&svg);
            placed.push((o.id.clone(), bbox));
        }
        if strict && placed.is_empty() {
            return Err(CoreError::new("INVALID_ARGUMENT", format!("page {page_id} has no objects")));
        }
        let edge = |i: usize, f: fn(f64, f64) -> f64, init: f64| placed.iter().map(|(_, b)| b[i]).fold(init, f);
        // Fit to content: far edge plus the near margin mirrored; an empty page is 0 x 0.
        let fit = |hi: usize, lo: usize| if placed.is_empty() { 0.0 } else { edge(hi, f64::max, 0.0) + edge(lo, f64::min, f64::MAX).max(0.0) };
        let width = page.width_pt.unwrap_or_else(|| fit(2, 0));
        let height = page.height_pt.unwrap_or_else(|| fit(3, 1));
        let outside: Vec<&String> = placed
            .iter()
            .filter(|(_, b)| b[0] < -1e-6 || b[1] < -1e-6 || b[2] > width + 1e-6 || b[3] > height + 1e-6)
            .map(|(id, _)| id)
            .collect();
        let info = json!({
            "document_id": doc.document_id, "page_id": page_id, "revision": doc.revision, "style_id": doc.style_id,
            "width_pt": width, "height_pt": height, "fit_to_content": [page.width_pt.is_none(), page.height_pt.is_none()],
            "objects": placed.iter().zip(&page.objects).map(|((id, b), o)| json!({ "id": id, "bbox": b, "transform": o.transform })).collect::<Vec<_>>(),
            "overlaps": canvas::overlaps(&placed), "outside": outside,
        });
        if strict && !outside.is_empty() {
            let mut e = CoreError::new("INVALID_ARGUMENT", "objects extend beyond the page; move them or enlarge the page");
            e.details = info;
            return Err(e);
        }
        Ok((info, format!("{}{body}</svg>\n", compose::header(width, height))))
    }

    // ---- batch ----

    /// Output in the workspace; refuses existing files (unless `force`) and documents.
    fn output_path(&self, p: &str, force: bool) -> Result<PathBuf> {
        let out = self.resolve(p, false)?;
        if out.extension().is_some_and(|e| e.eq_ignore_ascii_case("chemproj")) {
            return Err(CoreError::new("PATH_NOT_ALLOWED", "exports never overwrite a .chemproj document"));
        }
        if out.exists() && !force {
            return Err(CoreError::new("FILE_EXISTS", format!("{} exists; pass force to overwrite", out.display())));
        }
        Ok(out)
    }

    fn batch_convert(&mut self, a: BatchConvert) -> Result<Value> {
        let input = self.resolve(&a.input, true)?;
        let output = self.output_path(&a.output, a.force)?;
        if output == input {
            return Err(CoreError::new("INVALID_ARGUMENT", "input and output are the same file"));
        }
        let from = infer(a.from, &input, Format::from_path, "input format")?;
        let to = infer(a.to, &output, Format::from_path, "output format")?;
        // The engine streams into a temp file; it replaces `output` only when something was written.
        let tmp = store::temp_path(&output);
        let res = self
            .worker
            .call("batch.convert", json!({ "input": input, "output": tmp, "from_format": from, "to_format": to }))
            .and_then(|out| {
                if out["written"].as_u64().unwrap_or(0) == 0 {
                    let mut e = CoreError::new("INVALID_STRUCTURE", "no record could be converted");
                    e.details = json!({ "failed": out["failed"] });
                    return Err(e);
                }
                std::fs::rename(&tmp, &output).map_err(io)?;
                Ok(out)
            });
        if res.is_err() {
            let _ = std::fs::remove_file(&tmp);
        }
        let mut out = res?;
        out["output"] = json!(output);
        out["from"] = json!(from);
        out["to"] = json!(to);
        Ok(out)
    }

    fn batch_render(&mut self, a: BatchRender) -> Result<Value> {
        let output = self.output_path(&a.output, a.force)?;
        let format = infer(a.format, &output, ImageFormat::from_path, "image format")?;
        let dpi = dpi(a.dpi)?;
        let (cells, failed, style_id) = match (&a.input, &a.document_id) {
            (Some(p), None) => {
                let input = self.resolve(p, true)?;
                let from = infer(None, &input, Format::from_path, "input format")?;
                let style_id = a.style_id.clone().unwrap_or_else(|| "acs_1996".into());
                let style = self.style(&style_id)?;
                let font = self.label_font();
                let out = self.worker.call("batch.render", json!({ "input": input, "format": from, "style": style, "font_file": font }))?;
                let cells = out["cells"].as_array().cloned().unwrap_or_default();
                (cells, out["failed"].clone(), style_id)
            }
            (None, Some(doc_id)) => {
                let doc = store::read(&self.document_path(doc_id)?)?;
                let ids: Vec<String> = a.molecule_ids.clone().unwrap_or_else(|| doc.molecules.iter().map(|m| m.id.clone()).collect());
                let style_id = a.style_id.clone().unwrap_or_else(|| doc.style_id.clone());
                let style = self.style(&style_id)?;
                let mut cells = Vec::new();
                for id in &ids {
                    let m = doc.molecule(id)?;
                    let mut r = self.render_ket(&m.ket, &style)?;
                    r["name"] = json!(m.name);
                    r["properties"] = json!(m.properties);
                    cells.push(r);
                }
                (cells, json!([]), style_id)
            }
            _ => return Err(CoreError::new("INVALID_ARGUMENT", "give exactly one of input or document_id")),
        };
        if cells.is_empty() {
            let mut e = CoreError::new("INVALID_STRUCTURE", "no record could be drawn");
            e.details = json!({ "failed": failed });
            return Err(e);
        }
        let style = self.style(&style_id)?;
        let gap = style["bond"]["length"].as_f64().unwrap_or(14.4);
        let size = caption_size(&style);
        let cells: Vec<Cell> = cells.iter().enumerate().map(|(i, c)| cell_of(c, caption(i, c, &a, size))).collect();
        // One uncaptioned drawing is exported exactly as render_export/preview writes it.
        let fonts = &self.fonts;
        let (svg, width, height) = match cells.as_slice() {
            [one] if one.caption.is_empty() => (one.svg.clone(), one.width, one.height),
            many => compose::grid(many, a.columns.unwrap_or(4), gap, &|t| fonts.text_width(t))?,
        };
        let bytes = self.encode(&svg, format, dpi)?;
        store::write_atomic(&output, &bytes)?;
        Ok(json!({
            "output": output, "format": format, "bytes": bytes.len(), "drawn": cells.len(), "failed": failed,
            "style_id": style_id, "width_pt": width, "height_pt": height,
            "dpi": if format == ImageFormat::Png { json!(dpi) } else { Value::Null },
        }))
    }

    fn substructure_search(&mut self, a: SubstructureSearch) -> Result<Value> {
        match (&a.input, &a.document_id) {
            (Some(p), None) => {
                let input = self.resolve(p, true)?;
                let format = infer(a.format, &input, Format::from_path, "format")?;
                self.worker.call("batch.search", json!({ "input": input, "format": format, "smarts": a.smarts }))
            }
            (None, Some(id)) => {
                let doc = store::read(&self.document_path(id)?)?;
                // A list, not a JSON object: results keep the document order.
                let kets: Vec<(String, Value)> = doc.molecules.iter().map(|m| (m.id.clone(), m.ket.clone())).collect();
                let mut out = self.worker.call("molecule.search", json!({ "kets": kets, "smarts": a.smarts }))?;
                out["scanned"] = json!(doc.molecules.len());
                Ok(out)
            }
            _ => Err(CoreError::new("INVALID_ARGUMENT", "give exactly one of input or document_id")),
        }
    }

    // ---- styles ----

    fn style_list(&mut self) -> Result<Value> {
        let mut styles = Vec::new();
        for entry in std::fs::read_dir(self.root.join("resources/styles")).into_iter().flatten().flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if let Some(id) = name.strip_suffix(".json").filter(|id| *id != "schema") {
                let style = self.style(id)?;
                styles.push(json!({ "id": id, "name": style["name"], "bond_length_pt": style["bond"]["length"] }));
            }
        }
        styles.sort_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
        Ok(json!({ "styles": styles }))
    }

    fn style_apply(&mut self, a: StyleApply) -> Result<Value> {
        self.style(&a.style_id)?;
        let path = self.document_path(&a.document_id)?;
        store::transact(&path, a.expected_revision, &a.request_id, a.dry_run, |doc, _| {
            doc.style_id = a.style_id.clone();
            Ok(json!({ "style_id": a.style_id }))
        })
    }

    fn style(&self, id: &str) -> Result<Value> {
        if id.is_empty() || !id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_') {
            return Err(CoreError::new("INVALID_ARGUMENT", format!("bad style id {id:?}")));
        }
        let text = std::fs::read_to_string(self.root.join("resources/styles").join(format!("{id}.json")))
            .map_err(|_| CoreError::new("UNSUPPORTED_FEATURE", format!("style {id} not found")))?;
        serde_json::from_str(&text).map_err(|e| CoreError::new("INVALID_ARGUMENT", format!("style {id}: {e}")))
    }

    // ---- rendering ----

    fn label_font(&self) -> PathBuf {
        self.root.join("resources/fonts/LiberationSans-Regular.ttf")
    }

    /// The one publication drawing of a structure: previews, exports, grids, schemes and pages use it.
    fn render_ket(&mut self, ket: &Value, style: &Value) -> Result<Value> {
        let font = self.label_font();
        self.worker.call("render.svg", json!({ "ket": ket, "style": style, "font_file": font }))
    }

    fn render(&mut self, document_id: &str, target: &Target, style_id: Option<&str>) -> Result<(Value, String, u64)> {
        let doc = store::read(&self.document_path(document_id)?)?;
        let style_id = style_id.unwrap_or(&doc.style_id).to_string();
        let style = self.style(&style_id)?;
        let r = match target {
            Target::Molecule(id) => self.render_ket(&doc.molecule(id)?.ket, &style)?,
            Target::Reaction(id) => {
                let (svg, w, h) = self.reaction_svg(doc.reaction(id)?, &style)?;
                json!({ "svg": svg, "width_pt": w, "height_pt": h, "bond_length_pt": style["bond"]["length"] })
            }
            Target::Page(_) => return Err(CoreError::new("INVALID_ARGUMENT", "pages are drawn by canvas_*")),
        };
        Ok((r, style_id, doc.revision))
    }

    fn encode(&self, svg: &str, format: ImageFormat, dpi: f32) -> Result<Vec<u8>> {
        match format {
            ImageFormat::Svg => Ok(compose::size_in_pt(svg).into_bytes()),
            ImageFormat::Pdf => self.fonts.pdf(svg),
            ImageFormat::Png => self.fonts.png(svg, dpi),
        }
    }

    fn render_preview(&mut self, a: RenderPreview) -> Result<Value> {
        let target = Target::of(a.molecule_id, a.reaction_id)?;
        let (r, style_id, revision) = self.render(&a.document_id, &target, a.style_id.as_deref())?;
        Ok(json!({
            "svg": r["svg"], "style_id": style_id, "revision": revision,
            "width_pt": r["width_pt"], "height_pt": r["height_pt"], "bond_length_pt": r["bond_length_pt"],
        }))
    }

    fn render_export(&mut self, a: RenderExport) -> Result<Value> {
        let target = Target::of(a.molecule_id, a.reaction_id)?;
        let out_path = self.output_path(&a.output, a.force)?;
        let format = infer(a.format, &out_path, ImageFormat::from_path, "image format")?;
        self.export(&a.document_id, &target, a.style_id.as_deref(), format, dpi(a.dpi)?, &out_path)
    }

    /// GUI export to a file the user picked (anywhere on disk; the dialog asked before overwriting).
    pub fn export_external(&mut self, document_id: &str, target: &Target, format: ImageFormat, path: &Path) -> Result<Value> {
        self.export(document_id, target, None, format, DEFAULT_DPI, path)
    }

    fn export(&mut self, document_id: &str, target: &Target, style_id: Option<&str>, format: ImageFormat, dpi: f32, out: &Path) -> Result<Value> {
        let (mut meta, svg) = match target {
            Target::Page(page_id) => self.page(document_id, page_id, true)?,
            _ => {
                let (r, style_id, revision) = self.render(document_id, target, style_id)?;
                let meta = json!({
                    "style_id": style_id, "revision": revision,
                    "width_pt": r["width_pt"], "height_pt": r["height_pt"], "bond_length_pt": r["bond_length_pt"],
                });
                (meta, r["svg"].as_str().unwrap_or_default().to_string())
            }
        };
        let bytes = self.encode(&svg, format, dpi)?;
        store::write_atomic(out, &bytes)?;
        meta["output"] = json!(out);
        meta["format"] = json!(format);
        meta["bytes"] = json!(bytes.len());
        meta["dpi"] = if format == ImageFormat::Png { json!(dpi) } else { Value::Null };
        Ok(meta)
    }

    /// GUI "Save As": copy the document (and its sources/) to `dst`, optionally
    /// with an uncommitted editor draft applied to one molecule.
    pub fn save_as(&mut self, document_id: &str, dst: &Path, force: bool, draft: Option<(String, Value)>) -> Result<Value> {
        let src = self.document_path(document_id)?;
        if let Some((_, ket)) = &draft {
            Self::require_valid(&mut self.worker, ket)?;
        }
        store::save_as(&src, dst, force, |doc| match draft {
            Some((id, ket)) => {
                let mol = doc.molecule_mut(&id)?;
                mol.ket = ket;
                mark_graph_changed(mol);
                Ok(true)
            }
            None => Ok(false),
        })
    }

    // ---- system ----

    fn system_versions(&mut self) -> Result<Value> {
        let engine = self.worker.call("system.versions", json!({}))?;
        Ok(json!({
            "chemstudio": env!("CARGO_PKG_VERSION"), "engine": engine,
            "pdf": "svg2pdf 0.13", "png": "resvg 0.50", "root": self.root,
        }))
    }

    fn system_health(&mut self) -> Result<Value> {
        let t0 = std::time::Instant::now();
        let engine = self.worker.call("system.versions", json!({}))?;
        let styles = self.style_list()?["styles"].as_array().map_or(0, Vec::len);
        Ok(json!({
            "status": "ok", "worker_pid": self.worker.pid(), "worker_ms": t0.elapsed().as_millis() as u64,
            "python": engine["executable"], "styles": styles, "fonts": self.fonts.count(),
            "workspace": self.workspace,
        }))
    }

    /// Resolve a user path inside the workspace. The existing part is canonicalized
    /// (following `..`, symlinks and junctions); a link that cannot be resolved
    /// (dangling) or anything leading outside is PATH_NOT_ALLOWED; a missing file
    /// (`must_exist`) or a missing parent directory is NOT_FOUND.
    fn resolve(&self, p: &str, must_exist: bool) -> Result<PathBuf> {
        let outside = || CoreError::new("PATH_NOT_ALLOWED", format!("{p} is outside the workspace"));
        let joined = self.workspace.join(p);
        // Deepest part that exists; symlink_metadata also sees dangling links.
        let mut base = joined.as_path();
        let mut tail = Vec::new();
        while std::fs::symlink_metadata(base).is_err() {
            match base.components().next_back() {
                Some(Component::Normal(name)) => tail.push(name.to_owned()),
                _ => return Err(outside()),
            }
            base = base.parent().ok_or_else(outside)?;
        }
        let base = base.canonicalize().map(simplify_path).map_err(|_| outside())?;
        if !base.starts_with(&self.workspace) {
            return Err(outside());
        }
        let missing = |what: &str| CoreError::new("NOT_FOUND", format!("{p}: {what} does not exist"));
        match tail.len() {
            0 => Ok(base),
            _ if must_exist => Err(missing("file")),
            1 => Ok(base.join(&tail[0])),
            _ => Err(missing("directory")),
        }
    }
}

/// What a publication export draws.
pub enum Target {
    Molecule(String),
    Reaction(String),
    Page(String),
}

impl Target {
    fn of(molecule_id: Option<String>, reaction_id: Option<String>) -> Result<Target> {
        match (molecule_id, reaction_id) {
            (Some(m), None) => Ok(Target::Molecule(m)),
            (None, Some(r)) => Ok(Target::Reaction(r)),
            _ => Err(CoreError::new("INVALID_ARGUMENT", "give exactly one of molecule_id or reaction_id")),
        }
    }
}

fn not_found(what: &str) -> CoreError {
    CoreError::new("NOT_FOUND", format!("{what} not found"))
}

fn cell_of(r: &Value, caption: Vec<Text>) -> Cell {
    Cell {
        svg: r["svg"].as_str().unwrap_or_default().to_string(),
        width: r["width_pt"].as_f64().unwrap_or(0.0),
        height: r["height_pt"].as_f64().unwrap_or(0.0),
        caption,
    }
}

fn caption_size(style: &Value) -> f64 {
    style["caption"]["size"].as_f64().or_else(|| style["label"]["size"].as_f64()).unwrap_or(10.0)
}

/// Grid caption lines of cell `i` (`c` carries `name` and `properties`): bold number, name, properties.
fn caption(i: usize, c: &Value, a: &BatchRender, size: f64) -> Vec<Text> {
    let mut lines = Vec::new();
    if a.label_index {
        lines.push(Text { bold: true, ..Text::plain((i + 1).to_string(), size) });
    }
    if a.label_name {
        lines.push(Text::plain(c["name"].as_str().unwrap_or_default(), size));
    }
    for p in &a.label_properties {
        let value = c["properties"]
            .as_array()
            .into_iter()
            .flatten()
            .find(|q| q["name"] == json!(p))
            .and_then(|q| q["value"].as_str())
            .map_or("–".to_string(), |v| v.split_whitespace().collect::<Vec<_>>().join(" "));
        lines.push(Text::plain(format!("{p}: {value}"), size));
    }
    lines
}

fn positive_sizes(width: Option<f64>, height: Option<f64>) -> Result<()> {
    if [width, height].into_iter().flatten().all(|v| v.is_finite() && v > 0.0) {
        Ok(())
    } else {
        Err(CoreError::new("INVALID_ARGUMENT", "page sizes must be positive pt values"))
    }
}

/// Index and parsed copy of a page.
fn page_of(doc: &Document, page_id: &str) -> Result<(usize, Page)> {
    let idx = doc.pages.iter().position(|p| p["id"] == json!(page_id)).ok_or_else(|| not_found(page_id))?;
    let page = serde_json::from_value(doc.pages[idx].clone()).map_err(|e| CoreError::new("INVALID_DOCUMENT", format!("page {page_id}: {e}")))?;
    Ok((idx, page))
}

fn fnv128(s: &str) -> u128 {
    let mut h: u128 = 0x6c62_272e_07bb_0142_62b8_2175_6295_c58d;
    for b in s.bytes() {
        h = (h ^ u128::from(b)).wrapping_mul(0x0000_0000_0100_0000_0000_0000_0000_013b);
    }
    h
}

fn fnv_hex(s: &str) -> String {
    format!("{:032x}", fnv128(s))
}

fn base64_encode(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let n = chunk.iter().enumerate().fold(0u32, |n, (i, &b)| n | u32::from(b) << (16 - 8 * i));
        for i in 0..4 {
            out.push(if i <= chunk.len() { ALPHABET[(n >> (18 - 6 * i) & 63) as usize] as char } else { '=' });
        }
    }
    out
}

fn base64_decode(s: &str) -> Result<Vec<u8>> {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::with_capacity(s.len() * 3 / 4);
    let (mut buf, mut bits) = (0u32, 0);
    for c in s.bytes().filter(|c| !c.is_ascii_whitespace() && *c != b'=') {
        let v = ALPHABET.iter().position(|&a| a == c).ok_or_else(|| CoreError::new("WORKER_ERROR", "bad base64"))? as u32;
        buf = buf << 6 | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
        }
    }
    Ok(out)
}

/// Document id for a create without `document_id`: FNV-1a 128 of the request_id,
/// so a retried request reaches the same file and is replayed. A collision with
/// another request's document is refused as FILE_EXISTS, never overwritten.
fn derived_document_id(request_id: &str) -> String {
    format!("doc_{}", fnv_hex(request_id))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scratch(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("chemstudio_core_{tag}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn derived_document_id_is_stable_fnv1a_128() {
        assert_eq!(derived_document_id(""), "doc_6c62272e07bb014262b821756295c58d"); // offset basis
        assert_eq!(derived_document_id("a"), "doc_d228cb696f1a8caf78912b704e4a8964"); // FNV-1a 128 test vector
        assert_ne!(derived_document_id("r1"), derived_document_id("r2"));
    }

    #[test]
    fn base64_and_format_inference() {
        assert_eq!(base64_decode("VjCD0100").unwrap(), b"V0\x83\xd3]4");
        assert_eq!(base64_decode("aGk=").unwrap(), b"hi");
        for (raw, enc) in [(&b""[..], ""), (b"h", "aA=="), (b"hi", "aGk="), (b"V0\x83\xd3]4", "VjCD0100")] {
            assert_eq!(base64_encode(raw), enc);
            assert_eq!(base64_decode(enc).unwrap(), raw);
        }
        assert_eq!(ReactionFormat::from_path(Path::new("x.RXN")), Some(ReactionFormat::Rxn));
        assert_eq!(Format::from_path(Path::new("k.inchi")), Some(Format::Inchi));
        assert_eq!(Format::from_path(Path::new("a.SDF")), Some(Format::Sdf));
        assert_eq!(Format::from_path(Path::new("a.cdx")), Some(Format::Cdx));
        assert_eq!(Format::from_path(Path::new("a.xyz")), None);
        assert_eq!(ImageFormat::from_path(Path::new("g.PNG")), Some(ImageFormat::Png));
        assert!(dpi(Some(50.0)).is_err() && dpi(None).unwrap() == 600.0);
    }

    #[test]
    fn resolve_separates_missing_from_outside() {
        let base = scratch("resolve");
        let ws = base.join("ws");
        std::fs::create_dir_all(ws.join("sub")).unwrap();
        std::fs::write(ws.join("sub/a.sdf"), b"x").unwrap();
        let core = Core::open(&ws).unwrap();
        let ws = core.workspace().to_path_buf();
        assert_eq!(core.resolve("sub/a.sdf", true).unwrap(), ws.join("sub").join("a.sdf"));
        assert_eq!(core.resolve("sub/new.pdf", false).unwrap(), ws.join("sub").join("new.pdf"));
        for (p, must, code) in [
            ("sub/none.sdf", true, "NOT_FOUND"),
            ("missing/dir/out.pdf", false, "NOT_FOUND"),
            ("../x.pdf", false, "PATH_NOT_ALLOWED"),
            ("sub/../../x.pdf", false, "PATH_NOT_ALLOWED"),
            ("missing/../../x.pdf", false, "PATH_NOT_ALLOWED"),
            ("C:/Windows/win.ini", true, "PATH_NOT_ALLOWED"),
        ] {
            assert_eq!(core.resolve(p, must).unwrap_err().code, code, "{p}");
        }
        assert_eq!(core.output_path("x.chemproj", true).unwrap_err().code, "PATH_NOT_ALLOWED");
        std::fs::write(ws.join("taken.svg"), b"x").unwrap();
        assert_eq!(core.output_path("taken.svg", false).unwrap_err().code, "FILE_EXISTS");
        // Junctions need no privilege on Windows: one leading out, one dangling.
        let outside = base.join("outside");
        std::fs::create_dir_all(&outside).unwrap();
        let gone = base.join("gone");
        std::fs::create_dir_all(&gone).unwrap();
        for (link, target) in [("out_link", &outside), ("dangling", &gone)] {
            let ok = std::process::Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                .arg(ws.join(link))
                .arg(target)
                .output()
                .unwrap()
                .status
                .success();
            assert!(ok, "mklink /J {link}");
        }
        std::fs::remove_dir(&gone).unwrap();
        assert_eq!(core.resolve("out_link/x.pdf", false).unwrap_err().code, "PATH_NOT_ALLOWED");
        assert_eq!(core.resolve("dangling", false).unwrap_err().code, "PATH_NOT_ALLOWED");
        assert_eq!(core.resolve("dangling/x.pdf", false).unwrap_err().code, "PATH_NOT_ALLOWED");
        drop(core);
        let _ = std::process::Command::new("cmd").args(["/C", "rmdir"]).arg(ws.join("out_link")).status();
        let _ = std::process::Command::new("cmd").args(["/C", "rmdir"]).arg(ws.join("dangling")).status();
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn empty_fit_page_is_zero_sized() {
        let ws = scratch("empty_page");
        let mut core = Core::open(&ws).unwrap();
        core.call("document_create", json!({ "request_id": "r1", "document_id": "d" })).unwrap();
        core.call("canvas_create", json!({ "document_id": "d", "expected_revision": 1, "request_id": "r2", "page_id": "p" })).unwrap();
        let info = core.call("canvas_inspect", json!({ "document_id": "d", "page_id": "p" })).unwrap();
        assert_eq!((info["width_pt"].as_f64(), info["height_pt"].as_f64()), (Some(0.0), Some(0.0)));
        drop(core);
        std::fs::remove_dir_all(&ws).unwrap();
    }

    #[test]
    fn pdf_text_uses_bundled_liberation_sans() {
        let ws = scratch("fonts");
        let core = Core::open(&ws).unwrap();
        assert!(core.fonts.count() >= 4, "LiberationSans-*.ttf loaded: {}", core.fonts.count());
        let svg = "<svg xmlns='http://www.w3.org/2000/svg' width='80' height='20'>\
                   <text x='2' y='14' font-family='Arial, Helvetica, sans-serif' font-size='10'>CH3OH</text></svg>";
        let pdf = core.fonts.pdf(svg).unwrap();
        let text = String::from_utf8_lossy(&pdf);
        assert!(text.contains("LiberationSans") && text.contains("/FontFile2"), "embedded TrueType font expected");
        let png = core.fonts.png(svg, 600.0).unwrap();
        assert_eq!(&png[1..4], b"PNG");
        drop(core);
        std::fs::remove_dir_all(&ws).unwrap();
    }
}
