"""S3 acceptance (v0.2 section 10, S3 row) through `chemstudio.exe` (MCP stdio and CLI):
journal preset calibration of all six presets (bond length, line width, label size, wedge
geometry, zero clipping), RXN / reaction SMILES and InChI round trips with vector reaction
schemes, MCS alignment and captioned SAR grids, explicit undoable standardization, and
figure pages (canvas_*) exported as vector SVG / PDF and 600 ppi PNG.

Set CHEMSTUDIO_SAMPLE_DIR to keep the rendered samples and the calibration table."""
import hashlib
import json
import math
import os
import re
import shutil
import struct
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from harness import child_pids
from pdfgeom import measure
from test_s2_acceptance import P0_TOOLS, canon, cli, new_doc, sdf_record

ROOT = Path(__file__).resolve().parents[1]
STYLES = ["acs_1996", "nature", "rsc", "wiley_angewandte", "thieme_synthesis", "presentation_16x9"]
S3_TOOLS = {"molecule_align", "molecule_standardize", "reaction_import", "reaction_update", "reaction_convert",
            "canvas_create", "canvas_patch", "canvas_inspect", "canvas_export"}
CALIBRATION_SET = ("c1ccccc1 benzene\nCCCCCC n-hexane\nCC(=O)Oc1ccccc1C(=O)O aspirin\n"
                   "C[C@H](N)C(=O)O L-alanine\nC[C@@H](N)C(=O)O D-alanine\nC[N+](C)(C)CC(=O)[O-] betaine\n")
CAP_HEIGHT = 1409 / 2048  # Liberation Sans (= Arial) capital H, em
SAMPLES = os.environ.get("CHEMSTUDIO_SAMPLE_DIR")


def keep(path, name):
    if SAMPLES:
        Path(SAMPLES).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, Path(SAMPLES) / name)


def tol(x):
    return max(0.02 * x, 0.1)


def clipped(geo):
    x0, y0, x1, y1 = geo["media_box"]
    return [e for e in geo["extent"] if e[0] - e[2] < x0 - 1e-6 or e[0] + e[2] > x1 + 1e-6
            or e[1] - e[2] < y0 - 1e-6 or e[1] + e[2] > y1 + 1e-6]


def png_ppi(png):
    i = png.index(b"pHYs")
    ppm = struct.unpack(">I", png[i + 4:i + 8])[0]
    return round(ppm * 0.0254)


def glyph_heights(svg, atom):
    """Heights (pt) of the label glyph outlines RDKit drew for one atom (SVG drawn at K = 10)."""
    out = []
    for d in re.findall(rf"<path class='atom-{atom}' d='([^']*)'", svg):
        ys = [float(y) for y in re.findall(r"-?[\d.]+", d)[1::2]]  # M/L/Q/C points are x y pairs
        out.append((max(ys) - min(ys)) / 10)
    return out


def test_resource_manifest_matches_disk():
    """resources/MANIFEST.json lists every shipped resource file (references/ is local-only) with its size and hash."""
    res = ROOT / "resources"
    manifest = json.loads((res / "MANIFEST.json").read_text(encoding="utf-8"))
    on_disk = {p.relative_to(res).as_posix() for p in res.rglob("*") if p.is_file()} - {"MANIFEST.json"}
    on_disk = {p for p in on_disk if not p.startswith("references/")}
    listed = {f["path"]: f for f in manifest["files"]}
    assert set(listed) == on_disk and manifest["total_files"] == len(listed) == sum(manifest["summary"].values())
    for rel, f in listed.items():
        data = (res / rel).read_bytes()
        assert (f["bytes"], f["sha256"]) == (len(data), hashlib.sha256(data).hexdigest()), rel


def test_mcp_lists_p0_and_s3_tools(mcp):
    names = {t["name"] for t in mcp.request("tools/list", {})["tools"]}
    assert names == P0_TOOLS | S3_TOOLS
    assert child_pids(mcp.proc.pid) == []  # handshake + tools/list never start the Python engine
    err, payload = mcp.call("canvas_preview", document_id="x", page_id="p")  # GUI-only, not an MCP tool
    assert err and payload["code"] == "UNSUPPORTED_FEATURE"


