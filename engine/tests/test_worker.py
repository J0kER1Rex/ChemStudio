import json
import math
import re
from pathlib import Path

import pytest

from chemstudio_engine import worker

SDF_3D = """water3d
  hand-built

  3  2  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.1173 O   0  0  0  0  0  0  0  0  0  0  0  0
    0.0000    0.7572   -0.4692 H   0  0  0  0  0  0  0  0  0  0  0  0
    0.0000   -0.7572   -0.4692 H   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  1  0
  1  3  1  0
M  END
> <name>
water

> <note>
line one
line two

> <note>
second note

$$$$
broken
  hand-built

  1  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
  1  5  1  0
M  END
$$$$
ethane
  hand-built

  2  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
    1.5000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  1  0
M  END
> <name>
ethane

$$$$
"""


def test_smiles_import_gives_ket_without_conformer():
    out = worker.molecule_import("smiles", data="CCO\n\nc1ccccc1")
    assert [r["index"] for r in out["records"]] == [0, 2]
    rec = out["records"][0]
    assert rec["conformer_3d"] is None
    assert len(rec["ket"]["mol0"]["atoms"]) == 3


def test_sdf_keeps_properties_and_3d_apart():
    out = worker.molecule_import("sdf", data=SDF_3D)
    rec = out["records"][0]
    assert rec["name"] == "water3d"
    assert rec["properties"] == [{"name": "name", "value": "water"}, {"name": "note", "value": "line one\nline two"},
                                 {"name": "note", "value": "second note"}]
    assert rec["conformer_3d"][0] == pytest.approx([0.0, 0.0, 0.1173], abs=1e-4)
    assert all(a["location"][2] == 0 for a in rec["ket"]["mol0"]["atoms"])  # KET is 2D
    assert "V2000" in rec["source"]["raw"]


def test_sdf_bad_record_isolated_with_line_number():
    out = worker.molecule_import("sdf", data=SDF_3D)
    assert [r["name"] for r in out["records"]] == ["water3d", "ethane"]
    assert [r["index"] for r in out["records"]] == [0, 2]
    assert [r["source"]["line"] for r in out["records"]] == [1, 30]
    (err,) = out["errors"]
    assert (err["record"], err["line"]) == (1, 22)
    assert out["records"][1]["properties"] == [{"name": "name", "value": "ethane"}]


def test_invalid_structure_is_reported():
    ket = worker.molecule_import("smiles", data="C")["records"][0]["ket"]
    ket["mol0"]["atoms"][0]["charge"] = 0
    ket["mol0"]["atoms"][0]["explicitValence"] = 5
    out = worker.molecule_validate(ket)
    assert out["valid"] is False and out["problems"][0]["type"] == "AtomValenceException"
    assert out["problems"][0]["atoms"] == [0]
    with pytest.raises(worker.EngineError) as e:
        worker.molecule_describe(ket)
    assert e.value.code == "INVALID_STRUCTURE"


def test_describe_aspirin():
    ket = worker.molecule_import("smiles", data="CC(=O)Oc1ccccc1C(=O)O")["records"][0]["ket"]
    d = worker.molecule_describe(ket)
    assert d["formula"] == "C9H8O4" and d["hbd"] == 1 and d["hba"] == 3
    assert d["mw"] == pytest.approx(180.159, abs=1e-3) and d["exact_mass"] == pytest.approx(180.042259, abs=1e-6)
    assert d["tpsa"] == pytest.approx(63.6, abs=0.01) and d["logp"] == pytest.approx(1.3101, abs=1e-3)
    assert worker.molecule_validate(ket)["valid"] is True


def test_render_bond_length_matches_preset():
    style = json.loads((Path(__file__).resolve().parents[2] / "resources/styles/acs_1996.json").read_text())
    ket = worker.molecule_import("smiles", data="CCCCCC")["records"][0]["ket"]
    svg = worker.render_svg(ket, style)["svg"]
    segs = re.findall(r"class='bond-\d+[^']*' d='M ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+)'", svg)
    lengths = [math.dist((float(a), float(b)), (float(c), float(d))) / worker.K for a, b, c, d in segs]
    assert len(lengths) == 5 and all(abs(x - 14.4) <= 0.02 for x in lengths)


def test_render_has_no_abs_labels_but_keeps_and_groups():
    style = json.loads((Path(__file__).resolve().parents[2] / "resources/styles/acs_1996.json").read_text())
    ket = worker.molecule_import("smiles", data="C[C@H](N)C(=O)O")["records"][0]["ket"]
    assert "class='stereo" not in worker.render_svg(ket, style)["svg"]  # no "abs" label
    ket["mol0"]["atoms"][1]["stereoLabel"] = "&1"  # an AND (racemic) group, as Ketcher stores it
    assert "class='stereo" in worker.render_svg(ket, style)["svg"]


