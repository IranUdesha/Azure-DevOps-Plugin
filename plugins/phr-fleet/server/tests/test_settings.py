from pathlib import Path

import pytest

from phr_fleet.core.settings import REQUIRED_ENV, ConfigError, Settings, parse_org, ORG_ERROR

DUMMY = "dummy-not-a-token"
TARGET = {"ADO_ORG": "test-org", "ADO_PROJECT": "Test Project", "PHR_RELEASE_TEMPLATE": "PHR-TPL",
          "PHR_REPO_TEMPLATE": "PHR-RTPL"}


def make(**kw) -> Settings:
    """A Settings with test values for the required fields."""
    base = dict(org="test-org", project="Test Project", release_template="PHR-TPL", repo_template="PHR-RTPL")
    base.update(kw)
    return Settings(**base)


def test_required_env_names():
    assert REQUIRED_ENV == ("ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE")


def test_reads_required_values(tmp_path):
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": str(tmp_path / "h")})
    assert (s.org, s.project, s.release_template, s.repo_template) == (
        "test-org", "Test Project", "PHR-TPL", "PHR-RTPL")
    assert s.home == (tmp_path / "h").resolve()


def test_values_are_stripped():
    s = Settings.from_env({"ADO_ORG": "  o  ", "ADO_PROJECT": " p ", "PHR_RELEASE_TEMPLATE": " t ",
                           "PHR_REPO_TEMPLATE": " r "})
    assert (s.org, s.project, s.release_template, s.repo_template) == ("o", "p", "t", "r")


def test_no_built_in_defaults():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({})
    msg = str(ei.value)
    for name in REQUIRED_ENV:
        assert name in msg
    assert "PeoplesHR" not in msg and "Production-Customizations" not in msg


@pytest.mark.parametrize("missing", REQUIRED_ENV)
@pytest.mark.parametrize("bad", [None, "", "   ", "${X}", "${X:-}"])
def test_each_required_variable_is_checked(missing, bad):
    env = dict(TARGET)
    if bad is None:
        del env[missing]
    else:
        env[missing] = bad
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(env)
    msg = str(ei.value)
    assert missing in msg
    for other in set(REQUIRED_ENV) - {missing}:
        assert other not in msg.split(":", 1)[1].split(".")[0]
    assert "${" not in msg


def test_all_missing_listed_in_one_error():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({"ADO_ORG": "o"})
    msg = str(ei.value)
    assert "ADO_PROJECT" in msg and "PHR_RELEASE_TEMPLATE" in msg
    assert "ADO_ORG," not in msg


def test_home_defaults_when_unset():
    s = Settings.from_env(dict(TARGET))
    assert s.home == Path.home() / ".phr-fleet"
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": ""})
    assert s.home == Path.home() / ".phr-fleet"


def test_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("ADO_ORG", "FromOs")
    monkeypatch.setenv("ADO_PROJECT", "P")
    monkeypatch.setenv("PHR_RELEASE_TEMPLATE", "T")
    monkeypatch.setenv("PHR_REPO_TEMPLATE", "R")
    assert Settings.from_env().org == "FromOs"


def test_fields_are_required():
    with pytest.raises(TypeError):
        Settings()  # type: ignore[call-arg]


def test_home_expands_user():
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": "~/somewhere"})
    assert s.home == Path.home() / "somewhere"
    assert "~" not in str(s.home)


def test_dir_properties(tmp_path):
    s = make(home=tmp_path / "h")
    assert s.backup_dir == tmp_path / "h" / "backups"
    assert s.plans_dir == tmp_path / "h" / "plans"
    assert s.audit_dir == tmp_path / "h" / "audit"


def test_from_env_creates_nothing(tmp_path):
    home = tmp_path / "never"
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": str(home)})
    _ = (s.backup_dir, s.plans_dir, s.audit_dir)
    assert not home.exists()


def test_pat_returns_value():
    assert make().pat({"ADO_PAT": DUMMY}) == DUMMY


def test_pat_reads_os_environ(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)
    assert make().pat() == DUMMY


@pytest.mark.parametrize("env", [{}, {"ADO_PAT": ""}])
def test_missing_pat_raises(env):
    with pytest.raises(ConfigError) as ei:
        make().pat(env)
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
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": str(tmp_path / "h")})
    assert s.home == (tmp_path / "h").resolve()
    assert make(home=tmp_path / "x").home == tmp_path / "x"


def test_relative_home_becomes_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    s = Settings.from_env({**TARGET, "PHR_FLEET_HOME": "rel/home"})
    assert s.home.is_absolute()
    assert s.home == (tmp_path / "rel" / "home").resolve()


