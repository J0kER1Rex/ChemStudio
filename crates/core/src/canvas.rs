//! Figure pages (`document.pages`): molecules, reactions, text, arrows and CC-0 icons
//! placed in pt and composed into one vector SVG (then PDF / PNG like every drawing).

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::compose::ArrowKind;

fn one() -> f64 {
    1.0
}

/// Placement of an object's box: top-left corner at (x_pt, y_pt) from the page's top-left,
/// scaled by `scale` (keep 1 for publication bond lengths), rotated clockwise by
/// `rotation_deg` about the box centre.
#[derive(Serialize, Deserialize, JsonSchema, Clone, Debug, PartialEq)]
pub struct Transform {
    #[serde(default)]
    pub x_pt: f64,
    #[serde(default)]
    pub y_pt: f64,
    #[serde(default)]
    pub rotation_deg: f64,
    #[serde(default = "one")]
    pub scale: f64,
}

impl Default for Transform {
    fn default() -> Self {
        Transform { x_pt: 0.0, y_pt: 0.0, rotation_deg: 0.0, scale: 1.0 }
    }
}

#[derive(Serialize, Deserialize, JsonSchema, Clone, Debug)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Content {
    /// A document molecule drawn with the document style (fixed bond length).
    Molecule { molecule_id: String },
    /// A document reaction scheme (structures, arrow, conditions).
    Reaction { reaction_id: String },
    /// Text; lines split at "\n". Size defaults to the style's caption size.
    Text {
        text: String,
        size_pt: Option<f64>,
        #[serde(default)]
        bold: bool,
        #[serde(default)]
        italic: bool,
        /// Subscript digits after letters / closing brackets (CH2Cl2, Pd(PPh3)4).
        #[serde(default)]
        formula: bool,
    },
    /// A horizontal arrow `length_pt` long (rotate it with the transform).
    Arrow {
        length_pt: f64,
        #[serde(default)]
        kind: ArrowKind,
    },
    /// A bundled CC-0 vector icon, path relative to resources/icons/bioicons-cc0
    /// (e.g. "chemistry/OpenClipart/round-bottomed-flask-1-100ml.svg"), scaled to `width_pt`.
    Icon { icon: String, width_pt: f64 },
}

#[derive(Serialize, Deserialize, JsonSchema, Clone, Debug)]
pub struct Object {
    /// Generated when empty.
    #[serde(default)]
    pub id: String,
    #[serde(flatten)]
    pub content: Content,
    #[serde(default)]
    pub transform: Transform,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Page {
    pub id: String,
    /// Fixed page size in pt; `None` fits the content (with its left/top margin mirrored).
    pub width_pt: Option<f64>,
    pub height_pt: Option<f64>,
    #[serde(default)]
    pub objects: Vec<Object>,
}

/// An object drawn at the origin, before its transform.
pub struct Drawn {
    pub svg: String,
    pub width: f64,
    pub height: f64,
}

/// The object's SVG fragment in page coordinates and its bounding box [x0, y0, x1, y1].
pub fn place(d: &Drawn, t: &Transform) -> (String, [f64; 4]) {
    let (w, h) = (d.width * t.scale, d.height * t.scale);
    let (cx, cy) = (w / 2.0, h / 2.0);
    let (sin, cos) = t.rotation_deg.to_radians().sin_cos();
    let mut bbox = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
    for (x, y) in [(0.0, 0.0), (w, 0.0), (0.0, h), (w, h)] {
        let px = t.x_pt + cx + (x - cx) * cos - (y - cy) * sin;
        let py = t.y_pt + cy + (x - cx) * sin + (y - cy) * cos;
        bbox = [bbox[0].min(px), bbox[1].min(py), bbox[2].max(px), bbox[3].max(py)];
    }
    let svg = format!(
        "<g transform='translate({:.3} {:.3}) rotate({:.3} {cx:.3} {cy:.3}) scale({:.6})'>\n{}</g>\n",
        t.x_pt, t.y_pt, t.rotation_deg, t.scale, d.svg
    );
    (svg, bbox)
}

/// Pairs of objects whose boxes intersect (more than touching).
pub fn overlaps(boxes: &[(String, [f64; 4])]) -> Vec<[String; 2]> {
    let mut out = Vec::new();
    for (i, (a, p)) in boxes.iter().enumerate() {
        for (b, q) in &boxes[i + 1..] {
            if p[0] < q[2] - 1e-6 && q[0] < p[2] - 1e-6 && p[1] < q[3] - 1e-6 && q[1] < p[3] - 1e-6 {
                out.push([a.clone(), b.clone()]);
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotated_boxes_and_overlaps() {
        let d = Drawn { svg: String::new(), width: 20.0, height: 10.0 };
        let (svg, b) = place(&d, &Transform { x_pt: 5.0, y_pt: 5.0, rotation_deg: 90.0, scale: 1.0 });
        assert!(svg.contains("rotate(90.000 10.000 5.000)"));
        let r = |v: f64| (v * 1e6).round() / 1e6;
        assert_eq!(b.map(r), [10.0, 0.0, 20.0, 20.0]); // a 20 x 10 box turned upright about its centre (15, 10)
        let (_, half) = place(&d, &Transform { scale: 0.5, ..Transform::default() });
        assert_eq!(half, [0.0, 0.0, 10.0, 5.0]);
        let boxes = vec![("a".into(), [0.0, 0.0, 10.0, 10.0]), ("b".into(), [10.0, 0.0, 20.0, 10.0]), ("c".into(), [5.0, 5.0, 6.0, 6.0])];
        assert_eq!(overlaps(&boxes), vec![["a".to_string(), "c".to_string()]]); // a and b only touch
        let o: Object = serde_json::from_value(serde_json::json!({"type": "arrow", "length_pt": 30, "transform": {"x_pt": 1}})).unwrap();
        assert!(matches!(o.content, Content::Arrow { kind: ArrowKind::Forward, .. }) && o.transform.scale == 1.0);
    }
}