def test_path_points_spaces_commas_relative_hv():
    pts = worker.path_points("M 576.7 593.2\nQ 576.7 604.0, 572.6 612.1 L 1,2 3,4 h 5 v -6 Z m 1 1 l 2 0")
    assert pts == [(576.7, 593.2), (576.7, 604.0), (572.6, 612.1), (1.0, 2.0), (3.0, 4.0),
                   (8.0, 4.0), (8.0, -2.0), (577.7, 594.2), (579.7, 594.2)]


@pytest.mark.parametrize("smiles", ["C", "O", "[Na+].[Cl-]"])
def test_zero_bond_molecules_render(smiles):
    style = json.loads((Path(__file__).resolve().parents[2] / "resources/styles/acs_1996.json").read_text())
    ket = worker.molecule_import("smiles", data=smiles)["records"][0]["ket"]
    out = worker.render_svg(ket, style)
    assert out["width_pt"] > 0 and out["height_pt"] > 0


def test_cdxml_external_dtd_removed_entities_refused(tmp_path):
    ket = worker.molecule_import("smiles", data="CCO")["records"][0]["ket"]
    cdxml = worker.molecule_convert(ket, "cdxml")["text"]
    assert '<!DOCTYPE CDXML SYSTEM "http://www.cambridgesoft.com/xml/cdxml.dtd">' in cdxml  # what ChemDraw writes too
    hostile = cdxml.replace("http://www.cambridgesoft.com/xml/cdxml.dtd", "http://127.0.0.1:1/evil.dtd")
    rec = worker.molecule_import("cdxml", data=hostile)["records"][0]
    assert "DOCTYPE" not in rec["source"]["raw"] and len(rec["ket"]["mol0"]["atoms"]) == 3
    for bad in ['<!DOCTYPE CDXML [<!ELEMENT CDXML ANY>]><CDXML/>', '<!DOCTYPE x [<!ENTITY a "b">]><CDXML/>']:
        with pytest.raises(worker.EngineError):
            worker.molecule_import("cdxml", data=bad)
    # batch_convert reports the page objects the input loses, not only the output format's limits.
    src = tmp_path / "page.cdxml"
    src.write_text(cdxml.replace("</page>", '<t p="1 1"><s>x</s></t><arrow id="9"/><graphic id="8"/></page>'))
    out = worker.batch_convert(str(src), str(tmp_path / "page.sdf"), "cdxml", "sdf")
    assert sorted(l["detail"] for l in out["loss"]) == sorted(
        f"1 CDXML <{tag}> object(s) not imported" for tag in ("t", "arrow", "graphic"))


STYLES = Path(__file__).resolve().parents[2] / "resources/styles"


def _smiles(ket):
    return worker.molecule_validate(ket)["smiles"]


def _bond_lengths(ket):
    """(shortest, longest) bond of a KET molecule; a sane 2D layout has them equal."""
    mol = worker.indigo.loadMolecule(json.dumps(ket))
    ls = [math.dist(b.source().xyz()[:2], b.destination().xyz()[:2]) for b in mol.iterateBonds()]
    return min(ls), max(ls)


@pytest.mark.parametrize("style_id", ["acs_1996", "nature", "rsc", "wiley_angewandte", "thieme_synthesis", "presentation_16x9"])
def test_wedges_follow_the_preset(style_id):
    style = json.loads((STYLES / f"{style_id}.json").read_text())
    b = style["bond"]
    for smiles in ["C[C@H](N)C(=O)O", "C[C@@H](N)C(=O)O"]:  # RDKit draws one hashed, one solid
        svg = worker.render_svg(worker.molecule_import("smiles", data=smiles)["records"][0]["ket"], style)["svg"]
        widths = {float(w) for w in re.findall(r"stroke-width:([\d.]+)px", svg)}
        assert widths == {round(b["line_width"] * worker.K, 1)}, widths  # hashes as thick as bonds
        solid = re.findall(r"d='M ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+) Z' style='fill:#", svg)
        hashed = re.findall(r"d='((?:M [\d.]+,[\d.]+ L [\d.]+,[\d.]+ ?){3,})'", svg)
        if solid:
            x = [float(v) for v in solid[0]]
            assert abs(math.dist(x[2:4], x[4:6]) / worker.K - b["bold_width"]) <= 0.02
        else:
            segs = [[float(v) for v in s] for s in re.findall(r"M ([\d.]+),([\d.]+) L ([\d.]+),([\d.]+)", hashed[0])]
            mids = [((s[0] + s[2]) / 2, (s[1] + s[3]) / 2) for s in segs]
            gaps = [math.dist(p, q) / worker.K for p, q in zip(mids, mids[1:])]
            assert all(abs(g - b["hash_spacing"]) <= 0.02 for g in gaps) and abs(math.dist(segs[0][:2], segs[0][2:]) / worker.K - b["bold_width"]) <= 0.02


