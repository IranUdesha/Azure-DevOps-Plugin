"""Batch record, plan from sheet, show, replace (Phase 6 Task 7). Fakes and tmp_path only."""
import hashlib
import json

import pytest
from openpyxl import Workbook

from phr_devops.core.plans import PlanStore, Step, StepSet
from phr_devops.core.settings import Settings
from phr_devops.toolsets.batch import batches as bt

CRED = "Passw0rd-LEAK-123"
HDR = ["client", "action", "sync", "deployment_group", "trigger_branch", "secrets",
       "allow_stage_removal", "allow_sync_loss", "notes"]


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


def book(path, clients, variables=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(HDR)
    for r in clients:
        ws.append(list(r))
    if variables is not None:
        t = wb.create_sheet("Variables")
        t.append(["client", "name", "value"])
        for r in variables:
            t.append(list(r))
    wb.save(path)
    return path


def _row(client, action="change", sync=None, dg=None):
    return [client, action, sync, dg, None, None, None, None, None]


@pytest.fixture
def world(monkeypatch):
    """collect_* return one step per client unless the client is in ``quiet``; ``live`` errors."""
    w = {"quiet": set(), "fail": {}, "calls": [], "live": []}

    def steps(inputs, text):
        name = "PHR-" + inputs["client"].upper().replace("PHR-", "")
        if name in w["quiet"]:
            return [StepSet([], unchanged=["all right"])]
        return [StepSet([Step("1", "ensure_release_synced", name, text.replace("{c}", name), "perm", {"t": name})],
                        [f"warn {name}"], {"1": "would_change"})]

    def onboard(ado, settings, inputs):
        w["calls"].append(("onboard", dict(inputs)))
        if inputs["client"] in w["fail"]:
            raise ValueError(w["fail"][inputs["client"]])
        return steps(inputs, "create {c} release")

    def change(ado, settings, inputs, *, sync, allow_stage_removal, allow_sync_loss):
        w["calls"].append(("change", dict(inputs), sync, allow_stage_removal, allow_sync_loss))
        if inputs["client"] in w["fail"]:
            raise ValueError(w["fail"][inputs["client"]])
        return steps(inputs, "sync adds stage 'UAT'" if sync else "{c} variables change")

    monkeypatch.setattr(bt, "collect_client_onboard", onboard)
    monkeypatch.setattr(bt, "collect_client_change", change)
    monkeypatch.setattr(bt, "check_sheet_live", lambda ado, s, sheet: list(w["live"]))
    return w


def snapshot(settings):
    return {str(p.relative_to(settings.home)) for p in settings.home.rglob("*") if p.is_file()} \
        if settings.home.exists() else set()


def three(tmp_path):
    return book(tmp_path / "s.xlsx", [_row("aaa"), _row("bbb"), _row("ccc", "onboard", dg="DG")],
                variables=[["aaa", "Region", "eu"]])


def test_batch_from_sheet_saves_one_plan_per_client(settings, world, tmp_path):
    path = three(tmp_path)
    batch, shown = bt.plan_batch_from_sheet(object(), settings, path)
    assert [e.client for e in batch.entries] == ["PHR-AAA", "PHR-BBB", "PHR-CCC"]
    assert batch.id.startswith("B") and bt.BATCH_ID_RE.fullmatch(batch.id)
    assert batch.source_name == "s.xlsx"
    assert batch.source_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (batch.org, batch.project, batch.release_template, batch.repo_template) == ("o", "Proj", "PHR-ABC", "PHR-ABC")
    store = PlanStore(settings.plans_dir)
    for e in batch.entries:
        raw = (settings.plans_dir / f"{e.plan_id}.json").read_bytes()
        assert e.plan_sha256 == hashlib.sha256(raw).hexdigest()
        assert store.load(e.plan_id).steps[0].target == e.client and e.steps == 1
    assert len(list(settings.plans_dir.glob("*.json"))) == 3
    assert bt.BatchStore(settings.batches_dir).load(batch.id) == batch
    assert shown["count"] == 3 and shown["confirm_format"] == "<batch id> <count>"
    onboard = [c for c in world["calls"] if c[0] == "onboard"][0]
    assert onboard[1] == {"client": "ccc" if False else "PHR-CCC", "deployment_group": "DG"}
    change = [c for c in world["calls"] if c[1]["client"] == "PHR-AAA"][0]
    assert change[1]["variables"] == {"Region": "eu"} and change[2:] == (True, False, False)


def test_any_row_error_saves_nothing(settings, world, tmp_path):
    bad = book(tmp_path / "bad.xlsx", [_row("aaa"), _row("bbb", "delete")])
    with pytest.raises(ValueError, match=r"Clients row 3: ") as ei:
        bt.plan_batch_from_sheet(object(), settings, bad)
    assert snapshot(settings) == set() and world["calls"] == []
    world["live"] = [bt.SheetError("Variables", 4, "nope")]
    with pytest.raises(ValueError, match="Variables row 4: nope"):
        bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    world["live"] = []
    world["fail"] = {"PHR-BBB": "PHR-BBB has no release definition"}
    with pytest.raises(ValueError, match="PHR-BBB.*no release definition"):
        bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert snapshot(settings) == set()


def test_error_list_is_capped(settings, world, monkeypatch, tmp_path):
    world["live"] = [bt.SheetError("Clients", n, "bad") for n in range(2, 400)]
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert str(ei.value).count("Clients row") == 200 and "198 more" in str(ei.value)


def test_count_ignores_clients_with_no_steps(settings, world, tmp_path):
    world["quiet"] = {"PHR-BBB"}
    batch, shown = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert batch.count == 2 and shown["count"] == 2 and shown["clients"] == 3
    quiet = [e for e in batch.entries if e.client == "PHR-BBB"][0]
    assert quiet.steps == 0 and (settings.plans_dir / f"{quiet.plan_id}.json").is_file()
    assert any("PHR-BBB" in line and "unchanged" in line for line in shown["client_lines"])


def test_show_groups_identical_changes(settings, world, tmp_path):
    batch, shown = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert "2 clients: sync adds stage 'UAT'" in shown["groups"]
    assert "1 client: create PHR-CCC release" in shown["groups"]
    assert (shown["new"], shown["existing"], shown["syncs"], shown["updates"]) == (1, 2, 2, 0)
    again = bt.batch_show(settings, batch.id)
    assert again["groups"] == shown["groups"]
    review = (settings.batches_dir / f"{batch.id}-review.txt").read_text(encoding="utf-8")
    assert shown["review_file"].endswith(f"{batch.id}-review.txt")
    assert "2 clients: sync adds stage 'UAT'" in review and "warn PHR-AAA" in review


def test_show_caps_but_review_file_is_complete(settings, world, tmp_path):
    rows = [_row(f"c{n:03d}", "change", "no") for n in range(120)]
    s2 = Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                  home=settings.home, batch_max=200)
    batch, shown = bt.plan_batch_from_sheet(object(), s2, book(tmp_path / "big.xlsx", rows))
    assert len(shown["client_lines"]) == 100 and shown["clients"] == 120
    assert shown["updates"] == 120
    review = (settings.batches_dir / f"{batch.id}-review.txt").read_text(encoding="utf-8")
    assert "PHR-C119" in review


