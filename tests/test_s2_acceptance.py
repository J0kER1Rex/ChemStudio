"""S2 acceptance (v0.2 section 11) through `chemstudio.exe` (CLI and MCP stdio):
T01 format round trips, T02 SDF records and error isolation, T03 2D/3D separation,
T04 locking (with test_s0_mcp), T06 vector PDF + 600 ppi PNG, T07 CLI == MCP output,
T09 local security, CLI exit codes, CDX/CDXML loss reports, streaming batch and search.
T05 is test_s0_mcp, T08 test_s1_store, T10/T12 test_s2_package."""
import base64
import json
import os
import struct
import subprocess
import time
import zipfile
import zlib

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from harness import CLI_EXE, McpClient
from pdfgeom import measure

P0_TOOLS = {
    "document_create", "document_open", "document_inspect", "document_save",
    "molecule_import", "molecule_inspect", "molecule_patch", "molecule_validate", "molecule_describe",
    "molecule_clean_2d", "molecule_convert", "batch_convert", "batch_render", "substructure_search",
    "style_list", "style_get", "style_apply", "render_export", "system_health", "system_versions",
}
# R/S, E/Z, ring cis/trans, wedge-only centre, charge + isotope.
T01_CASES = ["C[C@H](N)C(=O)O", "F/C=C/Cl", "O[C@@H]1CC[C@H](O)CC1", "C[C@@](F)(Cl)Br", "[13CH3]C(=O)[O-].[Na+]"]


def canon(smiles):
    return Chem.MolToSmiles(Chem.MolFromSmiles(smiles))


def cli(ws, *args, env=None):
    p = subprocess.run([str(CLI_EXE), "--workspace", str(ws), *args], capture_output=True, text=True, env=env)
    out = json.loads(p.stdout) if p.stdout.strip() else None
    logs = [json.loads(line) for line in p.stderr.splitlines() if line.startswith("{")]
    return p.returncode, out, logs


def new_doc(mcp, doc_id):
    return mcp.ok("document_create", request_id=f"{doc_id}-c", document_id=doc_id)["revision"]


def molblock(smiles, three_d=False):
    mol = Chem.MolFromSmiles(smiles)
    if three_d:
        mol = Chem.AddHs(mol)
        AllChem.EmbedMolecule(mol, randomSeed=11)
        mol = Chem.RemoveHs(mol)
    else:
        AllChem.Compute2DCoords(mol)
    return Chem.MolToMolBlock(mol)


def sdf_record(name, block, props):
    return name + "\n" + block.split("\n", 1)[1] + "".join(f"> <{k}>\n{v}\n\n" for k, v in props) + "$$$$\n"


BROKEN = "broken\n  hand-built\n\n  1  1  0  0  0  0  0  0  0  0999 V2000\n" \
         "    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0\n  1  5  1  0\nM  END\n$$$$\n"


def test_mcp_lists_every_p0_tool(mcp):
    names = {t["name"] for t in mcp.request("tools/list", {})["tools"]}
    assert P0_TOOLS <= names  # S3 tools: test_s3
    health = mcp.ok("system_health")
    versions = mcp.ok("system_versions")
    assert health["status"] == "ok" and health["styles"] == 6 and health["fonts"] == 4
    assert versions["engine"]["rdkit"] == "2026.09.3" and versions["engine"]["indigo"].startswith("1.49.0")
    assert mcp.ok("style_get", style_id="acs_1996")["bond"]["length"] == 14.4
    print(f"\n[S2] {len(names)} MCP tools; engine {versions['engine']['python']} rdkit {versions['engine']['rdkit']} "
          f"indigo {versions['engine']['indigo'][:6]}; worker answered in {health['worker_ms']} ms")