def test_inchi_round_trip_and_key():
    for smiles in ["C[C@H](N)C(=O)O", "F/C=C/Cl", "O[C@@H]1CC[C@H](O)CC1"]:
        ket = worker.molecule_import("smiles", data=smiles)["records"][0]["ket"]
        inchi = worker.molecule_convert(ket, "inchi")
        assert inchi["text"].startswith("InChI=1S/") and inchi["loss"] == []
        back = worker.molecule_import("inchi", data=inchi["text"] + " name")["records"][0]
        assert _smiles(back["ket"]) == _smiles(ket) and back["name"] == "name"
        key = worker.molecule_convert(ket, "inchikey")
        assert re.fullmatch(r"[A-Z]{14}-[A-Z]{10}-[A-Z]", key["text"]) and key["loss"][0]["kind"] == "one_way"
    assert worker.molecule_import("inchi", data="InChI=1S/nonsense")["errors"]


def test_reaction_smiles_and_rxn_round_trip():
    rsmi = "CC(=O)O.OCC>[H+]>CC(=O)OCC.O esterification"
    rec = worker.reaction_import("smiles", data=rsmi)["records"][0]
    assert [len(rec[s]) for s in worker.REACTION_SIDES] == [2, 1, 2] and rec["name"] == "esterification"
    out = worker.reaction_convert(rec, "smiles")
    assert out["text"] == "CC(=O)O.CCO>[H+]>CCOC(C)=O.O" and out["loss"] == []
    rxn = worker.reaction_convert(dict(rec, name="esterification"), "rxn")
    assert rxn["text"].startswith("$RXN") and rxn["loss"] == []
    back = worker.reaction_import("rxn", data=rxn["text"])["records"][0]
    assert worker.reaction_convert(back, "smiles")["text"] == out["text"] and back["name"] == "esterification"
    stereo = worker.reaction_import("smiles", data="C[C@H](N)C(=O)O>>C[C@H](N)C(=O)OC")["records"][0]
    assert worker.reaction_convert(stereo, "smiles")["text"] == "C[C@H](N)C(=O)O>>COC(=O)[C@H](C)N"
    mapped = worker.reaction_import("smiles", data="[CH3:1][OH:2]>>[CH3:1][Cl:2]")
    assert mapped["loss"][0]["kind"] == "atom_mapping"


def test_align_places_the_common_core_and_keeps_stereo():
    kets = [worker.molecule_import("smiles", data=s)["records"][0]["ket"]
            for s in ["c1ccc2ccccc2c1C(=O)N", "C[C@H](O)c1ccc2ccccc2c1", "Clc1ccc2ccccc2c1CC"]]
    perimeter = "[#6]1:[#6]:[#6]:[#6]:[#6]:[#6]:[#6]:[#6]:[#6]:[#6]:1-[#6]"  # naphthalene rim without the fusion bond
    for core in (None, perimeter):
        out = worker.molecule_align(kets[0], kets[1:], core_smarts=core)
        # The 2-substituted one cannot take a 1-substituted rim mapping (it would draw crossing bonds).
        assert out["reference_core_atoms"] == (10 if core is None else 11)
        for before, r in zip(kets[1:], out["results"]):
            assert _smiles(r["ket"]) == _smiles(before)  # same graph and stereo
            if r["matched"]:
                assert r["core_rmsd"] < 0.01 and _bond_lengths(r["ket"]) == pytest.approx((1.0, 1.0), abs=0.02)
        assert [r["matched"] for r in out["results"]] == ([True, True] if core is None else [False, True])
    miss = worker.molecule_align(kets[0], [worker.molecule_import("smiles", data="CCCC")["records"][0]["ket"]],
                                 core_smarts="c1ccc2ccccc2c1")
    assert miss["results"][0]["matched"] is False


def test_standardize_is_explicit_and_reports_changes():
    ket = worker.molecule_import("smiles", data="C[C@H](N)C(=O)[O-].[Na+]")["records"][0]["ket"]
    out = worker.molecule_standardize(ket, ["largest_fragment", "neutralize", "canonical_tautomer"])
    assert out["changed"] and [c["operation"] for c in out["changes"]] == ["largest_fragment", "neutralize"]
    assert _smiles(out["ket"]) == "C[C@H](N)C(=O)O" and out["formula_before"] == "C3H6NNaO2"
    taut = worker.molecule_import("smiles", data="Oc1ccccn1")["records"][0]["ket"]
    assert _smiles(worker.molecule_standardize(taut, ["canonical_tautomer"])["ket"]) == "O=c1cccc[nH]1"
    same = worker.molecule_standardize(worker.molecule_import("smiles", data="CCO")["records"][0]["ket"], ["neutralize"])
    assert same["changed"] is False and "ket" not in same


def test_rpc_error_shape():
    resp = worker.handle(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "nope"}))
    assert resp["id"] == 7 and resp["error"]["code"] == -32601