def test_show_refuses_changed_plan_file(settings, world, tmp_path):
    batch, _ = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    p = settings.plans_dir / f"{batch.entries[0].plan_id}.json"
    p.write_text(p.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="changed since"):
        bt.batch_show(settings, batch.id)


def test_replace_makes_new_batch_superseding_old(settings, world, tmp_path):
    old, _ = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    path = settings.batches_dir / f"{old.id}.json"
    before = path.read_bytes()
    world["calls"].clear()
    new, shown = bt.plan_batch_replace(object(), settings, old.id, "bbb")
    assert path.read_bytes() == before
    assert new.id != old.id and new.supersedes == old.id
    by_old = {e.client: e for e in old.entries}
    for e in new.entries:
        if e.client == "PHR-BBB":
            assert e.plan_id != by_old[e.client].plan_id
        else:
            assert e == by_old[e.client]
    assert [c[1]["client"] for c in world["calls"]] == ["PHR-BBB"]
    assert shown["count"] == 3
    assert bt.BatchStore(settings.batches_dir).load(new.id).supersedes == old.id
    with pytest.raises(ValueError, match="not in batch"):
        bt.plan_batch_replace(object(), settings, old.id, "zzz")
    world["fail"] = {"PHR-AAA": "boom"}
    n = len(snapshot(settings))
    with pytest.raises(ValueError, match="PHR-AAA.*boom"):
        bt.plan_batch_replace(object(), settings, old.id, "aaa")
    assert len(snapshot(settings)) == n


