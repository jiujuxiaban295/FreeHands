"""freehands/mcp_server.py over the acceptance prototype's store and tools (acceptance.py). Started by the fake
harness through acceptance_fake.py; a real harness would be pointed at it as replay_review.py does."""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
import acceptance  # noqa: E402
from freehands import mcp_server  # noqa: E402

acceptance.install()
mcp_server.Store = acceptance.AcceptanceStore

if __name__ == "__main__":
    mcp_server.main()
