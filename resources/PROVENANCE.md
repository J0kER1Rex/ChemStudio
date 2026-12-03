# ChemStudio Resources Provenance & Licensing

Generated: 2026-12-01. All URLs are non-clickable plain text.

| Directory | Contents | Count | License | Distribution Policy | Source |
|---|---|---:|---|---|---|
| `styles/` | Journal JSON presets + JSON Schema (`acs_1996`, `rsc`, `nature`, `wiley_angewandte`, `thieme_synthesis`, `presentation_16x9`) | 7 | ChemStudio / Apache-2.0 numeric reference | Bundle in app | Public publisher specs + `github.com/SamChemMan/Octet-Draw` (`src/docstyle.ts`) |
| `fonts/` | Liberation Sans 2.1.5 TTF (Regular, Bold, Italic, BoldItalic) + LICENSE + AUTHORS | 6 | SIL OFL 1.1 | Bundle as Arial-metric fallback for `svg2pdf` / `fontdb` | `github.com/liberationfonts/liberation-fonts` v2.1.5 |
| `icons/bioicons-cc0/` | Chemistry (28) & Lab apparatus (59) vector SVGs + LICENSE | 87 SVGs | CC0-1.0 (repo MIT) | Bundle in app | `github.com/duerrsimon/bioicons` (`static/icons/cc-0/`) |
| `references/` | `nature_nr-chemical-structures-guide.pdf` (1,638,840 bytes) | 1 | Publisher author guide | Local calibration reference only; excluded from Git (`.gitignore`) and from binary releases | `nature.com/documents/nr-chemical-structures-guide.pdf` |

## Additional Resources Not Auto-Downloaded

- **RSC Official ChemDraw Templates (`.cdx` zip)**: `rsc.org/journals-books-databases/author-and-reviewer-hub/author-information/prepare-and-format/article-templates/` returned HTTP 403 to non-browser clients. Download manually in a desktop browser into `resources/references/` when calibrating `rsc.json`.
- **Ketcher Built-In Chemical Fragment Templates**: Bundled directly inside `apps/desktop/node_modules/ketcher-react` (`3.21.0`, Apache-2.0) along with `indigo-ketcher-1.49.0.wasm`.
- **Commercial Fonts & ChemDraw `.cds` Files**: Never bundle Windows `Arial`/`Helvetica` or proprietary `.cds` binaries from ChemDraw installations.

Full SHA256 checksums for every file are recorded in `resources/MANIFEST.json`.
