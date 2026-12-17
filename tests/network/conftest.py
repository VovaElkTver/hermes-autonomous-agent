"""Autouse: every test in this directory runs under the no-network preload."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from no_network_preload import install


@pytest.fixture(autouse=True)
def _no_network():
    restore = install()
    yield
    restore()