def test_replace_replans_onboard_with_stored_inputs(settings, world, tmp_path):
    old, _ = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    world["calls"].clear()
    bt.plan_batch_replace(object(), settings, old.id, "PHR-CCC")
    assert world["calls"] == [("onboard", {"client": "PHR-CCC", "deployment_group": "DG"})]


def test_batch_record_has_no_secret_values(settings, world, tmp_path):
    bad = book(tmp_path / "cred.xlsx", [_row("aaa")], variables=[["aaa", "ConnStr", "Password=" + CRED]])
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_from_sheet(object(), settings, bad)
    assert CRED not in str(ei.value) and snapshot(settings) == set()
    ok = book(tmp_path / "ok.xlsx", [["aaa", "change", None, None, None, "db_pwd", None, None, None]],
              variables=[["aaa", "Region", "eu"]])
    batch, shown = bt.plan_batch_from_sheet(object(), settings, ok)
    text = (settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8")
    assert CRED not in text and "db_pwd" in text and json.loads(text)["entries"][0]["inputs"]["secrets"] == ["db_pwd"]


def test_store_refuses_bad_ids_and_duplicates(settings, world, tmp_path):
    store = bt.BatchStore(settings.batches_dir)
    for bad in ("../x", "B1", "x" * 5, "B20261207-093000-ZZZZZZ", ""):
        with pytest.raises(ValueError, match="Invalid batch id"):
            store.load(bad)
    batch, _ = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    with pytest.raises(FileExistsError):
        store.save(batch)
    batch.id = "../evil"
    with pytest.raises(ValueError, match="Invalid batch id"):
        store.save(batch)
    with pytest.raises(ValueError, match="not found"):
        store.load("B20261207-093000-d4e5f6")


def test_confirm_format_is_never_prefilled(settings, world, tmp_path):
    batch, shown = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert f"{batch.id} {batch.count}" not in json.dumps(shown)


# ------------------------------------------------------------------ final review M-1
@pytest.mark.parametrize("content", ['{"id": "%s"}', "[]", '"text"', "{not json",
                                     '{"id": "%s", "entries": [{"client": 1}]}', '{"id": "%s", "entries": 5}'])
def test_store_load_malformed_record_is_a_value_error(settings, content):
    bid = "B20261207-093000-d4e5f6"
    settings.batches_dir.mkdir(parents=True)
    (settings.batches_dir / f"{bid}.json").write_text(content.replace("%s", bid), encoding="utf-8")
    with pytest.raises(ValueError, match=f"batch record {bid} is malformed"):
        bt.BatchStore(settings.batches_dir).load(bid)


# ------------------------------------------------------------------ final review I-5
def test_sheet_reports_every_client_that_cannot_be_planned(settings, world, tmp_path):
    world["fail"] = {"PHR-AAA": "PHR-AAA has no release definition", "PHR-CCC": "PHR-CCC deployment group gone"}
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    msg = str(ei.value)
    assert "2 client(s) cannot be planned; no batch was saved" in msg
    assert "Clients row 2: PHR-AAA" in msg and "no release definition" in msg
    assert "Clients row 4: PHR-CCC" in msg and "deployment group gone" in msg
    assert "PHR-BBB" not in msg
    assert {c[1]["client"] for c in world["calls"]} == {"PHR-AAA", "PHR-BBB", "PHR-CCC"}   # all planned
    assert snapshot(settings) == set()


def test_sheet_ado_error_names_the_client(settings, world, monkeypatch, tmp_path):
    from phr_devops.core.ado import AdoError

    def change(ado, s, inputs, **kw):
        if inputs["client"] == "PHR-BBB":
            raise AdoError(503, "Service unavailable", "https://dev.azure.com/o/x")
        return [StepSet([Step("1", "ensure_release_synced", inputs["client"], "s", "p", {"t": 1})])]
    monkeypatch.setattr(bt, "collect_client_change", change)
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    assert "Clients row 3: PHR-BBB: HTTP 503: Service unavailable" in str(ei.value)
    assert snapshot(settings) == set()


def test_replace_ado_error_names_the_client(settings, world, monkeypatch, tmp_path):
    from phr_devops.core.ado import AdoError
    old, _ = bt.plan_batch_from_sheet(object(), settings, three(tmp_path))
    n = len(snapshot(settings))

    def change(ado, s, inputs, **kw):
        raise AdoError(500, "boom", "https://dev.azure.com/o/x")
    monkeypatch.setattr(bt, "collect_client_change", change)
    with pytest.raises(AdoError) as ei:
        bt.plan_batch_replace(object(), settings, old.id, "aaa")
    assert str(ei.value).startswith("PHR-AAA: HTTP 500: boom") and ei.value.status == 500
    assert len(snapshot(settings)) == n


# ------------------------------------------------------------------ final review I-1: batch_show
def test_show_names_plan_flags_and_blocked_or_pending_steps(settings, world, monkeypatch, tmp_path):
    def change(ado, s, inputs, *, sync, allow_stage_removal, allow_sync_loss):
        name = inputs["client"]
        state = {"PHR-AAA": "pending: needs repo PHR-AAA (created by an earlier step)",
                 "PHR-BBB": "blocked: an explicit Deny for PHR-BBB Readers"}.get(name, "would_change")
        return [StepSet([Step("1", "ensure_x", name, f"x {name}", "p", {"t": 1})], [], {"1": state})]
    monkeypatch.setattr(bt, "collect_client_change", change)
    path = book(tmp_path / "f.xlsx", [["aaa", "change", "yes", None, None, None, "yes", "yes", None],
                                      _row("bbb"), _row("ccc")])
    batch, shown = bt.plan_batch_from_sheet(object(), settings, path)
    pid = {e.client: e.plan_id for e in batch.entries}
    lines = shown["client_lines"]
    assert shown["blocked"] == 1
    assert lines[0].startswith("BLOCKED PHR-BBB:") and pid["PHR-BBB"] in lines[0]
    assert "step 1 blocked: an explicit Deny for PHR-BBB Readers" in lines[0]
    aaa = next(ln for ln in lines if "PHR-AAA" in ln)
    assert pid["PHR-AAA"] in aaa and "allow_stage_removal" in aaa and "allow_sync_loss" in aaa
    assert "step 1 pending: needs repo PHR-AAA" in aaa
    ccc = next(ln for ln in lines if "PHR-CCC" in ln)
    assert pid["PHR-CCC"] in ccc and "allow_" not in ccc and "pending" not in ccc
    review = (settings.batches_dir / f"{batch.id}-review.txt").read_text(encoding="utf-8")
    assert "blocked 1" in review and all(ln in review for ln in lines)   # one pending state: same line
    assert review.index("BLOCKED PHR-BBB") < review.index("PHR-AAA: change")


def test_show_caps_the_warnings(settings, world, tmp_path):
    rows = [_row(f"c{n:03d}", "change", "no") for n in range(120)]
    s2 = Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                  home=settings.home, batch_max=200)
    batch, shown = bt.plan_batch_from_sheet(object(), s2, book(tmp_path / "big.xlsx", rows))
    assert len(shown["warnings"]) == 100 and shown["more"]["warnings"] == 20


