"""Run plans and their ensurers (spec 5.1, 5.2, 5.3 item 4, 5.8): ``run_plan_ci``,
``run_plan_release``, ``run_plan_redeploy``.

A run plan has one step that starts a pipeline run of one client (any client since
ADR-0028; the scope is ``core.runguard.RUN_SCOPE``). Plan builders only read; the run starts only in
``RunEnsurer.apply``, after the run guard (the combined registry wraps every ensurer
with ``guard_step``, and the ensurer calls it again, first thing in ``check`` too, so an
edited plan is refused before any read).

Step kinds:

* ``run_ci``: queue the client's CI build definition (``PHR-<CODE>``) on ``branch``.
* ``run_release``: create a release of the client's release definition (``PHR-<CODE>``)
  from one succeeded CI build (``build_id``, default the newest succeeded ``main`` build)
  as the primary build artifact (``artifact_alias``).
* ``run_redeploy``: start one stage (``env_id``, ``stage``) of an existing release again.

Step params (no bodies, no secrets): ``target, org, project, definition_name,
definition_id`` for every kind, plus ``definition_revision, branch`` (``run_ci``,
``run_release``), ``build_id, artifact_alias, ci_definition_id`` (``run_release``) and ``release_id,
env_id, stage, attempt_at_plan`` (``run_redeploy``). Every step also stores
``plan_id`` (apply refuses it unless it is the applied plan's id): the ensurer sees only the step,
and the plan id names the step's run record
and its marker.

No duplicate runs (spec 5.2, 5.8). Each step's marker is ``phr-fleet-<plan id>-<step id>``
(``marker``): a build tag added right after the queue call, the start of a release's
``description`` (``"<marker>: ..."``) and of a redeploy's comment. ``check`` answers "has
this step already started its run?": a ``started`` run record, or else a run found by its
marker (builds of the definition tagged with it; recent releases whose description starts
with it; a stage attempt above ``attempt_at_plan``), which is then recorded. A POST or
PATCH is never retried. Right before it, after the stale checks, apply creates the record
``unknown`` exclusively (write-ahead; a concurrent apply of the same plan then refuses).
Only a 4xx answer (nothing started) deletes it; success overwrites it with ``started``.
So after a timeout, a dropped connection, a 5xx, an answer without a run id or an
interrupted apply the record stays ``unknown``, and every later apply refuses ("outcome unknown ...") until the run is found
by its marker or the user makes a new plan. The refusal names the ``run_list`` call
that shows the run (``where_to_look``).

Stale checks at apply: the definition's id (and, for ``run_ci``/``run_release``, its
revision) must equal the plan's; for ``run_release`` the plan's ``ci_definition_id`` must be
the target's CI definition, resolved again by name, and the build one of its builds that
still succeeded; the stage must
still be redeployable. Apply returns at once with ``run_id`` and ``web_url``; it does
not wait for the run.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from ...core.ado import AdoError
from ...core.guard import guard_step
from ...core.naming import client_code, client_name
from ...core.plans import PLAN_ID_RE, Plan, PlanStore, Step, new_plan
from ...core.redact import scrub
from ...core.runguard import check_run_target
from ...core.settings import Settings
from . import rest
from .records import POLL_FIRST, RunRecord, RunRecords

__all__ = ["KINDS", "RUN_CI", "RUN_RELEASE", "RUN_REDEPLOY", "REDEPLOYABLE", "REQUIRED_PARAMS",
           "OUTCOME_UNKNOWN", "NON_MAIN_CI", "where_to_look", "outcome_unknown", "PLAN_EDITED", "PRODUCTION_CI", "REDEPLOY_WARNING", "INITIATE_FIRST", "marker",
           "runs_dir", "release_by_marker", "plan_run_ci", "plan_run_release", "plan_run_redeploy", "RunEnsurer",
           "registry"]

KINDS: Tuple[str, ...] = ("run_ci", "run_release", "run_redeploy")
RUN_CI, RUN_RELEASE, RUN_REDEPLOY = KINDS

ROUTE = "local"
ROUTE_REASON = "runs are started by apply on this machine"
MAX_SUMMARY = 300
RECENT_RELEASES = 50       # releases searched for a marker
TAGGED_BUILDS = 5

REDEPLOYABLE = ("succeeded", "partiallySucceeded", "rejected", "canceled")
OUTCOME_UNKNOWN = f"outcome unknown: the earlier apply may have started this run; {POLL_FIRST}"
PRODUCTION_CI = "on main this creates a release and deploys to the client's servers (PRODUCTION)"
NON_MAIN_CI = ("the client's CD trigger is expected on main: builds on branches other than main may not trigger "
               "a release, so run_status may report \"no release was created\" for this build")
PRODUCTION_RELEASE = "this release deploys to the client's servers (PRODUCTION)"
REDEPLOY_WARNING = "a redeploy reuses the variables copied when the release was created"
INITIATE_FIRST = "run the Onboarding release first (run_plan_initiate)"
PLAN_EDITED = "plan file was edited; make a new plan"

PERMISSIONS = {
    RUN_CI: "Build (Read & execute)",
    RUN_RELEASE: "Release (Read, write & execute)",
    RUN_REDEPLOY: "Release (Read, write & execute)",
}

_BASE = ("target", "org", "project", "definition_name", "definition_id", "plan_id")
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    RUN_CI: (*_BASE, "definition_revision", "branch"),
    RUN_RELEASE: (*_BASE, "definition_revision", "branch", "build_id", "artifact_alias", "ci_definition_id"),
    RUN_REDEPLOY: (*_BASE, "release_id", "env_id", "stage", "attempt_at_plan"),
}

_BRANCH_RE = re.compile(r"[A-Za-z0-9._\-][A-Za-z0-9._/\-]{0,199}")


# ------------------------------------------------------------------- helpers
def marker(plan_id: str, step_id: str) -> str:
    """The step's marker: a build tag and the start of a release description."""
    return f"phr-fleet-{plan_id}-{step_id}"


