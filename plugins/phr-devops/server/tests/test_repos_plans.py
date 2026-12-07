"""Repos plans (Phase 5 Task 1): ensure_repo and ensure_repo_seed against a fake ADO."""
import base64
import hashlib
import json

import pytest

from phr_devops.core.ado import AdoError, RevisionConflict
from phr_devops.core.plans import PlanStore, execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.repos import plans as rp

CORE = "https://dev.azure.com/o/p/_apis"
ORG_API = "https://dev.azure.com/o/_apis"
SECRET = "sup3r-s3cret-PAT-value"


def sha1(data):
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


class FakeAdo:
    """Models: repos by name (case-insensitive) with server-assigned ids, refs with a
    prefix filter, Items/Commits/Trees/Blobs at a commit, Pushes with oldObjectId zeros
    (409 when the ref already exists), Repositories - Create (409 on a duplicate)."""
    core, org_api, project = CORE, ORG_API, "p"

    def __init__(self):
        self.repos = {}        # upper name -> {id, name, defaultBranch?, refs: {ref: commit}}
        self.commits = {}      # commit id -> {"tree": tree id, "files": {path: (bytes, mode)}}
        self.writes = []
        self.reads = []
        self.on_blob = None        # hook: called on every blob GET (simulates a slow download)
        self.items_skip = set()    # paths Items - List leaves out (a truncated listing)
        self.push_error = None     # exception raised by the push POST
        self._n = 0
        self.add_repo("PHR-ABC")
        self.set_template({"/README.md": b"PHR-ABC readme\r\n", "/src/app.cfg": b"name=abc\n",
                           "/img/logo.png": b"\x89PNG\x00\x01\x02", "/bin/latin1.txt": "caf\xe9".encode("latin-1"),
                           "/bom.txt": b"\xef\xbb\xbfhello", "/other.txt": b"nothing here"})

    def _id(self, prefix):
        self._n += 1
        return f"{prefix}{self._n:04d}"

    def add_repo(self, name, disabled=False):
        r = {"id": self._id("repo-"), "name": name, "refs": {}, "isDisabled": disabled}
        self.repos[name.upper()] = r
        return r

    def set_template(self, files, branch="refs/heads/main", modes=None):
        modes = modes or {}
        commit = self._id("c") + "0" * 30
        self.commits[commit] = {"tree": self._id("t") + "1" * 30,
                                "files": {p: (b, modes.get(p, "100644")) for p, b in files.items()}}
        tpl = self.repos["PHR-ABC"]
        tpl["defaultBranch"] = branch
        tpl["refs"][branch] = commit
        tpl["refs"].setdefault(branch + "-old", "dead" * 10)
        return commit

    def _repo(self, key):
        for r in self.repos.values():
            if r["id"] == key or r["name"].upper() == str(key).upper():
                return r
        raise AdoError(404, "repo not found", key)

    # ---------------------------------------------------------------- reads
    def get_json(self, url, params=None):
        self.reads.append((url, dict(params or {})))
        if url == f"{ORG_API}/projects/p":
            return {"id": "proj-guid", "name": "p"}
        tail = url[len(CORE) + len("/git/repositories/"):]
        parts = tail.split("/")
        repo = self._repo(parts[0].replace("%2F", "/"))
        if len(parts) == 1:
            out = {k: v for k, v in repo.items() if k != "refs"}
            return out
        if parts[1] == "commits":
            c = self.commits[parts[2]]
            return {"commitId": parts[2], "treeId": c["tree"]}
        if parts[1] == "trees":
            c = next(c for c in self.commits.values() if c["tree"] == parts[2])
            entries, dirs = [], set()
            for p, (b, mode) in c["files"].items():
                segs = p.strip("/").split("/")
                for i in range(1, len(segs)):
                    dirs.add("/".join(segs[:i]))
                entries.append({"objectId": sha1(b), "relativePath": p.strip("/"), "mode": mode,
                                "gitObjectType": "commit" if mode == "160000" else "blob", "size": len(b)})
            entries += [{"objectId": "tree" + d, "relativePath": d, "mode": "40000",
                         "gitObjectType": "tree", "size": 0} for d in sorted(dirs)]
            return {"objectId": parts[2], "treeEntries": entries}
        raise AdoError(404, "nope", url)

    def get_paged(self, url, params=None, key="value"):
        self.reads.append((url, dict(params or {})))
        tail = url[len(CORE) + len("/git/repositories/"):]
        parts = tail.split("/")
        repo = self._repo(parts[0])
        if parts[1] == "refs":
            flt = (params or {}).get("filter")
            prefix = "refs/" + flt if flt else ""
            return [{"name": n, "objectId": c} for n, c in sorted(repo["refs"].items()) if n.startswith(prefix)]
        if parts[1] == "items":
            assert params["versionDescriptor.versionType"] == "commit"
            c = self.commits[params["versionDescriptor.version"]]
            out, dirs = [{"path": "/", "isFolder": True, "gitObjectType": "tree", "objectId": c["tree"]}], set()
            for p, (b, mode) in c["files"].items():
                segs = p.strip("/").split("/")
                for i in range(1, len(segs)):
                    dirs.add("/" + "/".join(segs[:i]))
                if p in self.items_skip:
                    continue
                out.append({"path": p, "objectId": sha1(b), "isSymLink": mode == "120000",
                            "gitObjectType": "commit" if mode == "160000" else "blob"})
            out += [{"path": d, "isFolder": True, "gitObjectType": "tree"} for d in sorted(dirs)]
            return out
        raise AdoError(404, "nope", url)

    def get_bytes(self, url, params=None, max_bytes=None):
        self.reads.append((url, dict(params or {})))
        assert params == {"$format": "octetstream"}
        if self.on_blob:
            self.on_blob()
        oid = url.rsplit("/", 1)[1]
        for c in self.commits.values():
            for b, _m in c["files"].values():
                if sha1(b) == oid:
                    if max_bytes is not None and len(b) > max_bytes:
                        raise AdoError(200, "too large", url)
                    return b
        raise AdoError(404, "no blob", url)

    # --------------------------------------------------------------- writes
    def post_json(self, url, body, params=None):
        self.writes.append(("POST", url, body))
        if url == f"{CORE}/git/repositories":
            if body["name"].upper() in self.repos:
                raise RevisionConflict(409, "exists", url)
            assert body["project"] == {"id": "proj-guid"}
            r = self.add_repo(body["name"])
            return {"id": r["id"], "name": r["name"]}
        if url.endswith("/pushes"):
            if self.push_error:
                raise self.push_error
            repo = self._repo(url.split("/")[-2])
            ref = body["refUpdates"][0]
            if ref["oldObjectId"] != "0" * 40 or ref["name"] in repo["refs"]:
                raise RevisionConflict(409, "ref moved", url)
            files = {}
            for ch in body["commits"][0]["changes"]:
                nc = ch["newContent"]
                if nc["contentType"] != "base64encoded":
                    raise AdoError(400, "test fake accepts base64encoded only", url)
                data = base64.b64decode(nc["content"], validate=True)
                files[ch["item"]["path"]] = (data, "100644")
            commit = self._id("c") + "2" * 30
            tpl_commit = self.repos["PHR-ABC"]["refs"][self.repos["PHR-ABC"]["defaultBranch"]]
            tpl_files = self.commits[tpl_commit]["files"]
            same = ({p: b for p, (b, _m) in files.items()} == {p: b for p, (b, _m) in tpl_files.items()}
                    and all(m == "100644" for _b, m in tpl_files.values()))   # a push loses modes
            tree = self.commits[tpl_commit]["tree"] if same else self._id("t") + "3" * 30
            self.commits[commit] = {"tree": tree, "files": files}
            repo["refs"][ref["name"]] = commit
            repo.setdefault("defaultBranch", ref["name"])
            return {"pushId": 7, "commits": [{"commitId": commit, "treeId": tree}],
                    "refUpdates": [{"name": ref["name"], "newObjectId": commit}]}
        raise AssertionError(f"unexpected POST {url}")

    def put_json(self, url, body, params=None):
        raise AssertionError("no PUT expected")

    def patch_json(self, url, body, params=None):
        raise AssertionError("no PATCH expected")


