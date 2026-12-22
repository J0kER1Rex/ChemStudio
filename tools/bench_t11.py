"""T11 baseline: start-up times (30 runs, p50/p95) and process-tree memory on this machine.

    engine\\.venv\\Scripts\\python.exe -X utf8 tools\\bench_t11.py --out <report.json> [--workdir <dir>]

Uses the packaged binaries (tools/package_windows.py) for CLI/MCP/desktop and the self-test
desktop build (target/selftest) to time "launch -> Ketcher ready".
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402
from netwatch import tree_pids  # noqa: E402
from package_windows import NAME  # noqa: E402

PACKAGE = ROOT / "target/package" / NAME
SELFTEST = ROOT / "target/selftest/release/chemstudio-desktop.exe"
ASPIRIN = "CC(=O)Oc1ccccc1C(=O)O"
# 50 heavy atoms: a protected tetrapeptide.
LAYOUT_MOL = "CC(C)C[C@H](NC(=O)[C@H](Cc1ccccc1)NC(=O)[C@@H](N)CCCCN)C(=O)N[C@@H](CC(=O)O)C(=O)NCc1ccc(O)cc1"


def stats(ms):
    s = sorted(ms)
    return {"n": len(s), "first": round(ms[0], 1), "p50": round(statistics.median(s), 1),
            "p95": round(s[min(len(s) - 1, round(0.95 * (len(s) - 1)))], 1), "max": round(s[-1], 1)}


def ps(script):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True).stdout


def memory(pids):
    """Working set and private bytes (MB) summed over `pids`."""
    ids = ",".join(map(str, pids))
    out = ps(f"ConvertTo-Json -Compress -InputObject @(Get-Process -Id {ids} -ErrorAction SilentlyContinue | "
             "Select-Object WorkingSet64,PrivateMemorySize64)")  # Windows PowerShell 5.1: no -AsArray
    rows = json.loads(out) if out.strip() else []
    return {"working_set_mb": round(sum(r["WorkingSet64"] for r in rows) / 2**20, 1),
            "private_mb": round(sum(r["PrivateMemorySize64"] for r in rows) / 2**20, 1), "processes": len(rows)}


def hardware():
    out = ps("$c=Get-CimInstance Win32_Processor; $o=Get-CimInstance Win32_OperatingSystem; "
             "$m=Get-CimInstance Win32_ComputerSystem; "
             "'' + $c.Name + '|' + $c.NumberOfCores + '|' + $c.NumberOfLogicalProcessors + '|' + "
             "[math]::Round($m.TotalPhysicalMemory/1GB,1) + '|' + $o.Caption + ' ' + $o.BuildNumber")
    cpu, cores, threads, ram, os_name = out.strip().split("|")
    return {"cpu": cpu.strip(), "cores": int(cores), "threads": int(threads), "ram_gb": float(ram), "os": os_name}


def mcp(workdir):
    harness.CLI_EXE = PACKAGE / "chemstudio.exe"
    return harness.McpClient(workdir)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workdir", default=str(ROOT / "target/bench"))
    ap.add_argument("--runs", type=int, default=30)
    a = ap.parse_args()
    wd = Path(a.workdir)
    wd.mkdir(parents=True, exist_ok=True)
    (wd / "one.smi").write_text(ASPIRIN + "\n")
    report = {"hardware": hardware(), "runs": a.runs}

    # CLI: new process + new engine worker every run (render one molecule to PDF).
    ms = []
    for _ in range(a.runs):
        t0 = time.perf_counter()
        subprocess.run([str(PACKAGE / "chemstudio.exe"), "--workspace", str(wd), "render", "one.smi", "-o", "one.pdf",
                        "--force"], check=True, capture_output=True)
        ms.append((time.perf_counter() - t0) * 1000)
    report["cli_render_pdf_process_ms"] = stats(ms)

    # Engine worker cold start: first call of a fresh MCP server (spawn + RDKit/Indigo import).
    ms = []
    for _ in range(a.runs):
        c = mcp(wd)
        try:
            ms.append(c.ok("system_health")["worker_ms"])
        finally:
            c.close()
    report["worker_cold_start_ms"] = stats(ms)

    # Warm session: SVG + PDF export of one molecule; CoordGen clean_2d of a 50-heavy-atom molecule.
    c = mcp(wd)
    try:
        c.ok("document_create", request_id=f"b{time.time_ns()}", document_id="bench")
        rev = c.ok("document_inspect", document_id="bench")["revision"]
        imp = c.ok("molecule_import", document_id="bench", expected_revision=rev, request_id=f"i{time.time_ns()}",
                   format="smiles", data=f"{ASPIRIN}\n{LAYOUT_MOL}")
        asp, big, rev = imp["molecule_ids"][0], imp["molecule_ids"][1], imp["revision"]
        export, layout = [], []
        for i in range(a.runs):
            t0 = time.perf_counter()
            c.ok("render_export", document_id="bench", molecule_id=asp, output="w.svg", force=True)
            c.ok("render_export", document_id="bench", molecule_id=asp, output="w.pdf", force=True)
            export.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            rev = c.ok("molecule_clean_2d", document_id="bench", molecule_id=big, expected_revision=rev,
                       request_id=f"l{i}{time.time_ns()}")["revision"]
            layout.append((time.perf_counter() - t0) * 1000)
        report["export_svg_plus_pdf_ms"] = stats(export)
        report["clean_2d_50_heavy_atoms_tool_call_ms"] = stats(layout)
        time.sleep(2)
        pids, names = tree_pids(c.proc.pid)
        worker = [p for p in pids if names[p] == "python.exe"]
        report["idle_memory_worker"] = memory(worker)
        report["idle_memory_mcp_server"] = memory([c.proc.pid])
    finally:
        c.close()

    # GUI: launch -> Ketcher ready -> self-test report written (S0 round trip only), 30 runs.
    ms, ready = [], []
    inp, rep = wd / "gui_in.json", wd / "gui_report.json"
    inp.write_text("{}")
    for _ in range(a.runs):
        rep.unlink(missing_ok=True)
        t0 = time.perf_counter()
        subprocess.run([str(SELFTEST), "--selftest-in", str(inp), "--selftest-out", str(rep)], check=True, timeout=120)
        ms.append((time.perf_counter() - t0) * 1000)
        ready.append(json.loads(rep.read_text())["init_ms"])
    report["gui_launch_to_ketcher_ready_and_exit_ms"] = stats(ms)
    report["gui_ketcher_init_in_page_ms"] = stats(ready)

    # GUI idle memory (packaged release build, no document open).
    p = subprocess.Popen([str(PACKAGE / "chemstudio-desktop.exe")])
    try:
        time.sleep(10)
        pids, names = tree_pids(p.pid)
        report["idle_memory_gui_tree"] = dict(memory(pids), names=sorted(set(names.values())))
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)

    Path(a.out).write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