def test_preset_calibration_all_six(mcp, workspace):
    """Every preset: PDF bonds at the preset length and every stroke at the preset line width
    (<= max(2 %, 0.1 pt)), labels at the preset size, wedges at bold width / hash spacing,
    nothing outside the page, no raster. Samples: grid PDF + 600 ppi PNG per preset."""
    (workspace / "set.smi").write_text(CALIBRATION_SET)
    rev = new_doc(mcp, "cal")
    ids = mcp.ok("molecule_import", document_id="cal", expected_revision=rev, request_id="i", path="set.smi")["molecule_ids"]
    table = {}
    for sid in STYLES:
        style = mcp.ok("style_get", style_id=sid)
        L, W, label = style["bond"]["length"], style["bond"]["line_width"], style["label"]["size"]
        out = mcp.ok("batch_render", document_id="cal", style_id=sid, output=f"{sid}.pdf", columns=3, label_name=True)
        pdf = (workspace / f"{sid}.pdf").read_bytes()
        geo = measure(pdf)
        bonds = [l for l, _ in geo["segments"] if abs(l - L) <= tol(L)]
        widths = sorted({round(w, 4) for _, w in geo["segments"]})
        longest = max(l for l, _ in geo["segments"])
        assert geo["images"] == 0 and b"/FontFile2" in pdf
        assert len(bonds) >= 20 and longest <= L + tol(L), (sid, longest)
        assert all(abs(w - W) <= tol(W) for w in widths), (sid, widths)
        assert clipped(geo) == [], sid
        mcp.ok("batch_render", document_id="cal", style_id=sid, output=f"{sid}.png", columns=3, label_name=True)
        png = (workspace / f"{sid}.png").read_bytes()
        assert png_ppi(png) == 600
        # Label size from the capital H of "HO"/"NH2"/"N+" glyph outlines; wedges from the SVG.
        meta = mcp.ok("render_export", document_id="cal", molecule_id=ids[3], style_id=sid, output=f"{sid}_la.svg")
        mcp.ok("render_export", document_id="cal", molecule_id=ids[4], style_id=sid, output=f"{sid}_da.svg")
        la, da = (workspace / f"{sid}_la.svg").read_text(), (workspace / f"{sid}_da.svg").read_text()
        # The file states its size in pt with K = 10 user units per pt, so PowerPoint inserts bonds at the preset length.
        root = [float(v) for v in re.search(r"<svg[^>]*\swidth='([\d.]+)pt' height='([\d.]+)pt' "
                                            r"viewBox='[\d.-]+ [\d.-]+ ([\d.]+) ([\d.]+)'", la).groups()]
        assert root == pytest.approx([meta["width_pt"], meta["height_pt"], 10 * root[0], 10 * root[1]], abs=0.06), sid
        h_cap = max(glyph_heights(la, 2))  # N and H of NH2 (the subscript 2 is smaller)
        size = h_cap / CAP_HEIGHT
        assert abs(size - label) <= tol(label), (sid, size)
        tri = [float(v) for v in re.search(r"d='M [\d.]+,[\d.]+ L ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+) Z' style='fill:#",
                                           la + da).groups()]
        bold = math.dist(tri[:2], tri[2:]) / 10
        hashes = re.search(r"d='((?:M [\d.]+,[\d.]+ L [\d.]+,[\d.]+ ?){3,})'", la + da).group(1)
        segs = [[float(v) for v in s] for s in re.findall(r"M ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+)", hashes)]
        mids = [((s[0] + s[2]) / 2, (s[1] + s[3]) / 2) for s in segs]
        spacing = [math.dist(p, q) / 10 for p, q in zip(mids, mids[1:])]
        assert abs(bold - style["bond"]["bold_width"]) <= tol(style["bond"]["bold_width"])
        assert all(abs(s - style["bond"]["hash_spacing"]) <= tol(style["bond"]["hash_spacing"]) for s in spacing)
        table[sid] = {
            "bond_length_pt": L, "measured_bond_mean_pt": round(sum(bonds) / len(bonds), 4), "full_bonds": len(bonds),
            "longest_segment_pt": round(longest, 4), "line_width_pt": W, "measured_stroke_widths_pt": widths,
            "label_size_pt": label, "measured_label_size_pt": round(size, 3),
            "bold_width_pt": style["bond"]["bold_width"], "measured_bold_width_pt": round(bold, 3),
            "hash_spacing_pt": style["bond"]["hash_spacing"],
            "measured_hash_spacing_pt": [round(min(spacing), 3), round(max(spacing), 3)],
            "clipped_points": 0, "raster_images": 0, "page_pt": [round(out["width_pt"], 2), round(out["height_pt"], 2)],
        }
        keep(workspace / f"{sid}.pdf", f"preset_{sid}.pdf")
        keep(workspace / f"{sid}.png", f"preset_{sid}.png")
    if SAMPLES:
        (Path(SAMPLES) / "preset_calibration.json").write_text(json.dumps(table, indent=1))
    print("\n[S3-cal] " + "; ".join(f"{k}: bond {v['measured_bond_mean_pt']}/{v['bond_length_pt']} pt, width "
                                     f"{v['measured_stroke_widths_pt']}/{v['line_width_pt']}, label "
                                     f"{v['measured_label_size_pt']}/{v['label_size_pt']}, bold {v['measured_bold_width_pt']}"
                                     for k, v in table.items()))


