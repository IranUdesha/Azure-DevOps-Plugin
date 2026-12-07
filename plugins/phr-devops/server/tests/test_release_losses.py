"""What a template sync would drop from a client's live release definition (spec 6.1)."""
from phr_devops.toolsets.release.losses import sync_losses

SECRET_VALUE = "Sup3r-S3cret-Value-42"


def _env(name, **kw):
    return {"name": name, "variables": {}, **kw}


def test_sync_losses_refuses_stage_secret_and_release_group():
    cur = {"variableGroups": [3, 9], "environments": [{"name": "QA", "variables": {
        "pw": {"value": None, "isSecret": True}, "x": {"value": "1"}}}]}
    body = {"variableGroups": [3], "environments": [{"name": "QA", "variables": {}}]}
    refused, warned = sync_losses(cur, body)
    assert any("secret variable 'pw'" in r for r in refused) and any("9" in r for r in refused)
    assert "stage 'QA': secret variable 'pw' would be dropped (its value cannot be restored)" in refused
    assert not any("'3'" in r or " 3 " in r for r in refused)
    assert any("'x'" in w for w in warned)


def test_secret_kept_as_secret_is_not_a_loss_but_made_plain_is():
    cur = {"environments": [_env("QA", variables={"pw": {"value": None, "isSecret": True}})]}
    kept = {"environments": [_env("QA", variables={"pw": {"value": None, "isSecret": True}})]}
    assert sync_losses(cur, kept) == ([], [])
    plain = {"environments": [_env("QA", variables={"pw": {"value": ""}})]}
    refused, _warned = sync_losses(cur, plain)
    assert refused == ["stage 'QA': secret variable 'pw' would be dropped (its value cannot be restored)"]


def test_non_secret_variable_changes_warn_by_name_only():
    cur = {"environments": [_env("QA", variables={"port": {"value": "8443"}, "same": {"value": "a"},
                                                  "gone": {"value": "b"}})]}
    body = {"environments": [_env("QA", variables={"port": {"value": "9000"}, "same": {"value": "a"}})]}
    refused, warned = sync_losses(cur, body)
    assert refused == []
    assert any("'port'" in w and "changed" in w for w in warned)
    assert any("'gone'" in w and "removed" in w for w in warned)
    assert not any("'same'" in w for w in warned)
    assert "8443" not in " ".join(warned) and "9000" not in " ".join(warned)


def test_stage_gates_conditions_schedules_warn_ignoring_ids():
    gates = {"id": 11, "gatesOptions": {"timeout": 15}, "gates": [{"tasks": [{"taskId": "t1"}]}]}
    cur = {"environments": [_env("QA", preDeploymentGates=gates, postDeploymentGates={"id": 12, "gates": []},
                                 conditions=[{"name": "ReleaseStarted", "conditionType": 1}],
                                 schedules=[{"jobId": "j", "startHours": 2}])]}
    same = {"environments": [_env("QA", preDeploymentGates={**gates, "id": 0},
                                  postDeploymentGates={"id": 0, "gates": []},
                                  conditions=[{"name": "ReleaseStarted", "conditionType": 1}],
                                  schedules=[{"jobId": "j", "startHours": 2}])]}
    assert sync_losses(cur, same) == ([], [])
    other = {"environments": [_env("QA", preDeploymentGates={"id": 0, "gates": []},
                                   postDeploymentGates={"id": 0, "gates": []},
                                   conditions=[], schedules=[])]}
    refused, warned = sync_losses(cur, other)
    assert refused == []
    joined = " | ".join(warned)
    for key in ("preDeploymentGates", "conditions", "schedules"):
        assert key in joined
    assert "postDeploymentGates" not in joined


def test_task_ids_in_gates_are_compared():
    a = {"environments": [_env("QA", preDeploymentGates={"id": 1, "gates": [{"tasks": [{"taskId": "t1"}]}]})]}
    b = {"environments": [_env("QA", preDeploymentGates={"id": 1, "gates": [{"tasks": [{"taskId": "t2"}]}]})]}
    assert sync_losses(a, b)[1]


def test_removed_stage_is_left_to_allow_stage_removal():
    # Final review M-10: the removal itself is gated by allow_stage_removal (not refused here),
    # but the secret variables it takes with it are named in a warning (names only).
    cur = {"environments": [_env("Old", variables={"pw": {"value": SECRET_VALUE, "isSecret": True},
                                                   "db_pwd": {"value": None, "isSecret": True},
                                                   "plain": {"value": "1"}},
                                 schedules=[{"startHours": 1}]), _env("Gone")]}
    body = {"environments": [_env("New")]}
    refused, warned = sync_losses(cur, body)
    assert refused == []
    assert warned == ["stage 'Old' is removed: its secret variable(s) 'db_pwd', 'pw' are lost "
                      "(their values cannot be restored)"]
    assert SECRET_VALUE not in " ".join(warned)


def test_no_secret_value_in_messages():
    cur = {"environments": [_env("QA", variables={"pw": {"value": SECRET_VALUE, "isSecret": True},
                                                  "x": {"value": SECRET_VALUE}})]}
    refused, warned = sync_losses(cur, {"environments": [_env("QA")]})
    assert refused and warned
    assert SECRET_VALUE not in " ".join(refused + warned)


def test_missing_keys_are_empty():
    assert sync_losses({}, {}) == ([], [])
    assert sync_losses({"environments": [{"name": "QA"}]}, {"environments": [{"name": "QA"}]}) == ([], [])