def make_settings(tmp_path, **kw):
    base = dict(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                home=tmp_path / "home", write_targets=("PHR-ZZTEST",))
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def ado():
    return FakeAdo()


def apply(ado, settings, plan_id):
    return combined.apply_plan_id(ado, settings, plan_id)


def plan_text(settings, plan_id):
    return (settings.plans_dir / f"{plan_id}.json").read_text(encoding="utf-8")


# ---------------------------------------------------------------------- tests
def test_kinds_and_registry(settings):
    assert rp.KINDS == ("ensure_repo", "ensure_repo_seed")
    assert set(rp.registry(settings)) == set(rp.KINDS)
    reg = combined.build_registry(settings)
    assert {"ensure_repo", "ensure_repo_seed"} <= set(reg)


def test_is_text():
    assert rp.is_text(b"plain\r\nCRLF") and rp.is_text(b"\xef\xbb\xbfbom") and rp.is_text("é".encode())
    assert not rp.is_text(b"a\x00b") and not rp.is_text(b"\xe9\xff")


def test_plan_without_writes(ado, settings):
    plan, result = rp.plan_repo_create(ado, settings, "zztest")
    assert ado.writes == []
    assert [s.kind for s in plan.steps] == ["ensure_repo", "ensure_repo_seed"]
    s1, s2 = plan.steps
    for s in plan.steps:
        assert s.target == s.params["target"] == s.params["repo_name"] == "PHR-ZZTEST"
        assert s.params["repo_template"] == "PHR-ABC" and s.params["org"] == "o"
    assert s2.params["template_branch"] == "refs/heads/main"
    assert s2.params["template_commit"] == ado.repos["PHR-ABC"]["refs"]["refs/heads/main"]
    assert s2.params["file_count"] == 6
    assert result["steps"][1]["state"].startswith("pending: needs repo PHR-ZZTEST (created by an earlier step)")
    assert result["unchanged"] == [] and result["plan_id"] == plan.id
    saved = PlanStore(settings.plans_dir).load(plan.id)
    assert [s.to_dict() for s in saved.steps] == [s.to_dict() for s in plan.steps]
    # nothing body-like in the plan: no file contents, no file list
    text = plan_text(settings, plan.id)
    assert "readme" not in text and "/src/app.cfg" not in text


