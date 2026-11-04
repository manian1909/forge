import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import tools


@pytest.fixture(autouse=True)
def _own_sandbox_roots():
    """Each sandboxed Toolbox adds its folder to a process-wide set; keep one test's folders out of the next test."""
    saved = set(tools._JAIL_ROOTS)
    yield
    tools._JAIL_ROOTS.clear()
    tools._JAIL_ROOTS.update(saved)
