import os
import sys
from pathlib import Path


def review_mcp_command() -> list[str]:
    server = Path(__file__).resolve().with_name("review_mcp.py")
    python = os.environ.get("PRA_MCP_PYTHON")
    if python:
        if not Path(python).is_absolute():
            raise ValueError("PRA_MCP_PYTHON must be an absolute path")
    else:
        venv_python = server.parent.parent / ".venv" / "bin" / "python"
        python = (
            str(venv_python)
            if venv_python.is_file() and os.access(venv_python, os.X_OK)
            else sys.executable
        )
    return [python, "-I", str(server)]
