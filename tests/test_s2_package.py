"""S2 offline distribution (run tools/package_windows.py first):
clean-path run with a minimal environment, T07 packaged == development output,
T10 network endpoints of every ChemStudio process, T12 licenses / SBOM / fonts."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from harness import CLI_EXE, McpClient
from netwatch import endpoints, tree_pids

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.search(r'^VERSION = "(.+)"', (ROOT / "tools/package_windows.py").read_text(encoding="utf-8"), re.M).group(1)
PACKAGE = ROOT / f"target/package/ChemStudio-{VERSION}-win64"
pytestmark = pytest.mark.skipif(not PACKAGE.is_dir(), reason="run tools/package_windows.py first")
SMILES = "CC(=O)Oc1ccccc1C(=O)O aspirin\nC[C@H](N)C(=O)O alanine\nc1ccccc1 benzene\n"


@pytest.fixture(scope="module")
def clean():
    """The package copied to a fresh path with a space, outside the repository and the test workspace, and a
    bare environment. (WebView2 can refuse hosts under a low-integrity folder with ERROR_BUSY, so the copy goes
    to the user's local Temp folder.)"""
    base = Path(os.environ["LOCALAPPDATA"]) / "Temp" / "chemstudio clean test"
    shutil.rmtree(base, ignore_errors=True)
    pkg = base / "Program Files Test" / "ChemStudio"
    shutil.copytree(PACKAGE, pkg)
    keep = ("SystemRoot", "windir", "SystemDrive", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "TEMP", "TMP", "COMSPEC")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = r"C:\Windows\System32;C:\Windows"  # no Python, Rust or Node on PATH
    yield pkg, env
    shutil.rmtree(base, ignore_errors=True)


class PackagedMcp(McpClient):
    def __init__(self, exe, workspace, env):
        import harness
        saved, harness.CLI_EXE = harness.CLI_EXE, exe  # McpClient reads the module constant
        try:
            old = os.environ.copy()
            os.environ.clear()
            os.environ.update(env)
            super().__init__(workspace)
        finally:
            os.environ.clear()
            os.environ.update(old)
            harness.CLI_EXE = saved


def test_clean_path_runs_offline_and_matches_development_build(clean, tmp_path):
    pkg, env = clean
    ws, dev_ws = tmp_path / "ws", tmp_path / "dev"
    for d in (ws, dev_ws):
        d.mkdir()
        (d / "in.smi").write_text(SMILES)
    outputs = {}
    for exe, wdir, tag in [(pkg / "chemstudio.exe", ws, "pkg"), (CLI_EXE, dev_ws, "dev")]:
        for args in (["render", "in.smi", "-o", "grid.pdf", "--columns", "3"], ["render", "in.smi", "-o", "grid.png"],
                     ["render", "in.smi", "-o", "grid.svg"], ["convert", "in.smi", "-o", "out.sdf"]):
            p = subprocess.run([str(exe), "--workspace", str(wdir), *args], capture_output=True, text=True,
                               env=env if tag == "pkg" else None)
            assert p.returncode == 0, (tag, args, p.stderr)
        outputs[tag] = {n: (wdir / n).read_bytes() for n in ["grid.pdf", "grid.png", "grid.svg", "out.sdf"]}
        # Indigo stamps the write time (to the minute) in each molfile header; the two runs may straddle a minute.
        outputs[tag]["out.sdf"] = re.sub(rb"(?m)^(  -INDIGO-)\d{10}", rb"\1", outputs[tag]["out.sdf"])
    assert outputs["pkg"] == outputs["dev"], "packaged output differs from the development build"

    mcp = PackagedMcp(pkg / "chemstudio.exe", ws, env)
    try:
        versions = mcp.ok("system_versions")
        health = mcp.ok("system_health")
    finally:
        mcp.close()
    exe = Path(versions["engine"]["executable"])
    assert exe.is_relative_to(pkg / "engine/python"), exe
    assert health["fonts"] == 4 and health["styles"] == 6
    print(f"\n[S2-pkg] clean copy at '{pkg}' with PATH=System32 only: engine {exe.relative_to(pkg)}; "
          "grid PDF/PNG/SVG and SDF byte-identical to the development build")


def test_t10_no_network_from_chemstudio_processes(clean, tmp_path):
    pkg, env = clean
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "in.smi").write_text(SMILES * 50)
    mcp = PackagedMcp(pkg / "chemstudio.exe", ws, env)
    seen = set()
    try:
        mcp.ok("document_create", request_id="c", document_id="d")
        rid = mcp.start("tools/call", {"name": "batch_render", "arguments": {"input": "in.smi", "output": "g.png"}})
        for _ in range(3):  # sample while the engine works
            pids, _ = tree_pids(mcp.proc.pid)
            seen |= set(endpoints(pids))
            time.sleep(0.3)
        assert not mcp.payload(mcp.result(rid))[0]
        mcp.ok("molecule_import", document_id="d", expected_revision=1, request_id="i", path="in.smi")
        pids, names = tree_pids(mcp.proc.pid)
        seen |= set(endpoints(pids))
    finally:
        mcp.close()
    assert "python.exe" in names.values() and set(names.values()) <= {"chemstudio.exe", "python.exe", "conhost.exe"}
    assert seen == set(), seen

    desktop = subprocess.Popen([str(pkg / "chemstudio-desktop.exe")], env=env)
    try:
        time.sleep(8)
        assert desktop.poll() is None, "desktop app exited"
        pids, names = tree_pids(desktop.pid)
        eps = set(endpoints(pids))
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(desktop.pid)], capture_output=True)
    # Every process except the WebView2 browser process must have no endpoint at all: the app, the page
    # (renderer), Chromium's own network service, GPU, storage. The WebView2 browser process makes
    # Windows-HTTP-stack connections of its own that no switch or app setting controls; they are recorded.
    boundary = "msedgewebview2.exe:browser"
    by_role = {}
    for e in eps:
        by_role.setdefault(names.get(int(e[3]), "?"), []).append(e)
    others = {r: v for r, v in by_role.items() if r != boundary}
    assert others == {}, others
    assert "msedgewebview2.exe:utility:network.mojom.NetworkService" in names.values()
    runtime = sorted(e[2] for e in by_role.get(boundary, []) if e[2] != "0.0.0.0:0")
    print(f"\n[T10] MCP + engine worker under load: 0 TCP/UDP endpoints. Desktop: 0 endpoints in "
          f"{sorted(set(names.values()) - {boundary})}; WebView2 browser-process connections (runtime boundary): {runtime}")