def where_to_look(step: Step) -> str:
    """The ``run_list`` call that shows the run ``step`` may have started."""
    p = step.params if isinstance(step.params, dict) else {}
    if step.kind in (RUN_CI, "run_first_ci"):
        return f'run_list(client="{step.target}", kind="ci")'
    if step.kind == "run_initiate":
        return f'run_list(definition="{p.get("definition_name")}", kind="release")'
    return f'run_list(client="{step.target}", kind="release")'


def outcome_unknown(step: Step) -> str:
    """OUTCOME_UNKNOWN plus where to look for this step's run."""
    return f"{OUTCOME_UNKNOWN} (look here: {where_to_look(step)})"


def runs_dir(settings: Settings):
    return settings.home / "runs"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _initiate_passed(ado: Any, settings: Settings, code: str) -> bool:
    """Has client ``code`` a passed Onboarding release? (T7; imported only when asked.)"""
    from .initiate import initiate_passed
    return bool(initiate_passed(ado, settings, code))


def _branch(branch: Any) -> str:
    b = str(branch or "").strip()
    if b.startswith("refs/heads/"):
        b = b[len("refs/heads/"):]
    if not _BRANCH_RE.fullmatch(b) or ".." in b or b.endswith("/"):
        raise ValueError(f"invalid branch {branch!r}")
    return b


def _short_branch(ref: Any) -> str:
    ref = str(ref or "")
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref


def _int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{what} must be a positive whole number, not {value!r}")
    return value


def _web(obj: Mapping[str, Any]) -> Optional[str]:
    return ((obj.get("_links") or {}).get("web") or {}).get("href")


def _ci_definition(ado: Any, name: str) -> Dict[str, Any]:
    d = rest.get_build_definition_by_name(ado, name)
    if not d or not d.get("id"):
        raise ValueError(f"{name}: there is no CI build definition named {name}")
    return d