@pytest.mark.parametrize("smiles", T01_CASES)
def test_t01_round_trip_every_format(mcp, workspace, smiles):
    rev = new_doc(mcp, "t01")
    mol_id = mcp.ok("molecule_import", document_id="t01", expected_revision=rev, request_id="i", format="smiles",
                    data=smiles)["molecule_ids"][0]
    rev += 1
    results = {}
    for fmt in ["smiles", "mol", "sdf", "ket", "cdxml", "cdx"]:
        out = mcp.ok("molecule_convert", document_id="t01", molecule_id=mol_id, format=fmt, output=f"rt.{fmt}")
        assert not [l for l in out["loss"] if l["kind"] in ("structure", "stereo")], out["loss"]
        back = mcp.ok("molecule_import", document_id="t01", expected_revision=rev, request_id=f"back-{fmt}",
                      path=f"rt.{fmt}")
        rev = back["revision"]
        smi = mcp.ok("molecule_validate", document_id="t01", molecule_id=back["molecule_ids"][0])["smiles"]
        results[fmt] = smi == canon(smiles)
    assert all(results.values()), results
    print(f"\n[T01] {smiles}: identical canonical isomeric SMILES after smiles/mol/sdf/ket/cdxml/cdx export + re-import")


def test_t01_v3000_when_needed_and_preserve_source(mcp, workspace):
    rev = new_doc(mcp, "big")
    imp = mcp.ok("molecule_import", document_id="big", expected_revision=rev, request_id="i", format="smiles",
                 data="C" * 1000 + "\nCCO")
    long_id, small_id = imp["molecule_ids"]
    assert "V3000" in mcp.ok("molecule_convert", document_id="big", molecule_id=long_id, format="mol")["text"]
    assert "V2000" in mcp.ok("molecule_convert", document_id="big", molecule_id=small_id, format="mol")["text"]
    assert mcp.ok("molecule_convert", document_id="big", molecule_id=small_id, format="smiles",
                  mode="preserve_source")["text"] == "CCO"
    err, payload = mcp.call("molecule_convert", document_id="big", molecule_id=small_id, format="sdf", mode="preserve_source")
    assert err and payload["code"] == "FORMAT_LOSS"


def test_t02_sdf_records_errors_and_properties(mcp, workspace):
    text = (sdf_record("first", molblock("CCO"), [("ID", "A-1"), ("note", "line one\nline two"), ("tag", "x"), ("tag", "y")])
            + BROKEN + sdf_record("third", molblock("c1ccccc1"), [("ID", "C-3")]))
    (workspace / "in.sdf").write_text(text)
    out = mcp.ok("batch_convert", input="in.sdf", output="out.sdf")
    assert out["written"] == 2 and [(f["record"], f["line"]) for f in out["failed"]] == [(1, text[:text.index("broken")].count("\n") + 1)]
    written = (workspace / "out.sdf").read_text()
    assert written.count("$$$$") == 2 and written.startswith("first")
    first = written.split("$$$$")[0]
    assert "> <tag>\nx\n\n> <tag>\ny\n" in first and "> <note>\nline one\nline two\n" in first, first
    # The same through the CLI: partial failure is exit code 1, the failed record goes to stderr.
    code, res, logs = cli(workspace, "convert", "in.sdf", "-o", "out.smi")
    assert code == 1 and res["written"] == 2 and logs[0]["record"] == 1 and logs[0]["level"] == "error"
    assert (workspace / "out.smi").read_text().splitlines() == ["CCO first", "c1ccccc1 third"]
    print(f"\n[T02] 3 records -> 2 written, record 1 failed at line {out['failed'][0]['line']}; repeated and multi-line "
          "properties written back in order; CLI exit 1 with the failure on stderr")


def test_t02_streaming_batch_of_5000_records(mcp, workspace):
    blocks = [molblock(s) for s in ["CCO", "c1ccccc1O", "CC(=O)Nc1ccc(O)cc1", "C1CCNCC1"]]
    with open(workspace / "many.sdf", "w") as f:
        for i in range(5000):
            f.write(sdf_record(f"m{i}", blocks[i % 4], [("n", str(i))]))
    t0 = time.perf_counter()
    out = mcp.ok("batch_convert", input="many.sdf", output="many.smi")
    dt = time.perf_counter() - t0
    lines = (workspace / "many.smi").read_text().splitlines()
    assert out["written"] == 5000 and out["failed"] == [] and len(lines) == 5000 and lines[4999].endswith("m4999")
    found = mcp.ok("substructure_search", input="many.sdf", smarts="C(=O)N")  # the acetanilide records only
    assert found["scanned"] == 5000 and [h["record"] for h in found["hits"]][:3] == [2, 6, 10] and len(found["hits"]) == 1250
    print(f"\n[T02] 5000-record SDF streamed from its path: convert {dt:.1f} s, SMARTS search over 5000 -> 1250 hits")


