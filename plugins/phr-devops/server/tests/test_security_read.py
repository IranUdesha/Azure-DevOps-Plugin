from phr_devops.core.ado import AdoError
from phr_devops.toolsets.security import service

V = "https://v"


class FakeAdo:
    vssps = V
    org_api = "https://o"
    project = "Proj"

    def __init__(self, nmembers=2):
        self.n = nmembers

    def get_json(self, url, params=None):
        if url == "https://o/projects/Proj":
            return {"id": "pid"}
        if url == f"{V}/graph/descriptors/pid":
            return {"value": "scp.abc"}
        if url == f"{V}/graph/memberships/vssgp.ril":
            assert params == {"direction": "down"}
            return {"value": [{"memberDescriptor": f"aad.u{i}"} for i in range(self.n)]}
        if url == f"{V}/graph/users/aad.u0":
            return {"displayName": "A", "principalName": "a@x.com"}
        if url == f"{V}/graph/groups/vssgp.child":
            return {"displayName": "Child", "principalName": "[P]\\Child"}
        raise AdoError(404, "nf", url)

    def get_paged(self, url, params=None, key="value"):
        assert params == {"scopeDescriptor": "scp.abc"}
        return [
            {"displayName": "PHR-RIL Approvers", "principalName": "[P]\\PHR-RIL Approvers",
             "description": "d", "descriptor": "vssgp.ril"},
            {"displayName": "PHR-ABC Approvers", "descriptor": "vssgp.other"},
        ]


def test_show_groups_filters_and_resolves():
    r = service.show_groups(FakeAdo(), "ril")
    assert r["count"] == 1
    g = r["groups"][0]
    assert g["displayName"] == "PHR-RIL Approvers" and g["memberCount"] == 2
    assert g["members"][0]["principalName"] == "a@x.com"
    assert g["members"][1] == {"descriptor": "aad.u1", "kind": "user", "unresolved": True}


def test_member_cap():
    g = service.show_groups(FakeAdo(nmembers=60), "RIL")["groups"][0]
    assert len(g["members"]) == 50 and "60" in g["membersTruncated"]


def test_group_member_uses_groups_endpoint():
    m = service._resolve_member(FakeAdo(), "vssgp.child")
    assert m["kind"] == "group" and m["displayName"] == "Child"