@pytest.mark.parametrize("value", ["${ADO_PAT}", "${ADO_PAT:-}", "${"])
def test_unexpanded_placeholder_counts_as_missing(value):
    with pytest.raises(ConfigError) as ei:
        make().pat({"ADO_PAT": value})
    assert "ADO_PAT" in str(ei.value)
    assert "${" not in str(ei.value)


# ------------------------------------------------------------- write rule (ADR-0020)
def test_write_targets_ignored_with_notice():
    s = Settings.from_env({**TARGET, "PHR_WRITE_TARGETS": "PHR-ZZTEST"})
    assert len(s.notices) == 1
    assert s.notices[0] == ("PHR_WRITE_TARGETS is no longer used (ADR-0020): every apply asks for the "
                            "plan id and the number of clients")
    assert s.can_write("PHR-RIL") and s.can_write("PHR-ZZTEST")
    assert not hasattr(s, "write_targets")


@pytest.mark.parametrize("raw", [None, "", "   ", "${PHR_WRITE_TARGETS}"])
def test_no_notice_when_write_targets_is_unset_blank_or_unexpanded(raw):
    env = dict(TARGET) if raw is None else {**TARGET, "PHR_WRITE_TARGETS": raw}
    assert Settings.from_env(env).notices == ()
    assert make().notices == ()


def test_can_write_any_client_is_case_insensitive():
    s = make()
    assert s.can_write("PHR-RIL") and s.can_write("ril") and s.can_write(" phr-zztest ")
    assert not s.can_write("")
    assert not s.can_write(None)


@pytest.mark.parametrize("name", ["PHR-TPL", "phr-tpl", "tpl", " Phr-Tpl ", "PHR-RTPL", "rtpl"])
def test_templates_never_writable(name):
    s = make()
    assert not s.can_write(name)
    assert s.is_template(name)


def test_batch_settings_defaults():
    s = Settings.from_env(TARGET)
    assert (s.batch_max, s.apply_workers, s.mcp_batch_max) == (100, 4, 20)
    assert make().batches_dir == make().home / "batches"


def test_batch_settings_are_read():
    s = Settings.from_env({**TARGET, "PHR_BATCH_MAX": "250", "PHR_APPLY_WORKERS": "8",
                           "PHR_MCP_BATCH_MAX": " 5 "})
    assert (s.batch_max, s.apply_workers, s.mcp_batch_max) == (250, 8, 5)


@pytest.mark.parametrize("var", ["PHR_BATCH_MAX", "PHR_APPLY_WORKERS", "PHR_MCP_BATCH_MAX"])
@pytest.mark.parametrize("raw", ["", "  ", "${user_config.x}"])
def test_empty_batch_setting_means_default(var, raw):
    s = Settings.from_env({**TARGET, var: raw})
    assert (s.batch_max, s.apply_workers, s.mcp_batch_max) == (100, 4, 20)


@pytest.mark.parametrize("var,val", [("PHR_APPLY_WORKERS", "0"), ("PHR_APPLY_WORKERS", "9"),
                                     ("PHR_APPLY_WORKERS", "-1"), ("PHR_BATCH_MAX", "x"),
                                     ("PHR_BATCH_MAX", "0"), ("PHR_BATCH_MAX", "1.5"),
                                     ("PHR_MCP_BATCH_MAX", "-3"), ("PHR_MCP_BATCH_MAX", "ten")])
def test_bad_batch_settings_refused(var, val):
    with pytest.raises(ValueError) as ei:
        Settings.from_env({**TARGET, var: val})
    assert var in str(ei.value)
    assert val not in str(ei.value)


@pytest.mark.parametrize("raw", ["", "  ", "${user_config.phr_initiate_release}"])
def test_initiate_release_default_and_env(raw):
    assert Settings.from_env(TARGET).initiate_release == "Client-Initiate"
    assert make().initiate_release == "Client-Initiate"
    assert Settings.from_env({**TARGET, "PHR_INITIATE_RELEASE": "CI-2"}).initiate_release == "CI-2"
    assert Settings.from_env({**TARGET, "PHR_INITIATE_RELEASE": " CI-2 "}).initiate_release == "CI-2"
    assert Settings.from_env({**TARGET, "PHR_INITIATE_RELEASE": raw}).initiate_release == "Client-Initiate"


