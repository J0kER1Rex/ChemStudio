svg2pdf 0.13.0 (crates.io, MIT OR Apache-2.0) with two changes so that the PDF bytes do not
depend on the process's HashMap seed:

- src/util/context.rs `write_global_objects`: fonts are written in fontdb ID order.
- src/util/resources.rs `finish`: resource dictionary entries are written in object-reference order.

- src/lib.rs: `#![allow(mismatched_lifetime_syntaxes)]` (a lint newer than the crate; no code change).

Everything else is the published crate unchanged. Drop this folder and the `[patch.crates-io]`
entry in the workspace Cargo.toml once upstream output is deterministic.
