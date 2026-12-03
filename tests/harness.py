"""Shared helpers for the end-to-end tests: MCP stdio client and process control."""
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI_EXE = Path(os.environ.get("CHEMSTUDIO_EXE", ROOT / "target/release/chemstudio.exe"))


class McpClient:
    def __init__(self, workspace):
        self.proc = subprocess.Popen(
            [str(CLI_EXE), "mcp", "serve", "--workspace", str(workspace)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self.next_id = 0
        init = self.request("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "s0-test", "version": "0"},
        })
        assert init["serverInfo"]["name"] == "chemstudio"
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def start(self, method, params):
        """Send a request without waiting; returns its id."""
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.next_id

    def result(self, request_id):
        while True:
            line = self.proc.stdout.readline()
            assert line, "MCP server closed stdout"
            msg = json.loads(line)
            if msg.get("id") == request_id:
                assert "error" not in msg, msg
                return msg["result"]

    def request(self, method, params):
        return self.result(self.start(method, params))

    @staticmethod
    def payload(res):
        """(is_error, structured payload) of a tools/call result."""
        return bool(res.get("isError")), res.get("structuredContent") or json.loads(res["content"][0]["text"])

    def call(self, tool, **args):
        """Returns (is_error, structured payload)."""
        return self.payload(self.request("tools/call", {"name": tool, "arguments": args}))

    def ok(self, tool, **args):
        err, payload = self.call(tool, **args)
        assert not err, payload
        return payload

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=30)


def child_pids(pid):
    """Process ids whose parent is `pid` (the engine worker of a ChemStudio process)."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={int(pid)}').ProcessId"],
        capture_output=True, text=True, check=True).stdout
    return [int(x) for x in out.split()]


def kill(pid, tree=False):
    subprocess.run(["taskkill", "/F", *(["/T"] if tree else []), "/PID", str(int(pid))],
                   capture_output=True, check=True)
