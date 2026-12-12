import os
import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Every test gets its own data dir and no real credentials."""
    monkeypatch.setenv("ZENO_HOME", str(tmp_path / "zeno-home"))
    for k in list(os.environ):
        if k.endswith("_API_KEY") or k.endswith("_TOKEN"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ZENO_DISABLE_KEYRING", "1")
    yield
