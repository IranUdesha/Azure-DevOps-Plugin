"""Spreadsheet reader, live checks and template (Phase 6 Task 6). Workbooks are built in tmp_path."""
import csv
import hashlib

import pytest
from openpyxl import Workbook, load_workbook

from phr_fleet.core.ado import AdoError
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets.batch import sheet as sh

CLIENTS_HDR = ["client", "action", "sync", "deployment_group", "trigger_branch", "secrets",
               "allow_stage_removal", "allow_sync_loss", "notes"]
CRED = "Passw0rd-LEAK-123"


def make_book(path, clients=(), variables=None, approvals=None, groups=None, clients_hdr=CLIENTS_HDR):
    wb = Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(list(clients_hdr))
    for r in clients:
        ws.append(list(r))
    for title, hdr, rows in (("Variables", ["client", "name", "value"], variables),
                             ("Approvals", ["client", "stage", "pre", "post", "mode"], approvals),
                             ("VariableGroups", ["client", "stage", "group_ids"], groups)):
        if rows is not None:
            t = wb.create_sheet(title)
            t.append(hdr)
            for r in rows:
                t.append(list(r))
    wb.save(path)
    return path


def read(tmp_path, **kw):
    return sh.read_sheet(make_book(tmp_path / "s.xlsx", **kw), max_rows=100)


def msgs(sheet):
    return [(e.tab, e.row, e.message) for e in sheet.errors]


def test_reads_all_tabs(tmp_path):
    s = read(tmp_path,
             clients=[["ril", "onboard", None, "DG-RIL", "main", "db_pwd;api_key ", None, None, "ignored"],
                      ["PHR-ABX", "change", "no", None, None, None, "yes", "yes", None]],
             variables=[["ril", "Region", "eu"], ["PHR-RIL", "Port", 8080]],
             approvals=[["ril", "Prod", "a@x.com; b@x.com", "c@x.com", "sequence"], ["ril", "QA", None, "none", None]],
             groups=[["ril", "Prod", "12;13.0"], ["ril", "QA", 7]])
    assert s.errors == []
    a, b = s.rows
    assert (a.row, a.client, a.action, a.sync) == (2, "PHR-RIL", "onboard", False)
    assert (a.deployment_group, a.trigger_branch) == ("DG-RIL", "main")
    assert a.secrets == ["db_pwd", "api_key"] and a.variables == {"Region": "eu", "Port": "8080"}
    assert a.approvals == {"Prod": {"pre": ["a@x.com", "b@x.com"], "post": ["c@x.com"], "mode": "sequence"},
                           "QA": {"post": [], "mode": "all"}}
    assert a.variable_groups == {"Prod": [12, 13], "QA": [7]}
    assert (b.row, b.client, b.action, b.sync, b.allow_stage_removal, b.allow_sync_loss) == \
        (3, "PHR-ABX", "change", False, True, True)
    assert b.approvals == {} and b.variables == {}
    assert s.sha256 == hashlib.sha256((tmp_path / "s.xlsx").read_bytes()).hexdigest()


def test_change_sync_defaults_yes(tmp_path):
    s = read(tmp_path, clients=[["ril", "change"]])
    assert s.errors == [] and s.rows[0].sync is True


def test_cell_types_normalised(tmp_path):
    s = read(tmp_path, clients_hdr=[" Client ", "ACTION", " Sync", "deployment_group", "trigger_branch", "secrets",
                                    "allow_stage_removal", "allow_sync_loss", "notes"],
             clients=[["ril", " Change ", " yes ", 12.0, None, None, True, "NO", None],
                      [None] * 9, [" ", None, None, None, None, None, None, None, None]],
             variables=[["ril", "Port", 12.0]])
    assert s.errors == []
    (r,) = s.rows
    assert r.deployment_group == "12" and r.sync is True and r.allow_stage_removal is True
    assert r.allow_sync_loss is False and r.variables == {"Port": "12"}


def test_bad_boolean_and_action(tmp_path):
    s = read(tmp_path, clients=[["ril", "change", "maybe"], ["abx", "delete"]])
    assert [(e.tab, e.row) for e in s.errors] == [("Clients", 2), ("Clients", 3)]