def test_t03_clean_2d_keeps_3d(mcp, workspace):
    (workspace / "c3d.sdf").write_text(sdf_record("ala3d", molblock("C[C@H](N)C(=O)O", three_d=True), []))
    rev = new_doc(mcp, "t03")
    imp = mcp.ok("molecule_import", document_id="t03", expected_revision=rev, request_id="i", path="c3d.sdf")
    mol_id = imp["molecule_ids"][0]
    before = mcp.ok("molecule_inspect", document_id="t03", molecule_id=mol_id)["molecule"]
    out = mcp.ok("molecule_clean_2d", document_id="t03", molecule_id=mol_id, expected_revision=imp["revision"], request_id="c")
    after = mcp.ok("molecule_inspect", document_id="t03", molecule_id=mol_id)["molecule"]
    assert after["conformers_3d"] == before["conformers_3d"] and after["conformers_3d"][0]["valid"] is True
    assert after["graph_revision"] == before["graph_revision"] == 1
    assert after["ket"] != before["ket"] and out["smiles"] == canon("C[C@H](N)C(=O)O")
    assert all(a["location"][2] == 0 for a in after["ket"]["mol0"]["atoms"])
    print("\n[T03] clean_2d (CoordGen): new 2D coordinates, same stereo SMILES, 3D conformer and graph_revision unchanged")


