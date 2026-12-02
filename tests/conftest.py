import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tape_library.core import TapeLibrary
from tape_library.seed import seed_demo_data


@pytest.fixture()
def tmpdir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture()
def seeded(tmpdir):
    lib_dir = tmpdir / "data"
    seed_demo_data(lib_dir)
    return TapeLibrary(lib_dir)
