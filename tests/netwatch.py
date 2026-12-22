"""T10 helper: process trees and their TCP/UDP endpoints (PowerShell CIM + NetTCPIP)."""
import json
import re
import subprocess


def role(name, cmd):
    """"msedgewebview2.exe:renderer", ":utility:network.mojom.NetworkService", ":browser" (no --type) ..."""
    if name.lower() != "msedgewebview2.exe":
        return name
    kind = re.search(r"--type=([\w-]+)", cmd or "")
    sub = re.search(r"--utility-sub-type=([\w.]+)", cmd or "")
    return f"{name}:{kind.group(1) if kind else 'browser'}" + (f":{sub.group(1)}" if sub else "")


def tree_pids(root_pid):
    """root_pid and all its descendants, with {pid: role} (see role()). Windows reuses process ids, so a child must
    also have started after its parent."""
    procs = json.loads(subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "  # command lines may hold non-ASCII paths
         "ConvertTo-Json -Compress -InputObject @(Get-CimInstance Win32_Process | "
         "Select-Object ProcessId,ParentProcessId,Name,CommandLine,@{n='Born';e={$_.CreationDate.Ticks}})"],
        capture_output=True, encoding="utf-8", check=True).stdout)
    born = {p["ProcessId"]: p["Born"] or 0 for p in procs}
    pids, changed = {int(root_pid)}, True
    while changed:
        changed = False
        for p in procs:
            parent = p["ParentProcessId"]
            if parent in pids and p["ProcessId"] not in pids and born[p["ProcessId"]] >= born.get(parent, 0):
                pids.add(p["ProcessId"])
                changed = True
    return pids, {p["ProcessId"]: role(p["Name"], p["CommandLine"]) for p in procs if p["ProcessId"] in pids}


def endpoints(pids):
    """TCP connections and UDP endpoints owned by `pids`, as (proto, local, remote, pid)."""
    ids = ",".join(str(p) for p in sorted(pids))
    script = (f"$p=@({ids}); "
              "$t=Get-NetTCPConnection -ErrorAction SilentlyContinue | Where-Object { $p -contains $_.OwningProcess } | "
              "ForEach-Object { 'tcp|' + $_.LocalAddress + ':' + $_.LocalPort + '|' + $_.RemoteAddress + ':' + $_.RemotePort + '|' + $_.OwningProcess }; "
              "$u=Get-NetUDPEndpoint -ErrorAction SilentlyContinue | Where-Object { $p -contains $_.OwningProcess } | "
              "ForEach-Object { 'udp|' + $_.LocalAddress + ':' + $_.LocalPort + '||' + $_.OwningProcess }; $t; $u")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=True).stdout
    return [tuple(line.split("|")) for line in out.splitlines() if line.strip()]