def test_t12_notice_sbom_fonts():
    bom = json.loads((PACKAGE / "sbom.cdx.json").read_text(encoding="utf-8"))
    comps = bom["components"]
    assert bom["bomFormat"] == "CycloneDX" and len(comps) > 600
    for c in comps:
        expr = c["licenses"][0]["expression"]
        alternatives = re.split(r"\s+OR\s+", expr.replace("(", " ").replace(")", " "))
        assert expr and "(*)" not in expr and not all("GPL" in a.upper() for a in alternatives), c
    names = {c["name"] for c in comps}
    assert {"rdkit", "epam-indigo", "pydantic", "svg2pdf", "resvg", "rmcp", "tauri", "ketcher-react"} <= names
    font_suffixes = (".ttf", ".otf", ".ttc", ".pfb", ".afm", ".pil", ".pbm")
    fonts = sorted(p.name for p in PACKAGE.rglob("*") if p.suffix.lower() in font_suffixes)
    assert fonts == ["LiberationSans-Bold.ttf", "LiberationSans-BoldItalic.ttf",
                     "LiberationSans-Italic.ttf", "LiberationSans-Regular.ttf"], fonts
    assert not (PACKAGE / "resources/references").exists()
    notice = (PACKAGE / "NOTICE.txt").read_text(encoding="utf-8")
    assert "Liberation Sans" in notice and "FreeSans.ttf" in notice and "Apache License 2.0" in notice
    assert "Apache License" in (PACKAGE / "LICENSE").read_text(encoding="utf-8")
    assert "ChemStudio contributors" in (PACKAGE / "NOTICE").read_text(encoding="utf-8")
    assert (PACKAGE / "README.md").is_file() and (PACKAGE / "THIRD_PARTY_NOTICES.md").is_file()
    assert len(list((PACKAGE / "licenses").rglob("*"))) > 500
    pypi = sorted(p.name for p in (PACKAGE / "licenses/pypi").iterdir())
    assert len(pypi) == 9 and all(any((PACKAGE / "licenses/pypi" / d).rglob("*")) for d in pypi), pypi
    site = PACKAGE / "engine/python/Lib/site-packages"
    assert not [p for p in site.iterdir() if p.name.lower().startswith(("pytest", "_pytest", "pluggy", "iniconfig", "pygments"))]
    counts = {eco: sum(1 for c in comps if c.get("purl", "").startswith(f"pkg:{eco}/")) for eco in ("cargo", "npm", "pypi")}
    print(f"\n[T12] SBOM {len(comps)} components {counts}; no GPL/AGPL-only license; fonts {fonts}; NOTICE + licenses/")
