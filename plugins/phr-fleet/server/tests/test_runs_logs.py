"""Failure text and scrubbed log tails (toolsets.runs.logs). No network: REST is faked."""
import pytest

from phr_fleet.core.redact import MASK
from phr_fleet.toolsets.runs import logs, rest

SECRET = "fixture-secret-value"
FAKE_PAT = "fixture-pat-value-0123456789"


class Calls:
    """Fake REST layer: answers from fixtures and records every call by name."""

    def __init__(self, monkeypatch, *, build=None, timeline=None, release=None, log=None):
        self.calls = []
        self.log = log if log is not None else ["line one", "line two"]

        def rec(name, value):
            def f(*args, **kwargs):
                self.calls.append((name, args[1:], kwargs))
                return value() if callable(value) else value
            return f

        monkeypatch.setattr(rest, "get_build", rec("get_build", build or {"id": 7, "result": "failed"}))
        monkeypatch.setattr(rest, "get_build_timeline", rec("get_build_timeline", timeline or {"records": []}))
        monkeypatch.setattr(rest, "get_release", rec("get_release", release or {}))
        monkeypatch.setattr(rest, "get_build_log_lines", rec("get_build_log_lines", lambda: list(self.log)))
        monkeypatch.setattr(rest, "get_release_task_log_lines",
                            rec("get_release_task_log_lines", lambda: list(self.log)))

    def names(self):
        return [c[0] for c in self.calls]


def _rec(rid, type_, name, result, *, parent=None, start="2026-12-09T10:00:00Z", order=1,
         issues=None, log_id=None):
    r = {"id": rid, "type": type_, "name": name, "result": result, "parentId": parent,
         "startTime": start, "order": order, "issues": issues or []}
    if log_id is not None:
        r["log"] = {"id": log_id}
    return r


def _failed_timeline():
    return {"records": [
        _rec("s1", "Stage", "Build", "failed", order=1),
        _rec("j1", "Job", "Job 1", "failed", parent="s1", order=1),
        _rec("t1", "Task", "Checkout", "succeeded", parent="j1", order=1, log_id=3,
             start="2026-12-09T10:00:00Z"),
        _rec("t3", "Task", "Publish", "failed", parent="j1", order=3, log_id=9,
             start="2026-12-09T10:05:00Z",
             issues=[{"type": "error", "category": "General", "message": "publish broke"}]),
        _rec("t2", "Task", "Compile", "failed", parent="j1", order=2, log_id=8,
             start="2026-12-09T10:01:00Z",
             issues=[{"type": "error", "message": "compile broke"},
                     {"type": "warning", "message": "deprecated thing"}]),
    ]}


def _task(tid, name, status, start, issues=None):
    return {"id": tid, "name": name, "status": status, "startTime": start, "issues": issues or []}


def _env(env_id, name, status, tasks, *, job_status=None, variables=None):
    job_status = job_status or ("failed" if any(t["status"] == "failed" for t in tasks) else "succeeded")
    env = {"id": env_id, "name": name, "status": status, "deploySteps": [
        {"attempt": 1, "releaseDeployPhases": [
            {"id": 100 + env_id, "deploymentJobs": [
                {"job": {"id": 1, "name": "Deploy job", "status": job_status}, "tasks": tasks}]}]}]}
    if variables is not None:
        env["variables"] = variables
    return env


def _failed_release(variables=None):
    rel = {"id": 55, "name": "Release-55", "environments": [
        _env(1, "DB", "succeeded", [_task(1, "Init", "succeeded", "2026-12-09T09:00:00Z")]),
        _env(2, "App", "rejected", [
            _task(1, "Init", "succeeded", "2026-12-09T10:00:00Z"),
            _task(5, "Copy files", "failed", "2026-12-09T10:09:00Z",
                  [{"issueType": "Error", "message": "copy broke"}]),
            _task(4, "Stop site", "failed", "2026-12-09T10:02:00Z",
                  [{"issueType": "Error", "message": "site broke"}]),
        ]),
        _env(3, "Web", "rejected", [
            _task(2, "Deploy web", "failed", "2026-12-09T11:00:00Z",
                  [{"issueType": "Error", "message": "web broke"}]),
        ]),
    ]}
    if variables is not None:
        rel["variables"] = variables
    return rel