def _release_definition(ado: Any, name: str) -> Dict[str, Any]:
    """The full release definition named ``name`` (the list omits artifacts)."""
    ref = rest.get_release_definition_by_name(ado, name)
    if not ref or not ref.get("id"):
        raise ValueError(f"{name}: there is no release definition named {name}")
    return ado.get_json(f"{ado.rm}/definitions/{int(ref['id'])}")


def _succeeded_main_builds(ado: Any, definition_id: int, top: int = 1) -> List[Dict[str, Any]]:
    return rest.list_builds(ado, definition_id, branch="main", result="succeeded", top=top)


def _build_ok(build: Mapping[str, Any]) -> bool:
    return build.get("status") == "completed" and build.get("result") == "succeeded"


def _primary_alias(defn: Mapping[str, Any], ci_definition_id: int) -> str:
    arts = [a for a in defn.get("artifacts") or [] if isinstance(a, dict)]
    primary = next((a for a in arts if a.get("isPrimary")), None) or \
        next((a for a in arts if a.get("type") == "Build"), None)
    name = defn.get("name")
    if primary is None or primary.get("type") != "Build" or not primary.get("alias"):
        raise ValueError(f"release definition {name} has no primary build artifact")
    ref = ((primary.get("definitionReference") or {}).get("definition") or {}).get("id")
    if ref is not None and str(ref) != str(ci_definition_id):
        raise ValueError(f"the primary artifact of release definition {name} is not the CI definition "
                         f"{name} (id {ci_definition_id})")
    return str(primary["alias"])


def _environment(release: Mapping[str, Any], *, name: Optional[str] = None,
                 env_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    for e in release.get("environments") or []:
        if not isinstance(e, dict):
            continue
        if env_id is not None and e.get("id") == env_id:
            return e
        if name is not None and str(e.get("name", "")).lower() == name.lower():
            return e
    return None


def _attempt(env: Mapping[str, Any]) -> int:
    return max((int(s.get("attempt") or 0) for s in env.get("deploySteps") or [] if isinstance(s, dict)),
               default=0)


def _revision(defn: Mapping[str, Any], what: str) -> int:
    rev = defn.get("revision")
    if isinstance(rev, bool) or not isinstance(rev, int):
        raise ValueError(f"{what} {defn.get('name')} (id {defn.get('id')}) reports no revision, so a change "
                         "to it could not be detected at apply; nothing was planned")
    return rev


def _base_params(settings: Settings, name: str, definition: Mapping[str, Any]) -> Dict[str, Any]:
    return {"target": name, "org": settings.org, "project": settings.project,
            "definition_name": name, "definition_id": int(definition["id"])}


def release_by_marker(ado: Any, definition_id: int, m: str) -> Optional[int]:
    """The id of a recent release of ``definition_id`` whose description is the marker
    ``m`` or starts with ``"<m>:"``; None when there is none."""
    for r in rest.list_releases(ado, int(definition_id), top=RECENT_RELEASES):
        desc = str(r.get("description") or "")
        if r.get("id") and (desc == m or desc.startswith(m + ":")):
            return int(r["id"])
    return None


def _finish(settings: Settings, title: str, step: Step, warnings: List[str],
            extra: str = "") -> Tuple[Plan, Dict[str, Any]]:
    plan = new_plan(title, [step], route=ROUTE, route_reason=ROUTE_REASON)
    plan.steps[0].params["plan_id"] = plan.id
    warnings = [scrub(w) for w in warnings]
    plan.warnings = {step.target: warnings} if warnings else {}
    PlanStore(settings.plans_dir).save(plan)
    text = plan.render_text()
    if extra:
        text += "\n\n" + extra
    if warnings:
        text += "\n\nWarnings:\n" + "\n".join(f"- {w}" for w in warnings)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary} for s in plan.steps],
        "warnings": dict(plan.warnings),
        "text": scrub(text, cap=5000),
        "unchanged": [],
        "step_errors": {},
        "route": ROUTE,
    }
    return plan, result


