import pytest

from phr_devops.toolsets.release.client_config import StageApprovals, make_client_config


def test_defaults_and_canonical_name():
    c = make_client_config("ril")
    assert c.name == "PHR-RIL" and c.ci_definition == "PHR-RIL" and c.source is None
    assert c.path is None and c.variables == {} and c.secrets == [] and c.approvals == {}
    assert make_client_config("phr-ril", ci_definition="Other").ci_definition == "Other"


def test_variables_are_stringified_and_none_becomes_empty():
    c = make_client_config("RIL", variables={"port": 4010, "api_endpoint": None, "flag": True})
    assert c.variables == {"port": "4010", "api_endpoint": "", "flag": "True"}


def test_invalid_client():
    with pytest.raises(ValueError, match="Invalid client"):
        make_client_config("bad name!")


def test_credential_like_variable_rejected():
    with pytest.raises(ValueError, match="looks like a credential: list it in secrets .name only.; "
                                         "values are set in Azure DevOps"):
        make_client_config("RIL", variables={"db_password": "x"})


def test_name_in_both_variables_and_secrets_rejected():
    with pytest.raises(ValueError, match="both variables and secrets"):
        make_client_config("RIL", variables={"cert_name": "x"}, secrets=["cert_name"])


def test_secrets_must_be_names_list():
    with pytest.raises(ValueError, match="secrets"):
        make_client_config("RIL", secrets="db_user_pw")
    with pytest.raises(ValueError, match="secrets"):
        make_client_config("RIL", secrets=[""])
    assert make_client_config("RIL", secrets=["a", "a", "b"]).secrets == ["a", "b"]


def test_variables_must_be_mapping():
    with pytest.raises(ValueError, match="variables"):
        make_client_config("RIL", variables=["a"])


def test_approvals_valid():
    c = make_client_config("RIL", approvals={
        "Deploy DB": {"pre": ["a@x.com", "b@x.com"], "mode": "ANY"},
        "Deploy Web": {"pre": [], "post": None}})
    assert c.approvals["Deploy DB"] == StageApprovals(pre=["a@x.com", "b@x.com"], post=None, mode="any")
    assert c.approvals["Deploy Web"].pre == [] and c.approvals["Deploy Web"].post is None


@pytest.mark.parametrize("approvals, match", [
    ({"S": {"mode": "some"}}, "mode must be 'all' or 'any'"),
    ({"S": {"pre": "a@x.com"}}, "list of email"),
    ({"S": {"pre": [1]}}, "email strings"),
    ({"S": {"pr": []}}, "unknown keys"),
    ({"S": "x"}, "must be a mapping"),
    (["S"], "mapping of stage"),
])
def test_approvals_invalid(approvals, match):
    with pytest.raises(ValueError, match=match):
        make_client_config("RIL", approvals=approvals)


def test_variable_groups():
    assert make_client_config("RIL", variable_groups={"Deploy Web": [23, "24"]}).variable_groups == {
        "Deploy Web": [23, 24]}
    for bad in ({"S": "23"}, {"S": ["x"]}, {"S": [True]}, [23]):
        with pytest.raises(ValueError):
            make_client_config("RIL", variable_groups=bad)


def test_other_argument_types():
    with pytest.raises(ValueError, match="deployment_group"):
        make_client_config("RIL", deployment_group=1.5)
    with pytest.raises(ValueError, match="trigger_branch"):
        make_client_config("RIL", trigger_branch=3)
    assert make_client_config("RIL", deployment_group="PHR-Production", trigger_branch="main").trigger_branch == "main"
