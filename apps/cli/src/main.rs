//! chemstudio.exe: console CLI and the standalone MCP stdio server.
//! Results go to stdout as JSON; diagnostics go to stderr as JSON lines.
//! Exit codes: 0 success, 1 partial failure (some records failed), 2 invalid input,
//! 3 runtime failure (engine, I/O).

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::{Arc, Mutex};

use chemstudio_core::{Core, CoreError, Format, ImageFormat};
use clap::{Parser, Subcommand};
use rmcp::model::*;
use rmcp::service::{RequestContext, RoleServer};
use rmcp::{ServerHandler, ServiceExt};
use serde_json::{json, Value};

const EXIT_PARTIAL: u8 = 1;
const EXIT_INVALID: u8 = 2;
const EXIT_RUNTIME: u8 = 3;

#[derive(Parser)]
#[command(name = "chemstudio", version, about = "ChemStudio headless CLI and MCP server")]
struct Cli {
    /// Every file read or written stays inside this directory (default: current directory).
    #[arg(long, global = true)]
    workspace: Option<PathBuf>,
    #[command(subcommand)]
    cmd: Cmd,
}

fn format_arg(s: &str) -> Result<Format, String> {
    serde_json::from_value(json!(s)).map_err(|_| "smiles, sdf, mol, ket, cdxml, cdx, inchi or inchikey".into())
}

fn image_arg(s: &str) -> Result<ImageFormat, String> {
    serde_json::from_value(json!(s)).map_err(|_| "svg, pdf or png".into())
}

#[derive(Subcommand)]
enum Cmd {
    /// Convert a structure file record by record (formats from the extensions or --from/--to).
    Convert {
        input: String,
        #[arg(short, long)]
        output: String,
        #[arg(long, value_parser = format_arg)]
        from: Option<Format>,
        #[arg(long, value_parser = format_arg)]
        to: Option<Format>,
        #[arg(long)]
        force: bool,
    },
    /// Draw a structure file or a .chemproj as a fixed-bond-length grid (SVG / PDF / PNG).
    Render {
        input: String,
        #[arg(short, long)]
        output: String,
        /// Style preset id (resources/styles), e.g. acs_1996, nature, rsc.
        #[arg(long)]
        style: Option<String>,
        /// Molecules per row.
        #[arg(long, default_value_t = 4)]
        columns: usize,
        #[arg(long, value_parser = image_arg)]
        format: Option<ImageFormat>,
        /// PNG pixels per inch.
        #[arg(long, default_value_t = chemstudio_core::DEFAULT_DPI)]
        dpi: f32,
        /// Molecule id(s) of a .chemproj to draw (default: all).
        #[arg(long)]
        molecule: Vec<String>,
        /// Caption each drawing with its bold number.
        #[arg(long)]
        label_index: bool,
        /// Caption each drawing with its name.
        #[arg(long)]
        label_name: bool,
        /// Caption each drawing with this SDF property ("IC50: 12"); repeatable.
        #[arg(long)]
        label_property: Vec<String>,
        #[arg(long)]
        force: bool,
    },
    /// Run any ChemStudio command (the MCP tool names) with JSON arguments, or "-" to read them from stdin.
    Call {
        tool: String,
        #[arg(default_value = "{}")]
        args: String,
    },
    /// SMARTS substructure search over a structure file or a .chemproj.
    Search {
        input: String,
        #[arg(long)]
        smarts: String,
        #[arg(long, value_parser = format_arg)]
        format: Option<Format>,
    },
    /// Document commands.
    Document {
        #[command(subcommand)]
        cmd: DocCmd,
    },
    /// Model Context Protocol server.
    Mcp {
        #[command(subcommand)]
        cmd: McpCmd,
    },
}

#[derive(Subcommand)]
enum DocCmd {
    /// Check a .chemproj (in the workspace root) and print its summary.
    Inspect { path: String },
}

#[derive(Subcommand)]
enum McpCmd {
    /// Serve ChemStudio tools over stdio; all file access stays inside --workspace.
    Serve {
        #[arg(long)]
        workspace: PathBuf,
    },
}

fn is_project(p: &str) -> bool {
    Path::new(p).extension().is_some_and(|e| e.eq_ignore_ascii_case("chemproj"))
}

/// document_open checks the file and gives the id later commands use.
fn open_document(core: &mut Core, path: &str) -> Result<String, CoreError> {
    let doc = core.call("document_open", json!({ "path": path }))?;
    Ok(doc["document_id"].as_str().unwrap_or_default().to_string())
}

