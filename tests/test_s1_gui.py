"""S1 GUI closed loop in the real desktop app (self-test build), driven by its
scripted self-test with this harness acting at checkpoints:

new -> import multi-record SDF -> Ketcher edit -> commit -> undo/redo -> style ->
preview == export -> worker kill -> external commit (no draft: auto reload) ->
external commit with a draft (conflict, no overwrite) -> save draft as copy -> reopen.
"""
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from harness import CLI_EXE, McpClient, kill

ROOT = Path(__file__).resolve().parents[1]
SELFTEST_EXE = os.environ.get("CHEMSTUDIO_SELFTEST_EXE",
                              str(ROOT / "target/selftest/release/chemstudio-desktop.exe"))
# Set CHEMSTUDIO_SHOT_DIR to screenshot the window (WebView2 DevTools on a local port).
SHOT_DIR = os.environ.get("CHEMSTUDIO_SHOT_DIR")
SHOT_PORT = "9335"
BROKEN = """broken
  hand-built

  1  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
  1  5  1  0
M  END
"""


def molblock(smiles, three_d):
    mol = Chem.MolFromSmiles(smiles)
    if three_d:
        mol = Chem.AddHs(mol)
        AllChem.EmbedMolecule(mol, randomSeed=7)
        mol = Chem.RemoveHs(mol)
    else:
        AllChem.Compute2DCoords(mol)
    return Chem.MolToMolBlock(mol)


def build_sdf():
    """benzene (2D), ethyl acetate (3D, repeated + multi-line properties), a broken record, caffeine (2D)."""
    def record(name, block, props):
        body = name + "\n" + block.split("\n", 1)[1]
        return body + "".join(f"> <{k}>\n{v}\n\n" for k, v in props) + "$$$$\n"
    return (record("benzene", molblock("c1ccccc1", False), [("ID", "B-1")])
            + record("ethyl_acetate_3d", molblock("CC(=O)OCC", True),
                     [("ID", "EA-2"), ("note", "first line\nsecond line"), ("tag", "a"), ("tag", "b")])
            + BROKEN + "$$$$\n"
            + record("caffeine", molblock("Cn1c(=O)c2c(ncn2C)n(C)c1=O", False), [("ID", "C-3")]))


def external_commit(workdir, data):
    """Another process (MCP) moves one atom of the first molecule: a new revision."""
    mcp = McpClient(workdir)
    try:
        mol = mcp.ok("molecule_inspect", document_id=data["document_id"], molecule_id=data["molecule_id"])
        loc = mol["molecule"]["ket"]["mol0"]["atoms"][0]["location"]
        out = mcp.ok("molecule_patch", document_id=data["document_id"], molecule_id=data["molecule_id"],
                     expected_revision=mol["revision"], request_id=f"ext-{time.time_ns()}",
                     ops=[{"op": "set_atom", "index": 0, "set": {"location": [loc[0] + 0.25, loc[1], 0]}}])
        return {"revision": out["revision"], "previous": mol["revision"]}
    finally:
        mcp.close()


def cli_matches_gui(workdir, data):
    """T07: the CLI renders the same molecule of the same file; bytes must equal the GUI export."""
    same = {}
    for ext, gui_file in data["files"].items():
        cli_file = workdir / f"cli_export.{ext}"
        subprocess.run([str(CLI_EXE), "--workspace", str(workdir), "render", "loop.chemproj", "--molecule",
                        data["molecule_id"], "-o", cli_file.name, "--force"], check=True, capture_output=True)
        same[ext] = Path(gui_file).read_bytes() == cli_file.read_bytes()
    return same


def cli_page_matches_gui(workdir, data):
    """S3: `chemstudio call canvas_export / render_export` on the same file gives the GUI's bytes."""
    same = {}
    for key, gui_file in data["files"].items():
        ext = Path(gui_file).suffix
        if key == "reaction_pdf":
            tool, args = "render_export", {"reaction_id": data["reaction_id"]}
        else:
            tool, args = "canvas_export", {"page_id": data["page_id"]}
        args |= {"document_id": data["document_id"], "output": f"cli_{key}{ext}", "force": True}
        subprocess.run([str(CLI_EXE), "--workspace", str(workdir), "call", tool, json.dumps(args)], check=True, capture_output=True)
        same[key] = Path(gui_file).read_bytes() == (workdir / f"cli_{key}{ext}").read_bytes()
    return same


def screenshot(name):
    if SHOT_DIR:
        Path(SHOT_DIR).mkdir(parents=True, exist_ok=True)
        subprocess.run(["node", str(ROOT / "tests/cdp_shot.mjs"), SHOT_PORT, str(Path(SHOT_DIR) / f"{name}.png")],
                       check=True, capture_output=True)


