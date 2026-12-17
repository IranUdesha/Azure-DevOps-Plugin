"""End-to-end plan/apply against a fake Azure DevOps client (no network)."""
import json
from pathlib import Path

from phr_fleet.toolsets.release import service
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets.release.client_config import make_client_config

FIXTURE = Path(__file__).parent / "fixtures" / "PHR-ABC.json"


class FakeAdo:
    def __init__(self):
        self.defs = {"PHR-ABC": json.loads(FIXTURE.read_text(encoding="utf-8-sig"))}
        self.puts, self.posts = [], []

    def find_release_definition(self, name):
        d = self.defs.get(name)
        return json.loads(json.dumps(d)) if d else None

    def get_build_definition(self, name):
        return {"id": 600, "name": name, "project": {"id": "cca706a2-6c9d-4d09-ba3b-63aa85ce4972"}}

    def get_deployment_group(self, name):
        return {"id": 470}

    def resolve_identity(self, email):
        return "id-" + email

    def create_release_definition(self, body):
        self.posts.append(body)
        body = json.loads(json.dumps(body))
        body.update(id=77, revision=1)
        for i, e in enumerate(body["environments"]):
            e["id"] = 200 + i
        self.defs[body["name"]] = body
        return body

    def update_release_definition(self, body):
        self.puts.append(body)
        body = json.loads(json.dumps(body))
        body["revision"] += 1
        self.defs[body["name"]] = body
        return body


def _cfg():
    return make_client_config(
        "xyz", secrets=["db_user_pw", "dab_db_user_pw", "api_key"], trigger_branch="main",
        variables={"client_name": "xyz", "site_name": "xyz.peopleshr.com", "port": 4010,
                   "db_name": "PHR_XYZ_PROD", "db_server_name": "xyz-db01", "db_server_ip": "10.0.0.6", "dab_server_name": "xyz-dab01",
                   "web_server_name": "xyz-web01", "job_server_name": "xyz-job01"})


def test_create_then_sync_roundtrip(tmp_path, capsys):
    settings = Settings(org="test-org", project="Test Project", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "home")
    ado = FakeAdo()
    cfg = _cfg()

    plan = service.plan_create(ado, settings, cfg)
    assert plan.ok, plan.errors
    service.apply_plan(ado, settings, plan)
    assert ado.posts and "PHR-ABC" not in json.dumps(ado.posts[0])

    # duplicate create is refused
    assert not service.plan_create(ado, settings, cfg).ok

    # server never returns secrets
    for v in ado.defs["PHR-XYZ"]["variables"].values():
        if v.get("isSecret"):
            v["value"] = None

    plan = service.plan_sync(ado, settings, cfg)
    assert plan.ok, plan.errors
    seen = []
    capsys.readouterr()
    res = service.apply_plan(ado, settings, plan, on_backup=seen.append)
    assert capsys.readouterr().out == ""                                          # nothing on stdout
    assert ado.puts[-1]["id"] == 77
    assert list((tmp_path / "home" / "backups" / "PHR-XYZ").glob("*.json"))      # backup written
    assert seen and res["_backup"] == str(seen[0]) and seen[0].is_file()

    backup_file = next((tmp_path / "home" / "backups" / "PHR-XYZ").glob("*.json"))
    rb = service.plan_rollback(ado, "PHR-XYZ", backup_file)
    assert rb.body["revision"] == ado.defs["PHR-XYZ"]["revision"]


def test_sync_refuses_template_itself(tmp_path):
    settings = Settings(org="test-org", project="Test Project", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "home")
    cfg = _cfg()
    cfg.name = "PHR-ABC"
    assert not service.plan_sync(FakeAdo(), settings, cfg).ok
