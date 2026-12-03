"""S0 end-to-end tests. Run with the engine venv from the repository root:

    engine\\.venv\\Scripts\\python.exe -m pytest engine/tests tests -v -s

Binaries default to target/release; override with CHEMSTUDIO_EXE / CHEMSTUDIO_DESKTOP_EXE.
"""
import pytest

from harness import McpClient


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


@pytest.fixture
def mcp(workspace):
    client = McpClient(workspace)
    yield client
    client.close()