def test_reactions_rxn_and_reaction_smiles(mcp, workspace):
    rev = new_doc(mcp, "rx")
    rsmi = "OB(O)c1ccccc1.Brc1ccc(C)cc1>>Cc1ccc(-c2ccccc2)cc1 Suzuki\nC[C@H](N)C(=O)O.CO>[H+]>C[C@H](N)C(=O)OC.O ester"
    imp = mcp.ok("molecule_import", document_id="rx", expected_revision=rev, request_id="m", format="smiles", data="CCO")
    out = mcp.ok("reaction_import", document_id="rx", expected_revision=imp["revision"], request_id="r", format="smiles",
                 data=rsmi, conditions={"above": ["Pd(PPh3)4 (5 mol%)", "K2CO3"], "below": ["toluene/H2O, 90 °C, 12 h"]})
    suzuki, ester = out["reaction_ids"]
    rev = out["revision"]
    doc = mcp.ok("document_inspect", document_id="rx")
    assert [(r["reactants"], r["agents"], r["products"]) for r in doc["reactions"]] == [(2, 0, 1), (2, 1, 2)]
    # RXN and reaction SMILES out and back in: the same reaction (stereo included).
    for rid in (suzuki, ester):
        smi = mcp.ok("reaction_convert", document_id="rx", reaction_id=rid, format="smiles")
        mcp.ok("reaction_convert", document_id="rx", reaction_id=rid, format="rxn", output=f"{rid}.rxn")
        back = mcp.ok("reaction_import", document_id="rx", expected_revision=rev, request_id=f"b{rid}", path=f"{rid}.rxn")
        rev = back["revision"]
        again = mcp.ok("reaction_convert", document_id="rx", reaction_id=back["reaction_ids"][0], format="smiles")
        assert smi["loss"] == [] and again["text"] == smi["text"], (smi, again)
    r, a, p = mcp.ok("reaction_convert", document_id="rx", reaction_id=ester, format="smiles")["text"].split(">")
    assert r.split(".") == [canon("C[C@H](N)C(=O)O"), "CO"] and a == "[H+]" and p.split(".") == [canon("C[C@H](N)C(=O)OC"), "O"]
    # Vector scheme at the preset bond length, conditions as embedded text, nothing clipped.
    for sid in ("acs_1996", "nature"):
        L = mcp.ok("style_get", style_id=sid)["bond"]["length"]
        mcp.ok("render_export", document_id="rx", reaction_id=suzuki, style_id=sid, output=f"suzuki_{sid}.pdf")
        pdf = (workspace / f"suzuki_{sid}.pdf").read_bytes()
        geo = measure(pdf)
        bonds = [l for l, _ in geo["segments"] if abs(l - L) <= tol(L)]
        shaft = max(l for l, _ in geo["segments"])
        assert len(bonds) >= 12 and shaft >= 2.6 * L - 0.01 and geo["images"] == 0 and b"/FontFile2" in pdf
        assert clipped(geo) == []
        keep(workspace / f"suzuki_{sid}.pdf", f"reaction_suzuki_{sid}.pdf")
    upd = mcp.ok("reaction_update", document_id="rx", reaction_id=ester, expected_revision=rev, request_id="u",
                 conditions={"above": [], "below": ["MeOH, reflux"]})
    assert upd["conditions"]["below"] == ["MeOH, reflux"]
    mcp.ok("render_export", document_id="rx", reaction_id=ester, output="ester.png")
    assert png_ppi((workspace / "ester.png").read_bytes()) == 600
    keep(workspace / "ester.png", "reaction_ester_agents_acs_1996.png")
    mcp.ok("render_export", document_id="rx", reaction_id=suzuki, output="suzuki.svg")
    assert "PPh<tspan font-size='7.00' baseline-shift='-1.500'>3</tspan>)" in (workspace / "suzuki.svg").read_text(encoding="utf-8")
    keep(workspace / "suzuki.svg", "reaction_suzuki_acs_1996.svg")
    print(f"\n[S3-rxn] RXN + reaction SMILES round trips (stereo kept); schemes at the preset bond length, "
          f"arrow {shaft:.1f} pt, conditions as embedded text")