# ------------------------------------------------------------------ planning
def plan_run_ci(ado: Any, settings: Settings, client: str, branch: str = "main") -> Tuple[Plan, Dict[str, Any]]:
    """Plan a CI build of ``client`` on ``branch`` and save it. Reads only.

    Refused (nothing saved) outside the run scope, without the client's CI definition,
    and (spec 5.3 item 4) when the client has no succeeded ``main`` build and no passed
    Onboarding release."""
    check_run_target(settings, client)
    name = client_name(client)
    branch = _branch(branch)
    defn = _ci_definition(ado, name)
    if not _succeeded_main_builds(ado, int(defn["id"])) and \
            not _initiate_passed(ado, settings, client_code(name).lower()):
        raise ValueError(f"{name} has no succeeded CI build on main and no passed Onboarding release: "
                         f"{INITIATE_FIRST}")
    params = {**_base_params(settings, name, defn), "definition_revision": _revision(defn, "CI build definition"),
              "branch": branch}
    step = Step("1", RUN_CI, name, scrub(f"Queue CI build {name} (definition {defn['id']}) on {branch}",
                                         cap=MAX_SUMMARY), PERMISSIONS[RUN_CI], params)
    warnings = [PRODUCTION_CI] if branch == "main" else [PRODUCTION_CI, NON_MAIN_CI]
    return _finish(settings, f"Run CI: {name} on {branch}", step, warnings)


def plan_run_release(ado: Any, settings: Settings, client: str,
                     build_id: Optional[int] = None) -> Tuple[Plan, Dict[str, Any]]:
    """Plan a release of ``client``'s release definition from ``build_id`` (default the
    newest succeeded ``main`` build of its CI definition) and save it. Reads only."""
    check_run_target(settings, client)
    name = client_name(client)
    ci = _ci_definition(ado, name)
    if build_id is None:
        builds = _succeeded_main_builds(ado, int(ci["id"]))
        if not builds:
            raise ValueError(f"{name} has no succeeded CI build on main to release")
        build = rest.get_build(ado, int(builds[0]["id"]))
    else:
        bid = _int(build_id, "build_id")
        try:
            build = rest.get_build(ado, bid)
        except AdoError as e:
            if e.status == 404:
                raise ValueError(f"build {bid} not found") from None
            raise
    bid = int(build.get("id") or 0)
    if (build.get("definition") or {}).get("id") != ci["id"]:
        raise ValueError(f"build {bid} is not a build of {name}'s CI definition (id {ci['id']})")
    if not _build_ok(build):
        raise ValueError(f"build {bid} has not succeeded (status {build.get('status')}, "
                         f"result {build.get('result')})")
    rdef = _release_definition(ado, name)
    alias = _primary_alias(rdef, int(ci["id"]))
    params = {**_base_params(settings, name, rdef), "definition_revision": _revision(rdef, "release definition"),
              "branch": _short_branch(build.get("sourceBranch")), "build_id": bid, "artifact_alias": alias,
              "ci_definition_id": int(ci["id"])}
    step = Step("1", RUN_RELEASE, name,
                scrub(f"Create a release of {name} (definition {rdef['id']}) from build {bid} "
                      f"({build.get('buildNumber')})", cap=MAX_SUMMARY), PERMISSIONS[RUN_RELEASE], params)
    return _finish(settings, f"Run release: {name} from build {bid}", step, [PRODUCTION_RELEASE])


