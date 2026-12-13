"""Loaded before any test file: the suite must never open the real database,
whichever file is run and whatever it imports first."""
import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="optiflow_test_")
os.environ["OPTIFLOW_DATA_DIR"] = _TMP
os.environ["OPTIFLOW_DB"] = os.path.join(_TMP, "test_hq.db")
os.environ["OPTIFLOW_TEST_MODE"] = "1"
os.environ["OPTIFLOW_NO_BACKUP"] = "1"
os.environ["OPTIFLOW_SEED"] = "demo"


def pytest_configure(config):
    from optiflow.db import get_engine
    path = str(get_engine("main").url.database)
    if not os.path.realpath(path).startswith(os.path.realpath(tempfile.gettempdir())):
        raise SystemExit(f"tests would use {path}: refusing to run")
