import os
import sys
from pathlib import Path

import pytest

# Tests never touch real APIs: force offline mode before scout is imported.
os.environ["SCOUT_OFFLINE"] = "1"
os.environ.setdefault("SCOUT_DATA_DIR", str(Path(__file__).parent / ".data"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scout.graph import compile_graph  # noqa: E402


@pytest.fixture
def graph():
    return compile_graph()


@pytest.fixture
def cfg(request):
    return {"configurable": {"thread_id": f"t-{request.node.name}", "user_id": "tester"}}