# ---------------------------------------------------------------------- build
def test_issues_only_by_default(monkeypatch):
    fake = Calls(monkeypatch, timeline=_failed_timeline())
    out = logs.explain_build(object(), 7)
    assert out["build_id"] == 7 and out["result"] == "failed"
    assert out["failures"], "failed records are reported"
    for f in out["failures"]:
        assert "log_tail" not in f
    assert "get_build_log_lines" not in fake.names()
    compile_ = next(f for f in out["failures"] if f["record"] == "Compile")
    assert compile_["type"] == "Task"
    assert compile_["issues"] == [{"type": "error", "message": "compile broke"},
                                  {"type": "warning", "message": "deprecated thing"}]
    # stage and job records that failed are listed too; succeeded records are not
    assert {f["record"] for f in out["failures"]} == {"Build", "Job 1", "Compile", "Publish"}


def test_issues_only_by_default_release(monkeypatch):
    fake = Calls(monkeypatch, release=_failed_release())
    out = logs.explain_release(object(), 55)
    assert out["release_id"] == 55
    assert out["failures"]
    for f in out["failures"]:
        assert "log_tail" not in f
    assert "get_release_task_log_lines" not in fake.names()


def test_first_failure_is_earliest_failed_task(monkeypatch):
    Calls(monkeypatch, timeline=_failed_timeline())
    out = logs.explain_build(object(), 7)
    assert out["first_failure"].startswith("Compile")
    assert "compile broke" in out["first_failure"]


def test_first_failure_is_earliest_failed_task_release(monkeypatch):
    Calls(monkeypatch, release=_failed_release())
    out = logs.explain_release(object(), 55)
    assert "Stop site" in out["first_failure"] and "site broke" in out["first_failure"]
    assert out["first_failure"].startswith("App")


def test_stage_filter(monkeypatch):
    Calls(monkeypatch, release=_failed_release())
    out = logs.explain_release(object(), 55, stage="web")
    assert [(f["stage"], f["job"], f["task"]) for f in out["failures"]] == \
        [("Web", "Deploy job", "Deploy web")]
    assert out["failures"][0]["issues"] == [{"type": "Error", "message": "web broke"}]
    assert "Deploy web" in out["first_failure"]


def test_release_failures_listed_per_task(monkeypatch):
    Calls(monkeypatch, release=_failed_release())
    out = logs.explain_release(object(), 55)
    assert [(f["stage"], f["task"]) for f in out["failures"]] == \
        [("App", "Copy files"), ("App", "Stop site"), ("Web", "Deploy web")]


def test_release_log_tail_uses_env_phase_task_ids(monkeypatch):
    fake = Calls(monkeypatch, release=_failed_release())
    out = logs.explain_release(object(), 55, stage="Web", log_tail=True)
    assert out["failures"][0]["log_tail"] == ["line one", "line two"]
    assert fake.calls[-1] == ("get_release_task_log_lines", (55, 3, 103, 2),
                              {"tail": logs.LOG_TAIL_LINES})


def test_build_log_tail_only_for_failed_tasks(monkeypatch):
    fake = Calls(monkeypatch, timeline=_failed_timeline())
    out = logs.explain_build(object(), 7, log_tail=True)
    tasks = [f for f in out["failures"] if f["type"] == "Task"]
    assert all(f["log_tail"] == ["line one", "line two"] for f in tasks)
    assert all("log_tail" not in f for f in out["failures"] if f["type"] != "Task")
    log_calls = [c for c in fake.calls if c[0] == "get_build_log_lines"]
    assert sorted(c[1] for c in log_calls) == [(7, 8), (7, 9)]
    assert all(c[2] == {"tail": logs.LOG_TAIL_LINES} for c in log_calls)