def test_show_puts_blocked_first_and_keeps_the_mcp_result_small(settings, world, monkeypatch, tmp_path):
    def change(ado, s, inputs, *, sync, allow_stage_removal, allow_sync_loss):
        name = inputs["client"]
        steps = [Step(str(i), "ensure_x", name, f"x{i} {name}", "p", {"t": 1}) for i in range(1, 16)]
        states = {str(i): f"pending: needs CI definition {name} (created by an earlier step)" for i in range(1, 15)}
        states["15"] = f"blocked: an explicit Deny for {name} Readers" if name == "PHR-C099" else "would_change"
        return [StepSet(steps, [], states)]
    monkeypatch.setattr(bt, "collect_client_change", change)
    rows = [_row(f"c{n:03d}", "change", "no") for n in range(100)]
    batch, shown = bt.plan_batch_from_sheet(object(), settings, book(tmp_path / "big.xlsx", rows))
    first = shown["client_lines"][0]
    assert first.startswith("BLOCKED PHR-C099:")
    assert first.index("blocked: an explicit Deny") < first.index("pending")       # blocked state first
    assert "13 more pending step(s): 2, 3" in first and first.count("needs CI definition") == 1   # summarised
    assert len(json.dumps(shown)) < 30_000
    review = (settings.batches_dir / f"{batch.id}-review.txt").read_text(encoding="utf-8")
    assert "step 1 pending: needs CI definition PHR-C000 (created by an earlier step)" in review   # complete
