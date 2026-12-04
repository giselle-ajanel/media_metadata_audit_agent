import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import make_data  # noqa: E402


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    """Generate a fresh copy of every data file in a temp folder."""
    out = tmp_path_factory.mktemp("data")
    make_data.build(config.SOURCE_CSV, out)
    return out