# ------------------------------------------------------------------- scrubbing
def _dirty_lines():
    return [
        f"db_user_pw={SECRET}",
        f"Server=x;User Id=u;Password={SECRET};",
        f"Server=x;Uid=u;Pwd={SECRET};Database=d",
        f"api_key: {SECRET}",
        f"curl -H 'Authorization: Basic' using {FAKE_PAT} now",
        f"sqlcmd -password {SECRET}",
        "y" * 2000,
        "plain progress line 42%",
    ]


def test_log_tail_masks_secret_values_and_patterns(monkeypatch):
    monkeypatch.setenv("ADO_PAT", FAKE_PAT)
    fake = Calls(monkeypatch, timeline=_failed_timeline(), log=_dirty_lines())
    out = logs.explain_build(object(), 7, log_tail=True)
    tails = [line for f in out["failures"] for line in f.get("log_tail", [])]
    assert tails
    for line in tails:
        assert SECRET not in line
        assert FAKE_PAT not in line
        assert len(line) <= logs.MAX_LINE_CHARS
    assert "plain progress line 42%" in tails
    assert any(MASK in line for line in tails)
    assert "get_build_log_lines" in fake.names()


def test_scrub_lines_rules(monkeypatch):
    monkeypatch.setenv("ADO_PAT", FAKE_PAT)
    out = logs.scrub_lines(_dirty_lines() + ["value is another-fixture-value here"],
                           {"another-fixture-value"})
    joined = "\n".join(out)
    assert SECRET not in joined and FAKE_PAT not in joined
    assert "another-fixture-value" not in joined
    assert out[0] == f"db_user_pw={MASK}"
    assert "Server=x" in out[1] and "Password=" in out[1]
    assert out[3] == f"api_key: {MASK}"
    assert len(out[6]) <= logs.MAX_LINE_CHARS
    assert out[7] == "plain progress line 42%"
    # non-secret key=value pairs stay readable
    assert logs.scrub_lines(["Server=db01;Database=hr", "scriptPath=C:/x"], set()) == \
        ["Server=db01;Database=hr", "scriptPath=C:/x"]


def test_scrub_lines_ignores_short_secret_values():
    assert logs.scrub_lines(["abc a b c"], {"abc", "", "a"}) == ["abc a b c"]


def test_issue_messages_are_scrubbed(monkeypatch):
    monkeypatch.setenv("ADO_PAT", FAKE_PAT)
    tl = {"records": [_rec("t", "Task", "Run", "failed", log_id=1, issues=[
        {"type": "error", "message": f"login failed: Password={SECRET}; pat {FAKE_PAT}"},
        {"type": "error", "message": "z" * 3000}])]}
    Calls(monkeypatch, timeline=tl)
    out = logs.explain_build(object(), 7)
    msgs = [i["message"] for i in out["failures"][0]["issues"]]
    assert all(SECRET not in m and FAKE_PAT not in m for m in msgs)
    assert all(len(m) <= logs.MAX_LINE_CHARS for m in msgs)
    assert SECRET not in out["first_failure"] and FAKE_PAT not in out["first_failure"]


def test_secret_values_of_release():
    rel = _failed_release(variables={
        "conn": {"value": "release-level-fixture", "isSecret": True},
        "plain": {"value": "not-secret-at-all", "isSecret": False},
        "hidden": {"value": None, "isSecret": True},
        "short": {"value": "abc", "isSecret": True},
    })
    rel["environments"][1]["variables"] = {"envpw": {"value": "env-level-fixture", "isSecret": True}}
    rel["variableGroups"] = [{"variables": {"g": {"value": "group-level-fixture", "isSecret": True}}}]
    assert logs.secret_values_of_release(rel) == {
        "release-level-fixture", "env-level-fixture", "group-level-fixture"}
    assert logs.secret_values_of_release({"id": 1}) == set()


