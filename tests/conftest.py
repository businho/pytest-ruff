import pytest


@pytest.fixture(autouse=True)
def default_colors(monkeypatch):
    """Run the tests with the same colors in every shell."""
    for name in ("FORCE_COLOR", "NO_COLOR", "CLICOLOR_FORCE", "PY_COLORS"):
        monkeypatch.delenv(name, raising=False)
