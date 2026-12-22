//! SVG composer (fixed-bond-length grids, reaction schemes, figure pages) and the
//! three publication encodings: SVG sized in pt, vector PDF (svg2pdf) and lossless PNG (resvg).
//! Drawings are placed, never scaled, so every bond keeps the preset length.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::{CoreError, Result};

/// Liberation Sans / Arial vertical metrics (em fractions) and the line pitch used for text.
pub const ASCENT: f64 = 0.905;
pub const DESCENT: f64 = 0.212;
pub const LINE: f64 = 1.2;
const FAMILY: &str = "Arial, Helvetica, 'Liberation Sans', sans-serif";

/// One molecule drawing; `width`/`height` in pt (= SVG user units of its viewport), with
/// optional caption lines drawn centred below it (grids).
pub struct Cell {
    pub svg: String,
    pub width: f64,
    pub height: f64,
    pub caption: Vec<Text>,
}

/// A line of text in pt.
#[derive(Clone, Debug)]
pub struct Text {
    pub text: String,
    pub size: f64,
    pub bold: bool,
    pub italic: bool,
    /// Formula subscripts: digits right after a letter or `)` / `]` (H2SO4, Pd(PPh3)4) are set lowered and smaller.
    pub formula: bool,
}

impl Text {
    pub fn plain(text: impl Into<String>, size: f64) -> Text {
        Text { text: text.into(), size, bold: false, italic: false, formula: false }
    }
}

/// Escaped text content; in formula mode digit runs after a letter or closing bracket become subscript tspans.
fn text_content(t: &Text) -> String {
    if !t.formula {
        return esc(&t.text);
    }
    let (mut out, mut prev, mut sub) = (String::new(), ' ', false);
    for c in t.text.chars() {
        let digit = c.is_ascii_digit() && (sub || prev.is_alphabetic() || prev == ')' || prev == ']');
        if digit && !sub {
            // Digits have no descender: lowered 0.15 em they stay above the line's descent.
            out.push_str(&format!("<tspan font-size='{:.2}' baseline-shift='{:.3}'>", 0.7 * t.size, -0.15 * t.size));
        } else if sub && !digit {
            out.push_str("</tspan>");
        }
        sub = digit;
        out.push_str(&esc(&c.to_string()));
        prev = c;
    }
    if sub {
        out.push_str("</tspan>");
    }
    out
}

/// Text width in pt (`&Fonts::text_width` in the core; a stub in unit tests).
pub type Measure<'a> = &'a dyn Fn(&Text) -> f64;

pub fn esc(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;").replace('\'', "&apos;")
}

/// `<text>` with its baseline at `y`; `anchor` start / middle / end at `x`.
pub fn text_el(x: f64, y: f64, t: &Text, anchor: &str) -> String {
    format!(
        "<text x='{x:.3}' y='{y:.3}' font-family=\"{FAMILY}\" font-size='{:.2}'{}{} text-anchor='{anchor}' fill='#000000'>{}</text>\n",
        t.size,
        if t.bold { " font-weight='bold'" } else { "" },
        if t.italic { " font-style='italic'" } else { "" },
        text_content(t)
    )
}

pub fn header(width: f64, height: f64) -> String {
    format!(
        "<?xml version='1.0' encoding='UTF-8'?>\n<svg xmlns='http://www.w3.org/2000/svg' version='1.1' \
         width='{width:.3}px' height='{height:.3}px' viewBox='0 0 {width:.3} {height:.3}'>\n"
    )
}

/// The SVG file as written to disk: root width/height in pt. Drawings use 1 user unit = 1 pt but say `px`, which
/// PowerPoint and browsers read as 1/96 in (75 % of the preset size). Only for files: usvg would scale pt by 4/3.
pub fn size_in_pt(svg: &str) -> String {
    let start = svg.find("<svg").unwrap_or(0);
    let end = svg[start..].find('>').map_or(svg.len(), |i| start + i);
    format!("{}{}{}", &svg[..start], svg[start..end].replace("px'", "pt'"), &svg[end..])
}

