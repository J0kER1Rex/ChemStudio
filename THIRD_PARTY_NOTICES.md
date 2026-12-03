# Third-party notices

ChemStudio's own code is licensed under the Apache License 2.0 (see `LICENSE` and `NOTICE`).
The components below keep their own licenses.

## Included in this repository

| Path | Component | License | Notes |
|---|---|---|---|
| `crates/svg2pdf/` | [svg2pdf](https://github.com/typst/svg2pdf) 0.13.0 | MIT OR Apache-2.0 | Modified copy: fonts and PDF resource dictionaries are written in sorted order so the output is byte-identical between processes. The changes are listed in `crates/svg2pdf/PATCH.md`, and each modified file carries a notice in its first line. The crate's `LICENSE-MIT`, `LICENSE-APACHE` and `NOTICE` are kept alongside it. `crates/svg2pdf/NOTICE` also covers the CC0-1.0 ICC profiles (`src/icc/*`) and the MPL-2.0 helper functions derived from resvg (`src/util/helper.rs`, parts of `src/render/path.rs`). Their source code is included in this repository (https://github.com/J0kER1Rex/ChemStudio). |
| `resources/fonts/` | [Liberation Sans](https://github.com/liberationfonts/liberation-fonts) 2.1.5 | SIL Open Font License 1.1 | Arial-metric text font for vector PDF and PNG output. `LICENSE` and `AUTHORS` are kept alongside the font files. |
| `resources/icons/bioicons-cc0/` | [Bioicons](https://github.com/duerrsimon/bioicons), CC0 set only (87 chemistry and lab-apparatus SVGs) | CC0-1.0 | All 87 SVGs come only from the upstream `static/icons/cc-0/` folder and are CC0-1.0. `resources/icons/bioicons-cc0/LICENSE` is the upstream Bioicons web repository's MIT license file; it does not apply to the SVGs. Other Bioicons folders have different licenses and are not used. |

## Reference data

| Used in | Source | License | Notes |
|---|---|---|---|
| `resources/styles/*.json` | [Octet-Draw](https://github.com/SamChemMan/Octet-Draw) `src/docstyle.ts` | Apache-2.0 | Bond length, line width and font size values of the journal presets were cross-checked against Octet-Draw. No code was copied. |
| `resources/styles/nature.json` | Nature Portfolio chemical structures guide | Publisher document | Used to calibrate the Nature preset. The guide is not redistributed. |
| `resources/styles/acs_1996.json` | ACS Document 1996 settings; IUPAC 2008 graphical representation recommendations (doi:10.1351/pac200880020277) | Publisher specifications | Used to set the numeric values only. |

## Main dependencies (installed by cargo, npm and uv; not stored in this repository)

| Component | Version | License | Role |
|---|---|---|---|
| [Ketcher](https://github.com/epam/ketcher) (`ketcher-react`, `ketcher-core`, `ketcher-standalone`) | 3.21.0 | Apache-2.0 | Structure editor in the desktop app |
| [EPAM Indigo](https://github.com/epam/Indigo) (`indigo-ketcher` WASM, `epam.indigo` Python) | 1.49.0 | Apache-2.0 | Format conversion (KET, CDX/CDXML, RXN) |
| [RDKit](https://github.com/rdkit/rdkit) | 2026.9.3 | BSD-3-Clause | Depiction, standardization, MCS, InChI |
| [Tauri](https://github.com/tauri-apps/tauri) | 2.13.0 | Apache-2.0 OR MIT | Desktop shell |
| [rmcp](https://github.com/modelcontextprotocol/rust-sdk) | 3.12.0 | Apache-2.0 | MCP server |
| [resvg / usvg](https://github.com/linebender/resvg) | 0.50.0 (and 0.45.1 via svg2pdf) | Apache-2.0 OR MIT | SVG parsing and PNG rendering |
| [pydantic](https://github.com/pydantic/pydantic) | 2.14.4 | MIT | Engine request validation |
| [React](https://github.com/facebook/react) | 18.3.1 | MIT | Desktop UI |
| CPython ([python-build-standalone](https://github.com/astral-sh/python-build-standalone)) | 3.12 | PSF-2.0 | Engine runtime in the Windows package |

## Binary releases

The Windows package (`ChemStudio-<version>-win64.zip`) contains every bundled component's license and NOTICE files
under `licenses/<ecosystem>/<name>-<version>/`, a full component list with licenses in `NOTICE.txt`, and a CycloneDX
SBOM in `sbom.cdx.json`. `tools/package_windows.py` builds it and refuses to package a GPL/AGPL-only component, an
unknown license or a commercial font. Three font sets inside the RDKit wheel that ChemStudio never uses, including
the GPL-licensed FreeSans, are removed from the package.
