import os
import tempfile
from pathlib import Path

# Keep test decisions out of the real guard.db. Must be set before api.main is imported.
os.environ.setdefault("AGENTGUARD_DB", str(Path(tempfile.mkdtemp()) / "test_guard.db"))

import pytest  # noqa: E402

from scanner.scan import clear_cache  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_scan_cache():
    clear_cache()
    yield
    clear_cache()