/// A drawing placed with its top-left corner at (x, y): a nested <svg> keeps its own viewBox.
pub fn nest(svg: &str, x: f64, y: f64) -> Result<String> {
    let start = svg.find("<svg").ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "drawing is not an SVG document"))?;
    Ok(format!("<svg x='{x:.3}' y='{y:.3}'{}\n", &svg[start + 4..]))
}

/// Height of a block of caption lines (with the gap above it), and the baseline offsets.
fn caption_block(lines: &[Text]) -> (f64, Vec<f64>) {
    let Some(first) = lines.first() else { return (0.0, vec![]) };
    let mut y = 0.4 * first.size;
    let mut baselines = Vec::new();
    for t in lines {
        baselines.push(y + ASCENT * t.size);
        y += LINE * t.size;
    }
    (y, baselines)
}

/// Lay out cells row by row, `columns` per row, each centred in a cell of the largest
/// drawing's size (widened to its widest caption line), `gap` pt apart.
pub fn grid(cells: &[Cell], columns: usize, gap: f64, measure: Measure) -> Result<(String, f64, f64)> {
    if cells.is_empty() {
        return Err(CoreError::new("INVALID_ARGUMENT", "nothing to lay out"));
    }
    let cols = columns.clamp(1, cells.len());
    let rows = cells.len().div_ceil(cols);
    let widest_caption = cells.iter().flat_map(|c| &c.caption).map(measure).fold(0.0, f64::max);
    let cw = cells.iter().map(|c| c.width).fold(widest_caption, f64::max);
    let dh = cells.iter().map(|c| c.height).fold(0.0, f64::max);
    let ch = dh + cells.iter().map(|c| caption_block(&c.caption).0).fold(0.0, f64::max);
    let width = cols as f64 * cw + (cols - 1) as f64 * gap;
    let height = rows as f64 * ch + (rows - 1) as f64 * gap;
    let mut out = header(width, height);
    for (i, c) in cells.iter().enumerate() {
        let (x0, y0) = ((i % cols) as f64 * (cw + gap), (i / cols) as f64 * (ch + gap));
        out.push_str(&nest(&c.svg, x0 + (cw - c.width) / 2.0, y0 + (dh - c.height) / 2.0)?);
        for (t, base) in c.caption.iter().zip(caption_block(&c.caption).1) {
            out.push_str(&text_el(x0 + cw / 2.0, y0 + dh + base, t, "middle"));
        }
    }
    out.push_str("</svg>\n");
    Ok((out, width, height))
}

#[derive(Serialize, Deserialize, JsonSchema, Clone, Copy, Default, PartialEq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum ArrowKind {
    /// Reaction arrow.
    #[default]
    Forward,
    /// Two half-headed arrows (equilibrium).
    Equilibrium,
    /// Open double-shafted arrow (retrosynthesis).
    Retrosynthesis,
    /// Double-headed arrow (resonance).
    Resonance,
}