def test_duplicate_client_after_canonicalisation(tmp_path):
    s = read(tmp_path, clients=[["ril", "change"], ["abx", "change"], ["PHR-RIL", "change"]])
    dups = [e for e in s.errors if "duplicate" in e.message.lower()]
    assert len(dups) == 1 and dups[0].message == "duplicate client PHR-RIL: rows 2, 4" and dups[0].row == 4
    assert [r.client for r in s.rows] == ["PHR-ABX"]   # a duplicated client yields no row


def test_invalid_client_name(tmp_path):
    s = read(tmp_path, clients=[["bad name!", "change"]])
    assert len(s.errors) == 1 and s.errors[0].row == 2 and s.rows == []


def test_other_tabs_must_reference_listed_clients(tmp_path):
    s = read(tmp_path, clients=[["ril", "change"]], variables=[["zzz", "A", "1"]],
             approvals=[["zzz", "Prod", "a@x.com", None, None]], groups=[["zzz", "Prod", "1"]])
    assert sorted((e.tab, e.row) for e in s.errors) == [("Approvals", 2), ("VariableGroups", 2), ("Variables", 2)]


def test_csv_bom_ok_and_semicolon_refused(tmp_path):
    p = tmp_path / "c.csv"
    p.write_bytes(("\ufeff" + ",".join(CLIENTS_HDR) + "\r\nril,change,,,,,,,\r\n").encode("utf-8"))
    s = sh.read_sheet(p, max_rows=10)
    assert s.errors == [] and s.rows[0].client == "PHR-RIL" and s.rows[0].row == 2
    q = tmp_path / "d.csv"
    q.write_text(";".join(CLIENTS_HDR) + "\nril;change\n", encoding="utf-8")
    with pytest.raises(ValueError, match="semicolon"):
        sh.read_sheet(q, max_rows=10)


def test_missing_clients_tab_or_headers(tmp_path):
    wb = Workbook()
    wb.active.title = "Other"
    wb.save(tmp_path / "a.xlsx")
    with pytest.raises(ValueError, match="Clients"):
        sh.read_sheet(tmp_path / "a.xlsx", max_rows=5)
    make_book(tmp_path / "b.xlsx", clients_hdr=["client", "sync"])
    with pytest.raises(ValueError, match="action"):
        sh.read_sheet(tmp_path / "b.xlsx", max_rows=5)


@pytest.mark.parametrize("name", ["db_password", "api_token"])
def test_secret_looking_variable_refused(tmp_path, name):
    s = read(tmp_path, clients=[["ril", "change"]], variables=[["ril", name, "x"]])
    assert [(e.tab, e.row) for e in s.errors] == [("Variables", 2)] and name in s.errors[0].message


def test_variable_and_secret_overlap_refused(tmp_path):
    s = read(tmp_path, clients=[["ril", "change", None, None, None, "Region"]], variables=[["ril", "Region", "eu"]])
    assert len(s.errors) == 1 and "Region" in s.errors[0].message


def test_credential_value_refused_and_never_echoed(tmp_path):
    s = read(tmp_path, clients=[["ril", "change", None, None, None, "a b=" + CRED]],
             variables=[["ril", "ConnStr", "Password=" + CRED]])
    assert {(e.tab, e.row) for e in s.errors} == {("Variables", 2), ("Clients", 2)}
    assert CRED not in "".join(e.message for e in s.errors)
    assert any("ConnStr" in e.message and "looks like a credential" in e.message for e in s.errors)


def test_xlsm_and_large_file_refused(tmp_path):
    p = make_book(tmp_path / "m.xlsm", clients=[["ril", "change"]])
    with pytest.raises(ValueError, match="xlsx"):
        sh.read_sheet(p, max_rows=5)
    big = tmp_path / "big.xlsx"
    big.write_bytes(b"0" * (5 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match="5 MB"):
        sh.read_sheet(big, max_rows=5)
    (tmp_path / "junk.xlsx").write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="readable"):
        sh.read_sheet(tmp_path / "junk.xlsx", max_rows=5)


def test_too_many_rows_refused(tmp_path):
    p = make_book(tmp_path / "r.xlsx", clients=[["a", "change"], ["b", "change"], ["c", "change"]])
    with pytest.raises(ValueError, match="at most 2"):
        sh.read_sheet(p, max_rows=2)


def test_onboard_without_deployment_group_refused(tmp_path):
    s = read(tmp_path, clients=[["ril", "onboard"]])
    assert [(e.tab, e.row) for e in s.errors] == [("Clients", 2)] and "deployment_group" in s.errors[0].message


