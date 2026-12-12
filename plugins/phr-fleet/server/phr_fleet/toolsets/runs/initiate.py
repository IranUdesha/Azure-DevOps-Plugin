"""Onboarding release run plans (spec 1, 3 decisions 6-8, (b), (e), 5.2, 5.3, 5.8):
``run_plan_initiate`` and the ``run_initiate`` ensurer. No MCP code.

The Onboarding release (``Settings.initiate_release``) is a classic release with queue-time
variables ``client_code``, ``db_server_name``, ``db_name``, ``site_name``, ``email``,
``rotate_password``, ``update_location`` and ``run_dab``, and (0.13.0) the six values in
``LOCATION_VARS``: ``default_schema`` (the client database user's default schema) and the
client's location ``db_server_ip``, ``dab_server_name``, ``web_server_name``,
``job_server_name`` and ``port``. Its first job publishes the location to App Configuration
and refuses a required value left empty, so all six are required here too. Stage 1 **DB User** is
idempotent; stage 2 **DAB** is NOT: it rotates the DAB user's password and
overwrites ``DAB_info``, so re-running it on a live client breaks that client.

History (``history``): every release of the Onboarding definition (all pages), each
read in full, matched on its ``client_code`` variable, newest (highest id) first. A
release that cannot be read is an error, never skipped: a missed release could mean
``run_dab=true`` on a live client. So is a release with no readable ``client_code``
(missing, empty or secret): the error names the release id. ``client_code`` is compared trimmed and in lower case
(the Onboarding release takes lower case only; a wider match can only find more history, the
safe direction). DAB *succeeded* means Azure DevOps reports the stage ``succeeded``
and its jobs were not all skipped (a skipped DAB, ``run_dab=false``, set nothing up).

Still running (``History.running_release_id``, ``check_not_running``): a plan, and apply,
is refused while a matching release (not abandoned) has DB User or DAB unfinished:
either stage ``inProgress``, ``queued``, ``scheduled`` or waiting for an approval; DB User
``notStarted``/``undefined``; or DAB ``notStarted``/``undefined`` after DB User
succeeded (or partially succeeded). A DAB that never starts because DB User failed is
final. Otherwise a second DAB could start while the first is still going.

Re-run rule (decision 6, ``decide_run_dab``): no earlier release -> ``run_dab=true``;
found with DAB succeeded -> ``run_dab=false``; found but DAB never succeeded
-> ``run_dab=true`` with an ``attention:`` note in the plan's warnings and step summary.
``rotate_password`` and ``update_location`` are not params: apply always sends ``"false"``.

Client database check (ADR-0028, ``client_db_reference``; replaces the test-phase DB lock of
ADR-0026 decision 8): ``db_server_name``/``db_name`` are compared with the release-level
variables of the same name on the client's own release definition ``PHR-<CODE>`` (read in
full; the definitions list leaves variables out). Each is compared on its own:
``db_server_name`` case-insensitively, ``db_name`` exactly. A difference refuses. A variable
that is absent, empty, secret or a macro (``$(...)``) is not compared: the plan carries an
``attention:`` warning naming it. Checked at plan time and again at apply, so a variable
added or changed after the plan refuses the apply.

Validation (as the Onboarding release's Job 1; values are refused, never corrected):
``client_code`` is the canonical target's code in lower case, ``[a-z0-9-]+``;
``db_server_name`` only lower-case letters, digits, ``-`` and ``.``; ``db_name`` and
``site_name`` non-empty without leading or trailing spaces; ``email`` exactly one ``@``.
The six ``LOCATION_VARS`` follow the Onboarding tool's own checks (PHR-Pipelines
``client-config/phrvars/types.py``): the server names as ``db_server_name``; ``db_server_ip`` an
IPv4 address written canonically; ``port`` 1-65535 without a leading zero; ``default_schema`` text
sent as typed (1-1024 characters, no control characters, no leading or trailing spaces).

Onboarding variables (``check_initiate_variables``): the Onboarding definition must have a
release-level variable for each of ``LOCATION_VARS`` (name compared ignoring case, as Azure
DevOps does) that is settable at release time (``allowOverride``); otherwise the value would be
dropped without a word. Checked at plan time and again at apply.

Prerequisites at plan time (5.3): the client's release definition ``PHR-<CODE>`` exists;
every deployment group used by the Onboarding definition's deployment-group jobs has
a target tagged ``db_server_name`` (a definition with no deployment-group job is refused:
the check must not pass with nothing checked). The App Configuration ``srv-<db_server_name>``
entries and the database cannot be checked by the plugin; the plan text asks the user to
confirm them.

Apply (``InitiateEnsurer``, the duplicate guard of ``plans.RunEnsurer``): the run guard;
values validated again; stale check on the definition id and revision; the client
database check again; the deployment group agent check again; no earlier release still
running; the re-run rule evaluated again must give the planned ``run_dab``
("Onboarding release history changed: make a new plan"); then the write-ahead record and
``create_release`` with the definition's default artifacts (none sent; LIVE CHECK) and a
``description`` starting with the step's marker, which ``check`` searches for.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from ...core import runguard
from ...core.naming import client_code as _client_code
from ...core.naming import client_name
from ...core.plans import Plan, Step
from ...core.redact import scrub
from ...core.runguard import check_run_target
from ...core.settings import Settings, initiate_release_problem
from . import rest
from .plans import (_BASE, MAX_SUMMARY, RunEnsurer, _finish, _release_definition, _revision, marker,
                    release_by_marker)
from .verdict import DAB_STAGES, PASSED, _job_statuses, _waiting, initiate_verdict

__all__ = ["KINDS", "RUN_INITIATE", "REQUIRED_PARAMS", "LOCATION_VARS", "validate_location",
           "check_initiate_variables", "HISTORY_CHANGED", "History", "history",
           "decide_run_dab", "check_not_running", "initiate_passed", "client_db_reference", "check_client_db", "validate", "plan_run_initiate",
           "InitiateEnsurer", "registry"]

RUN_INITIATE = runguard.RUN_INITIATE
KINDS: Tuple[str, ...] = (RUN_INITIATE,)
PERMISSION = "Release (Read, write & execute)"
LOCATION_VARS: Tuple[str, ...] = ("default_schema", "db_server_ip", "dab_server_name", "web_server_name",
                                   "job_server_name", "port")
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    RUN_INITIATE: (*_BASE, "definition_revision", "client_code", "db_server_name", "db_name", "site_name",
                   "email", *LOCATION_VARS, "run_dab"),
}
HISTORY_CHANGED = "Onboarding release history changed: make a new plan"
DB_USER = "db user"
_ACTIVE = {"inprogress", "queued", "scheduled"}
_NOT_STARTED = {"notstarted", "undefined", ""}
_DB_USER_DONE_OK = {"succeeded", "partiallysucceeded"}
CLIENT_DB_VARS: Tuple[str, ...] = ("db_server_name", "db_name")

_CODE_RE = re.compile(r"[a-z0-9-]+")
_SERVER_RE = re.compile(r"[a-z0-9.\-]+")
_PORT_RE = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)
_TEXT_MAX = 1024
_DEPLOYMENT_GROUP_PHASE = (4, "machinegroupbaseddeployment")


@dataclass
class History:
    found: bool
    dab_init_succeeded: bool
    latest_release_id: Optional[int]
    db_server_name: Optional[str]
    db_name: Optional[str]
    running_release_id: Optional[int] = None    # newest matching release still running


# ------------------------------------------------------------------- helpers
def _var(variables: Any, name: str) -> Optional[str]:
    """The non-secret, non-empty value of variable ``name`` (case-insensitive), or None."""
    if not isinstance(variables, Mapping):
        return None
    for key, var in variables.items():
        if isinstance(key, str) and key.lower() == name.lower():
            if isinstance(var, Mapping):
                if var.get("isSecret"):
                    return None
                value = var.get("value")
            else:
                value = var
            if isinstance(value, str) and value.strip():
                return value
            return None
    return None


def _initiate_definition_ref(ado: Any, settings: Settings) -> Dict[str, Any]:
    ref = rest.get_release_definition_by_name(ado, settings.initiate_release)
    if not ref or not ref.get("id"):
        raise ValueError(f"there is no release definition named {settings.initiate_release} "
                         "(PHR_INITIATE_RELEASE), so Onboarding release history cannot be read")
    return ref


def _matching_releases(ado: Any, settings: Settings, code: str) -> List[Dict[str, Any]]:
    """Every Onboarding release (full) whose ``client_code`` is ``code``, newest first."""
    want = str(code).strip().lower()
    ref = _initiate_definition_ref(ado, settings)
    listed = rest.list_releases(ado, int(ref["id"]), top=None)
    ids = sorted({int(r["id"]) for r in listed if isinstance(r, dict) and r.get("id")}, reverse=True)
    out = []
    for rid in ids:
        release = rest.get_release(ado, rid)          # an error propagates: never skip a release
        value = _var(release.get("variables"), "client_code")
        if value is None:                             # never skipped: it could be this client's
            raise ValueError(f"Onboarding release {rid} has no readable client_code (missing, empty or "
                             "secret), so the Onboarding release history cannot be checked; ask the DevOps "
                             "Engineer to look at that release")
        if value.strip().lower() == want:
            out.append(release)
    return out


def _dab_init_succeeded(release: Mapping[str, Any]) -> bool:
    for env in release.get("environments") or []:
        if not isinstance(env, dict) or str(env.get("name", "")).strip().lower() not in DAB_STAGES:
            continue
        if str(env.get("status") or "").lower() != "succeeded":
            return False
        jobs = _job_statuses(env)
        return not (jobs and all(j == "skipped" for j in jobs))
    return False


def _stage(release: Mapping[str, Any], names: Any) -> Optional[Mapping[str, Any]]:
    """The first stage whose lower-case name is ``names`` (a string) or one of ``names`` (a set)."""
    wanted = {names} if isinstance(names, str) else set(names)
    for env in release.get("environments") or []:
        if isinstance(env, dict) and str(env.get("name", "")).strip().lower() in wanted:
            return env
    return None


def _still_running(release: Mapping[str, Any]) -> bool:
    """True while DB User or DAB of ``release`` may still run (module docstring)."""
    if str(release.get("status") or "").lower() == "abandoned":
        return False
    db_user, dab = _stage(release, DB_USER), _stage(release, DAB_STAGES)
    for env in (db_user, dab):
        if env is not None and (str(env.get("status") or "").lower() in _ACTIVE or _waiting(env)):
            return True
    db_status = str((db_user or {}).get("status") or "").lower()
    if db_user is not None and db_status in _NOT_STARTED:
        return True
    return dab is not None and str(dab.get("status") or "").lower() in _NOT_STARTED \
        and (db_user is None or db_status in _DB_USER_DONE_OK)


# ------------------------------------------------------------------ history
def history(ado: Any, settings: Settings, code: str) -> History:
    """Onboarding release history of client ``code`` (lower case, e.g. ``abc``). Reads only."""
    releases = _matching_releases(ado, settings, code)
    if not releases:
        return History(False, False, None, None, None)
    latest = releases[0]
    return History(found=True,
                   dab_init_succeeded=any(_dab_init_succeeded(r) for r in releases),
                   latest_release_id=int(latest["id"]),
                   db_server_name=_var(latest.get("variables"), "db_server_name"),
                   db_name=_var(latest.get("variables"), "db_name"),
                   running_release_id=next((int(r["id"]) for r in releases if _still_running(r)), None))


def check_not_running(h: History, tail: str) -> None:
    """Raise ValueError while an earlier Onboarding release of the client is still
    running (plan time and apply; ``tail`` ends the message)."""
    if h.running_release_id is not None:
        raise ValueError(f"an earlier Onboarding release {h.running_release_id} is still running: wait for "
                         "it to finish (or abandon it in Azure DevOps if it will never finish), then make a "
                         f"new plan; {tail}")


def decide_run_dab(h: History) -> Tuple[bool, Optional[str]]:
    """Decision 6: ``(run_dab, attention note or None)``."""
    if not h.found:
        return True, None
    if h.dab_init_succeeded:
        return False, None
    return True, (f"attention: the Onboarding release ran before for this client (latest release "
                  f"{h.latest_release_id}) but DAB never succeeded; run_dab=true runs DAB "
                  "again, which rotates the DAB user's password and overwrites DAB_info: make sure "
                  "the client is not live before applying")


def initiate_passed(ado: Any, settings: Settings, code: str) -> bool:
    """True when client ``code``'s latest Onboarding release has the verdict
    ``passed`` (spec (b); used by ``plans.plan_run_ci`` refusal 4)."""
    releases = _matching_releases(ado, settings, code)
    return bool(releases) and initiate_verdict(releases[0]).state == PASSED


def _reference_value(variables: Any, name: str) -> Optional[str]:
    """``_var`` without macros: a ``$(...)`` value is resolved by Azure DevOps at run time, so
    it is no reference."""
    value = _var(variables, name)
    if value is None or "$(" in value:
        return None
    return value


def client_db_reference(ado: Any, client: str) -> Dict[str, Optional[str]]:
    """``{"db_server_name": ..., "db_name": ...}`` from the release-level variables of client
    ``client``'s own release definition (full GET); None where absent, empty, secret or a macro.
    ValueError when the client has no release definition."""
    defn = _release_definition(ado, client)
    variables = defn.get("variables")
    return {name: _reference_value(variables, name) for name in CLIENT_DB_VARS}


def check_client_db(ado: Any, client: str, db_server_name: str, db_name: str,
                    tail: str = "nothing was planned") -> List[str]:
    """Raise PermissionError when ``db_server_name`` or ``db_name`` differs from the value on
    ``client``'s own release definition (ADR-0028). Return an ``attention:`` warning for each
    variable that could not be compared."""
    ref = client_db_reference(ado, client)
    wrong = []
    server = ref["db_server_name"]
    if server is not None and server.strip().lower() != db_server_name.lower():
        wrong.append(f"db_server_name {db_server_name!r} is not {server.strip()!r}")
    db = ref["db_name"]
    if db is not None and db != db_name:
        wrong.append(f"db_name {db_name!r} is not {db!r}")
    if wrong:
        raise PermissionError(f"{client}: {'; '.join(wrong)} (the value on {client}'s release definition); "
                              f"use the client's own values or correct its release definition; {tail}")
    return [f"attention: {client}'s release definition has no readable {name} variable (absent, secret or "
            f"a macro), so {name} was not checked against it: confirm it before applying"
            for name in CLIENT_DB_VARS if ref[name] is None]


# --------------------------------------------------------------- validation
def validate(code: Any, db_server_name: Any, db_name: Any, site_name: Any, email: Any) -> None:
    """Raise ValueError unless the values pass the Onboarding release's Job 1 checks (refused,
    never corrected)."""
    if not isinstance(code, str) or _CODE_RE.fullmatch(code) is None:
        raise ValueError(f"client_code {code!r} must be lower-case letters, digits and '-'")
    if not isinstance(db_server_name, str) or _SERVER_RE.fullmatch(db_server_name) is None:
        raise ValueError(f"db_server_name {db_server_name!r} must be only lower-case letters, digits, "
                         "'-' and '.'")
    for key, value in (("db_name", db_name), ("site_name", site_name)):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError(f"{key} {value!r} must be non-empty, without leading or trailing spaces")
    if not isinstance(email, str) or email.count("@") != 1:
        raise ValueError(f"email {email!r} must contain exactly one '@'")


def _server_name(key: str, value: Any) -> None:
    if not isinstance(value, str) or _SERVER_RE.fullmatch(value) is None:
        raise ValueError(f"{key} {value!r} must be only lower-case letters, digits, '-' and '.'")


def validate_location(values: Mapping[str, Any]) -> None:
    """Raise ValueError unless the six ``LOCATION_VARS`` pass the Onboarding tool's checks
    (refused, never corrected). ``values`` must hold every one of them."""
    schema = values["default_schema"]
    if (not isinstance(schema, str) or not schema or len(schema) > _TEXT_MAX
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in schema) or schema != schema.strip()):
        raise ValueError(f"default_schema {schema!r} must be 1-{_TEXT_MAX} characters, without control "
                         "characters or leading or trailing spaces")
    ip = values["db_server_ip"]
    try:
        ok = isinstance(ip, str) and str(ipaddress.IPv4Address(ip)) == ip
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"db_server_ip {ip!r} must be an IPv4 address such as 10.0.0.1 (four numbers 0-255, "
                         "no leading zeros, no spaces)")
    for key in ("dab_server_name", "web_server_name", "job_server_name"):
        _server_name(key, values[key])
    port = values["port"]
    if not isinstance(port, str) or _PORT_RE.fullmatch(port) is None or not 1 <= int(port) <= 65535:
        raise ValueError(f"port {port!r} must be a number from 1 to 65535 (digits only, no leading zero, "
                         "no spaces)")


def _port_text(port: Any) -> Any:
    """An integer port is taken as its digits; anything else is left for ``validate_location``."""
    return str(port) if isinstance(port, int) and not isinstance(port, bool) else port


def check_initiate_variables(defn: Mapping[str, Any], tail: str = "nothing was planned") -> None:
    """The Onboarding definition has a release-level variable for each ``LOCATION_VARS`` value,
    settable at release time; otherwise the value sent would be dropped."""
    found = {str(k).lower(): v for k, v in (defn.get("variables") or {}).items()}
    missing = [n for n in LOCATION_VARS if n not in found]
    fixed = [n for n in LOCATION_VARS if n in found and not (found[n] or {}).get("allowOverride")]
    if missing:
        raise ValueError(f"{defn.get('name')} has no release variable {', '.join(missing)}: add it (settable "
                         f"at release time) to the Onboarding release definition; {tail}")
    if fixed:
        raise ValueError(f"{defn.get('name')} variable {', '.join(fixed)} is not settable at release time: "
                         f"tick 'Settable at release time' on it in the Onboarding release definition; {tail}")


# ------------------------------------------------------------- prerequisites
def _deployment_groups(defn: Mapping[str, Any], tail: str = "nothing was planned") -> List[Tuple[int, str]]:
    """``(deployment group id, "stage / job")`` of every deployment-group job."""
    out: List[Tuple[int, str]] = []
    for env in defn.get("environments") or []:
        for ph in (env or {}).get("deployPhases") or []:
            kind = (ph or {}).get("phaseType")
            is_dg = (kind.strip().lower() in (_DEPLOYMENT_GROUP_PHASE[1], str(_DEPLOYMENT_GROUP_PHASE[0]))
                     if isinstance(kind, str) else kind == _DEPLOYMENT_GROUP_PHASE[0])
            if not is_dg:
                continue
            qid = (ph.get("deploymentInput") or {}).get("queueId")
            if isinstance(qid, bool) or not isinstance(qid, int) or qid <= 0:
                raise ValueError(f"{defn.get('name')}: stage '{env.get('name')}' / job '{ph.get('name')}' has "
                                 f"no deployment group; {tail}")
            out.append((qid, f"{env.get('name')} / {ph.get('name')}"))
    return out


def _check_agents(ado: Any, defn: Mapping[str, Any], db_server_name: str,
                  tail: str = "nothing was planned") -> None:
    """Every deployment group of ``defn``'s deployment-group jobs has a target tagged
    ``db_server_name``. Plan time and apply (``tail`` ends each refusal)."""
    groups = _deployment_groups(defn, tail)
    if not groups:
        raise ValueError(f"{defn.get('name')} has no deployment group job, so no deployment group agent "
                         f"tagged {db_server_name} can be checked; {tail}")
    seen = set()
    for gid, where in groups:
        if gid in seen:
            continue
        seen.add(gid)
        targets = rest.list_deployment_targets(ado, gid, tags=[db_server_name])
        tagged = [t for t in targets if isinstance(t, dict) and
                  ("tags" not in t or db_server_name.lower() in {str(x).lower() for x in t.get("tags") or []})]
        if not tagged:
            raise ValueError(f"deployment group {gid} (used by {defn.get('name')} {where}) has no target "
                             f"tagged {db_server_name}: add the tag to the DB server's agent first; "
                             f"{tail}")


# ------------------------------------------------------------------ planning
def plan_run_initiate(ado: Any, settings: Settings, client: str, db_server_name: str, db_name: str,
                      site_name: str, email: str, *, default_schema: str, db_server_ip: str,
                      dab_server_name: str, web_server_name: str, job_server_name: str,
                      port: Any) -> Tuple[Plan, Dict[str, Any]]:
    """Plan an Onboarding release for ``client`` and save it. Reads only."""
    check_run_target(settings, client)
    problem = initiate_release_problem(settings)
    if problem:
        raise PermissionError(f"{problem}; nothing was planned")
    name = client_name(client)
    code = _client_code(name).lower()
    validate(code, db_server_name, db_name, site_name, email)
    location = {"default_schema": default_schema, "db_server_ip": db_server_ip,
                "dab_server_name": dab_server_name, "web_server_name": web_server_name,
                "job_server_name": job_server_name, "port": _port_text(port)}
    validate_location(location)
    own = rest.get_release_definition_by_name(ado, name)
    if not own or not own.get("id"):
        raise ValueError(f"{name}: there is no release definition named {name}; onboard the client "
                         "(client_plan_onboard) before the Onboarding release; nothing was planned")
    db_notes = check_client_db(ado, name, db_server_name, db_name)
    defn = _release_definition(ado, settings.initiate_release)
    revision = _revision(defn, "release definition")
    check_initiate_variables(defn)
    _check_agents(ado, defn, db_server_name)
    h = history(ado, settings, code)
    check_not_running(h, "nothing was planned")
    run_dab, note = decide_run_dab(h)

    params = {"target": name, "org": settings.org, "project": settings.project,
              "definition_name": settings.initiate_release, "definition_id": int(defn["id"]),
              "definition_revision": revision, "client_code": code, "db_server_name": db_server_name,
              "db_name": db_name, "site_name": site_name, "email": email, **location, "run_dab": run_dab}
    flag = "true" if run_dab else "false"
    summary = f"Create a {settings.initiate_release} release (definition {defn['id']}) for {name}: " \
              f"client_code={code}, run_dab={flag}"
    if note:
        summary = "attention: DAB never succeeded before. " + summary
    step = Step("1", RUN_INITIATE, name, scrub(summary, cap=MAX_SUMMARY), PERMISSION, params)
    values = [("client_code", code), ("db_server_name", db_server_name), ("db_name", db_name),
              ("site_name", site_name), ("email", email), *location.items(), ("run_dab", flag),
              ("rotate_password", "false"), ("update_location", "false")]
    extra = "\n".join(
        ["Queue-time values:"] + [f"- {k}={v}" for k, v in values] +
        ["", "Confirm before applying (the plugin cannot check these):",
         f"- the App Configuration entries srv-{db_server_name} exist",
         f"- the database {db_name} exists on {db_server_name}"])
    return _finish(settings, f"Run Onboarding: {name} (run_dab={flag})", step,
                   db_notes + ([note] if note else []), extra=extra)


# ------------------------------------------------------------------ ensurer
class InitiateEnsurer(RunEnsurer):
    """``run_initiate``: the duplicate guard of ``RunEnsurer`` (records, write-ahead,
    4xx handling), its own stale checks and its own marker search."""

    required_params = REQUIRED_PARAMS

    def _search(self, step: Step, ado: Any) -> Optional[int]:
        if step.kind != RUN_INITIATE:
            raise ValueError(f"unknown run step kind {step.kind!r}")
        p = step.params
        return release_by_marker(ado, int(p["definition_id"]), marker(p["plan_id"], step.id))

    def _prepare(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        if step.kind != RUN_INITIATE:
            raise ValueError(f"unknown run step kind {step.kind!r}")
        p = step.params
        if not isinstance(p["run_dab"], bool):
            raise ValueError(f"plan step {step.id} has run_dab {p['run_dab']!r}: plan file was edited; "
                             "make a new plan")
        validate(p["client_code"], p["db_server_name"], p["db_name"], p["site_name"], p["email"])
        validate_location(p)
        ref = rest.get_release_definition_by_name(ado, p["definition_name"])
        full = ado.get_json(f"{ado.rm}/definitions/{int(ref['id'])}") if ref and ref.get("id") else None
        self._check_definition(step, ref, (full or {}).get("revision"))
        check_initiate_variables(full or {}, tail="nothing was started")
        _check_agents(ado, full or {}, p["db_server_name"], tail="nothing was started")
        check_client_db(ado, p["target"], p["db_server_name"], p["db_name"], tail="nothing was started")
        h = history(ado, self.settings, p["client_code"])
        check_not_running(h, "nothing was started")
        run_dab, _note = decide_run_dab(h)
        if run_dab != p["run_dab"]:
            raise ValueError(f"{HISTORY_CHANGED} (run_dab would now be {'true' if run_dab else 'false'}); "
                             "nothing was started")
        flag = "true" if run_dab else "false"
        variables = {"client_code": p["client_code"], "db_server_name": p["db_server_name"],
                     "db_name": p["db_name"], "site_name": p["site_name"], "email": p["email"],
                     **{k: p[k] for k in LOCATION_VARS}, "run_dab": flag, "rotate_password": "false", "update_location": "false"}
        description = (f"{marker(p['plan_id'], step.id)}: Onboarding for {p['client_code']} by phr-fleet "
                       f"(run_dab={flag})")

        def write() -> Any:
            return rest.create_release(ado, int(p["definition_id"]), description=description, variables=variables)
        return write, None, (lambda run_id: "")


def registry(settings: Settings) -> Dict[str, InitiateEnsurer]:
    ensurer = InitiateEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