def test_files_mentioning_template_and_warnings(ado, settings):
    _plan, result = rp.plan_repo_create(ado, settings, "zztest")
    files = {f["path"]: f["where"] for f in result["files_mentioning_template"]}
    assert files == {"/README.md": ["content"], "/src/app.cfg": ["content"]}
    w = " ".join(result["warnings"]["PHR-ZZTEST"])
    assert "copied as-is and nothing is rewritten" in w
    assert "best-effort" in w and "content scan limited" not in w


def test_path_mentions(ado, settings):
    ado.set_template({"/ABC/x.txt": b"x", "/y.txt": b"y"})
    _plan, result = rp.plan_repo_create(ado, settings, "zztest")
    assert result["files_mentioning_template"] == [{"path": "/ABC/x.txt", "where": ["path"]}]


def test_content_scan_cap(ado, settings, monkeypatch):
    monkeypatch.setattr(rp, "SCAN_MAX_FILES", 2)
    _plan, result = rp.plan_repo_create(ado, settings, "zztest")
    assert any(w.startswith("content scan limited") for w in result["warnings"]["PHR-ZZTEST"])


def test_dry_run_check_reports_pending_without_crash(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    res = execute(plan, combined.build_registry(settings), ado)
    assert [r.status for r in res] == ["would_change", "pending"]
    assert res[1].detail.startswith("pending: needs repo PHR-ZZTEST")
    assert ado.writes == []


def test_apply_creates_and_seeds(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    out = apply(ado, settings, plan.id)
    assert [r["status"] for r in out] == ["changed", "changed"]
    assert [w[1] for w in ado.writes] == [f"{CORE}/git/repositories",
                                         f"{CORE}/git/repositories/{ado.repos['PHR-ZZTEST']['id']}/pushes"]
    body = ado.writes[1][2]
    assert body["refUpdates"] == [{"name": "refs/heads/main", "oldObjectId": "0" * 40}]
    assert body["commits"][0]["comment"] == "Initial commit from template PHR-ABC"
    kinds = {c["item"]["path"]: c["newContent"]["contentType"] for c in body["commits"][0]["changes"]}
    assert set(kinds.values()) == {"base64encoded"} and len(kinds) == 6
    assert out[1]["result"]["tree_matches_template"] is True and out[1]["result"]["file_count"] == 6
    assert "content" not in json.dumps(out[1]["result"])


def test_apply_reads_tree_at_the_stored_commit(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.reads.clear()
    apply(ado, settings, plan.id)
    commit = plan.steps[1].params["template_commit"]
    items = [p for u, p in ado.reads if u.endswith("/items")]
    assert items and all(p["versionDescriptor.version"] == commit
                         and p["versionDescriptor.versionType"] == "commit" for p in items)


def test_replan_unchanged_and_reapply_no_writes(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    apply(ado, settings, plan.id)
    n = len(ado.writes)
    plan2, result2 = rp.plan_repo_create(ado, settings, "zztest")
    assert plan2.steps == [] and result2["unchanged"] == ["PHR-ZZTEST"]
    out = apply(ado, settings, plan.id)
    assert [r["status"] for r in out] == ["unchanged", "unchanged"]
    assert out[1]["detail"] == "repo already has commits; not seeded"
    assert len(ado.writes) == n


def test_existing_repo_with_commits_is_unchanged(ado, settings):
    r = ado.add_repo("PHR-ZZTEST")
    r["refs"]["refs/tags/v1"] = "f" * 40          # any ref counts, tags too
    del ado.repos["PHR-ABC"]["defaultBranch"]      # a broken template must not block a seeded client
    ado.reads.clear()
    _plan, result = rp.plan_repo_create(ado, settings, "zztest")
    assert result["steps"] == [] and result["unchanged"] == ["PHR-ZZTEST"]
    assert not any("/items" in u or "/blobs/" in u for u, _p in ado.reads)
    assert rp.steps_repo_create(ado, settings, "zztest") == []


def test_existing_empty_repo_only_seeds(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    assert [s.kind for s in plan.steps] == ["ensure_repo_seed"] and plan.steps[0].id == "1"
    apply(ado, settings, plan.id)
    assert [w[1].endswith("/pushes") for w in ado.writes] == [True]


def test_branch_appears_between_plan_and_apply_no_push(ado, settings):
    r = ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    step = plan.steps[0]
    r["refs"]["refs/tags/t"] = "e" * 40
    with pytest.raises(ValueError, match="repo is no longer empty; not seeded"):
        rp.RepoEnsurer(settings).apply(step, ado)
    assert ado.writes == []


def test_late_race_ref_appears_during_blob_downloads(ado, settings):
    r = ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.on_blob = lambda: r["refs"].setdefault("refs/heads/someone", "a" * 40)
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "repo is no longer empty; not seeded" in out[0]["detail"]
    assert ado.writes == []


def test_items_missing_a_file_is_refused(ado, settings):
    ado.items_skip = {"/other.txt"}
    with pytest.raises(ValueError, match="Items and Trees disagree"):
        rp.plan_repo_create(ado, settings, "zztest")


def test_items_truncated_between_plan_and_apply_no_push(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.items_skip = {"/img/logo.png"}
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "Items and Trees disagree" in out[0]["detail"]
    assert ado.writes == []


def test_body_limit(ado, settings, monkeypatch):
    monkeypatch.setattr(rp, "MAX_BODY_BYTES", 500)
    with pytest.raises(ValueError, match="base64 push body"):
        rp.plan_repo_create(ado, settings, "zztest")
    assert rp.estimated_body_bytes([rp._Entry("/a", "x", 3)]) >= 4


def test_body_limit_at_apply(ado, settings, monkeypatch):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    monkeypatch.setattr(rp, "estimated_body_bytes", lambda files: 0)
    monkeypatch.setattr(rp, "MAX_BODY_BYTES", 300)
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "push body is" in out[0]["detail"]
    assert ado.writes == []


def test_push_timeout_says_it_may_have_been_applied(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.push_error = TimeoutError("read timed out")
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed"
    assert "the push may have been applied: check repo PHR-ZZTEST before re-planning" in out[0]["detail"]
    ado.push_error = AdoError(503, "unavailable", "u")
    out = apply(ado, settings, plan.id)
    assert "may have been applied" in out[0]["detail"]


def test_network_error_before_push_says_nothing_was_pushed(ado, settings):
    import requests
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")

    def drop():
        raise requests.ConnectionError("Remote end closed connection without response")
    ado.on_blob = drop
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed"
    assert "network error while reading before the push (ConnectionError" in out[0]["detail"]
    assert "nothing was pushed" in out[0]["detail"]
    assert "may have been applied" not in out[0]["detail"]
    assert not [w for w in ado.writes if w[1].endswith("/pushes")]


def test_connection_drop_on_push_says_it_may_have_been_applied(ado, settings):
    import requests
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.push_error = requests.ConnectionError("Remote end closed connection without response")
    out = apply(ado, settings, plan.id)
    assert "the push may have been applied" in out[0]["detail"]


def test_repo_without_name_is_refused(ado, settings, monkeypatch):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    real = rp._get_repo
    monkeypatch.setattr(rp, "_get_repo", lambda a, n: {k: v for k, v in (real(a, n) or {}).items()
                                                       if k != "name"} or None)
    with pytest.raises(ValueError, match="has no name"):
        rp.RepoEnsurer(settings).apply(plan.steps[0], ado)
    assert ado.writes == []


def test_seed_content_mismatch_fails(ado, settings, monkeypatch):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    real = ado.post_json

    def other_tree(url, body, params=None):
        out = real(url, body, params)
        out["commits"][0]["treeId"] = "f" * 40
        return out
    monkeypatch.setattr(ado, "post_json", other_tree)
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed"
    assert "seed content differs from the template; check repo PHR-ZZTEST before re-planning" in out[0]["detail"]


def test_exec_bit_tree_difference_is_a_warning(ado, settings):
    ado.set_template({"/run.sh": b"#!/bin/sh\n", "/a.txt": b"a"}, modes={"/run.sh": "100755"})
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    out = apply(ado, settings, plan.id)
    assert out[1]["status"] == "changed" and out[1]["result"]["tree_matches_template"] is False
    assert "executable bit" in out[1]["result"]["warning"]


def test_stale_template_refused(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.set_template({"/new.txt": b"new"})
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "changed"
    assert out[1]["status"] == "failed" and "template changed: create a new plan" in out[1]["detail"]
    assert not any(w[1].endswith("/pushes") for w in ado.writes)


def test_blob_mismatch_refused(ado, settings, monkeypatch):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    real = ado.get_bytes
    monkeypatch.setattr(ado, "get_bytes", lambda u, p=None, max_bytes=None: real(u, p, max_bytes) + b"!")
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "does not match its object id" in out[0]["detail"]
    assert ado.writes == []


def test_repo_create_409_is_a_failure_not_changed(ado, settings, monkeypatch):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    step = plan.steps[0]
    real_get = rp._get_repo
    calls = {"n": 0}

    def racing(a, name):   # first lookup misses, then someone else creates it
        calls["n"] += 1
        if calls["n"] == 1:
            ado.add_repo("PHR-ZZTEST")
            return None
        return real_get(a, name)
    monkeypatch.setattr(rp, "_get_repo", racing)
    with pytest.raises(ValueError, match="already exists .*nothing was created"):
        rp.RepoEnsurer(settings).apply(step, ado)
    assert len(ado.writes) == 1   # one POST, not retried


def test_repo_appearing_before_create_is_a_failure(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ado.add_repo("PHR-ZZTEST")
    with pytest.raises(ValueError, match="appeared after the check"):
        rp.RepoEnsurer(settings).apply(plan.steps[0], ado)
    assert ado.writes == []


def test_write_guard_non_allowed_target(ado, tmp_path):
    s_plan = make_settings(tmp_path, write_targets=("PHR-ZZTEST",))
    plan, _ = rp.plan_repo_create(ado, s_plan, "zztest")
    s_apply = make_settings(tmp_path, write_targets=("PHR-OTHER",))
    out = combined.apply_plan_id(ado, s_apply, plan.id)
    assert out[0]["status"] == "failed" and "write guard" in out[0]["detail"]
    assert ado.writes == []
    with pytest.raises(ValueError, match="write guard"):
        rp.plan_repo_create(ado, s_plan, "ril")


def test_template_is_never_a_target(ado, tmp_path):
    s = make_settings(tmp_path, write_targets=("PHR-ZZTEST", "PHR-ABC"))
    with pytest.raises(ValueError, match="repo template"):
        rp.plan_repo_create(ado, s, "abc")
    with pytest.raises(ValueError, match="repo template"):
        rp.steps_repo_create(ado, s, "phr-abc")
    # a hand-made step pointing at the template is refused through the registry
    plan, _ = rp.plan_repo_create(ado, s, "zztest")
    for st in plan.steps:
        st.target = st.params["target"] = st.params["repo_name"] = "PHR-ABC"
    res = execute(plan, combined.build_registry(s), ado, apply=True, audit_dir=tmp_path / "audit")
    assert res[0].status == "failed" and "repo template" in res[0].detail
    # the registry's guard wrapper refuses the apply itself, before the ensurer runs
    reg = combined.build_registry(s)
    for st in plan.steps:
        with pytest.raises(PermissionError, match="never a write target"):
            reg[st.kind].apply(st, ado)
    assert ado.writes == []


def test_settings_changed_refused(ado, settings, tmp_path):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    other = make_settings(tmp_path, repo_template="PHR-TPL")
    out = combined.apply_plan_id(ado, other, plan.id)
    assert out[0]["status"] == "failed" and "different target" in out[0]["detail"]
    assert ado.writes == []


@pytest.mark.parametrize("files, modes, match", [
    ({"/a": b"x", "/link": b"target"}, {"/link": "120000"}, "symlink /link"),
    ({"/a": b"x", "/sub": b"s"}, {"/sub": "160000"}, "submodule /sub"),
])
def test_symlinks_and_submodules_refused(ado, settings, files, modes, match):
    ado.set_template(files, modes=modes)
    with pytest.raises(ValueError, match=match):
        rp.plan_repo_create(ado, settings, "zztest")
    assert not list(settings.plans_dir.glob("*.json")) if settings.plans_dir.exists() else True


def test_limits(ado, settings, monkeypatch):
    monkeypatch.setattr(rp, "MAX_FILES", 3)
    with pytest.raises(ValueError, match="6 files, above the limit of 3"):
        rp.plan_repo_create(ado, settings, "zztest")
    monkeypatch.setattr(rp, "MAX_FILES", 2000)
    monkeypatch.setattr(rp, "MAX_FILE_BYTES", 10)
    with pytest.raises(ValueError, match="per-file limit: /README.md"):
        rp.plan_repo_create(ado, settings, "zztest")
    monkeypatch.setattr(rp, "MAX_FILE_BYTES", 1000)
    monkeypatch.setattr(rp, "MAX_TOTAL_BYTES", 20)
    with pytest.raises(ValueError, match="above the .* limit for one initial push"):
        rp.plan_repo_create(ado, settings, "zztest")
    assert rp.MAX_TOTAL_BYTES == 20 and ado.writes == []


def test_limit_constants():
    assert (rp.MAX_TOTAL_BYTES, rp.MAX_FILES, rp.MAX_FILE_BYTES) == (50 * 2**20, 2000, 25 * 2**20)
    assert (rp.SCAN_MAX_FILE_BYTES, rp.SCAN_MAX_FILES) == (rp.MAX_FILE_BYTES, rp.MAX_FILES)


def test_lfs_and_exec_warnings(ado, settings):
    ado.set_template({"/.gitattributes": b"*.bin filter=lfs diff=lfs merge=lfs -text\n",
                      "/big.bin": b"version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 9\n",
                      "/run.sh": b"#!/bin/sh\n"}, modes={"/run.sh": "100755"})
    _plan, result = rp.plan_repo_create(ado, settings, "zztest")
    w = " ".join(result["warnings"]["PHR-ZZTEST"])
    assert "Git LFS" in w and "/big.bin" in w and "/.gitattributes" in w
    assert "executable bit is lost" in w and "/run.sh" in w


def test_refs_prefix_collision_picks_exact_branch(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    assert plan.steps[1].params["template_commit"] != "dead" * 10


def test_empty_template_refused(ado, settings):
    del ado.repos["PHR-ABC"]["defaultBranch"]
    with pytest.raises(ValueError, match="no default branch"):
        rp.plan_repo_create(ado, settings, "zztest")


def test_steps_repo_create_returns_both_steps(ado, settings):
    steps = rp.steps_repo_create(ado, settings, "PHR-zztest")
    assert [s.kind for s in steps] == ["ensure_repo", "ensure_repo_seed"]
    assert ado.writes == [] and not settings.plans_dir.exists()


def test_missing_param_fails_closed(ado, settings):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    step = plan.steps[1]
    del step.params["template_hash"]
    with pytest.raises(ValueError, match="missing"):
        rp.RepoEnsurer(settings).check(step, ado)


def test_no_secrets_in_plan_or_output(ado, settings, monkeypatch):
    monkeypatch.setenv("ADO_PAT", SECRET)
    ado.set_template({"/cfg.txt": f"token={SECRET}".encode()})
    plan, result = rp.plan_repo_create(ado, settings, "zztest")
    out = apply(ado, settings, plan.id)
    for text in (plan_text(settings, plan.id), json.dumps(result), json.dumps(out)):
        assert SECRET not in text


def test_template_given_as_code_is_protected(ado, tmp_path):
    s = make_settings(tmp_path, repo_template="ABC", release_template="PHR-REL",
                      write_targets=("PHR-ZZTEST", "PHR-ABC"))
    with pytest.raises(ValueError, match="repo template"):
        rp.plan_repo_create(ado, s, "PHR-ABC")


def test_guard_not_template_right_before_each_write(ado, settings, monkeypatch):
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    ens = rp.RepoEnsurer(settings)
    monkeypatch.setattr(ens, "_verify_step", lambda step: None)
    for st in plan.steps:
        st.params["repo_name"] = "PHR-ABC"   # resolves to the template repo
    with pytest.raises(PermissionError, match="it is a template"):
        _create_template(ens, plan.steps[0], ado)
    with pytest.raises(PermissionError, match="it is a template"):
        ens._apply_seed(plan.steps[1], ado)   # resolves to the template repo: refused before any read of its refs

    assert ado.writes == []


def _create_template(ens, step, ado):
    # The template repo exists, so make the lookup miss to reach the create path.
    real = rp._get_repo
    try:
        rp._get_repo = lambda a, n: None
        return ens._apply_repo(step, ado)
    finally:
        rp._get_repo = real


def test_empty_push_response_fails_closed(ado, settings, monkeypatch):
    ado.add_repo("PHR-ZZTEST")
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    real = ado.post_json

    def empty(url, body, params=None):
        real(url, body, params)
        return {}
    monkeypatch.setattr(ado, "post_json", empty)
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "seed content differs" in out[0]["detail"]


def test_pending_at_apply_fails_and_does_not_push(ado, settings, tmp_path, monkeypatch):
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)   # apply re-checks pending
    plan, _ = rp.plan_repo_create(ado, settings, "zztest")
    plan.steps = plan.steps[1:]        # seed without ensure_repo: the repo never appears
    res = execute(plan, combined.build_registry(settings), ado, apply=True, audit_dir=tmp_path / "audit")
    assert res[0].status == "failed" and "pending" in res[0].detail
    assert ado.writes == []


def test_collect_repo_create_states_and_unchanged(ado, settings):
    s = rp.collect_repo_create(ado, settings, "zztest", first_id=5)
    assert [st.id for st in s.steps] == ["5", "6"]
    assert set(s.states) == {"5", "6"}
    assert s.states["5"] == "would_change"
    assert s.states["6"].startswith("pending: needs repo PHR-ZZTEST")
    assert ado.writes == [] and not settings.plans_dir.exists()
    execute(new_plan("t", s.steps), combined.build_registry(settings), ado, apply=True,
            audit_dir=settings.audit_dir)
    again = rp.collect_repo_create(ado, settings, "zztest")
    assert again.steps == [] and again.unchanged and again.states == {}


def test_collect_repo_create_keeps_seed_for_an_empty_repo(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    s = rp.collect_repo_create(ado, settings, "zztest")
    assert [st.kind for st in s.steps] == ["ensure_repo_seed"] and s.steps[0].id == "1"
    assert s.states == {"1": "would_change"} and s.unchanged
