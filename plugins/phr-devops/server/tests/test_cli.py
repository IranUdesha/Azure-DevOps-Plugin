import pytest

from phr_devops import cli


def test_parser_has_no_settings_option():
    parser = cli.build_parser()
    help_text = parser.format_help()
    assert "--settings" not in help_text
    assert "phr-release.yaml" not in help_text


def test_write_commands_and_clients_dir_are_gone():
    parser = cli.build_parser()
    help_text = parser.format_help()
    assert "--clients-dir" not in help_text
    for cmd in ("create", "update", "sync"):
        with pytest.raises(SystemExit):
            parser.parse_args([cmd, "PHR-X"])
    for cmd in ("list", "show", "export", "rollback"):
        assert cmd in help_text


def test_list_without_pat_fails_before_network(capsys):
    assert cli.main(["list"]) == 2
    err = capsys.readouterr().err
    assert "ADO_PAT" in err


def test_list_without_target_variables_fails_before_network(monkeypatch, capsys):
    monkeypatch.delenv("ADO_ORG")
    monkeypatch.delenv("ADO_PROJECT")
    monkeypatch.setenv("ADO_PAT", "dummy-not-a-token")
    rc = cli.main(["list"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "ADO_ORG" in err and "ADO_PROJECT" in err
    assert "PHR_TEMPLATE" not in err


def test_help_works_without_any_settings(monkeypatch, capsys):
    for name in ("ADO_ORG", "ADO_PROJECT", "PHR_TEMPLATE"):
        monkeypatch.delenv(name)
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    assert "ADO_ORG" in capsys.readouterr().out
