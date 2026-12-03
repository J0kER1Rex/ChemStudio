"""S1 storage and recovery through `chemstudio.exe mcp serve`:
sources/ archive, repeated SDF properties, worker killed mid-request,
server killed mid-write, and path errors."""
import base64
import json
import os
import time
import zipfile

from harness import McpClient, child_pids, kill

SDF = """first
  hand-built

  2  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
    1.5000    0.0000    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  1  0
M  END
> <tag>
alpha

> <note>
line one
line two

> <tag>
beta

$$$$
broken
  hand-built

  1  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
  1  5  1  0
M  END
$$$$
"""


def create(mcp, doc="d"):
    return mcp.ok("document_create", request_id=f"{doc}-create", document_id=doc)["revision"]


def chemproj_files(ws):
    return sorted(p.name for p in ws.iterdir())


def test_sources_archive_and_repeated_properties(mcp, workspace):
    raw = SDF.replace("\n", "\r\n").encode()  # CRLF bytes must be archived unchanged
    (workspace / "in.sdf").write_bytes(raw)
    rev = create(mcp)
    imp = mcp.ok("molecule_import", document_id="d", expected_revision=rev, request_id="i", format="sdf", path="in.sdf")
    assert len(imp["molecule_ids"]) == 1
    assert [(e["record"], e["line"]) for e in imp["errors"]] == [(1, 20)]
    mol = mcp.ok("molecule_inspect", document_id="d", molecule_id=imp["molecule_ids"][0])["molecule"]
    assert mol["name"] == "first"
    assert mol["properties"] == [{"name": "tag", "value": "alpha"}, {"name": "note", "value": "line one\nline two"},
                                 {"name": "tag", "value": "beta"}]
    assert mol["source"]["file_name"] == "in.sdf" and mol["source"]["archive"] == imp["archive"]

    # A later commit keeps the archive; its bytes equal the imported file.
    mcp.ok("molecule_patch", document_id="d", molecule_id=mol["id"], expected_revision=imp["revision"], request_id="p",
           ops=[{"op": "set_atom", "index": 1, "set": {"label": "N"}}])
    with zipfile.ZipFile(workspace / "d.chemproj") as z:
        assert z.read(imp["archive"]) == raw
        assert sorted(z.namelist()) == sorted(["manifest.json", "document.json", imp["archive"]])
    print(f"\n[S1] sources archive {imp['archive']} = {len(raw)} original bytes; 3 properties kept in order "
          f"(tag twice); bad record 1 reported at line 20")


def test_worker_killed_mid_request_leaves_document_intact(mcp, workspace):
    rev = create(mcp)
    first = mcp.ok("molecule_import", document_id="d", expected_revision=rev, request_id="i1", format="smiles", data="CCO")
    before = (workspace / "d.chemproj").read_bytes()
    (worker,) = child_pids(mcp.proc.pid)
    big = "\n".join(f"C{'C' * (i % 20)}O" for i in range(60_000))
    rid = mcp.start("tools/call", {"name": "molecule_import", "arguments": {
        "document_id": "d", "expected_revision": first["revision"], "request_id": "big", "format": "smiles", "data": big}})
    time.sleep(0.5)
    kill(worker)
    t_killed = time.perf_counter()
    err, payload = mcp.payload(mcp.result(rid))
    reply_ms = (time.perf_counter() - t_killed) * 1000
    assert err and payload["code"] == "WORKER_UNAVAILABLE", payload
    assert (workspace / "d.chemproj").read_bytes() == before, "document untouched"
    assert chemproj_files(workspace) == ["d.chemproj", "d.chemproj.lock"]
    # The next call starts a new worker and commits normally.
    again = mcp.ok("molecule_import", document_id="d", expected_revision=first["revision"], request_id="i2",
                   format="smiles", data="CCN")
    (new_worker,) = child_pids(mcp.proc.pid)
    assert again["revision"] == first["revision"] + 1 and new_worker != worker
    print(f"\n[S1] worker {worker} killed mid-import -> WORKER_UNAVAILABLE "
          f"{reply_ms:.0f} ms after the kill; file byte-identical; new worker {new_worker} committed rev "
          f"{again['revision']}")


