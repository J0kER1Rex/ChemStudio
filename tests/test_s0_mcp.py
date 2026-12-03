"""S0 criteria 2 and 3 through `chemstudio.exe mcp serve` (stdio MCP):
SMILES/SDF -> KET -> RDKit ACS 1996 SVG -> svg2pdf vector PDF with 14.4 pt bonds,
SDF properties and 3D conformer kept apart, and the create/import/inspect/patch/export
chain with REVISION_CONFLICT on a stale expected_revision."""
import json
from pathlib import Path

import pytest
from rdkit import Chem

from pdfgeom import measure

ROOT = Path(__file__).resolve().parents[1]
ACS = json.loads((ROOT / "resources/styles/acs_1996.json").read_text())
BOND, WIDTH = ACS["bond"]["length"], ACS["bond"]["line_width"]
TOL = max(0.02 * BOND, 0.1)  # T05: max(2 %, 0.1 pt)

# Hand-built 3D record (ethanol, heavy atoms) with multi-line and plain properties.
SDF_3D = """ethanol_3d
  hand-built 3D

  3  2  0  0  0  0  0  0  0  0999 V2000
   -1.1500    0.2300    0.0400 C   0  0  0  0  0  0  0  0  0  0  0  0
    0.2100   -0.4100    0.3700 C   0  0  0  0  0  0  0  0  0  0  0  0
    1.1900    0.5600   -0.2200 O   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  1  0
  2  3  1  0
M  END
> <ID>
EtOH-001

> <comment>
first line
second line

$$$$
"""
SDF_3D_COORDS = [[-1.15, 0.23, 0.04], [0.21, -0.41, 0.37], [1.19, 0.56, -0.22]]


def flat(rows):
    return [v for row in rows for v in row]


def new_doc(mcp, doc_id):
    return mcp.ok("document_create", request_id=f"{doc_id}-create", document_id=doc_id)["revision"]


def carbon_carbon_bonds(smiles):
    mol = Chem.MolFromSmiles(smiles)
    return sum(1 for b in mol.GetBonds() if b.GetBeginAtom().GetSymbol() == b.GetEndAtom().GetSymbol() == "C")


def check_pdf(path, min_full_bonds):
    pdf = path.read_bytes()
    geo = measure(pdf)
    lengths = [l for l, _ in geo["segments"]]
    widths = {round(w, 3) for _, w in geo["segments"]}
    full = [l for l in lengths if abs(l - BOND) <= TOL]
    assert geo["images"] == 0, "PDF must not contain raster images"
    assert len(full) >= min_full_bonds, (sorted(lengths), min_full_bonds)
    assert not lengths or max(lengths) <= BOND + TOL
    assert all(abs(w - WIDTH) <= 0.01 for w in widths), widths

    # Nothing clipped: every stroked point (+ half line width) and glyph outline point inside the MediaBox.
    x0, y0, x1, y1 = geo["media_box"]
    assert geo["extent"], "nothing painted"
    margin = min(min(x - hw - x0, x1 - x - hw, y - hw - y0, y1 - y - hw) for x, y, hw in geo["extent"])
    assert margin >= -0.01, f"drawing exceeds MediaBox by {-margin:.3f} pt"
    stats = {"segments": len(lengths), "full_bonds": len(full), "line_widths": sorted(widths),
             "glyph_fills": geo["fills"], "min_margin_pt": round(margin, 3)}
    if full:
        stats.update(bond_min=round(min(full), 3), bond_max=round(max(full), 3))
    return stats


