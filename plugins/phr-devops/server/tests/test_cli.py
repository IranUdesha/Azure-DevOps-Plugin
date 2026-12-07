import json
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
    for cmd in ("list", "show", "export", "plans", "plan-show", "plan-rollback", "apply"):
        assert cmd in help_text
    with pytest.raises(SystemExit):
        parser.parse_args(["rollback", "PHR-X"])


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
    assert "PHR_RELEASE_TEMPLATE" not in err


def test_help_works_without_any_settings(monkeypatch, capsys):
    for name in ("ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE"):
        monkeypatch.delenv(name)
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    assert "ADO_ORG" in capsys.readouterr().out


# ---------------------------------------------------------------- plans and apply
from phr_devops.core.plans import PlanStore, Step, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.release import plans as release_plans


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("PHR_DEVOPS_HOME", str(tmp_path))
    monkeypatch.setenv("ADO_PAT", "dummy-not-a-token")
    monkeypatch.setattr(cli, "AdoClient", lambda *a, **k: object())
    return tmp_path


def _save(home, with_inputs=True):
    params = {"client": "PHR-ZZTEST", "target": "PHR-ZZTEST", "target_revision": 3}
    if with_inputs:
        params["inputs"] = {"client": "PHR-ZZTEST", "variables": {"SECRETLOOKING": "hunter2-value"}}
    step = Step("1", "ensure_release_updated", "PHR-ZZTEST", "update PHR-ZZTEST: 1 change",
                "Release Management: Edit release pipeline", params)
    plan = new_plan("Release update: 1 client(s)", [step], route="local")
    PlanStore(Settings.from_env().plans_dir).save(plan)
    return plan


def test_plans_lists_newest_first(home, capsys):
    a = _save(home)
    b = _save(home)
    assert cli.main(["plans"]) == 0
    out = capsys.readouterr().out
    first, second = sorted([a.id, b.id], reverse=True)
    assert out.index(first) < out.index(second)
    assert "Release update" in out


def test_plan_show_hides_inputs(home, capsys):
    plan = _save(home)
    assert cli.main(["plan-show", plan.id]) == 0
    out = capsys.readouterr().out
    assert "update PHR-ZZTEST" in out and "target_revision" in out
    assert "hunter2-value" not in out and "SECRETLOOKING" not in out


def test_plan_show_unknown_id(home, capsys):
    assert cli.main(["plan-show", "20260101-000000-abcdef"]) == 1


def test_plan_rollback_prints_id_and_text(home, monkeypatch, capsys):
    plan = _save(home)
    seen = {}

    def fake(ado, settings, client, backup_file):
        seen["args"] = (client, backup_file)
        return plan, {"plan_id": plan.id}
    monkeypatch.setattr(release_plans, "plan_rollback", fake)
    assert cli.main(["plan-rollback", "PHR-ZZTEST", "--backup", "b.json"]) == 0
    out = capsys.readouterr().out
    assert seen["args"] == ("PHR-ZZTEST", "b.json")
    assert plan.id in out and "update PHR-ZZTEST" in out


def test_plan_rollback_value_error(home, monkeypatch, capsys):
    def fake(*a):
        raise ValueError("no backups for PHR-ZZTEST")
    monkeypatch.setattr(release_plans, "plan_rollback", fake)
    assert cli.main(["plan-rollback", "PHR-ZZTEST"]) == 1
    assert "no backups" in capsys.readouterr().err


def _fake_apply(results, calls):
    def fake(ado, settings, plan, *, continue_on_error=False):   # registry.apply_plan: a loaded plan
        calls.append((plan.id, continue_on_error))
        return results
    return fake


OK = [{"step_id": "1", "status": "changed", "detail": "done", "result": {"backup": "/b/x.json"}}]


def test_apply_with_confirm_prints_details(home, monkeypatch, capsys):
    plan = _save(home)
    calls = []
    res = [{"step_id": "1", "status": "unchanged", "detail": "exists; not created by this apply",
            "result": {}}]
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(res, calls))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1", "--continue-on-error"]) == 0
    assert calls == [(plan.id, True)]
    assert "exists; not created by this apply" in capsys.readouterr().out