def test_secret_release_variable_value_masked(monkeypatch):
    rel = _failed_release(variables={"dbLogin": {"value": "odd-fixture-login", "isSecret": True}})
    rel["environments"][2]["deploySteps"][0]["releaseDeployPhases"][0]["deploymentJobs"][0][
        "tasks"][0]["issues"] = [{"issueType": "Error", "message": "bad login odd-fixture-login"}]
    Calls(monkeypatch, release=rel,
          log=["connecting as odd-fixture-login", "done"])
    out = logs.explain_release(object(), 55, stage="Web", log_tail=True)
    f = out["failures"][0]
    assert f["log_tail"] == [f"connecting as {MASK}", "done"]
    assert f["issues"][0]["message"] == f"bad login {MASK}"
    assert "odd-fixture-login" not in out["first_failure"]


# ------------------------------------------------------------------ succeeded
def test_explain_on_succeeded_run_has_no_failures(monkeypatch):
    tl = {"records": [_rec("s", "Stage", "Build", "succeeded"),
                      _rec("j", "Job", "Job 1", "succeeded", parent="s"),
                      _rec("t", "Task", "Compile", "succeeded", parent="j", log_id=2,
                           issues=[{"type": "warning", "message": "just a warning"}])]}
    fake = Calls(monkeypatch, build={"id": 7, "result": "succeeded"}, timeline=tl)
    out = logs.explain_build(object(), 7, log_tail=True)
    assert out == {"build_id": 7, "result": "succeeded", "failures": [], "first_failure": None}
    assert "get_build_log_lines" not in fake.names()

    rel = {"id": 56, "environments": [
        _env(1, "DB", "succeeded", [_task(1, "Init", "succeeded", "2026-12-09T09:00:00Z")])]}
    fake = Calls(monkeypatch, release=rel)
    out = logs.explain_release(object(), 56, log_tail=True)
    assert out == {"release_id": 56, "failures": [], "first_failure": None}
    assert "get_release_task_log_lines" not in fake.names()


def test_failed_job_without_failed_task_is_reported(monkeypatch):
    rel = {"id": 57, "environments": [
        _env(1, "DB", "rejected", [_task(1, "Init", "succeeded", "2026-12-09T09:00:00Z")],
             job_status="failed")]}
    Calls(monkeypatch, release=rel)
    out = logs.explain_release(object(), 57, log_tail=True)
    assert out["failures"] == [{"stage": "DB", "job": "Deploy job", "task": None, "issues": [],
                                "log_tail": []}]
    assert out["first_failure"].startswith("DB / Deploy job")


