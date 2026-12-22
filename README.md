# ChemStudio

ChemStudio draws chemical structures, reactions and figure pages for publications, and is built to be driven by AI
agents as easily as by hand. One Rust core serves three front ends that give identical results:

- a desktop app (Tauri + the [Ketcher](https://github.com/epam/ketcher) editor),
- a command-line tool, `chemstudio.exe`,
- a local [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server, `chemstudio.exe mcp serve`.

Chemistry runs in a headless Python engine built on [RDKit](https://www.rdkit.org) and
[EPAM Indigo](https://lifescience.opensource.epam.com/indigo/). Everything is local: no account, no network
access and no installer.

**What it does**

- Imports and exports SMILES, SDF/MOL, KET, CDXML/CDX, InChI and InChIKey, plus RXN and reaction SMILES. Every
  conversion reports what the target format could not keep. 3D conformers and SDF properties are stored separately
  from the 2D drawing.
- Draws with journal presets (ACS 1996, Nature, RSC, Wiley/Angewandte, Thieme, 16:9 slides) at a fixed bond length.
  Output is vector SVG, vector PDF with embedded fonts, or lossless PNG at 600 ppi. SVG goes
  straight into PowerPoint at the right size (see [Use in PowerPoint](#use-in-powerpoint)).
- Draws reaction schemes with condition text above and below the arrow, with subscripts in formulas.
- Builds SAR grids aligned on a common core (MCS), captioned with number, name and SDF properties such as IC50.
- Standardizes molecules (largest fragment, neutralize, canonical tautomer) as an explicit, previewable and undoable
  step. Imports never change a structure silently.
- Composes figure pages from molecules, reactions, text, arrows and CC0 lab icons. It reports overlapping objects and
  refuses an export that would clip any object.

## Why it suits agents

- **Starts fast and stays small.** The MCP server answers the handshake and the tool list without starting Python.
  The RDKit/Indigo engine starts on the first chemistry call and is restarted automatically after a crash or timeout.
  On a Windows 11 laptop the handshake plus tool list takes about 0.05 s (0.8 s on a cold disk cache), with no child
  process.
- **29 tools with JSON Schemas.** Every tool takes one JSON object and returns one JSON object. Errors are
  structured as `{"code", "message", "details"}`, with codes such as `REVISION_CONFLICT`, `NOT_FOUND`,
  `PATH_NOT_ALLOWED` and `INVALID_STRUCTURE`.
- **Safe to retry.** Write tools take the `expected_revision` from the last result and a unique `request_id`. A
  repeated `request_id` replays the earlier result instead of writing twice. A stale revision is refused, never
  merged. Document-editing tools accept `dry_run` to preview the change without saving it.
- **Sandboxed files.** Every path is resolved inside the workspace folder given at start-up. An export never
  overwrites an existing file unless `force` is set, and never overwrites a `.chemproj` document.
- **Same bytes everywhere.** The GUI, the CLI and MCP share one core, so the same request gives byte-identical SVG,
  PDF and PNG files from each.

## Install (Windows x64)

1. Download `ChemStudio-<version>-win64.zip` from the
   [Releases](https://github.com/J0kER1Rex/ChemStudio/releases) page and unzip it anywhere, for example to
   `C:\Tools\ChemStudio`.
2. Run `chemstudio-desktop.exe` for the desktop app, or use `chemstudio.exe` from a terminal or an agent.

The folder is self-contained (about 230 MB unpacked): the two executables, a private Python 3.12 runtime with RDKit
and Indigo, the style presets, fonts and icons. Keep the files together, because `chemstudio.exe` finds the engine
and resources next to itself. To use another layout, set `CHEMSTUDIO_ROOT` to the folder that holds `engine\` and
`resources\`. The desktop app needs the Microsoft Edge WebView2 runtime, which Windows 10 and 11 normally include.

## Use in PowerPoint

Structures, reaction schemes, grids and figure pages go into slides as vector pictures:

1. Export as SVG, the default in the desktop app's **Export…** dialog. An agent or script gives an output name that
   ends in `.svg`.
2. In PowerPoint, choose **Insert > Pictures** and pick the file.

The picture stays sharp at any zoom and arrives at the preset's physical size: with the 16:9 slide preset
(`presentation_16x9`), bonds are 28.8 pt long and atom labels are 18 pt. Drawings made with the same preset therefore
match each other on the slide. If you resize them, use the same scale for all of them. SVG pictures need
PowerPoint 2019 or later, or Microsoft 365. For older versions, export PNG at 600 ppi.

## Use with AI agents (MCP)

The server speaks MCP over standard input and output (stdio). Start it with a workspace folder; every document,
import and export path stays inside that folder:

```
C:\Tools\ChemStudio\chemstudio.exe mcp serve --workspace D:\chem
```

Register it once with your agent. Replace the two paths with your own.

**Claude Code**

```powershell
claude mcp add --scope user chemstudio -- C:\Tools\ChemStudio\chemstudio.exe mcp serve --workspace D:\chem
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.chemstudio]
command = 'C:\Tools\ChemStudio\chemstudio.exe'
args = ['mcp', 'serve', '--workspace', 'D:\chem']
```

**Claude Desktop, Gemini CLI, Antigravity, Cursor and other clients** that take an `mcpServers` JSON block:

```json
{
  "mcpServers": {
    "chemstudio": {
      "command": "C:/Tools/ChemStudio/chemstudio.exe",
      "args": ["mcp", "serve", "--workspace", "D:/chem"]
    }
  }
}
```

Restart the agent or its MCP connection afterwards. The server sends a short usage note during the MCP initialize
handshake, so the agent needs no extra prompt.

### Without MCP: the same tools from a shell

An agent that can only run commands uses `chemstudio.exe call <tool> <json>`, which accepts the MCP tool names and
arguments. Use `-` to read the JSON from standard input and avoid shell quoting:

```powershell
$cs = 'C:\Tools\ChemStudio\chemstudio.exe'
'{"request_id": "r1", "document_id": "demo", "style_id": "nature"}' | & $cs --workspace D:\chem call document_create -
'{"document_id": "demo", "expected_revision": 1, "request_id": "r2", "format": "smiles", "data": "CC(=O)Oc1ccccc1C(=O)O aspirin"}' | & $cs --workspace D:\chem call molecule_import -
```

The result is printed as JSON on standard output. The exit code is 0 for success, 1 when some records of a batch
failed, 2 for invalid input and 3 for a runtime failure. Warnings and errors also go to standard error as JSON lines. Shortcuts cover the common batch
jobs:

```powershell
chemstudio.exe --workspace D:\chem render compounds.sdf -o grid.pdf --style nature --label-index --label-property IC50
chemstudio.exe --workspace D:\chem convert compounds.sdf -o compounds.smi
chemstudio.exe --workspace D:\chem search compounds.sdf --smarts "c1ccccc1C(=O)O"
```

### A typical session

1. `document_create`: a new `.chemproj` in the workspace. It returns `revision: 1`.
2. `molecule_import` (inline `data` and `format`, or a `path` in the workspace): returns `molecule_ids` and the new
   `revision`.
3. Optionally `molecule_standardize` (with `dry_run` first), `molecule_align` or `molecule_clean_2d`.
4. `render_export` for one molecule or reaction, `batch_render` for a grid, or `canvas_create` + `canvas_patch` +
   `canvas_export` for a figure page. Each writes SVG, PDF or PNG (600 ppi by default) inside the workspace.

Pass the `revision` from each result as `expected_revision` to the next write, and use a new `request_id` per write.

### Tools

| Area | Tools |
|---|---|
| Documents | `document_create`, `document_open`, `document_inspect`, `document_save` |
| Molecules | `molecule_import`, `molecule_inspect`, `molecule_patch`, `molecule_validate`, `molecule_describe`, `molecule_clean_2d`, `molecule_convert`, `molecule_align`, `molecule_standardize` |
| Reactions | `reaction_import`, `reaction_update`, `reaction_convert` |
| Files | `batch_convert`, `batch_render`, `substructure_search` |
| Styles | `style_list`, `style_get`, `style_apply` |
| Output | `render_export` |
| Figure pages | `canvas_create`, `canvas_patch`, `canvas_inspect`, `canvas_export` |
| System | `system_health`, `system_versions` |

Each tool's description and JSON Schema come with the MCP tool list, or ask the agent to list them.

## Build from source

Requirements: Windows 10/11 x64, [Rust](https://rustup.rs) (stable, MSVC toolchain), Node.js 20 or later,
[uv](https://docs.astral.sh/uv/) and the WebView2 runtime. Other platforms are not supported yet, because the engine
worker and the package script use Windows paths.

```powershell
cd engine; uv sync; cd ..                        # Python 3.12 engine environment in engine\.venv
cd apps\desktop; npm ci; npx tauri build --no-bundle; cd ..\..   # desktop app -> target\release
cargo build --release -p chemstudio-cli         # CLI and MCP server -> target\release\chemstudio.exe
```

Run from the repository, `target\release\chemstudio.exe` uses `engine\.venv` and `resources\` directly. To build the
offline package in `target\package\`:

```powershell
engine\.venv\Scripts\python.exe -X utf8 tools\package_windows.py
```

Tests, after the builds and the package:

```powershell
cargo test --workspace
engine\.venv\Scripts\python.exe -X utf8 -m pytest engine\tests tests
```

The desktop GUI self-tests are skipped unless the `selftest` desktop target is built into `target\selftest`:

```powershell
cd apps\desktop
$env:VITE_SELFTEST = '1'; $env:CARGO_TARGET_DIR = (Resolve-Path ..\..\target).Path + '\selftest'
npx tauri build --no-bundle --features selftest --config src-tauri/tauri.selftest.conf.json
```

## Repository layout

| Path | Contents |
|---|---|
| `crates/core` | Rust core: documents, transactions, tool dispatch, SVG composition, PDF/PNG output |
| `crates/svg2pdf` | Patched svg2pdf 0.13.0 (deterministic PDF output) |
| `apps/cli` | `chemstudio.exe`: CLI and MCP server |
| `apps/desktop` | Tauri desktop app with the Ketcher editor |
| `engine` | Python engine worker (RDKit, Indigo) |
| `resources` | Journal style presets, Liberation Sans fonts, CC0 icons; sources in `resources/PROVENANCE.md` |
| `tests` | End-to-end tests through the CLI, MCP and the desktop app |
| `tools` | Windows package builder with license checks and SBOM |

## License and acknowledgements

ChemStudio is licensed under the [Apache License 2.0](LICENSE). Copyright 2026 ChemStudio contributors.

ChemStudio builds on [RDKit](https://github.com/rdkit/rdkit), [EPAM Indigo](https://github.com/epam/Indigo),
[Ketcher](https://github.com/epam/ketcher), [Tauri](https://github.com/tauri-apps/tauri),
[svg2pdf](https://github.com/typst/svg2pdf), [resvg](https://github.com/linebender/resvg), the
[Liberation fonts](https://github.com/liberationfonts/liberation-fonts) and
[Bioicons](https://github.com/duerrsimon/bioicons). Journal preset values were cross-checked against
[Octet-Draw](https://github.com/SamChemMan/Octet-Draw). Licenses and details are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