fn run(core: &mut Core, cmd: Cmd) -> Result<Value, CoreError> {
    match cmd {
        Cmd::Convert { input, output, from, to, force } => core.call(
            "batch_convert",
            json!({ "input": input, "output": output, "from": from, "to": to, "force": force }),
        ),
        Cmd::Call { tool, args } => {
            let text = if args == "-" { std::io::read_to_string(std::io::stdin()).map_err(|e| CoreError::new("IO_ERROR", e.to_string()))? } else { args };
            let args: Value = serde_json::from_str(&text).map_err(|e| CoreError::new("INVALID_ARGUMENT", format!("arguments: {e}")))?;
            core.call(&tool, args)
        }
        Cmd::Render { input, output, style, columns, format, dpi, molecule, label_index, label_name, label_property, force } => {
            let mut args = json!({
                "output": output, "format": format, "style_id": style, "columns": columns, "dpi": dpi, "force": force,
                "label_index": label_index, "label_name": label_name, "label_properties": label_property,
            });
            if is_project(&input) {
                args["document_id"] = json!(open_document(core, &input)?);
                if !molecule.is_empty() {
                    args["molecule_ids"] = json!(molecule);
                }
            } else {
                args["input"] = json!(input);
            }
            core.call("batch_render", args)
        }
        Cmd::Search { input, smarts, format } => {
            if is_project(&input) {
                let id = open_document(core, &input)?;
                core.call("substructure_search", json!({ "smarts": smarts, "document_id": id }))
            } else {
                core.call("substructure_search", json!({ "smarts": smarts, "input": input, "format": format }))
            }
        }
        Cmd::Document { cmd: DocCmd::Inspect { path } } => core.call("document_open", json!({ "path": path })),
        Cmd::Mcp { .. } => unreachable!("handled in main"),
    }
}

fn log(level: &str, v: Value) {
    let mut v = v;
    v["level"] = json!(level);
    eprintln!("{v}");
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    if let Cmd::Mcp { cmd: McpCmd::Serve { workspace } } = cli.cmd {
        return serve(&workspace);
    }
    let workspace = cli.workspace.unwrap_or_else(|| PathBuf::from("."));
    let result = Core::open(&workspace).and_then(|mut core| run(&mut core, cli.cmd));
    match result {
        Ok(out) => {
            let failed: Vec<Value> = out["failed"].as_array().cloned().unwrap_or_default();
            failed.iter().for_each(|f| log("error", f.clone()));
            out["loss"].as_array().into_iter().flatten().for_each(|l| log("warning", l.clone()));
            println!("{out}");
            if failed.is_empty() { ExitCode::SUCCESS } else { ExitCode::from(EXIT_PARTIAL) }
        }
        Err(e) => {
            log("error", serde_json::to_value(&e).unwrap_or_default());
            let runtime = matches!(e.code, "WORKER_UNAVAILABLE" | "WORKER_ERROR" | "TIMEOUT" | "IO_ERROR" | "CANCELLED");
            ExitCode::from(if runtime { EXIT_RUNTIME } else { EXIT_INVALID })
        }
    }
}

// ---- MCP ----

#[derive(Clone)]
struct Server {
    // ponytail: one core behind a mutex serializes tool calls; per-document locks if concurrency matters
    core: Arc<Mutex<Core>>,
    tools: Arc<Vec<Tool>>,
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new("chemstudio", env!("CARGO_PKG_VERSION")))
            .with_instructions(
                "ChemStudio workspace tools. Write tools need expected_revision (from the last result, document_inspect, or molecule_inspect) \
                 and a unique request_id; a stale revision returns REVISION_CONFLICT.",
            )
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(self.tools.to_vec()))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let name = request.name.to_string();
        if !self.tools.iter().any(|t| t.name == name) {
            let e = CoreError::new("UNSUPPORTED_FEATURE", format!("unknown tool {name}"));
            return Ok(CallToolResult::structured_error(serde_json::to_value(e).unwrap_or_default()).into());
        }
        let core = self.core.clone();
        let args = Value::Object(request.arguments.unwrap_or_default());
        let result = tokio::task::spawn_blocking(move || core.lock().unwrap_or_else(|e| e.into_inner()).call(&name, args))
            .await
            .map_err(|e| ErrorData::internal_error(e.to_string(), None))?;
        Ok(match result {
            Ok(v) => CallToolResult::structured(v),
            Err(e) => CallToolResult::structured_error(serde_json::to_value(e).unwrap_or_default()),
        }
        .into())
    }
}

fn serve(workspace: &Path) -> ExitCode {
    let core = match Core::open(workspace) {
        Ok(core) => core,
        Err(e) => {
            log("error", serde_json::to_value(&e).unwrap_or_default());
            return ExitCode::from(EXIT_INVALID);
        }
    };
    let tools = chemstudio_core::tools()
        .into_iter()
        .map(|(name, desc, schema)| {
            let Value::Object(schema) = schema else { unreachable!("object schema") };
            Tool::new(name, desc, Arc::new(schema))
        })
        .collect();
    let server = Server { core: Arc::new(Mutex::new(core)), tools: Arc::new(tools) };
    let runtime = tokio::runtime::Builder::new_multi_thread().enable_all().build();
    let res = runtime.map_err(|e| e.to_string()).and_then(|rt| {
        rt.block_on(async {
            server.serve(rmcp::transport::stdio()).await.map_err(|e| e.to_string())?.waiting().await.map_err(|e| e.to_string())
        })
    });
    match res {
        Ok(_) => ExitCode::SUCCESS,
        Err(e) => {
            log("error", json!({ "code": "IO_ERROR", "message": e }));
            ExitCode::from(EXIT_RUNTIME)
        }
    }
}