@pytest.mark.parametrize("smiles", ["C[C@H](N)C(=O)O", "F/C=C/Cl", "O[C@@H]1CC[C@H](O)CC1", "[13CH3]C(=O)O"])
def test_inchi_round_trip(mcp, workspace, smiles):
    rev = new_doc(mcp, "ic")
    mol = mcp.ok("molecule_import", document_id="ic", expected_revision=rev, request_id="i", format="smiles",
                 data=smiles)["molecule_ids"][0]
    inchi = mcp.ok("molecule_convert", document_id="ic", molecule_id=mol, format="inchi", output="x.inchi")
    key = mcp.ok("molecule_convert", document_id="ic", molecule_id=mol, format="inchikey")
    assert inchi["loss"] == [] and key["text"] == Chem.MolToInchiKey(Chem.MolFromSmiles(smiles))
    back = mcp.ok("molecule_import", document_id="ic", expected_revision=rev + 1, request_id="b", path="x.inchi")
    assert mcp.ok("molecule_validate", document_id="ic", molecule_id=back["molecule_ids"][0])["smiles"] == canon(smiles)


def sar_sdf():
    """Naphthalene series with IC50 values; record 2 is 3D (its conformer must survive alignment)."""
    out = ""
    for i, (smi, ic50) in enumerate([("c1ccc2ccccc2c1C(=O)N", "12"), ("C[C@H](O)c1ccc2ccccc2c1", "340"),
                                     ("Clc1ccc2ccccc2c1CC", "5.1"), ("COc1ccc2cc(ccc2c1)[C@@H](C)C(=O)O", "88")]):
        m = Chem.MolFromSmiles(smi)
        if i == 1:
            m = Chem.AddHs(m)
            AllChem.EmbedMolecule(m, randomSeed=5)
            m = Chem.RemoveHs(m)
        else:
            AllChem.Compute2DCoords(m)
        block = Chem.MolToMolBlock(m)
        out += sdf_record(f"NAP-{i + 1}", block, [("IC50", f"{ic50} nM")])
    return out