/// Arrow along y = `y` from x0 to x0 + len, sized from the preset bond length and line width.
/// Returns the SVG and the half height of its box (the arrow is centred in it).
pub fn arrow(x0: f64, y: f64, len: f64, kind: ArrowKind, bond: f64, lw: f64) -> (String, f64) {
    let (hl, hh, sep) = (0.45 * bond, 0.16 * bond, 0.12 * bond);
    let x1 = x0 + len;
    let line = |xa: f64, ya: f64, xb: f64, yb: f64| format!("M {xa:.3},{ya:.3} L {xb:.3},{yb:.3} ");
    let tri = |pts: [(f64, f64); 3]| {
        format!("M {:.3},{:.3} L {:.3},{:.3} L {:.3},{:.3} Z ", pts[0].0, pts[0].1, pts[1].0, pts[1].1, pts[2].0, pts[2].1)
    };
    let (stroke, fill, half) = match kind {
        ArrowKind::Forward => (line(x0, y, x1 - 0.8 * hl, y), tri([(x1, y), (x1 - hl, y - hh), (x1 - hl, y + hh)]), hh),
        ArrowKind::Resonance => (
            line(x0 + 0.8 * hl, y, x1 - 0.8 * hl, y),
            tri([(x1, y), (x1 - hl, y - hh), (x1 - hl, y + hh)]) + &tri([(x0, y), (x0 + hl, y - hh), (x0 + hl, y + hh)]),
            hh,
        ),
        ArrowKind::Equilibrium => (
            line(x0, y - sep, x1 - 0.8 * hl, y - sep) + &line(x0 + 0.8 * hl, y + sep, x1, y + sep),
            tri([(x1, y - sep), (x1 - hl, y - sep - hh), (x1 - hl, y - sep)])
                + &tri([(x0, y + sep), (x0 + hl, y + sep + hh), (x0 + hl, y + sep)]),
            sep + hh,
        ),
        ArrowKind::Retrosynthesis => {
            let h = 1.4 * hh;
            let end = x1 - hl * sep / h; // where the shafts meet the open head
            (
                line(x0, y - sep, end, y - sep) + &line(x0, y + sep, end, y + sep)
                    + &format!("M {:.3},{:.3} L {x1:.3},{y:.3} L {:.3},{:.3}", x1 - hl, y - h, x1 - hl, y + h),
                String::new(),
                h,
            )
        }
    };
    let mut svg = format!("<path d='{}' style='fill:none;stroke:#000000;stroke-width:{lw:.3}px;stroke-linecap:butt;stroke-linejoin:miter' />\n", stroke.trim());
    if !fill.is_empty() {
        svg.push_str(&format!("<path d='{}' style='fill:#000000;stroke:none' />\n", fill.trim()));
    }
    (svg, half + lw)
}

/// A reaction: reactants + ... -> products, agents drawn above the arrow, condition text
/// lines above and below it; the arrow is as long as the widest of those (at least 3 bonds).
pub struct Scheme<'a> {
    pub reactants: &'a [Cell],
    pub agents: &'a [Cell],
    pub products: &'a [Cell],
    pub above: &'a [Text],
    pub below: &'a [Text],
}

pub fn scheme(s: &Scheme, bond: f64, lw: f64, measure: Measure) -> Result<(String, f64, f64)> {
    let gap = 0.5 * bond;
    let arm = 0.25 * bond;
    let mut parts: Vec<String> = Vec::new(); // positioned with y = 0 on the arrow axis
    let (mut top, mut bottom) = (-arm - lw, arm + lw);
    let mut x = 0.0;
    let side = |cells: &[Cell], x: &mut f64, parts: &mut Vec<String>, top: &mut f64, bottom: &mut f64| -> Result<()> {
        for (i, c) in cells.iter().enumerate() {
            if i > 0 {
                let cx = *x + arm;
                parts.push(format!(
                    "<path d='M {:.3},0 L {:.3},0 M {cx:.3},{:.3} L {cx:.3},{arm:.3}' style='fill:none;stroke:#000000;stroke-width:{lw:.3}px' />\n",
                    *x, *x + 2.0 * arm, -arm
                ));
                *x += 2.0 * arm + gap;
            }
            parts.push(nest(&c.svg, *x, -c.height / 2.0)?);
            (*top, *bottom) = (top.min(-c.height / 2.0), bottom.max(c.height / 2.0));
            *x += c.width + gap;
        }
        Ok(())
    };
    side(s.reactants, &mut x, &mut parts, &mut top, &mut bottom)?;

    let agents_w: f64 = s.agents.iter().map(|c| c.width).sum::<f64>() + gap * s.agents.len().saturating_sub(1) as f64;
    let text_w = s.above.iter().chain(s.below).map(measure).fold(0.0, f64::max);
    let len = (agents_w.max(text_w) + 2.0 * gap).max(3.0 * bond);
    let (svg, half) = arrow(x, 0.0, len, ArrowKind::Forward, bond, lw);
    parts.push(svg);
    let mid = x + len / 2.0;
    let mut y = -(half + 0.25 * bond);
    for t in s.above.iter().rev() {
        parts.push(text_el(mid, y - DESCENT * t.size, t, "middle"));
        y -= LINE * t.size;
    }
    if !s.agents.is_empty() {
        let row = s.agents.iter().map(|c| c.height).fold(0.0, f64::max);
        let mut ax = mid - agents_w / 2.0;
        for c in s.agents {
            parts.push(nest(&c.svg, ax, y - row + (row - c.height) / 2.0)?);
            ax += c.width + gap;
        }
        y -= row;
    }
    top = top.min(y).min(-half);
    let mut y = half + 0.25 * bond;
    for t in s.below {
        parts.push(text_el(mid, y + ASCENT * t.size, t, "middle"));
        y += LINE * t.size;
    }
    bottom = bottom.max(y).max(half);
    x += len + gap;
    side(s.products, &mut x, &mut parts, &mut top, &mut bottom)?;

    let pad = lw.max(0.5);
    let (width, height) = (x - gap + 2.0 * pad, bottom - top + 2.0 * pad);
    let mut out = header(width, height);
    out.push_str(&format!("<g transform='translate({pad:.3} {:.3})'>\n", pad - top));
    parts.iter().for_each(|p| out.push_str(p));
    out.push_str("</g>\n</svg>\n");
    Ok((out, width, height))
}