def test_approval_mode_and_group_ids_validated(tmp_path):
    s = read(tmp_path, clients=[["ril", "change"]],
             approvals=[["ril", "Prod", "a@x.com", None, "bogus"], ["ril", "QA", "not-an-email", None, None]],
             groups=[["ril", "Prod", "x"]])
    assert sorted((e.tab, e.row) for e in s.errors) == [("Approvals", 2), ("Approvals", 3), ("VariableGroups", 2)]


# ------------------------------------------------------------------ live checks
class FakeAdo:
    core = "https://x/_apis"

    def __init__(self):
        self.calls = []
        self.releases = {"PHR-HAS": {"name": "PHR-HAS"}}
        self.template = {"name": "PHR-ABC", "environments": [{"name": "QA"}, {"name": "Prod"}]}

    def find_release_definition(self, name):
        self.calls.append(("rel", name))
        return self.template if name == "PHR-ABC" else self.releases.get(name)

    def get_deployment_group(self, name):
        self.calls.append(("dg", name))
        if name != "DG-OK":
            raise AdoError(404, f"no deployment group {name}")
        return {"id": 5}

    def resolve_identity(self, email):
        self.calls.append(("id", email))
        if email != "ok@x.com":
            raise AdoError(404, f"cannot resolve {email}")
        return "guid"

    def get_json(self, url, params=None):
        self.calls.append(("get", url))
        if url.endswith("/variablegroups/7") or url.endswith("/deploymentgroups/9"):
            return {"id": 7}
        raise AdoError(404, "not found", url)


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="P", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")


def test_live_checks(tmp_path, settings):
    s = read(tmp_path, clients=[["chg", "change", None, None, None], ["has", "onboard", None, "DG-OK"],
                                ["dgx", "onboard", None, "DG-NO"], ["good", "onboard", None, "DG-OK"],
                                ["abc", "change"]],
             approvals=[["good", "Prod", "ok@x.com", "nobody@x.com", None], ["good", "Nope", None, None, None]],
             groups=[["good", "QA", "7;8"], ["good", "Ghost", "7"]])
    assert s.errors == []
    ado = FakeAdo()
    errs = sh.check_sheet_live(ado, settings, s)
    by = {}
    for e in errs:
        by.setdefault((e.tab, e.row), []).append(e.message)
    assert len(by[("Clients", 2)]) == 1 and "no release" in by[("Clients", 2)][0].lower()   # chg
    assert len(by[("Clients", 3)]) == 1 and "use action change" in by[("Clients", 3)][0]    # has
    assert "group_plan_create" in by[("Clients", 3)][0]   # a stopped onboarding: per-area tools
    assert len(by[("Clients", 4)]) == 1 and "DG-NO" in by[("Clients", 4)][0]                # unknown DG
    assert len(by[("Clients", 6)]) == 1 and "template" in by[("Clients", 6)][0]             # abc
    assert len(by[("Approvals", 2)]) == 1 and "nobody@x.com" in by[("Approvals", 2)][0]
    assert len(by[("Approvals", 3)]) == 1 and "Nope" in by[("Approvals", 3)][0]             # unknown stage
    assert len(by[("VariableGroups", 2)]) == 1 and "8" in by[("VariableGroups", 2)][0]
    assert len(by[("VariableGroups", 3)]) == 1 and "Ghost" in by[("VariableGroups", 3)][0]
    assert ("Clients", 5) not in by and len(errs) == 8
    # cached: the template and DG-OK are looked up once
    assert ado.calls.count(("rel", "PHR-ABC")) == 1 and ado.calls.count(("dg", "DG-OK")) == 1


def test_live_numeric_deployment_group_and_clean_sheet(tmp_path, settings):
    s = read(tmp_path, clients=[["good", "onboard", None, 9]])
    assert sh.check_sheet_live(FakeAdo(), settings, s) == []


# --------------------------------------------------------------------- template
def test_write_template(tmp_path):
    p = sh.write_template(tmp_path / "t.xlsx")
    wb = load_workbook(p)
    assert wb.sheetnames == ["Clients", "Variables", "Approvals", "VariableGroups", "Instructions"]
    assert [c.value for c in wb["Clients"][1]] == CLIENTS_HDR
    assert [c.value for c in wb["Approvals"][1]] == ["client", "stage", "pre", "post", "mode"]
    text = " ".join(str(c.value) for row in wb["Instructions"].iter_rows() for c in row if c.value)
    for word in ("secret VALUES are never accepted", "allow_sync_loss", "sequence", "group_ids", "onboard",
                 "Formulas are not evaluated", "treated as a deployment group id"):
        assert word in text
    assert sh.read_sheet(p, max_rows=5).rows == []


