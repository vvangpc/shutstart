import pytest


@pytest.fixture
def appdata(tmp_path, monkeypatch):
    """Point config.json at a throwaway %APPDATA%."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path
