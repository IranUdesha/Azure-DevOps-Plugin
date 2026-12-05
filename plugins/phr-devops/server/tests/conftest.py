import os

import pytest


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    """Never touch the real ~/.phr-devops and never see a real PAT or client secret."""
    monkeypatch.setenv("PHR_DEVOPS_HOME", str(tmp_path / "home"))
    for name in list(os.environ):
        if name.startswith("PHR_") and name != "PHR_DEVOPS_HOME":
            monkeypatch.delenv(name, raising=False)
    for name in ("ADO_ORG", "ADO_PROJECT", "ADO_PAT"):
        monkeypatch.delenv(name, raising=False)
    # The target has no built-in defaults; tests get fixed, fake values.
    monkeypatch.setenv("ADO_ORG", "test-org")
    monkeypatch.setenv("ADO_PROJECT", "Test Project")
    monkeypatch.setenv("PHR_RELEASE_TEMPLATE", "PHR-ABC")
    monkeypatch.setenv("PHR_REPO_TEMPLATE", "PHR-ABC")