def test_write_template_refuses_overwrite(tmp_path):
    p = tmp_path / "t.xlsx"
    p.write_text("keep")
    with pytest.raises(FileExistsError):
        sh.write_template(p)
    assert p.read_text() == "keep"
    with pytest.raises(ValueError, match="xlsx"):
        sh.write_template(tmp_path / "t.csv")


# ---------------------------------------------------------- review fix round 1
def test_credential_in_client_or_stage_cell_never_echoed(tmp_path):
    bad = "Password=" + CRED
    s = read(tmp_path, clients=[[bad, "change"], ["ril", "change"]],
             variables=[[bad, "A", "1"]], approvals=[["ril", bad, "a@x.com", None, None], ["ril", bad, None, None, None]],
             groups=[[bad, "QA", "1"], ["ril", bad, "1"], ["ril", bad, "2"]])
    assert s.errors
    assert CRED not in "".join(e.message for e in s.errors)
    # the invalid Clients row is reported once; other tabs do not cascade "not listed" errors for it
    assert [(e.tab, e.row) for e in s.errors if "not listed" in e.message] == []
    assert {e.tab for e in s.errors if "credential" in e.message} == {"Approvals", "VariableGroups"}


def test_invalid_client_other_tabs_do_not_cascade(tmp_path):
    s = read(tmp_path, clients=[["bad name!", "change"]], variables=[["bad name!", "A", "1"]])
    assert [(e.tab, e.row) for e in s.errors] == [("Clients", 2)]


def test_date_and_formula_cells(tmp_path):
    import datetime
    p = make_book(tmp_path / "d.xlsx", clients=[["ril", "change", None, None, "main"]],
                  variables=[["ril", "Since", datetime.date(2026, 12, 7)], ["ril", "Calc", "=1+1"]])
    s = sh.read_sheet(p, max_rows=5)
    assert s.errors == []
    # a date reads as ISO text; a formula never written by Excel has no cached value -> empty
    assert s.rows[0].variables["Since"].startswith("2026-12-07") and s.rows[0].variables["Calc"] == ""


def test_malformed_csv_is_valueerror(tmp_path):
    p = tmp_path / "x.csv"
    p.write_bytes(b"client,action" + bytes([10]) + b"ri" + b"x" * 200_000 + b",change")   # over the csv field-size limit
    with pytest.raises(ValueError, match="CSV"):
        sh.read_sheet(p, max_rows=5)


def test_runaway_sheet_stops_early(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "MAX_RAW_ROWS", 5)
    p = make_book(tmp_path / "r.xlsx", clients=[["c%d" % i, "change"] for i in range(8)])
    with pytest.raises(ValueError, match="more than 5 rows"):
        sh.read_sheet(p, max_rows=100)


# ------------------------------------------------------------------ final review M-4
@pytest.mark.parametrize("column", [3, 4])   # deployment_group, trigger_branch
def test_credential_in_deployment_group_or_trigger_branch_refused(tmp_path, column):
    row = ["ril", "onboard", None, "DG-OK", None]
    row[column] = "Password=" + CRED
    s = read(tmp_path, clients=[row])
    assert s.rows == [] and len(s.errors) == 1
    assert "credential" in s.errors[0].message and CRED not in s.errors[0].message


def test_credential_looking_variable_name_refused(tmp_path):
    s = read(tmp_path, clients=[["ril", "change"]], variables=[["ril", "token=" + CRED, "x"]])
    assert len(s.errors) == 1 and CRED not in s.errors[0].message
    assert s.rows[0].variables == {}


def test_live_check_never_echoes_a_credential_looking_deployment_group(settings):
    row = sh.ClientRow(row=2, client="PHR-GOOD", action="onboard", sync=False,
                       deployment_group="token=" + CRED)
    sheet = sh.Sheet(path=None, sha256="0", rows=[row])
    ado = FakeAdo()
    errs = sh.check_sheet_live(ado, settings, sheet)
    text = " ".join(e.message for e in errs)
    assert errs and "<value looks like a credential>" in text and CRED not in text
    assert not any(c[0] == "dg" for c in ado.calls)
