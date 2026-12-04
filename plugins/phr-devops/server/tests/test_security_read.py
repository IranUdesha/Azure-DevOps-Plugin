import pytest

from phr_devops.core.ado import AdoError
from phr_devops.toolsets.security import service

V = "https://v"
PREVIEW = {"api-version": "7.1-preview.1"}


class FakeAdo:
    vssps = V
    org_api = "https://o"
    project = "Proj"

    def __init__(self, nmembers=2, groups=None, fail_members=None, fail_user=None):
        self.n = nmembers
        self.groups = groups
        self.fail_members = fail_members
        self.fail_user = fail_user
        self.calls = []  # (url, params)

    def get_json(self, url, params=None):
        self.calls.append((url, params))
        if url == "https://o/projects/Proj":
            return {"id": "pid"}
        if url == f"{V}/graph/descriptors/pid":
            return {"value": "scp.abc"}
        if "/graph/memberships/" in url:
            if self.fail_members:
                raise AdoError(self.fail_members, "x", url)
            if url.endswith("vssgp.ril"):
                return {"value": [{"memberDescriptor": f"aad.u{i}"} for i in range(self.n)]}
            return {"value": []}
        if url == f"{V}/graph/users/aad.u0":
            return {"displayName": "A", "principalName": "a@x.com"}
        if url == f"{V}/graph/groups/vssgp.child":
            return {"displayName": "Child", "principalName": "[P]\\Child"}
        if self.fail_user and "/graph/users/" in url:
            raise AdoError(self.fail_user, "x", url)
        raise AdoError(404, "nf", url)

    def get_paged(self, url, params=None, key="value"):
        self.calls.append((url, params))
        assert params["scopeDescriptor"] == "scp.abc"
        return self.groups or [
            {"displayName": "PHR-RIL Approvers", "principalName": "[P]\\PHR-RIL Approvers",
             "description": "d", "descriptor": "vssgp.ril"},
            {"displayName": "PHR-ABC Approvers", "descriptor": "vssgp.other"},
        ]


def test_show_groups_filters_and_resolves():
    ado = FakeAdo()
    r = service.show_groups(ado, "ril")
    assert r["count"] == 1
    g = r["groups"][0]
    assert g["displayName"] == "PHR-RIL Approvers" and g["memberCount"] == 2
    assert g["members"][0]["principalName"] == "a@x.com"
    assert g["members"][1] == {"descriptor": "aad.u1", "kind": "user", "unresolved": True,
                               "unresolvedReason": "404"}
    graph = [(u, p) for u, p in ado.calls if u.startswith(V)]
    assert graph and all(p["api-version"] == "7.1-preview.1" for _, p in graph)
    assert not any(p and "api-version" in p for u, p in ado.calls if u.startswith("https://o"))
    memberships = [p for u, p in ado.calls if "/graph/memberships/" in u][0]
    assert memberships == {"direction": "down", **PREVIEW}
    paged = [p for u, p in ado.calls if u.endswith("/graph/groups")][0]
    assert paged == {"scopeDescriptor": "scp.abc", **PREVIEW}


def test_group_filter_is_prefix_with_boundary():
    groups = [{"displayName": n, "descriptor": None} for n in
              ["PHR-ABC Approvers", "PHR-AB Approvers", "PHR-AB", "XPHR-AB Team"]]
    groups.append({"displayName": "Contributors",
                   "principalName": "[Production-Customizations]\\PHR-AB Contributors"})
    names = [g["displayName"] for g in
             service.show_groups(FakeAdo(groups=groups), "AB")["groups"]]
    assert names == ["PHR-AB Approvers", "PHR-AB", "Contributors"]
    ril = [{"displayName": "PHR-RIL Approvers"}, {"displayName": "PHR-RIL"}]
    assert service.show_groups(FakeAdo(groups=ril), "RIL")["count"] == 2


def test_member_cap():
    g = service.show_groups(FakeAdo(nmembers=60), "RIL")["groups"][0]
    assert len(g["members"]) == 50 and "60" in g["membersTruncated"]


def test_group_member_uses_groups_endpoint():
    ado = FakeAdo()
    m = service._resolve_member(ado, "vssgp.child")
    assert m["kind"] == "group" and m["displayName"] == "Child"
    assert ado.calls[0][1] == PREVIEW


def test_resolve_member_reraises_auth_errors():
    for status in (401, 403):
        with pytest.raises(AdoError):
            service._resolve_member(FakeAdo(fail_user=status), "aad.u9")


def test_lookup_budget():
    groups = [{"displayName": f"PHR-RIL G{i}", "descriptor": "vssgp.ril"} for i in range(5)]
    r = service.show_groups(FakeAdo(nmembers=50, groups=groups), "RIL")
    assert r["truncated"] is True
    members = [m for g in r["groups"] for m in g["members"]]
    assert sum(1 for m in members if m.get("unresolvedReason") == "lookup budget") == 50
    assert len(members) == 250
    assert all(m.get("kind") in ("user", "group") for m in members)


def test_memberships_error_per_group():
    r = service.show_groups(FakeAdo(fail_members=500), "RIL")
    assert r["groups"][0]["membersError"] == "500" and r["groups"][0]["members"] == []
    with pytest.raises(AdoError):
        service.show_groups(FakeAdo(fail_members=403), "RIL")