def test_nothing_written_to_disk(monkeypatch, tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    before = sorted(tmp_path.rglob("*"))
    Calls(monkeypatch, timeline=_failed_timeline(), log=_dirty_lines())
    logs.explain_build(object(), 7, log_tail=True)
    assert sorted(tmp_path.rglob("*")) == before


def test_unknown_stage_raises(monkeypatch):
    Calls(monkeypatch, release=_failed_release())
    with pytest.raises(ValueError, match="no stage 'Nope'"):
        logs.explain_release(object(), 55, stage="Nope")


def test_url_and_bearer_credentials_masked():
    out = logs.scrub_lines(["git clone https://user:fixture-secret-value@host/repo",
                            "Authorization: Bearer fixtureTOKENvalue123"], set())
    assert all(SECRET not in line and "fixtureTOKENvalue123" not in line for line in out)
    assert out[0] == f"git clone https://{MASK}@host/repo"


# ------------------------------------------------------------- fix round 1
@pytest.mark.parametrize("line", [
    '{"password": "fixture-secret-value"}',
    '{"adminPassword":"fixture-secret-value","user":"u"}',
    "{'db_pw': 'fixture secret-value fixture-secret-value'}",
    '"apiKey" : "a,fixture-secret-value"',
])
def test_quoted_json_keys_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and "secret-value" not in out
    assert MASK in out


def test_quoted_json_key_kept_and_other_pairs_readable():
    out = logs.scrub_lines(['{"adminPassword":"fixture-secret-value","user":"u"}'], set())[0]
    assert out == '{"adminPassword":"' + MASK + '","user":"u"}'


@pytest.mark.parametrize("line", [
    "api_key=abc,fixture-secret-value",
    "password: my fixture-secret-value",
    "db_pw = one two fixture-secret-value",
])
def test_secret_key_masks_rest_of_value(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out


def test_secret_key_value_stops_at_semicolon():
    out = logs.scrub_lines(["db_pw=one two;Server=db01"], set())[0]
    assert out == f"db_pw={MASK};Server=db01"


def test_url_password_with_slash_masked():
    out = logs.scrub_lines(["https://u:pa/fixture-secret-value@host/x"], set())[0]
    assert SECRET not in out
    assert out == f"https://{MASK}@host/x"


def test_xml_secret_element_masked():
    out = logs.scrub_lines(["<Password>fixture-secret-value</Password>",
                            '<add key="x"><DbPwd attr="1">fixture-secret-value</DbPwd>',
                            "<Server>db01</Server>"], set())
    assert all(SECRET not in line for line in out)
    assert out[0] == f"<Password>{MASK}</Password>"
    assert out[2] == "<Server>db01</Server>"


def test_debug_arrow_separator_masked():
    out = logs.scrub_lines(["##[debug]Evaluating: variables.dbpw => fixture-secret-value",
                            "##[debug]Evaluating: variables.server => db01"], set())
    assert SECRET not in out[0] and MASK in out[0]
    assert out[1] == "##[debug]Evaluating: variables.server => db01"


def test_first_failure_capped(monkeypatch):
    tl = {"records": [_rec("t", "Task", "n" * 300, "failed", issues=[
        {"type": "error", "message": "m" * 300}])]}
    Calls(monkeypatch, timeline=tl)
    assert len(logs.explain_build(object(), 7)["first_failure"]) <= logs.MAX_LINE_CHARS
    rel = {"id": 58, "environments": [_env(1, "s" * 200, "rejected", [
        _task(1, "t" * 200, "failed", "2026-12-09T10:00:00Z",
              [{"issueType": "Error", "message": "e" * 300}])])]}
    rel["environments"][0]["deploySteps"][0]["releaseDeployPhases"][0]["deploymentJobs"][0][
        "job"]["name"] = "j" * 200
    Calls(monkeypatch, release=rel)
    assert len(logs.explain_release(object(), 58)["first_failure"]) <= logs.MAX_LINE_CHARS


def test_config_add_key_value_masked():
    out = logs.scrub_lines(['<add key="DbPassword" value="fixture-secret-value"/>',
                            "<add key='Server' value='db01'/>"], set())
    assert out[0] == f'<add key="DbPassword" value="{MASK}"/>'
    assert out[1] == "<add key='Server' value='db01'/>"


# ------------------------------------------------------------- fix round 2
_N = 50_000


def _long_shapes():
    return {
        "word": "a" * _N,
        "password-run": "password" * (_N // 8),
        "password-spaced": "password " * (_N // 9),
        "kv-run": "a=" * (_N // 2),
        "secret-kv-run": "pw=" * (_N // 3),
        "url-cred": "://a:b" * (_N // 6),
        "url-start": "://" + "a" * _N,
        "xml-open": "<a " * (_N // 3),
        "xml-tags": "<Pwd>" * (_N // 5),
        "cdata-open": "<Pwd><![CDATA[" * (_N // 14),
        "add-key": 'key="pw" value="' * (_N // 16),
        "quotes": '"' * _N,
        "bearer": "bearer " * (_N // 7),
        "conn": "password=" * (_N // 9),
        "dash-p": " -p" * (_N // 3),
    }


@pytest.mark.parametrize("shape", sorted(_long_shapes()))
def test_long_lines_scrub_in_linear_time(shape):
    import time
    line = _long_shapes()[shape]
    t0 = time.perf_counter()
    out = logs.scrub_lines([line], set())
    assert time.perf_counter() - t0 < 2.0, shape
    assert len(out[0]) <= logs.MAX_LINE_CHARS


def test_escaped_quote_in_quoted_value_masked():
    out = logs.scrub_lines(['"password":"ab\\"fixture-secret-value","user":"u"'], set())[0]
    assert SECRET not in out
    assert out == '"password":"' + MASK + '","user":"u"'


@pytest.mark.parametrize("line", [
    "##[debug]Evaluating: variables['dbpw'] => fixture-secret-value",
    '##[debug]Evaluating: variables["dbpw"] => fixture-secret-value',
    "##[debug]Evaluating: variables[dbpw] => fixture-secret-value",
])
def test_bracket_variable_form_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out


def test_bracket_non_secret_variable_readable():
    line = "##[debug]Evaluating: variables['server'] => db01"
    assert logs.scrub_lines([line], set()) == [line]


def test_cdata_in_secret_element_masked():
    out = logs.scrub_lines(["<Pwd><![CDATA[fixture-secret-value]]></Pwd>",
                            "<Password><![CDATA[fixture-secret-value",
                            "<Server><![CDATA[db01]]></Server>",
                            "<Config><![CDATA[<Password>fixture-secret-value</Password>]]></Config>"],
                           set())
    assert all(SECRET not in line for line in out)
    assert out[0] == f"<Pwd><![CDATA[{MASK}]]></Pwd>"
    assert out[2] == "<Server><![CDATA[db01]]></Server>"


# ------------------------------------------------------------- fix round 3
@pytest.mark.parametrize("size", [300, 2000])
def test_long_url_password_masked(size):
    token = "fixtureTOKEN" * (size // 12 + 1)
    out = logs.scrub_lines([f"git fetch https://u:{token}@host/repo.git"], set())[0]
    assert "fixtureTOKEN" not in out
    assert out == f"git fetch https://{MASK}@host/repo.git"


def test_long_url_user_masked():
    user = "fixtureUSER" * 40
    out = logs.scrub_lines([f"https://{user}:pw@host"], set())[0]
    assert "fixtureUSER" not in out and out == f"https://{MASK}@host"


def test_url_without_credentials_readable():
    lines = ["see https://dev.azure.com/org/p/_build?id=1 and mailto:a@b",
             "https://host/path:x@y", "https://host:8080/x"]
    assert logs.scrub_lines(lines, set()) == lines


@pytest.mark.parametrize("line", [
    '-Password:"a fixture-secret-value"',
    "-token:a fixture-secret-value",
    "--api_key=a fixture-secret-value",
    "1password=a fixture-secret-value",
    "2fa_token=x fixture-secret-value",
])
def test_dash_and_digit_prefixed_keys_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out


# ------------------------------------------------------------- fix round 4
@pytest.mark.parametrize("line", [
    "see https://host/path,https://u:fixture-secret-value@host2",
    '{"url":"https://x.com/a","remote":"https://u:fixture-secret-value@host"}',
    "https://a.com/x;https://u:fixture-secret-value@h",
    "mirror=https://h/p|https://u:fixture-secret-value@h",
    "https://host/a?next=https://u:fixture-secret-value@h",
])
def test_url_creds_after_earlier_url_in_segment_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out
    assert f"https://{MASK}@h" in out


def test_url_creds_after_earlier_url_keeps_first_url():
    out = logs.scrub_lines(["see https://host/path,https://u:fixture-secret-value@host2"],
                           set())[0]
    assert out == f"see https://host/path,https://{MASK}@host2"


def test_many_dashes_before_secret_key_masked():
    out = logs.scrub_lines(["---token=a fixture-secret-value"], set())[0]
    assert SECRET not in out and MASK in out


def _round4_shapes():
    return {
        "url-list-cred": "https://a/b," * (_N // 12) + "https://u:p@h",
        "colon-slashes-at": "://" * (_N // 3) + "@",
        "nested-url-at": "a://b/c://" * (_N // 10) + "@",
        "url-colon-run-at": "://" + ":" * _N + "@",
        "dashes": "-" * _N,
        "dash-key-run": "---a" * (_N // 4),
    }


@pytest.mark.parametrize("shape", sorted(_round4_shapes()))
def test_long_lines_scrub_in_linear_time_round4(shape):
    import time
    line = _round4_shapes()[shape]
    t0 = time.perf_counter()
    out = logs.scrub_lines([line], set())
    assert time.perf_counter() - t0 < 2.0, shape
    assert len(out[0]) <= logs.MAX_LINE_CHARS


# ------------------------------------------------------- final review: finding 4
def test_url_creds_with_empty_user_masked():
    out = logs.scrub_lines(["git fetch https://:fixture-secret-value@host/repo.git"], set())[0]
    assert SECRET not in out
    assert out == f"git fetch https://{MASK}@host/repo.git"


def test_macro_variable_arrow_form_masked():
    out = logs.scrub_lines(["##[debug]$(dbpw) => fixture-secret-value",
                            "##[debug]$(server) => db01"], set())
    assert SECRET not in out[0] and MASK in out[0]
    assert out[1] == "##[debug]$(server) => db01"


@pytest.mark.parametrize("line", [
    "<Password><![CDATA[a]]>fixture-secret-value</Password>",
    "<Password><![CDATA[a]]> fixture-secret-value <![CDATA[b]]></Password>",
    "<Password>a<![CDATA[fixture-secret-value]]></Password>",
    "<Password><![CDATA[a]]>fixture-secret-value",
])
def test_secret_element_masked_to_its_closing_tag(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out


def test_secret_element_mask_keeps_closing_tag_and_rest():
    out = logs.scrub_lines(["<Password><![CDATA[a]]>fixture-secret-value</Password><Server>db01</Server>"],
                           set())[0]
    assert out == f"<Password>{MASK}</Password><Server>db01</Server>"


@pytest.mark.parametrize("line", [
    '-DbPassword "a fixture-secret-value"',
    "-DbPassword 'a fixture-secret-value' -Server db01",
    "-DbPassword fixture-secret-value -Server db01",
    "Invoke-Thing -Server db01 -ApiToken fixture-secret-value",
    '-DbPassword "a fixture-secret-value',                      # no closing quote
])
def test_powershell_space_separated_secret_param_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out


def test_powershell_secret_param_keeps_other_params():
    out = logs.scrub_lines(["-DbPassword 'a fixture-secret-value' -Server db01"], set())[0]
    assert out == f"-DbPassword '{MASK}' -Server db01"
    line = "Invoke-Thing -Server db01 -Name web"
    assert logs.scrub_lines([line], set()) == [line]


@pytest.mark.parametrize("line", [
    'ConvertTo-SecureString "fixture-secret-value" -AsPlainText -Force',
    "ConvertTo-SecureString 'fixture-secret-value' -AsPlainText -Force",
    "convertto-securestring fixture-secret-value -AsPlainText",
    "ConvertTo-SecureString -String 'fixture-secret-value' -AsPlainText",
    "ConvertTo-SecureString -AsPlainText -Force -String \"fixture-secret-value\"",
    "$p = ConvertTo-SecureString -AsPlainText \"fixture-secret-value\" -Force",
])
def test_convertto_securestring_argument_masked(line):
    out = logs.scrub_lines([line], set())[0]
    assert SECRET not in out and MASK in out
    assert "-AsPlainText" in out


def _final_shapes():
    return {
        "ps-param-run": "-DbPassword " * (_N // 12),
        "ps-param-quote-run": '-pw "' * (_N // 5),
        "ps-param-long-bare": "-pw " + "a" * _N,
        "ps-param-long-quote": '-pw "' + "a" * _N,
        "xml-unclosed-values": "<Pwd>x" * (_N // 6),
        "xml-distinct-unclosed": "".join(f"<Pwd{i}>x" for i in range(_N // 10)),
        "xml-close-run": "<Pwd>x</Pwd>" * (_N // 12),
        "securestring-run": "ConvertTo-SecureString " * (_N // 23),
        "securestring-dash-run": "ConvertTo-SecureString" + " -a" * (_N // 3),
        "url-empty-user-run": "https://:" * (_N // 9) + "@",
        "macro-run": "$(a)" * (_N // 4),
    }


@pytest.mark.parametrize("shape", sorted(_final_shapes()))
def test_long_lines_scrub_in_linear_time_final(shape):
    import time
    line = _final_shapes()[shape]
    t0 = time.perf_counter()
    out = logs.scrub_lines([line], set())
    assert time.perf_counter() - t0 < 2.0, shape
    assert len(out[0]) <= logs.MAX_LINE_CHARS