pub fn font_files(root: &Path) -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = std::fs::read_dir(root.join("resources/fonts"))
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            let name = p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
            name.starts_with("LiberationSans-") && name.ends_with(".ttf")
        })
        .collect();
    files.sort();
    files
}

/// Bundled Liberation Sans (OFL) for each renderer's font database; it is also the
/// fallback for any family that is not found (Arial, Helvetica, sans-serif).
pub struct Fonts {
    pdf: Arc<svg2pdf::usvg::fontdb::Database>,
    png: Arc<resvg::usvg::fontdb::Database>,
}

impl Fonts {
    pub fn load(root: &Path) -> Fonts {
        let files = font_files(root);
        let mut pdf = svg2pdf::usvg::fontdb::Database::new();
        let mut png = resvg::usvg::fontdb::Database::new();
        for f in &files {
            let _ = pdf.load_font_file(f);
            let _ = png.load_font_file(f);
        }
        pdf.set_sans_serif_family("Liberation Sans");
        png.set_sans_serif_family("Liberation Sans");
        Fonts { pdf: Arc::new(pdf), png: Arc::new(png) }
    }

    pub fn count(&self) -> usize {
        self.pdf.len()
    }

    /// Width of a text line as both renderers lay it out (bundled Liberation Sans), in pt.
    pub fn text_width(&self, t: &Text) -> f64 {
        let svg = format!(
            "<svg xmlns='http://www.w3.org/2000/svg' width='100000' height='1000'>{}</svg>",
            text_el(0.0, 500.0, t, "start")
        );
        let opts = resvg::usvg::Options { fontdb: self.png.clone(), font_family: "Liberation Sans".into(), ..Default::default() };
        resvg::usvg::Tree::from_str(&svg, &opts)
            .ok()
            .and_then(|tree| tree.root().abs_bounding_box())
            .map_or(0.0, |b| f64::from(b.right()))
    }

    /// Size in pt (user units) of a standalone SVG document.
    pub fn svg_size(&self, svg: &str) -> Result<(f64, f64)> {
        let opts = resvg::usvg::Options { fontdb: self.png.clone(), ..Default::default() };
        let tree = resvg::usvg::Tree::from_str(svg, &opts).map_err(|e| CoreError::new("INVALID_ARGUMENT", format!("svg: {e}")))?;
        Ok((f64::from(tree.size().width()), f64::from(tree.size().height())))
    }

    /// Vector PDF; 1 SVG user unit = 1 pt (svg2pdf default 72 dpi). Text is embedded.
    pub fn pdf(&self, svg: &str) -> Result<Vec<u8>> {
        let opts = svg2pdf::usvg::Options { fontdb: self.pdf.clone(), font_family: "Liberation Sans".into(), ..Default::default() };
        let tree = svg2pdf::usvg::Tree::from_str(svg, &opts).map_err(|e| CoreError::new("INVALID_STRUCTURE", format!("svg: {e}")))?;
        svg2pdf::to_pdf(&tree, svg2pdf::ConversionOptions::default(), svg2pdf::PageOptions::default())
            .map_err(|e| CoreError::new("UNSUPPORTED_FEATURE", format!("pdf: {e:?}")))
    }