def test_server_killed_mid_write_keeps_a_readable_document(workspace):
    # One record with a 20 MB incompressible property (80-character lines): each write takes a while.
    filler = base64.b64encode(os.urandom(15_000_000)).decode()
    big = SDF.split("$$$$")[0].replace("alpha", "\n".join(filler[i:i + 79] for i in range(0, len(filler), 79))) + "$$$$\n"
    mcp = McpClient(workspace)
    rev = create(mcp)
    (workspace / "big.sdf").write_text(big)
    imp = mcp.ok("molecule_import", document_id="d", expected_revision=rev, request_id="i", format="sdf", path="big.sdf")
    mol_id, rev = imp["molecule_ids"][0], imp["revision"]
    mcp.close()

    trials = []
    for n in range(4):
        mcp = McpClient(workspace)
        mcp.start("tools/call", {"name": "molecule_patch", "arguments": {
            "document_id": "d", "molecule_id": mol_id, "expected_revision": rev, "request_id": f"k{n}",
            "ops": [{"op": "set_atom", "index": 0, "set": {"location": [n, 1, 0]}}]}})
        # Kill the server the moment its temp file appears, i.e. inside the write.
        deadline = time.time() + 60
        while not any(".tmp" in f for f in chemproj_files(workspace)):
            assert time.time() < deadline and mcp.proc.poll() is None, "write never started"
        mcp.proc.kill()  # TerminateProcess, no delay; the orphaned worker exits on stdin EOF
        mcp.proc.wait(timeout=30)
        leftovers = [f for f in chemproj_files(workspace) if ".tmp" in f]
        with zipfile.ZipFile(workspace / "d.chemproj") as z:  # readable, consistent manifest and document
            doc_rev = json.loads(z.read("manifest.json"))["revision"]
            assert json.loads(z.read("document.json"))["revision"] == doc_rev
        assert doc_rev == (rev if leftovers else rev + 1), "a partial temp file never replaces the document"

        mcp = McpClient(workspace)  # restart and keep working; the stale temp file is removed
        rev = mcp.ok("molecule_patch", document_id="d", molecule_id=mol_id, expected_revision=doc_rev,
                     request_id=f"after{n}", ops=[{"op": "set_atom", "index": 0, "set": {"location": [n, 2, 0]}}])["revision"]
        assert chemproj_files(workspace) == ["big.sdf", "d.chemproj", "d.chemproj.lock"], "stale temp files removed"
        mcp.close()
        trials.append((leftovers, doc_rev, rev))
    interrupted = sum(bool(t[0]) for t in trials)
    assert interrupted >= 3, f"kills must land inside the write: {trials}"
    size = (workspace / "d.chemproj").stat().st_size
    print(f"\n[S1] {size / 1e6:.1f} MB document; {interrupted}/4 servers killed mid-write (partial temp file left); "
          f"document stayed at the previous revision, reopened, next commit removed the temp: {trials}")


def test_export_path_errors_are_distinct(mcp, workspace):
    rev = create(mcp)
    mol = mcp.ok("molecule_import", document_id="d", expected_revision=rev, request_id="i", format="smiles",
                 data="CCO")["molecule_ids"][0]
    for output, code in [("missing/dir/x.svg", "NOT_FOUND"), ("../x.svg", "PATH_NOT_ALLOWED"),
                         ("missing/../../x.svg", "PATH_NOT_ALLOWED")]:
        err, payload = mcp.call("render_export", document_id="d", molecule_id=mol, format="svg", output=output)
        assert err and payload["code"] == code, (output, payload)
    err, payload = mcp.call("render_preview", document_id="d", molecule_id=mol)  # GUI-only, not an MCP tool
    assert err and payload["code"] == "UNSUPPORTED_FEATURE"
