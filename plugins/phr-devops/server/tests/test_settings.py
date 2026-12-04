from pathlib import Path

import pytest

from phr_devops.core.settings import ConfigError, Settings

DUMMY = "dummy-not-a-token"


def test_defaults_when_env_empty():
    s = Settings.from_env({})
    assert (s.org, s.project, s.template) == ("PeoplesHR", "Production-Customizations", "PHR-ABC")
    assert s.home == Path.home() / ".phr-devops"


def test_overrides(tmp_path):
    s = Settings.from_env({"ADO_ORG": "O", "ADO_PROJECT": "P", "PHR_TEMPLATE": "T",
                           "PHR_DEVOPS_HOME": str(tmp_path / "h")})
    assert (s.org, s.project, s.template, s.home) == ("O", "P", "T", tmp_path / "h")


def test_empty_string_means_default():
    s = Settings.from_env({"ADO_ORG": "", "ADO_PROJECT": "", "PHR_TEMPLATE": "", "PHR_DEVOPS_HOME": ""})
    assert (s.org, s.project, s.template) == ("PeoplesHR", "Production-Customizations", "PHR-ABC")
    assert s.home == Path.home() / ".phr-devops"


def test_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("ADO_ORG", "FromOs")
    assert Settings.from_env().org == "FromOs"


def test_home_expands_user():
    s = Settings.from_env({"PHR_DEVOPS_HOME": "~/somewhere"})
    assert s.home == Path.home() / "somewhere"
    assert "~" not in str(s.home)


def test_dir_properties(tmp_path):
    s = Settings(home=tmp_path / "h")
    assert s.backup_dir == tmp_path / "h" / "backups"
    assert s.plans_dir == tmp_path / "h" / "plans"
    assert s.audit_dir == tmp_path / "h" / "audit"


def test_from_env_creates_nothing(tmp_path):
    home = tmp_path / "never"
    s = Settings.from_env({"PHR_DEVOPS_HOME": str(home)})
    _ = (s.backup_dir, s.plans_dir, s.audit_dir)
    assert not home.exists()


def test_pat_returns_value():
    assert Settings().pat({"ADO_PAT": DUMMY}) == DUMMY


def test_pat_reads_os_environ(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)
    assert Settings().pat() == DUMMY


@pytest.mark.parametrize("env", [{}, {"ADO_PAT": ""}])
def test_missing_pat_raises(env):
    with pytest.raises(ConfigError) as ei:
        Settings().pat(env)
    assert "ADO_PAT" in str(ei.value)


def test_pat_never_leaks(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)
    s = Settings.from_env()
    assert s.pat() == DUMMY
    assert DUMMY not in repr(s)
    assert DUMMY not in str(vars(s))
    monkeypatch.setenv("ADO_PAT", "")
    with pytest.raises(ConfigError) as ei:
        s.pat()
    assert DUMMY not in str(ei.value)


def test_home_not_resolved_via_path_home_when_env_set(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("Path.home() must not be called")
    monkeypatch.setattr(Path, "home", boom)
    s = Settings.from_env({"PHR_DEVOPS_HOME": str(tmp_path / "h")})
    assert s.home == (tmp_path / "h").resolve()
    assert Settings(home=tmp_path / "x").home == tmp_path / "x"


def test_relative_home_becomes_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    s = Settings.from_env({"PHR_DEVOPS_HOME": "rel/home"})
    assert s.home.is_absolute()
    assert s.home == (tmp_path / "rel" / "home").resolve()


@pytest.mark.parametrize("value", ["${ADO_PAT}", "${ADO_PAT:-}", "${"])
def test_unexpanded_placeholder_counts_as_missing(value):
    with pytest.raises(ConfigError) as ei:
        Settings().pat({"ADO_PAT": value})
    assert "ADO_PAT" in str(ei.value)
    assert "${" not in str(ei.value)