@pytest.mark.parametrize("name,smiles", [
    ("benzene", "c1ccccc1"), ("n_hexane", "CCCCCC"), ("aspirin", "CC(=O)Oc1ccccc1C(=O)O"),
    ("ethanol", "CCO"), ("methane", "C"), ("water", "O"), ("sodium_chloride", "[Na+].[Cl-]"),
])
def test_smiles_to_vector_pdf(mcp, workspace, name, smiles):
    rev = new_doc(mcp, name)
    mol_id = mcp.ok("molecule_import", document_id=name, expected_revision=rev, request_id="imp",
                    format="smiles", data=smiles)["molecule_ids"][0]
    out = mcp.ok("render_export", document_id=name, molecule_id=mol_id, format="pdf", output=f"{name}.pdf")
    stats = check_pdf(workspace / f"{name}.pdf", carbon_carbon_bonds(smiles))
    print(f"\n[S0-2] {name}: page {out['width_pt']} x {out['height_pt']} pt, {stats}")


def test_sdf_properties_and_3d_survive(mcp, workspace):
    (workspace / "in").mkdir()
    (workspace / "in/ethanol_3d.sdf").write_text(SDF_3D, encoding="utf-8")
    rev = new_doc(mcp, "sdf")
    imp = mcp.ok("molecule_import", document_id="sdf", expected_revision=rev, request_id="imp",
                 format="sdf", path="in/ethanol_3d.sdf")
    assert imp["errors"] == []
    mol_id = imp["molecule_ids"][0]
    mol = mcp.ok("molecule_inspect", document_id="sdf", molecule_id=mol_id)["molecule"]
    assert mol["properties"] == [{"name": "ID", "value": "EtOH-001"}, {"name": "comment", "value": "first line\nsecond line"}]
    (conf,) = mol["conformers_3d"]
    assert conf["valid"] is True and flat(conf["coords"]) == pytest.approx(flat(SDF_3D_COORDS), abs=1e-4)
    assert all(a["location"][2] == 0 for a in mol["ket"]["mol0"]["atoms"]), "KET carries 2D only"
    assert mol["source"]["raw"].startswith("ethanol_3d")

    mcp.ok("render_export", document_id="sdf", molecule_id=mol_id, format="pdf", output="ethanol.pdf")
    stats = check_pdf(workspace / "ethanol.pdf", 1)
    mcp.ok("render_export", document_id="sdf", molecule_id=mol_id, format="svg", output="ethanol.svg")
    assert (workspace / "ethanol.svg").read_text().lstrip().startswith("<?xml")

    # Topology edit: conformer marked stale but kept, properties untouched.
    mcp.ok("molecule_patch", document_id="sdf", molecule_id=mol_id, expected_revision=imp["revision"],
           request_id="p1", ops=[{"op": "set_atom", "index": 2, "set": {"label": "N"}}])
    mol = mcp.ok("molecule_inspect", document_id="sdf", molecule_id=mol_id)["molecule"]
    assert mol["conformers_3d"][0]["valid"] is False
    assert flat(mol["conformers_3d"][0]["coords"]) == pytest.approx(flat(SDF_3D_COORDS), abs=1e-4)
    assert mol["properties"][0] == {"name": "ID", "value": "EtOH-001"}
    print(f"\n[S0-2] sdf ethanol: {stats}; properties + 3D kept, conformer stale after patch")