# ------------------------------------------------------- org name or URL (ADR-0017)
@pytest.mark.parametrize("value, expected", [
    ("PeoplesHR", "PeoplesHR"),
    ("  PeoplesHR  ", "PeoplesHR"),
    ("my-org-2", "my-org-2"),
    ("https://dev.azure.com/PeoplesHR", "PeoplesHR"),
    ("https://dev.azure.com/PeoplesHR/", "PeoplesHR"),
    ("https://dev.azure.com/PeoplesHR//", "PeoplesHR"),
    ("https://dev.azure.com/PeoplesHR/Production-Customizations/_git/PHR-ABC", "PeoplesHR"),
    ("HTTPS://DEV.AZURE.COM/PeoplesHR", "PeoplesHR"),
    ("https://Dev.Azure.Com/PeoplesHR/", "PeoplesHR"),
    ("https://PeoplesHR.visualstudio.com", "PeoplesHR"),
    ("https://PeoplesHR.visualstudio.com/", "PeoplesHR"),
    ("https://PeoplesHR.VisualStudio.COM/Production-Customizations", "PeoplesHR"),
])
def test_org_accepts_name_or_url(value, expected):
    assert parse_org(value) == expected
    assert Settings.from_env({**TARGET, "ADO_ORG": value}).org == expected


@pytest.mark.parametrize("value", [
    "http://dev.azure.com/PeoplesHR",
    "https://dev.azure.com/",
    "https://dev.azure.com",
    "https://dev.azure.com.evil.example/PeoplesHR",
    "https://vssps.dev.azure.com/PeoplesHR",
    "https://evil.example/PeoplesHR",
    "https://a.b.visualstudio.com",
    "https://user:pw@dev.azure.com/PeoplesHR",
    "https://dev.azure.com:8443/PeoplesHR",
    "https://dev.azure.com/PeoplesHR?x=1",
    "https://dev.azure.com/bad_org!",
    "ftp://dev.azure.com/PeoplesHR",
    "dev.azure.com/PeoplesHR",
    "Peoples HR",
    "-leading-hyphen",
    "x" * 51,
    "https://dev.azure.com/" + "y" * 5000,
])
def test_org_rejects_anything_else_without_echoing_input(value):
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({**TARGET, "ADO_ORG": value})
    msg = str(ei.value)
    assert msg == ORG_ERROR   # a fixed message: the input is never echoed
    assert "ADO_ORG" in msg
    assert "ADO_PAT" not in msg   # run_tool maps ConfigErrors naming ADO_PAT to the PAT message


@pytest.mark.parametrize("name", ["ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE", "ADO_PAT"])
@pytest.mark.parametrize("key", ["ado_org_url", "ado_project", "phr_release_template", "phr_repo_template", "ado_pat"])
def test_unexpanded_user_config_counts_as_missing(name, key):
    raw = "${user_config." + key + "}"
    if name == "ADO_PAT":
        with pytest.raises(ConfigError) as ei:
            make().pat({"ADO_PAT": raw})
        assert "ADO_PAT" in str(ei.value) and "${" not in str(ei.value)
        return
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({**TARGET, name: raw})
    assert name in str(ei.value) and "${" not in str(ei.value)


def test_missing_message_points_to_setup():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({})
    assert "/phr-fleet:setup" in str(ei.value)


def test_repo_template_is_required_with_no_default():
    env = {k: v for k, v in TARGET.items() if k != "PHR_REPO_TEMPLATE"}
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(env)
    assert "PHR_REPO_TEMPLATE" in str(ei.value)
    with pytest.raises(TypeError):
        Settings(org="o", project="p", release_template="t")  # type: ignore[call-arg]


def test_repo_template_is_a_template():
    s = make()
    assert s.is_template("PHR-RTPL") and s.is_template("phr-tpl") and not s.is_template("PHR-ZZTEST")


def test_old_template_variable_is_never_read_and_named_as_renamed():
    env = {k: v for k, v in TARGET.items() if k != "PHR_RELEASE_TEMPLATE"}
    env["PHR_TEMPLATE"] = "PHR-OLD"
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(env)
    msg = str(ei.value)
    assert "PHR_RELEASE_TEMPLATE" in msg
    assert "PHR_TEMPLATE was renamed to PHR_RELEASE_TEMPLATE." in msg
    assert "PHR-OLD" not in msg


def test_rename_hint_only_when_old_variable_is_set():
    env = {k: v for k, v in TARGET.items() if k != "PHR_RELEASE_TEMPLATE"}
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(env)
    assert "renamed" not in str(ei.value)
    s = Settings.from_env({**TARGET, "PHR_TEMPLATE": "PHR-OLD"})
    assert s.release_template == "PHR-TPL"
