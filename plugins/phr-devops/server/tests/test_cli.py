import pytest
from pathlib import Path

from phr_devops import cli
from phr_devops.toolsets.release.client_config import client_files


def test_parser_has_no_settings_option():
    parser = cli.build_parser()
    help_text = parser.format_help()
    assert "--settings" not in help_text
    assert "phr-release.yaml" not in help_text


def test_sync_all_uses_clients_dir(tmp_path):
    (tmp_path / "PHR-A.yaml").write_text("name: PHR-A\n", encoding="utf-8")
    (tmp_path / "PHR-B.yml").write_text("name: PHR-B\n", encoding="utf-8")
    (tmp_path / "_example.yaml").write_text("name: PHR-X\n", encoding="utf-8")
    args = cli.build_parser().parse_args(["sync", "--all", "--clients-dir", str(tmp_path)])
    assert args.all is True
    assert args.clients_dir == tmp_path
    assert [p.name for p in client_files(args.clients_dir)] == ["PHR-A.yaml", "PHR-B.yml"]
    assert [p.name for p in cli._client_paths(args)] == ["PHR-A.yaml", "PHR-B.yml"]


def test_clients_dir_defaults_to_clients():
    args = cli.build_parser().parse_args(["sync", "--all"])
    assert args.clients_dir == Path("clients")


def test_client_files_missing_dir(tmp_path):
    assert client_files(tmp_path / "nope") == []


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
