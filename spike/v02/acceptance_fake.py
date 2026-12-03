"""The fake harness (freehands/adapters/fake.py), but starting the acceptance prototype's MCP server."""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from freehands.adapters import fake  # noqa: E402

SERVER = os.path.join(HERE, "acceptance_server.py")
fake.server_spec = lambda: (sys.executable, [SERVER])

if __name__ == "__main__":
    fake.main()
