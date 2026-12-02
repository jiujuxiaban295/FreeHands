"""The MCP server for E2's scripted agents: freehands/mcp_server.py, unchanged, run with E2Store in place of Store.
e2_agents.py points the fake harness at this file instead of the real server."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(os.path.dirname(HERE)), HERE]

import e2_store  # noqa: E402  (patches the store's ALLOWED and the tool lists)
from freehands import mcp_server  # noqa: E402

mcp_server.Store = e2_store.E2Store

if __name__ == "__main__":
    mcp_server.main()