def drive(proc, report_path, workdir):
    """Answer checkpoints until the app exits."""
    cp, ack = Path(f"{report_path}.checkpoint"), Path(f"{report_path}.ack")
    done, log = set(), []
    deadline = time.time() + 300
    while proc.poll() is None:
        assert time.time() < deadline, f"self-test did not finish; checkpoints {log}"
        try:
            msg = json.loads(cp.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.05)
            continue
        if msg["name"] in done:
            time.sleep(0.05)
            continue
        if msg["name"] == "kill-worker":
            kill(msg["data"]["pid"])
            reply = {"killed": msg["data"]["pid"]}
        elif msg["name"] == "exported":
            reply = cli_matches_gui(workdir, msg["data"])
        elif msg["name"] == "conflict-visible":
            screenshot("conflict_banner")
            reply = {}
        elif msg["name"] == "pages-visible":
            screenshot("s3_figure_page")
            reply = {}
        elif msg["name"] == "page-exported":
            reply = cli_page_matches_gui(workdir, msg["data"])
        else:
            reply = external_commit(workdir, msg["data"])
        done.add(msg["name"])
        log.append((msg["name"], reply))
        ack.write_text(json.dumps({"name": msg["name"], "data": reply}))
    return log


def formula(smiles):
    return Chem.rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(smiles))


