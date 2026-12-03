"""S0 criterion 1: the built chemstudio-desktop.exe loads Ketcher from embedded
assets only (no failed or off-origin loads, no CSP violations) and Ketcher
getKet()/setMolecule() round trips agree with the engine's Indigo/RDKit."""
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest
from rdkit import Chem

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/src"))
from chemstudio_engine import worker  # noqa: E402

# The self-test commands exist only in the `selftest` feature build (target/selftest).
DESKTOP_EXE = os.environ.get("CHEMSTUDIO_SELFTEST_EXE", str(ROOT / "target/selftest/release/chemstudio-desktop.exe"))
pytestmark = pytest.mark.skipif(not Path(DESKTOP_EXE).is_file(), reason="build selftest desktop target first")
CAFFEINE = "Cn1c(=O)c2c(ncn2C)n(C)c1=O"


def canon(smiles):
    return Chem.MolToSmiles(Chem.MolFromSmiles(smiles))


def engine_smiles(ket_text):
    return worker.molecule_validate(json.loads(ket_text))["smiles"]


def test_ketcher_offline_roundtrip(tmp_path):
    ket_in = tmp_path / "input.json"
    ket = worker.molecule_import("smiles", data=CAFFEINE)["records"][0]["ket"]
    ket_in.write_text(json.dumps({"ket": json.dumps(ket)}))
    report_path = tmp_path / "report.json"
    proc = subprocess.run([DESKTOP_EXE, "--selftest-in", str(ket_in), "--selftest-out", str(report_path)],
                          timeout=180)
    assert proc.returncode == 0
    report = json.loads(report_path.read_text())
    assert "error" not in report, report.get("error")

    origin = urlparse(report["page"]).netloc
    urls = [urlparse(r["name"]) for r in report["resources"]]
    off_origin = [u.geturl() for u in urls if u.scheme not in ("blob", "data") and u.netloc not in (origin, "ipc.localhost")]
    bad_status = [r for r in report["resources"] if (r["status"] or 0) >= 400]
    # Tauri answers unknown asset paths with index.html (200), so also require each asset to exist in dist/.
    missing = [u.path for u in urls if u.netloc == origin and not (ROOT / "apps/desktop/dist-selftest" / u.path.lstrip("/")).is_file()]
    assert report["failures"] == [] and report["console_errors"] == [] and report["csp_violations"] == []
    assert off_origin == [] and bad_status == [] and missing == []

    # Ketcher: SMILES -> getKet -> setMolecule(KET) -> getKet, both KETs read by the engine.
    rt = report["from_smiles"]
    aspirin = canon(rt["input"])
    assert canon(rt["smiles"]) == aspirin
    assert engine_smiles(rt["ket1"]) == engine_smiles(rt["ket2"]) == aspirin
    # Engine (Indigo 1.49 Python) KET -> Ketcher (indigo-ketcher 1.49 WASM) -> KET -> engine.
    back = report["from_engine_ket"]
    assert engine_smiles(back["ket"]) == canon(back["smiles"]) == canon(CAFFEINE)
    print(f"\n[S0-1] page {report['page']}; {len(report['resources'])} resource loads, all on {origin}; "
          f"0 failures, 0 CSP violations; statuses {sorted({r['status'] for r in report['resources']}, key=str)}; "
          f"aspirin and caffeine KET round trips match")