def test_mcs_align_and_sar_grid(mcp, workspace):
    (workspace / "sar.sdf").write_text(sar_sdf())
    rev = new_doc(mcp, "sar")
    ids = mcp.ok("molecule_import", document_id="sar", expected_revision=rev, request_id="i", path="sar.sdf")["molecule_ids"]
    before = {i: mcp.ok("molecule_inspect", document_id="sar", molecule_id=i)["molecule"] for i in ids}
    smiles = {i: mcp.ok("molecule_validate", document_id="sar", molecule_id=i)["smiles"] for i in ids}
    dry = mcp.ok("molecule_align", document_id="sar", expected_revision=rev + 1, request_id="a0", molecule_ids=ids, dry_run=True)
    assert dry["dry_run"] and dry["revision"] == rev + 1
    out = mcp.ok("molecule_align", document_id="sar", expected_revision=rev + 1, request_id="a", molecule_ids=ids)
    assert out["revision"] == rev + 2 and out["reference_id"] == ids[0]
    for r in out["results"]:
        after = mcp.ok("molecule_inspect", document_id="sar", molecule_id=r["molecule_id"])["molecule"]
        prev = before[r["molecule_id"]]
        assert r["matched"] and r["core_atoms"] >= 10 and r["core_rmsd_bond_lengths"] < 0.01
        assert after["graph_revision"] == prev["graph_revision"] and after["conformers_3d"] == prev["conformers_3d"]
        assert mcp.ok("molecule_validate", document_id="sar", molecule_id=r["molecule_id"])["smiles"] == smiles[r["molecule_id"]]
        # A sound layout: every bond the same length (a wrong core mapping draws stretched, crossing bonds).
        m = Chem.MolFromMolBlock(mcp.ok("molecule_convert", document_id="sar", molecule_id=r["molecule_id"], format="mol")["text"])
        p = m.GetConformer().GetPositions()
        ls = [math.dist(p[b.GetBeginAtomIdx()], p[b.GetEndAtomIdx()]) for b in m.GetBonds()]
        assert max(ls) / min(ls) < 1.02, (r, min(ls), max(ls))
    assert before[ids[1]]["conformers_3d"][0]["valid"] is True
    # Captioned SAR grid: number (bold), name, IC50; PDF / PNG through MCP; the CLI gives the same bytes.
    for ext in ("pdf", "png", "svg"):
        mcp.ok("batch_render", document_id="sar", output=f"sar.{ext}", columns=2, label_index=True, label_name=True,
               label_properties=["IC50"])
    code, _, _ = cli(workspace, "render", "sar.chemproj", "-o", "sar_cli.pdf", "--columns", "2", "--label-index",
                     "--label-name", "--label-property", "IC50")
    assert code == 0 and (workspace / "sar_cli.pdf").read_bytes() == (workspace / "sar.pdf").read_bytes()
    svg = (workspace / "sar.svg").read_text(encoding="utf-8")
    assert svg.count(">NAP-") == 4 and "IC50: 340 nM" in svg and svg.count("font-weight='bold'") == 4
    geo = measure((workspace / "sar.pdf").read_bytes())
    assert clipped(geo) == [] and geo["images"] == 0
    assert png_ppi((workspace / "sar.png").read_bytes()) == 600
    for ext in ("pdf", "png"):
        keep(workspace / f"sar.{ext}", f"sar_grid_aligned.{ext}")
    print(f"\n[S3-sar] MCS core {out['core_smarts'][:40]}...; RMSD {[r['core_rmsd_bond_lengths'] for r in out['results']]} "
          "bond lengths; stereo, graph_revision and the 3D conformer unchanged; captioned grid CLI == MCP")


