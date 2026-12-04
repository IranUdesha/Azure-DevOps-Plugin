import pytest


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """Never touch the real ~/.phr-devops and never see a real PAT."""
    monkeypatch.setenv("PHR_DEVOPS_HOME", str(tmp_path / "home"))
    for name in ("ADO_ORG", "ADO_PROJECT", "PHR_TEMPLATE", "ADO_PAT"):
        monkeypatch.delenv(name, raising=False)