    /// Lossless RGBA PNG at `dpi` (1 pt = dpi/72 px) with the density stored in pHYs.
    pub fn png(&self, svg: &str, dpi: f32) -> Result<Vec<u8>> {
        const MAX_PIXELS: f32 = 200e6;
        let opts = resvg::usvg::Options { fontdb: self.png.clone(), font_family: "Liberation Sans".into(), ..Default::default() };
        let tree = resvg::usvg::Tree::from_str(svg, &opts).map_err(|e| CoreError::new("INVALID_STRUCTURE", format!("svg: {e}")))?;
        let scale = dpi / 72.0;
        let (w, h) = ((tree.size().width() * scale).ceil(), (tree.size().height() * scale).ceil());
        if w * h > MAX_PIXELS {
            return Err(CoreError::new("INVALID_ARGUMENT", format!("{w} x {h} px at {dpi} dpi exceeds {MAX_PIXELS} pixels")));
        }
        let mut pixmap = resvg::tiny_skia::Pixmap::new(w as u32, h as u32)
            .ok_or_else(|| CoreError::new("INVALID_ARGUMENT", "empty drawing"))?;
        resvg::render(&tree, resvg::tiny_skia::Transform::from_scale(scale, scale), &mut pixmap.as_mut());
        let png = pixmap.encode_png().map_err(|e| CoreError::new("IO_ERROR", format!("png: {e}")))?;
        Ok(with_density(png, dpi))
    }
}