def test_standardize_explicit_preview_and_undo(mcp, workspace):
    (workspace / "s.sdf").write_text(sdf_record("salt3d", molblock3d("C[C@H](N)C(=O)[O-].[Na+]"), []))
    rev = new_doc(mcp, "std")
    imp = mcp.ok("molecule_import", document_id="std", expected_revision=rev, request_id="i", path="s.sdf")
    salt = imp["molecule_ids"][0]
    taut = mcp.ok("molecule_import", document_id="std", expected_revision=imp["revision"], request_id="j", format="smiles",
                  data="Oc1ccccn1")
    ids, rev = [salt, taut["molecule_ids"][0]], taut["revision"]
    # Import changed nothing: the salt and the hydroxypyridine are stored as given.
    assert mcp.ok("molecule_validate", document_id="std", molecule_id=salt)["smiles"] == canon("C[C@H](N)C(=O)[O-].[Na+]")
    original = {i: mcp.ok("molecule_inspect", document_id="std", molecule_id=i)["molecule"] for i in ids}
    ops = ["largest_fragment", "neutralize", "canonical_tautomer"]
    preview = mcp.ok("molecule_standardize", document_id="std", expected_revision=rev, request_id="p", molecule_ids=ids,
                     operations=ops, dry_run=True)
    assert preview["dry_run"] and [r["after"] for r in preview["results"]] == ["C[C@H](N)C(=O)O", "O=c1cccc[nH]1"]
    assert mcp.ok("document_inspect", document_id="std")["revision"] == rev  # nothing written
    done = mcp.ok("molecule_standardize", document_id="std", expected_revision=rev, request_id="s", molecule_ids=ids, operations=ops)
    rev = done["revision"]
    m = mcp.ok("molecule_inspect", document_id="std", molecule_id=salt)["molecule"]
    assert m["graph_revision"] == 2 and m["conformers_3d"][0]["valid"] is False
    assert mcp.ok("molecule_validate", document_id="std", molecule_id=salt)["smiles"] == "C[C@H](N)C(=O)O"
    undo = mcp.ok("molecule_standardize", document_id="std", expected_revision=rev, request_id="u", molecule_ids=ids, undo=True)
    for i in ids:
        restored = mcp.ok("molecule_inspect", document_id="std", molecule_id=i)["molecule"]
        assert restored["ket"] == original[i]["ket"] and restored["graph_revision"] == original[i]["graph_revision"]
        assert restored["conformers_3d"] == original[i]["conformers_3d"]
    err, payload = mcp.call("molecule_standardize", document_id="std", expected_revision=undo["revision"], request_id="u2",
                            molecule_ids=[salt], undo=True)
    assert err and payload["code"] == "NOT_FOUND"
    # A molecule edited after its standardization is never silently reverted.
    s2 = mcp.ok("molecule_standardize", document_id="std", expected_revision=undo["revision"], request_id="s2",
                molecule_ids=[salt], operations=["largest_fragment"])
    mcp.ok("molecule_clean_2d", document_id="std", molecule_id=salt, expected_revision=s2["revision"], request_id="c")
    err, payload = mcp.call("molecule_standardize", document_id="std", expected_revision=s2["revision"] + 1, request_id="u3",
                            molecule_ids=[salt], undo=True)
    assert err and payload["code"] == "INVALID_ARGUMENT" and "edited" in payload["message"]
    err, payload = mcp.call("molecule_standardize", document_id="std", expected_revision=s2["revision"] + 1, request_id="x",
                            molecule_ids=[salt])
    assert err and payload["code"] == "INVALID_ARGUMENT"  # no operation named: nothing implicit
    print("\n[S3-std] dry_run preview wrote nothing; desalt + neutralize + tautomer applied in one revision; undo restored "
          "KET, graph_revision and 3D validity exactly; edited molecules are not reverted")


def molblock3d(smiles):
    m = Chem.AddHs(Chem.MolFromSmiles(smiles))
    AllChem.EmbedMolecule(m, randomSeed=3)
    return Chem.MolToMolBlock(Chem.RemoveHs(m))


FLASK = "chemistry/OpenClipart/round-bottomed-flask-1-100ml.svg"


def build_page(mcp, doc_id, rev):
    imp = mcp.ok("molecule_import", document_id=doc_id, expected_revision=rev, request_id="m", format="smiles",
                 data="CC(=O)Oc1ccccc1C(=O)O aspirin")
    rx = mcp.ok("reaction_import", document_id=doc_id, expected_revision=imp["revision"], request_id="r", format="smiles",
                data="CC(=O)OC(C)=O.Oc1ccccc1C(=O)O>>CC(=O)Oc1ccccc1C(=O)O.CC(=O)O", conditions={"above": ["H2SO4 (cat.)"],
                                                                                              "below": ["85 °C, 3 h"]})
    page = mcp.ok("canvas_create", document_id=doc_id, expected_revision=rx["revision"], request_id="p", page_id="fig1")
    objects = [
        {"id": "title", "type": "text", "text": "Figure 1. Synthesis of aspirin", "bold": True, "size_pt": 9,
         "transform": {"x_pt": 10, "y_pt": 10}},
        {"id": "scheme", "type": "reaction", "reaction_id": rx["reaction_ids"][0], "transform": {"x_pt": 10, "y_pt": 30}},
        {"id": "flask", "type": "icon", "icon": FLASK, "width_pt": 40, "transform": {"x_pt": 10, "y_pt": 170}},
        {"id": "arrow", "type": "arrow", "length_pt": 60, "kind": "retrosynthesis", "transform": {"x_pt": 70, "y_pt": 190}},
        {"id": "product", "type": "molecule", "molecule_id": imp["molecule_ids"][0], "transform": {"x_pt": 150, "y_pt": 150}},
        {"id": "note", "type": "text", "text": "isolated yield 85 %\nm.p. 135 °C", "transform": {"x_pt": 150, "y_pt": 245}},
    ]
    out = mcp.ok("canvas_patch", document_id=doc_id, page_id="fig1", expected_revision=page["revision"], request_id="o",
                 ops=[{"op": "add", "object": o} for o in objects])
    return out, imp["molecule_ids"][0]