def plan_run_redeploy(ado: Any, settings: Settings, client: str, release_id: int,
                      stage: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan a redeploy of stage ``stage`` of release ``release_id`` of ``client`` and save
    it. Reads only. The stage must be succeeded, partiallySucceeded, rejected or canceled."""
    check_run_target(settings, client)
    name = client_name(client)
    rid = _int(release_id, "release_id")
    if not isinstance(stage, str) or not stage.strip():
        raise ValueError("stage must be a stage name")
    ref = rest.get_release_definition_by_name(ado, name)
    if not ref or not ref.get("id"):
        raise ValueError(f"{name}: there is no release definition named {name}")
    try:
        release = rest.get_release(ado, rid)
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"release {rid} not found") from None
        raise
    if (release.get("releaseDefinition") or {}).get("id") != ref["id"]:
        raise ValueError(f"release {rid} is not a release of {name} (definition id {ref['id']})")
    env = _environment(release, name=stage.strip())
    if env is None:
        names = ", ".join(str(e.get("name")) for e in release.get("environments") or [] if isinstance(e, dict))
        raise ValueError(f"release {rid} has no stage {stage!r} (stages: {names})")
    status = env.get("status")
    if status not in REDEPLOYABLE:
        raise ValueError(f"stage {env.get('name')} of release {rid} is {status}: only a stage that is "
                         f"{', '.join(REDEPLOYABLE)} can be redeployed")
    params = {**_base_params(settings, name, ref), "release_id": rid, "env_id": int(env["id"]),
              "stage": str(env.get("name")), "attempt_at_plan": _attempt(env)}
    step = Step("1", RUN_REDEPLOY, name,
                scrub(f"Redeploy stage {env.get('name')} of release {release.get('name') or rid} of {name}",
                      cap=MAX_SUMMARY), PERMISSIONS[RUN_REDEPLOY], params)
    return _finish(settings, f"Redeploy: {name} release {rid} stage {env.get('name')}", step,
                   [REDEPLOY_WARNING, PRODUCTION_RELEASE])


# ------------------------------------------------------------------ ensurer
def _started(kind: str, run_id: Any) -> str:
    return f"already started: {kind} run {run_id}"


def _stale(what: str) -> ValueError:
    return ValueError(f"{what} since the plan was made: create a new plan; nothing was started")


class RunEnsurer:
    """``core.plans.Ensurer`` for every kind in KINDS. ``check`` reads (and records a run it
    finds by its marker); ``apply`` starts the run once.

    Another toolset's run kind (``run_initiate``) subclasses it: it sets
    ``required_params`` and overrides ``_prepare`` and ``_search``; the duplicate guard
    (records, write-ahead, 4xx handling) stays here."""

    required_params: Mapping[str, Tuple[str, ...]] = REQUIRED_PARAMS
    # A run starts only when every earlier step of its plan succeeded (ADR-0029: an onboarding
    # plan ends with run steps; a one-step run plan has no earlier step).
    requires_prior_success = True

    def __init__(self, settings: Settings):
        self.settings = settings
        self.records = RunRecords(runs_dir(settings))

    def _verify(self, step: Step) -> None:
        guard_step(step, self.settings)
        required = self.required_params.get(step.kind)
        if required is None:
            raise ValueError(f"unknown run step kind {step.kind!r}")
        missing = [k for k in required if step.params.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if not isinstance(step.params["plan_id"], str) or PLAN_ID_RE.fullmatch(step.params["plan_id"]) is None:
            raise ValueError(f"plan step {step.id} has an invalid plan_id: {PLAN_EDITED}")

    def _load(self, step: Step) -> Optional[RunRecord]:
        """The step's record; an unreadable one is refused, naming where to look."""
        try:
            return self.records.load(step.params["plan_id"], step.id)
        except ValueError as e:
            raise ValueError(f"{e} (look here: {where_to_look(step)})") from None

    def _save(self, step: Step, run_id: Optional[int], state: str) -> None:
        self.records.save(RunRecord(plan_id=step.params["plan_id"], step_id=step.id, kind=step.kind,
                                    definition_id=int(step.params["definition_id"]), run_id=run_id,
                                    state=state, created=_now()))

    def _create_unknown(self, step: Step) -> None:
        self.records.create(RunRecord(plan_id=step.params["plan_id"], step_id=step.id, kind=step.kind,
                                      definition_id=int(step.params["definition_id"]), run_id=None,
                                      state="unknown", created=_now()))

    # ----------------------------------------------------------------- check
    def check(self, step: Step, ado: Any):
        """``"already started: <kind> run <id>"`` when this step has started its run;
        False when it has not (or the outcome is unknown: ``apply`` then refuses)."""
        self._verify(step)
        rec = self._load(step)
        if rec is not None and rec.state == "started":
            return _started(step.kind, rec.run_id)
        found = self._search(step, ado)
        if found is not None:
            self._save(step, found, "started")
            return _started(step.kind, found)
        return False

    def _search(self, step: Step, ado: Any) -> Optional[int]:
        """The id of the run this step started, found by its marker in Azure DevOps."""
        p = step.params
        m = marker(p["plan_id"], step.id)
        if step.kind == RUN_CI:
            for b in rest.list_builds(ado, int(p["definition_id"]), tag=m, top=TAGGED_BUILDS):
                if b.get("id") and ("tags" not in b or m in (b.get("tags") or [])):
                    return int(b["id"])
            return None
        if step.kind == RUN_RELEASE:
            return release_by_marker(ado, int(p["definition_id"]), m)
        if step.kind == RUN_REDEPLOY:
            release = rest.get_release(ado, int(p["release_id"]))
            env = _environment(release, env_id=p["env_id"])
            if env is not None and _attempt(env) > int(p["attempt_at_plan"]):
                return int(p["release_id"])
            return None
        raise ValueError(f"unknown run step kind {step.kind!r}")

    # ----------------------------------------------------------------- apply
    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        self._verify(step)
        rec = self._load(step)
        if rec is not None and rec.state == "unknown":
            raise RuntimeError(outcome_unknown(step))
        if rec is not None:
            raise RuntimeError(f"{_started(step.kind, rec.run_id)}; nothing was started")
        write, web, finish = self._prepare(step, ado)
        # Write-ahead: record "unknown" BEFORE the start call, exclusively. From here on, any
        # interruption (exception, Ctrl-C, process kill) leaves a record that blocks a second
        # start; a concurrent apply of the same plan finds it and refuses. If this write
        # fails, nothing has started.
        try:
            self._create_unknown(step)
        except FileExistsError:
            raise RuntimeError(outcome_unknown(step)) from None
        try:
            res = write()
        except AdoError as e:
            if 400 <= e.status < 500:     # refused by Azure DevOps: nothing started
                self.records.delete(step.params["plan_id"], step.id)
            raise                         # anything else keeps the "unknown" record
        res = res if isinstance(res, dict) else {}
        run_id = int(step.params["release_id"]) if step.kind == RUN_REDEPLOY else res.get("id")
        if isinstance(run_id, bool) or not isinstance(run_id, int):
            raise RuntimeError(f"the start call returned no run id; {outcome_unknown(step)}")
        try:
            self._save(step, run_id, "started")
        except Exception:
            finish(run_id)                # the marker still finds the run on a re-apply
            raise
        out: Dict[str, Any] = {"run_id": run_id, "web_url": web or _web(res)}
        note = finish(run_id)
        if note:
            out["detail"] = note
        return out

    def _prepare(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        """Stale checks, then ``(write, web url, finish)``; raises (nothing started, no
        record written) when the step may not start."""
        if step.kind == RUN_CI:
            return self._prepare_ci(step, ado)
        if step.kind == RUN_RELEASE:
            return self._prepare_release(step, ado)
        if step.kind == RUN_REDEPLOY:
            return self._prepare_redeploy(step, ado)
        raise ValueError(f"unknown run step kind {step.kind!r}")

    def _check_definition(self, step: Step, found: Optional[Mapping[str, Any]], revision: Any = None) -> None:
        p = step.params
        if not found or not found.get("id"):
            raise _stale(f"definition {p['definition_name']} no longer exists")
        if found.get("id") != p["definition_id"]:
            raise _stale(f"definition {p['definition_name']} id changed ({p['definition_id']} -> {found.get('id')})")
        if "definition_revision" in p and revision != p["definition_revision"]:
            raise _stale(f"definition {p['definition_name']} changed (revision {p['definition_revision']} -> "
                         f"{revision})")

    def _prepare_ci(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        p = step.params
        ref = rest.get_build_definition_by_name(ado, p["definition_name"])
        self._check_definition(step, ref, (ref or {}).get("revision"))
        branch = _branch(p["branch"])
        m = marker(p["plan_id"], step.id)

        def finish(run_id: int) -> str:
            try:
                rest.add_build_tag(ado, run_id, m)
            except Exception as e:   # the run started; a missing tag is a note, not a failure
                return scrub(f"build {run_id} queued, but the tag {m} was not added "
                             f"({type(e).__name__}: {e}); the run record still prevents a second run",
                             cap=300)
            return ""
        return (lambda: rest.queue_build(ado, int(p["definition_id"]), branch)), None, finish

    def _prepare_release(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        p = step.params
        ref = rest.get_release_definition_by_name(ado, p["definition_name"])
        full = ado.get_json(f"{ado.rm}/definitions/{int(ref['id'])}") if ref and ref.get("id") else None
        self._check_definition(step, ref, (full or {}).get("revision"))
        ci = rest.get_build_definition_by_name(ado, p["definition_name"])   # the target's own CI
        if not ci or not ci.get("id") or ci.get("id") != p["ci_definition_id"]:
            raise _stale(f"the plan's CI definition (id {p['ci_definition_id']}) is not {step.target}'s CI "
                         f"definition {p['definition_name']} (id {(ci or {}).get('id')})")
        bid = int(p["build_id"])
        try:
            build = rest.get_build(ado, bid)
        except AdoError as e:
            if e.status == 404:
                raise _stale(f"build {bid} no longer exists") from None
            raise
        if (build.get("definition") or {}).get("id") != p["ci_definition_id"]:
            raise _stale(f"build {bid} is not a build of {step.target}'s CI definition "
                         f"(id {p['ci_definition_id']})")
        if not _build_ok(build):
            raise _stale(f"build {bid} is no longer succeeded (status {build.get('status')}, "
                         f"result {build.get('result')})")
        m = marker(p["plan_id"], step.id)
        artifacts = [{"alias": p["artifact_alias"],
                      "instanceReference": {"id": str(bid), "name": str(build.get("buildNumber") or bid)}}]
        description = f"{m}: created by phr-fleet from build {bid}"

        def write() -> Any:
            return rest.create_release(ado, int(p["definition_id"]), description=description, artifacts=artifacts)
        return write, None, (lambda run_id: "")

    def _prepare_redeploy(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        p = step.params
        ref = rest.get_release_definition_by_name(ado, p["definition_name"])
        self._check_definition(step, ref)
        rid = int(p["release_id"])
        try:
            release = rest.get_release(ado, rid)
        except AdoError as e:
            if e.status == 404:
                raise _stale(f"release {rid} no longer exists") from None
            raise
        if (release.get("releaseDefinition") or {}).get("id") != p["definition_id"]:
            raise _stale(f"release {rid} is not a release of {step.target}")
        env = _environment(release, env_id=p["env_id"])
        if env is None or str(env.get("name")) != p["stage"]:
            raise _stale(f"stage {p['stage']} (id {p['env_id']}) of release {rid} no longer exists")
        if env.get("status") not in REDEPLOYABLE:
            raise _stale(f"stage {p['stage']} of release {rid} is now {env.get('status')}")
        comment = f"{marker(p['plan_id'], step.id)}: redeploy of stage {p['stage']} by phr-fleet"

        def write() -> Any:
            return rest.redeploy_stage(ado, rid, int(p["env_id"]), comment)
        return write, _web(release), (lambda run_id: "")


def registry(settings: Settings) -> Dict[str, RunEnsurer]:
    ensurer = RunEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