/// Insert a pHYs chunk (pixels per metre) right after IHDR.
fn with_density(png: Vec<u8>, dpi: f32) -> Vec<u8> {
    const IHDR_END: usize = 8 + 25; // signature + IHDR (length, type, 13 data bytes, CRC)
    if png.windows(4).any(|w| w == b"pHYs") || png.len() < IHDR_END {
        return png;
    }
    let ppm = (dpi as f64 / 0.0254).round() as u32;
    let mut chunk = b"pHYs".to_vec();
    chunk.extend_from_slice(&ppm.to_be_bytes());
    chunk.extend_from_slice(&ppm.to_be_bytes());
    chunk.push(1); // unit: metre
    let crc = crc32fast::hash(&chunk);
    let mut out = Vec::with_capacity(png.len() + 21);
    out.extend_from_slice(&png[..IHDR_END]);
    out.extend_from_slice(&9u32.to_be_bytes());
    out.extend_from_slice(&chunk);
    out.extend_from_slice(&crc.to_be_bytes());
    out.extend_from_slice(&png[IHDR_END..]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cell(w: f64, h: f64) -> Cell {
        Cell { svg: format!("<?xml version='1.0'?>\n<svg xmlns='http://www.w3.org/2000/svg' width='{w}px' height='{h}px' viewBox='0 0 {w} {h}'><path d='M 0,0 L {w},0'/></svg>"), width: w, height: h, caption: vec![] }
    }

    fn chars(t: &Text) -> f64 {
        t.text.len() as f64 * t.size // stub: 1 em per character
    }

    #[test]
    fn grid_places_cells_unscaled_and_centred() {
        let (svg, w, h) = grid(&[cell(20.0, 10.0), cell(10.0, 10.0), cell(20.0, 30.0)], 2, 5.0, &chars).unwrap();
        assert_eq!((w, h), (45.0, 65.0)); // 2 x 20 + 5; 2 x 30 + 5
        assert!(svg.contains("<svg x='0.000' y='10.000' xmlns")); // row 0, centred vertically in a 30 pt row
        assert!(svg.contains("<svg x='30.000' y='10.000' xmlns")); // 25 + (20 - 10) / 2
        assert!(svg.contains("<svg x='0.000' y='35.000' xmlns"));
        assert_eq!(svg.matches("width='20px'").count(), 2, "cells keep their own size");
        assert!(grid(&[], 2, 5.0, &chars).is_err());
    }

    #[test]
    fn exported_svg_states_its_size_in_pt() {
        let (svg, _, _) = grid(&[cell(20.0, 10.0)], 1, 5.0, &chars).unwrap();
        let out = size_in_pt(&svg);
        assert!(out.contains("width='20.000pt' height='10.000pt' viewBox='0 0 20.000 10.000'"), "{out}");
        assert!(out.contains("width='20px' height='10px'"), "nested drawings keep user units: {out}");
    }

    #[test]
    fn captions_widen_cells_and_sit_below_every_drawing() {
        let mut a = cell(20.0, 10.0);
        a.caption = vec![Text { bold: true, ..Text::plain("1", 5.0) }, Text::plain("IC50: <5 & 7", 5.0)];
        let (svg, w, h) = grid(&[a, cell(10.0, 30.0)], 2, 5.0, &chars).unwrap();
        assert_eq!(w, 2.0 * 60.0 + 5.0); // 12 characters x 5 pt is wider than either drawing
        assert!((h - (30.0 + 0.4 * 5.0 + 2.0 * LINE * 5.0)).abs() < 1e-9);
        assert!(svg.contains("IC50: &lt;5 &amp; 7") && svg.contains("font-weight='bold'"));
        assert!(svg.contains(&format!("y='{:.3}'", 30.0 + 2.0 + ASCENT * 5.0)), "first caption under the tallest drawing");
    }

    #[test]
    fn scheme_places_parts_around_a_long_enough_arrow() {
        let (r, p) = ([cell(20.0, 10.0), cell(10.0, 20.0)], [cell(30.0, 10.0)]);
        let above = [Text::plain("Pd(PPh3)4, K2CO3", 5.0)]; // 80 pt with the stub
        let s = Scheme { reactants: &r, agents: &[], products: &p, above: &above, below: &[] };
        let (svg, w, _) = scheme(&s, 10.0, 0.5, &chars).unwrap();
        // 20 + gap + plus + gap + 10 + gap + (80 + 2 gaps) + gap + 30 + 2 x pad(0.5)
        assert!((w - (20.0 + 5.0 + 5.0 + 5.0 + 10.0 + 5.0 + 90.0 + 5.0 + 30.0 + 1.0)).abs() < 1e-9, "{w}");
        assert_eq!(svg.matches("<svg x=").count(), 3);
        assert!(svg.contains("text-anchor='middle'") && svg.contains("Pd(PPh3)4"));
    }

    #[test]
    fn formula_subscripts_only_follow_letters_and_brackets() {
        let t = Text { formula: true, ..Text::plain("Pd(PPh3)4, H2O, 5 mol%, 90 °C, 1a", 10.0) };
        let sub = |d: &str| format!("<tspan font-size='7.00' baseline-shift='-1.500'>{d}</tspan>");
        let s = text_content(&t);
        assert_eq!(s, format!("Pd(PPh{})4, H{}O, 5 mol%, 90 °C, 1a", sub("3"), sub("2")).replace(")4", &format!("){}", sub("4"))));
        assert_eq!(text_content(&Text::plain("IC50 & H2", 10.0)), "IC50 &amp; H2");
    }

    #[test]
    fn png_density_chunk() {
        let fonts = Fonts { pdf: Arc::default(), png: Arc::default() };
        let png = fonts.png(&cell(72.0, 36.0).svg, 600.0).unwrap();
        assert_eq!(&png[12..16], b"IHDR");
        assert_eq!(u32::from_be_bytes(png[16..20].try_into().unwrap()), 600);
        assert_eq!(u32::from_be_bytes(png[20..24].try_into().unwrap()), 300);
        assert_eq!(&png[37..41], b"pHYs");
        assert_eq!(u32::from_be_bytes(png[41..45].try_into().unwrap()), 23_622); // 600 / 0.0254
        assert_eq!(crc32fast::hash(&png[37..50]), u32::from_be_bytes(png[50..54].try_into().unwrap()));
    }
}