def test_t06_t07_pdf_png_and_cli_equals_mcp(mcp, workspace):
    rev = new_doc(mcp, "t07")
    ids = mcp.ok("molecule_import", document_id="t07", expected_revision=rev, request_id="i", format="smiles",
                 data="CC(=O)Oc1ccccc1C(=O)O\nc1ccccc1\nCCCCCC\nCn1c(=O)c2c(ncn2C)n(C)c1=O\nC[C@H](N)C(=O)O")["molecule_ids"]
    for ext in ["svg", "pdf", "png"]:
        mcp.ok("render_export", document_id="t07", molecule_id=ids[0], output=f"mcp.{ext}")
    mcp.ok("batch_render", document_id="t07", output="grid_mcp.pdf", columns=3)
    for ext in ["svg", "pdf", "png"]:
        code, _, _ = cli(workspace, "render", "t07.chemproj", "--molecule", ids[0], "-o", f"cli.{ext}")
        assert code == 0 and (workspace / f"cli.{ext}").read_bytes() == (workspace / f"mcp.{ext}").read_bytes(), ext
    code, grid, _ = cli(workspace, "render", "t07.chemproj", "-o", "grid_cli.pdf", "--columns", "3")
    assert code == 0 and (workspace / "grid_cli.pdf").read_bytes() == (workspace / "grid_mcp.pdf").read_bytes()

    # T06: vector grid, every full bond still 14.4 pt, no raster; PNG lossless at 600 ppi.
    geo = measure((workspace / "grid_cli.pdf").read_bytes())
    full = [l for l, _ in geo["segments"] if abs(l - 14.4) <= 0.1]
    assert geo["images"] == 0 and len(full) >= 20 and max(l for l, _ in geo["segments"]) <= 14.5
    png = (workspace / "cli.png").read_bytes()
    w, h, depth, color = struct.unpack(">IIBB", png[16:26])
    meta = mcp.ok("render_export", document_id="t07", molecule_id=ids[0], output="check.svg")
    assert (w, h) == (-(-meta["width_pt"] * 600 // 72), -(-meta["height_pt"] * 600 // 72)) and (depth, color) == (8, 6)
    phys = png.index(b"pHYs")
    assert struct.unpack(">IIB", png[phys + 4:phys + 13]) == (23622, 23622, 1)  # 600 ppi
    print(f"\n[T06/T07] CLI == MCP bytes for svg/pdf/png and a 5-molecule grid; grid {grid['width_pt']:.1f} x "
          f"{grid['height_pt']:.1f} pt, {len(full)} bonds at 14.4 +- 0.1 pt, 0 raster images; PNG {w} x {h} px, "
          "RGBA 8-bit, pHYs 600 ppi")


def test_cdxml_and_cdx_with_loss_report(mcp, workspace):
    rev = new_doc(mcp, "cd")
    mol_id = mcp.ok("molecule_import", document_id="cd", expected_revision=rev, request_id="i", format="smiles",
                    data="C[C@H](N)C(=O)O")["molecule_ids"][0]
    conv = mcp.ok("molecule_convert", document_id="cd", molecule_id=mol_id, format="cdxml")
    assert {l["kind"] for l in conv["loss"]} == {"page_objects"}
    page = conv["text"].replace("</page>", '<t p="10 10"><s>Scheme 1</s></t><arrow id="900"/><graphic id="901"/></page>')
    (workspace / "scheme.cdxml").write_text(page)
    imp = mcp.ok("molecule_import", document_id="cd", expected_revision=rev + 1, request_id="j", path="scheme.cdxml")
    assert sorted(l["detail"] for l in imp["loss"]) == sorted(
        [f"1 CDXML <{t}> object(s) not imported" for t in ("t", "arrow", "graphic")])
    cdx = mcp.ok("molecule_convert", document_id="cd", molecule_id=mol_id, format="cdx")
    (workspace / "x.cdx").write_bytes(base64.b64decode(cdx["base64"]))
    back = mcp.ok("molecule_import", document_id="cd", expected_revision=imp["revision"], request_id="k", path="x.cdx")
    assert mcp.ok("molecule_validate", document_id="cd", molecule_id=back["molecule_ids"][0])["smiles"] == canon("C[C@H](N)C(=O)O")
    print(f"\n[S2] CDXML page objects reported: {[l['detail'] for l in imp['loss']]}; CDX binary round trip keeps stereo")


def test_search_and_document_tools(mcp, workspace):
    rev = new_doc(mcp, "s")
    ids = mcp.ok("molecule_import", document_id="s", expected_revision=rev, request_id="i", format="smiles",
                 data="c1ccccc1O\nCCO\nOc1ccc(O)cc1")["molecule_ids"]
    hits = mcp.ok("substructure_search", document_id="s", smarts="c[OX2H]")
    assert [h["molecule_id"] for h in hits["hits"]] == [ids[0], ids[2]] and len(hits["hits"][1]["matches"]) == 2
    err, payload = mcp.call("substructure_search", document_id="s", smarts="[[[")
    assert err and payload["code"] == "INVALID_ARGUMENT"
    assert mcp.ok("document_save", document_id="s")["saved"] is True
    copy = mcp.ok("document_save", document_id="s", path="s_copy.chemproj")
    assert copy["document_id"] == "s_copy" and mcp.ok("document_open", path="s_copy.chemproj")["molecules"][2]["id"] == ids[2]
    code, doc, _ = cli(workspace, "document", "inspect", "s.chemproj")
    assert code == 0 and doc["revision"] == 2 and len(doc["molecules"]) == 3
    code, found, _ = cli(workspace, "search", "s.chemproj", "--smarts", "[OX2H]")
    assert code == 0 and len(found["hits"]) == 3


def test_cli_exit_codes(workspace, tmp_path):
    (workspace / "a.smi").write_text("CCO\n")
    assert cli(workspace, "convert", "a.smi", "-o", "a.sdf")[0] == 0
    assert cli(workspace, "convert", "a.smi", "-o", "a.sdf")[0] == 2  # FILE_EXISTS
    assert cli(workspace, "convert", "missing.smi", "-o", "b.sdf")[0] == 2  # NOT_FOUND
    assert cli(workspace, "search", "a.smi", "--smarts", "[[[")[0] == 2  # bad SMARTS
    assert cli(workspace, "render", "a.smi", "-o", "x.png", "--dpi", "10")[0] == 2  # dpi range
    assert cli(workspace, "convert", "a.smi")[0] == 2  # clap usage error
    env = dict(os.environ, CHEMSTUDIO_PYTHON=str(tmp_path / "no_python.exe"))
    code, _, logs = cli(workspace, "convert", "a.smi", "-o", "c.sdf", env=env)
    assert code == 3 and logs[-1]["code"] == "WORKER_UNAVAILABLE"  # runtime failure


def test_t09_local_security(mcp, workspace, tmp_path):
    rev = new_doc(mcp, "sec")
    mol = mcp.ok("molecule_import", document_id="sec", expected_revision=rev, request_id="i", format="smiles",
                 data="CCO")["molecule_ids"][0]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.smi").write_text("CCO\n")
    subprocess.run(["cmd", "/C", "mklink", "/J", str(workspace / "link"), str(outside)], check=True, capture_output=True)
    for tool, args in [
        ("render_export", {"document_id": "sec", "molecule_id": mol, "output": "../x.pdf"}),
        ("render_export", {"document_id": "sec", "molecule_id": mol, "output": "link/x.pdf"}),
        ("molecule_import", {"document_id": "sec", "expected_revision": rev + 1, "request_id": "j", "path": "link/secret.smi"}),
        ("batch_convert", {"input": "C:/Windows/win.ini", "output": "w.smi", "from": "smiles"}),
        ("document_open", {"path": "link/../../outside/x.chemproj"}),
    ]:
        err, payload = mcp.call(tool, **args)
        assert err and payload["code"] == "PATH_NOT_ALLOWED", (tool, args, payload)
    assert not (outside / "x.pdf").exists() and not (tmp_path / "x.pdf").exists()

    # XXE: an entity pointing at a local file is refused before any XML parser runs.
    xxe = '<?xml version="1.0"?><!DOCTYPE CDXML [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]>' \
          '<CDXML><page><fragment><n id="1" p="0 0"/></fragment><t><s>&x;</s></t></page></CDXML>'
    (workspace / "xxe.cdxml").write_text(xxe)
    err, payload = mcp.call("molecule_import", document_id="sec", expected_revision=rev + 1, request_id="x", path="xxe.cdxml")
    assert err and payload["code"] == "INVALID_ARGUMENT" and "ENTITY" in payload["message"]

    # Hostile .chemproj archives: path traversal, too many entries, an oversized entry.
    def archive(name, entries):
        with zipfile.ZipFile(workspace / name, "w", zipfile.ZIP_DEFLATED) as z:
            for n, data in entries:
                z.writestr(n, data)
    archive("trav.chemproj", [("document.json", "{}"), ("../../evil.txt", "x")])
    archive("many.chemproj", [("document.json", "{}")] + [(f"assets/{i}", "") for i in range(10_001)])
    with zipfile.ZipFile(workspace / "bomb.chemproj", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("document.json", "{}")
        with z.open("sources/zeros.bin", "w") as f:
            for _ in range(300):
                f.write(bytes(1 << 20))  # 300 MiB of zeros, ~300 KiB compressed
    assert (workspace / "bomb.chemproj").stat().st_size < 2_000_000
    for name in ["trav.chemproj", "many.chemproj", "bomb.chemproj"]:
        err, payload = mcp.call("document_open", path=name)
        assert err and payload["code"] == "INVALID_DOCUMENT", (name, payload)
    assert not (workspace.parent.parent / "evil.txt").exists()
    print("\n[T09] .. / junction / absolute paths -> PATH_NOT_ALLOWED; CDXML <!ENTITY> refused; ZIP traversal, "
          "10001 entries and a 300 MiB bomb (compressed < 2 MB) -> INVALID_DOCUMENT")