def test_apply_prompt_correct_id_and_count(home, monkeypatch, capsys):
    plan = _save(home)
    calls = []
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(OK, calls))
    asked = []

    def answer(prompt=""):
        asked.append(prompt)
        return f"{plan.id} 1"
    monkeypatch.setattr("builtins.input", answer)
    assert cli.main(["apply", plan.id]) == 0
    out = capsys.readouterr().out
    assert calls and "update PHR-ZZTEST" in out and "/b/x.json" in out
    assert "1 client(s)" in asked[0] and "PHR-ZZTEST" in asked[0]


@pytest.mark.parametrize("answer", ["yes", "", "PHR-ZZTEST", "{id}", "{id} 2", "{id} 0", "x 1"])
def test_apply_prompt_wrong_answer_aborts(home, monkeypatch, capsys, answer):
    plan = _save(home)
    calls = []
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(OK, calls))
    monkeypatch.setattr("builtins.input", lambda prompt="": answer.replace("{id}", plan.id))
    assert cli.main(["apply", plan.id]) == 1
    assert calls == [] and "Aborted" in capsys.readouterr().out


@pytest.mark.parametrize("count", ["2", "0", "one"])
def test_apply_confirm_flag_wrong_count_exits_1_and_writes_nothing(home, monkeypatch, capsys, count):
    plan = _save(home)
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} {count}"]) == 1
    captured = capsys.readouterr()
    assert "nothing was applied" in captured.err and "Aborted" in captured.out


def test_apply_confirm_flag_applies_and_does_not_prompt(home, monkeypatch, capsys):
    plan = _save(home)
    calls = []
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(OK, calls))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("must not prompt"))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1"]) == 0
    assert calls == [(plan.id, False)]


def test_apply_has_no_yes_flag(home):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["apply", "20260101-000000-abcdef", "--yes"])


def test_apply_eof_aborts(home, monkeypatch):
    plan = _save(home)
    calls = []
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(OK, calls))

    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert cli.main(["apply", plan.id]) == 1
    assert calls == []


@pytest.mark.parametrize("status", ["failed", "skipped"])
def test_apply_nonzero_on_failed_or_skipped(home, monkeypatch, capsys, status):
    plan = _save(home)
    res = [{"step_id": "1", "status": "changed", "detail": "", "result": {}},
           {"step_id": "2", "status": status, "detail": "boom", "result": {}}]
    monkeypatch.setattr(combined, "apply_plan", _fake_apply(res, []))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1"]) == 1
    assert "boom" in capsys.readouterr().out


def test_apply_unknown_plan(home, capsys):
    assert cli.main(["apply", "20260101-000000-abcdef", "--confirm", "20260101-000000-abcdef 1"]) == 1


def test_apply_without_pat_is_config_error(home, monkeypatch, capsys):
    plan = _save(home)
    monkeypatch.delenv("ADO_PAT")
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1"]) == 2
    assert "ADO_PAT" in capsys.readouterr().err


def test_apply_refuses_plan_without_target_up_front(home, monkeypatch, capsys):
    plan = _save(home)
    path = Settings.from_env().plans_dir / f"{plan.id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["steps"][0]["params"]["target"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1"]) == 1
    err = capsys.readouterr().err
    assert "create a new plan" in err and "nothing was applied" in err


def test_apply_refuses_a_template_target_up_front(home, monkeypatch, capsys):
    plan = _save(home)
    monkeypatch.setenv("PHR_RELEASE_TEMPLATE", "PHR-ZZTEST")
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    assert cli.main(["apply", plan.id, "--confirm", f"{plan.id} 1"]) == 1
    assert "release template" in capsys.readouterr().err


def test_write_targets_is_ignored_with_a_notice(home, monkeypatch, capsys):
    monkeypatch.setenv("PHR_WRITE_TARGETS", "PHR-OTHER")
    assert cli.main(["plans"]) == 0
    assert "PHR_WRITE_TARGETS is no longer used (ADR-0020)" in capsys.readouterr().err


def test_invalid_batch_setting_is_a_config_error(home, monkeypatch, capsys):
    monkeypatch.setenv("PHR_APPLY_WORKERS", "9")
    assert cli.main(["plans"]) == 2
    assert "PHR_APPLY_WORKERS" in capsys.readouterr().err