def test_canvas_page_vector_export_cli_equals_mcp(mcp, workspace):
    rev = new_doc(mcp, "fig")
    out, _ = build_page(mcp, "fig", rev)
    assert out["added"] == ["title", "scheme", "flask", "arrow", "product", "note"]
    info = mcp.ok("canvas_inspect", document_id="fig", page_id="fig1")
    assert info["overlaps"] == [] and info["outside"] == [], info
    assert info["fit_to_content"] == [True, True] and info["width_pt"] > 200
    for ext in ("svg", "pdf", "png"):
        mcp.ok("canvas_export", document_id="fig", page_id="fig1", output=f"fig.{ext}")
        args = json.dumps({"document_id": "fig", "page_id": "fig1", "output": f"fig_cli.{ext}"})
        code, res, _ = cli(workspace, "call", "canvas_export", args)
        assert code == 0 and (workspace / f"fig_cli.{ext}").read_bytes() == (workspace / f"fig.{ext}").read_bytes(), ext
    pdf = (workspace / "fig.pdf").read_bytes()
    geo = measure(pdf)
    L = mcp.ok("style_get", style_id="acs_1996")["bond"]["length"]
    assert geo["images"] == 0 and clipped(geo) == [] and b"/FontFile2" in pdf
    assert len([l for l, _ in geo["segments"] if abs(l - L) <= tol(L)]) >= 20  # molecules keep 14.4 pt bonds on the page
    assert abs(geo["media_box"][2] - info["width_pt"]) < 0.01
    assert png_ppi((workspace / "fig.png").read_bytes()) == 600
    for ext in ("pdf", "png", "svg"):
        keep(workspace / f"fig.{ext}", f"canvas_figure.{ext}")

    # A fixed page that is too small is refused, naming the objects that would be clipped.
    r2 = mcp.ok("canvas_patch", document_id="fig", page_id="fig1", expected_revision=out["revision"], request_id="s",
                ops=[{"op": "resize", "width_pt": 120, "height_pt": 120}])
    err, payload = mcp.call("canvas_export", document_id="fig", page_id="fig1", output="small.pdf")
    assert err and payload["code"] == "INVALID_ARGUMENT" and "scheme" in payload["details"]["outside"]
    assert not (workspace / "small.pdf").exists()
    # Moving an object onto another is reported; icon paths cannot leave the bundled icon folder.
    r3 = mcp.ok("canvas_patch", document_id="fig", page_id="fig1", expected_revision=r2["revision"], request_id="m2",
                ops=[{"op": "resize", "width_pt": None, "height_pt": None},
                     {"op": "update", "object_id": "note", "transform": {"x_pt": 12, "y_pt": 12}}])
    assert ["title", "note"] in mcp.ok("canvas_inspect", document_id="fig", page_id="fig1")["overlaps"]
    for icon in ["../../styles/acs_1996.json", "../../../engine/src/chemstudio_engine/worker.py", "C:/Windows/win.ini", "x/../../a.svg"]:
        err, payload = mcp.call("canvas_patch", document_id="fig", page_id="fig1", expected_revision=r3["revision"],
                                request_id=f"bad{icon}", ops=[{"op": "add", "object": {"type": "icon", "icon": icon, "width_pt": 10}}])
        assert err and payload["code"] == "PATH_NOT_ALLOWED", (icon, payload)
    err, payload = mcp.call("canvas_patch", document_id="fig", page_id="fig1", expected_revision=r3["revision"], request_id="g",
                            ops=[{"op": "add", "object": {"type": "molecule", "molecule_id": "nope"}}])
    assert err and payload["code"] == "NOT_FOUND"
    print(f"\n[S3-canvas] page {info['width_pt']:.1f} x {info['height_pt']:.1f} pt, 6 objects, no overlaps / clipping; "
          "SVG / PDF / PNG identical from MCP and CLI; vector icon, 0 raster images")
