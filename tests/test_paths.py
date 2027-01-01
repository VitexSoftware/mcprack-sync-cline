"""Where the client keeps its files, Windows included."""

from pathlib import Path

import pytest

from mcprack_sync_cline import  paths


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("HERMES_HOME", "CLINE_DIR", "CODEX_HOME", "VIBE_HOME", "XDG_CONFIG_HOME",
                 "OMP_PROFILE", "PI_PROFILE", "PI_CONFIG_DIR", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    return tmp_path


def test_cline_in_the_home_directory(home):
    assert paths.mcp_settings_path() == home / ".cline" / "data" / "settings" / "cline_mcp_settings.json"