@pytest.mark.skipif(not Path(SELFTEST_EXE).is_file(), reason="build selftest desktop target first")
def test_gui_closed_loop(tmp_path):
    workdir = tmp_path / "gui"
    workdir.mkdir()
    sdf = tmp_path / "input.sdf"
    sdf.write_text(build_sdf())
    inp = tmp_path / "input.json"
    rxn = tmp_path / "suzuki.rxn"
    rxn.write_text(AllChem.ReactionToRxnBlock(AllChem.ReactionFromSmarts(
        "OB(O)c1ccccc1.Brc1ccc(C)cc1>>Cc1ccc(-c2ccccc2)cc1", useSmiles=True)))
    inp.write_text(json.dumps({"workdir": str(workdir), "sdf_path": str(sdf), "rxn_path": str(rxn), "edit_index": 1}))
    report_path = tmp_path / "report.json"
    env = dict(os.environ, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={SHOT_PORT}") if SHOT_DIR else None
    proc = subprocess.Popen([SELFTEST_EXE, "--selftest-in", str(inp), "--selftest-out", str(report_path)], env=env)
    try:
        log = drive(proc, report_path, workdir)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert "error" not in report, report.get("error")
    assert report["failures"] == [] and report["csp_violations"] == [] and report["console_errors"] == []
    s = report["s1"]

    # Import: 3 molecules, the broken record reported with its line, original file archived.
    imp = s["import"]
    assert [m["name"] for m in imp["molecules"]] == ["benzene", "ethyl_acetate_3d", "caffeine"]
    assert [m["conformers"] for m in imp["molecules"]] == [0, 1, 0]
    assert [(e["record"], e["line"]) for e in imp["errors"]] == [(2, 1 + sdf.read_text().split("$$$$\n")[0].count("\n")
                                                                  + sdf.read_text().split("$$$$\n")[1].count("\n") + 2)]
    assert len(imp["sources"]) == 1
    assert s["before_edit"]["properties"] == [
        {"name": "ID", "value": "EA-2"}, {"name": "note", "value": "first line\nsecond line"},
        {"name": "tag", "value": "a"}, {"name": "tag", "value": "b"}]
    assert s["before_edit"]["formula"] == formula("CC(=O)OCC") and s["before_edit"]["validation"]["valid"]
    assert s["before_edit"]["preview"] == {"style": "acs_1996", "bond": 14.4}

    assert s["panel_switch"]["states"] > 0 and s["panel_switch"]["stale"] == 0, s["panel_switch"]

    # Ketcher edit -> commit -> undo -> redo, each a revision.
    r0 = imp["revision"]
    assert s["draft"] == {"dirty": True, "revision": r0}
    edited = s["after_commit"]
    assert edited["revision"] == r0 + 1 and not edited["dirty"]
    assert edited["formula"] == "C4H9NO"  # one O -> N
    assert edited["molecule"]["graph_revision"] == 2 and edited["molecule"]["conformers_valid"] == [False]
    assert s["after_undo"] == {"revision": r0 + 2, "formula": formula("CC(=O)OCC")}
    assert s["after_redo"] == {"revision": r0 + 3, "formula": "C4H9NO"}

    # Style switch drives the publication preview; preview == exported file, whose root size is in pt.
    assert s["style"] == {"doc": "nature", "preview": "nature", "bond": 10.8, "revision": r0 + 4}
    exported = Path(s["preview_vs_export"]["output"]).read_text()
    assert "pt' height='" in exported and exported.replace("pt'", "px'") == s["preview_vs_export"]["preview_svg"]

    # T07: GUI export == CLI render of the same molecule, byte for byte, in all three formats.
    assert s["gui_export"]["compared"] == {"svg": True, "pdf": True, "png": True}

    # Worker killed by the harness: the next panel refresh restarts it.
    wk = s["worker_kill"]
    assert wk["new_pid"] not in (None, wk["old_pid"]) and wk["formula"] == "C4H9NO"

    # External commit with no draft: reloaded automatically.
    ext = dict(log)
    assert s["external_clean"] == {"before": r0 + 4, "after": ext["external-clean"]["revision"], "conflict": None,
                                   "dirty": False}
    # External commit with a draft: conflict shown, draft kept, commit refused, nothing overwritten.
    xd = s["external_dirty"]
    assert xd["conflict"] is not None and xd["dirty"] and xd["canvas_kept"]
    assert xd["commit_error"] == "REVISION_CONFLICT" and xd["window_revision"] == ext["external-clean"]["revision"]

    # With the draft open, New / Open / Import / window close each asked first and changed nothing.
    g = s["guards"]
    assert len(g["asked"]) == 4 and all("unsaved structure edit" in q for q in g["asked"]), g["asked"]
    assert g["unchanged"] and g["dirty"] and g["canvas_kept"]
    assert not (workdir / "never_created.chemproj").exists()

    # Save the draft as a copy; reopen both files.
    assert s["save_as"]["path"].endswith("loop_draft.chemproj") and not s["save_as"]["dirty"]
    orig, copy = s["reopen_original"], s["reopen_copy"]
    assert orig["revision"] == ext["external-dirty"]["revision"] and orig["style_id"] == "nature"
    assert orig["formula"] == "C4H9NO" and orig["molecules"] == 3
    assert copy["formula"] == formula("ClC(=N)OCC") == "C3H6ClNO" and copy["molecules"] == 3  # terminal CH3 -> Cl draft
    assert copy["molecule"]["id"] == orig["molecule"]["id"]
    with zipfile.ZipFile(workdir / "loop.chemproj") as zo, zipfile.ZipFile(workdir / "loop_draft.chemproj") as zc:
        src = [n for n in zo.namelist() if n.startswith("sources/")]
        assert src == [n for n in zc.namelist() if n.endswith(".sdf")] and zo.read(src[0]) == sdf.read_bytes()
        # The copy also archives what the S3 step imported into it: the RXN file and the SMILES line.
        assert zc.read(next(n for n in zc.namelist() if n.endswith(".rxn"))) == rxn.read_bytes()
        first_o = json.loads(zo.read("document.json"))["molecules"][0]["ket"]
        first_c = json.loads(zc.read("document.json"))["molecules"][0]["ket"]
        assert first_o == first_c, "the copy carries the external commits too"
    print(f"\n[S1-GUI] init {report['init_ms']} ms; revisions {r0}->{orig['revision']}; checkpoints "
          f"{[n for n, _ in log]}; draft conflict -> {xd['commit_error']}, copy {copy['formula']}, "
          f"original {orig['formula']}")

    # S3 in the GUI: reaction file, explicit standardization, alignment refusal, figure page == CLI.
    s3 = s["s3"]
    assert len(s3["reaction"]["ids"]) == 1 and s3["reaction"]["shown"] == s3["reaction"]["ids"][0]
    assert s3["reaction"]["preview_style"] == "nature" and s3["reaction_svg_has_subscript"]
    std = s3["standardize"]
    rev = std["imported"]["revision"]
    assert std["declined"]["result"] is None and std["declined"]["revision"] == rev
    assert std["declined"]["smiles"] == Chem.MolToSmiles(Chem.MolFromSmiles("C[C@H](N)C(=O)[O-].[Na+]"))
    assert len(std["asked"]) == 2 and "→ C[C@H](N)C(=O)O" in std["asked"][0]
    assert std["applied"] == {"revision": rev + 1, "smiles": "C[C@H](N)C(=O)O", "graph_revision": 2}
    assert std["undone"] == {"revision": rev + 2, "smiles": std["declined"]["smiles"], "graph_revision": 1}
    assert s3["align"] == {"error": "INVALID_STRUCTURE", "before": rev + 2, "after": rev + 2}
    assert s3["page"]["objects"] == 3 and s3["page"]["overlaps"] == []
    assert s3["exports"]["compared"] == {"svg": True, "pdf": True, "png": True, "reaction_pdf": True}
    print(f"[S3-GUI] reaction import + conditions, standardize declined/applied/undone, page of 3 objects; "
          f"GUI == CLI {s3['exports']['compared']}")


def test_release_build_has_no_selftest_commands():
    release = ROOT / "target/release/chemstudio-desktop.exe"
    assert b"selftest_checkpoint" not in release.read_bytes()
    bundle = b"".join(p.read_bytes() for p in (ROOT / "apps/desktop/dist/assets").glob("*.js"))
    assert b"selftest_checkpoint" not in bundle and b"selftest_input" not in bundle
    if Path(SELFTEST_EXE).is_file():
        assert b"selftest_checkpoint" in Path(SELFTEST_EXE).read_bytes()
