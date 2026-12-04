"""core.redact: shared secret patterns, scrub and mask_definition (no network)."""
import json

import pytest

from phr_devops.core import plans
from phr_devops.core.redact import (
    MASK,
    SECRET_NAME_STRICT,
    SECRET_NAME_WIDE,
    SECRET_VALUE_RE,
    mask_definition,
    scrub,
)

DUMMY = "dummy-not-a-token"


@pytest.mark.parametrize("name", [
    "db_password", "PASSWORD", "AppPoolPassword", "clientSecret", "secret_value", "my_token_x",
    "ado_pat", "ADO_PAT", "ADO-PAT", "adoPat", "myPatValue", "adoPAT", "pat",
    "connectionstring", "ConnectionString", "connection_string", "privatekey", "private_key",
    "sshkey", "ssh-key", "api_key", "apiKey", "db_user_pw", "credentials",
])
def test_wide_matches(name):
    assert SECRET_NAME_WIDE.search(name)


@pytest.mark.parametrize("name", [
    "scriptPath", "SCRIPT_PATH", "filePath", "Report_Path", "site_folder_path", "pattern",
    "compat", "dispatch", "WebsitePhysicalPath", "pwsh", "db_user", "site_name", "keepme",
])
def test_wide_does_not_match(name):
    assert not SECRET_NAME_WIDE.search(name)


@pytest.mark.parametrize("name, hit", [
    ("db_user_pw", True), ("admin_password", True), ("api_key", True), ("my_token", True),
    ("db_password_hint", False), ("password_policy", False), ("ado_pat", False), ("site_name", False),
])
def test_strict_only_matches_name_endings(name, hit):
    assert bool(SECRET_NAME_STRICT.search(name)) is hit


@pytest.mark.parametrize("value", [
    "Server=x;Password=y;", "Data Source=x;Pwd=y", "-password hunter2", "token=abc",
    "sqlcmd -S x -U sa -P hunter2", "tool --pass hunter2",
])
def test_value_re_matches(value):
    assert SECRET_VALUE_RE.search(value)


@pytest.mark.parametrize("value", ["plain text", "Server=x;Database=y;", "C:\\sites\\app"])
def test_value_re_ignores_plain(value):
    assert not SECRET_VALUE_RE.search(value)


def test_scrub_masks_pat_and_caps(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)
    out = scrub(f"echo {DUMMY} " + "x" * 1000, cap=100)
    assert DUMMY not in out and len(out) == 100 and out.endswith("...")
    assert scrub("short") == "short"


def test_scrub_ignores_short_pat(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "abc")
    assert scrub("abc def") == "abc def"


def test_mask_definition_every_level_and_inputs():
    d = {
        "revision": 5,
        "variables": {"db_password": {"value": "v1"}, "conn": {"value": "Server=x;Password=y;"},
                      "site": {"value": "keep-1"}, "s": {"value": "v0", "isSecret": True}},
        "environments": [{
            "variables": {"stage_token": {"value": "v2"}, "plain": {"value": "keep-2"}},
            "deployPhases": [{
                "variables": {"phase_secret": {"value": "v3"}},
                "workflowTasks": [{"inputs": {"AppPoolPassword": "v4", "arguments": "-p v5",
                                              "scriptPath": "keep-3"},
                                   "overrideInputs": {"apiKey": "v6"}}]}]}],
        "process": {"phases": [{"steps": [{"inputs": {"ado_pat": "v7"}}]}]},
    }
    out = mask_definition(d)
    text = json.dumps(out)
    for leak in ("v0", "v1", "Password=y", "v2", "v3", "v4", "v5", "v6", "v7"):
        assert leak not in text, leak
    for keep in ("keep-1", "keep-2", "keep-3"):
        assert keep in text
    assert out["variables"]["db_password"]["value"] == MASK
    assert out["variables"]["s"]["value"].startswith("<secret")
    assert "revision" not in out
    assert d["variables"]["db_password"]["value"] == "v1"  # deep copy


def test_mask_definition_tolerates_odd_shapes():
    out = mask_definition({"variables": {"a": None, "b": "str"}, "inputs": None,
                           "x": [{"inputs": {"k": None}}]})
    assert out["variables"] == {"a": None, "b": "str"}


def test_validate_params_still_strict():
    plans.validate_params({"db_password_hint": "x", "ado_pat": "y", "pattern": 1})
    with pytest.raises(ValueError):
        plans.validate_params({"nested": {"admin_password": "x"}})