def test_mcp_chain_with_revision_conflict(mcp, workspace):
    tools = {t["name"] for t in mcp.request("tools/list", {})["tools"]}
    assert {"document_create", "molecule_import", "molecule_inspect", "molecule_patch", "render_export"} <= tools

    r1 = new_doc(mcp, "chain")
    replay = mcp.ok("document_create", request_id="chain-create", document_id="chain")
    assert replay["replayed"] is True and replay["revision"] == r1
    err, payload = mcp.call("document_create", request_id="other-create", document_id="chain")
    assert err and payload["code"] == "FILE_EXISTS"

    # Without document_id the id derives from request_id: a retry is replayed, not a second document.
    first = mcp.ok("document_create", request_id="auto-1")
    retry = mcp.ok("document_create", request_id="auto-1")
    other = mcp.ok("document_create", request_id="auto-2")
    assert retry["replayed"] is True and retry["document_id"] == first["document_id"]
    assert other["document_id"] != first["document_id"] and "replayed" not in other
    assert len(list(workspace.glob("doc_*.chemproj"))) == 2
    imp = mcp.ok("molecule_import", document_id="chain", expected_revision=r1, request_id="imp-1",
                 format="smiles", data="CCO")
    mol_id, r2 = imp["molecule_ids"][0], imp["revision"]
    ins = mcp.ok("molecule_inspect", document_id="chain", molecule_id=mol_id)
    assert ins["revision"] == r2 == r1 + 1
    atoms = ins["molecule"]["ket"]["mol0"]["atoms"]
    o_index = next(i for i, a in enumerate(atoms) if a["label"] == "O")

    # Malformed add_bond: structured INVALID_STRUCTURE, server keeps serving, nothing committed.
    for bad in ({"type": 1}, {"type": 1, "atoms": [0, -1, 1]}, {"type": 1, "atoms": [0, -1]}):
        err, payload = mcp.call("molecule_patch", document_id="chain", molecule_id=mol_id, expected_revision=r2,
                                request_id=f"bad-{bad}", ops=[{"op": "add_bond", "bond": bad}])
        assert err and payload["code"] == "INVALID_STRUCTURE", payload
    assert mcp.ok("molecule_inspect", document_id="chain", molecule_id=mol_id)["revision"] == r2

    patch = dict(document_id="chain", molecule_id=mol_id,
                 ops=[{"op": "set_atom", "index": o_index, "set": {"label": "N"}}])
    ok = mcp.ok("molecule_patch", expected_revision=r2, request_id="patch-1", **patch)
    assert ok["revision"] == r2 + 1 and ok["smiles"] == "CCN"

    # Same request_id again: replayed, not applied twice.
    again = mcp.ok("molecule_patch", expected_revision=r2, request_id="patch-1", **patch)
    assert again["replayed"] is True and again["revision"] == ok["revision"]

    # Stale revision with a new request_id: rejected, document unchanged.
    err, payload = mcp.call("molecule_patch", expected_revision=r2, request_id="patch-2",
                            **{**patch, "ops": [{"op": "set_atom", "index": o_index, "set": {"label": "S"}}]})
    assert err and payload["code"] == "REVISION_CONFLICT"
    assert payload["details"]["current_revision"] == ok["revision"]

    # Invalid chemistry is rejected without a partial commit.
    err, payload = mcp.call("molecule_patch", expected_revision=ok["revision"], request_id="patch-3",
                            document_id="chain", molecule_id=mol_id,
                            ops=[{"op": "set_atom", "index": 0, "set": {"label": "N"}},
                                 {"op": "set_atom", "index": 0, "set": {"charge": 0, "explicitValence": 6}}])
    assert err and payload["code"] == "INVALID_STRUCTURE"
    after = mcp.ok("molecule_inspect", document_id="chain", molecule_id=mol_id)
    assert after["revision"] == ok["revision"] and after["molecule"]["ket"]["mol0"]["atoms"][0]["label"] == "C"

    out = mcp.ok("render_export", document_id="chain", molecule_id=mol_id, format="pdf", output="chain.pdf")
    assert (workspace / "chain.pdf").read_bytes().startswith(b"%PDF")
    assert out["revision"] == ok["revision"]

    # Workspace boundary and overwrite protection.
    err, payload = mcp.call("render_export", document_id="chain", molecule_id=mol_id, format="pdf", output="chain.pdf")
    assert err and payload["code"] == "FILE_EXISTS"
    err, payload = mcp.call("render_export", document_id="chain", molecule_id=mol_id, format="pdf", output="../escape.pdf")
    assert err and payload["code"] == "PATH_NOT_ALLOWED"
    assert not (workspace.parent / "escape.pdf").exists()
    print(f"\n[S0-3] chain revisions {r1}->{r2}->{ok['revision']}; stale patch -> REVISION_CONFLICT; "
          f"render_export {out['bytes']} bytes")

