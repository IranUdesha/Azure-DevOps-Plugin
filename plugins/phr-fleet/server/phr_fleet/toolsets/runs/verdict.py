"""Run verdict: which release stages a build's tags select, and whether they passed.

Pure functions over a classic release as Release - Get returns it (the release carries
the definition snapshot it was created from). No REST and no MCP code.

A stage is **expected** when every artifact condition on it is satisfied by the build
tags and it has a release-start trigger, or every stage it waits on is expected. Stages
with no automatic trigger (manual only) are not expected. Stages that are not expected
are listed for information and never counted (design 5.4).

Triggers this module cannot read (an unknown condition type, a schedule, an artifact
condition on any artifact but the one primary artifact, several primary artifacts,
wildcard or exclude tag filters, an unknown predecessor, a cycle) make the
verdict ``unknown``, naming the stage and the condition; never ``passed`` (design 5.8).

Template v2's loader stage (ADR-0009) changes how stages are selected; it replaces
``expected_stages`` only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

PASSED = "passed"
FAILED = "failed"
RUNNING = "running"
WAITING = "waiting_for_approval"
NO_STAGES = "no_stages_selected"
UNKNOWN = "unknown"

_EVENT, _ENV_STATE, _ARTIFACT = "event", "environmentState", "artifact"
# Release - Get may give the enum name; the definition export gives the number.
_CONDITION_TYPES = {1: _EVENT, 2: _ENV_STATE, 4: _ARTIFACT,
                    _EVENT: _EVENT, _ENV_STATE: _ENV_STATE, _ARTIFACT: _ARTIFACT}
_RELEASE_STARTED = "releasestarted"

_SUCCEEDED = {"succeeded"}
_FAILED = {"rejected", "canceled", "partiallysucceeded", "failed"}
_UNFINISHED = {"notstarted", "inprogress", "queued", "scheduled", "undefined"}

# The Onboarding release's second stage, lower case. It is named "DAB" (checked live on
# definition 32); "DAB", the name the design used, is accepted too.
DAB_STAGES = frozenset({"dab", "dab init"})


@dataclass
class StageView:
    name: str
    env_id: int
    status: str
    expected: bool
    reason: str
    waiting_for_approval: bool
    attempt: int


@dataclass
class Verdict:
    state: str
    stages: List[StageView]
    detail: str


# ---- reading one stage ----------------------------------------------------------------

@dataclass
class _Triggers:
    started: bool
    predecessors: List[str]
    tags: List[str]            # required tags of the one artifact condition ([] = no tag filter)
    has_artifact: bool


def _condition_type(cond: Dict[str, Any]) -> Optional[str]:
    raw = cond.get("conditionType")
    if isinstance(raw, bool):
        return None
    return _CONDITION_TYPES.get(raw)


def _primary_alias(release: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """The alias of the release's one primary artifact, or (None, why it cannot be used).

    Other (non-primary) artifacts are allowed: PHR-ABC also carries ``_PHR-Pipelines``.
    A stage condition on one of them is still not understood (``_read_triggers``)."""
    artifacts = [a for a in release.get("artifacts") or [] if isinstance(a, dict)]
    primary = [a for a in artifacts if a.get("isPrimary") is True]
    if len(primary) > 1:
        return None, f"the release has {len(primary)} primary artifacts, which is not understood"
    if not primary or not primary[0].get("alias"):
        return None, "the release has no primary artifact"
    return str(primary[0]["alias"]), ""


def _read_triggers(env: Dict[str, Any], primary: Tuple[Optional[str], str]
                   ) -> Tuple[Optional[_Triggers], Optional[str]]:
    """Return (triggers, None) or (None, why the stage's triggers cannot be read).
    ``primary`` is (alias of the primary artifact, why there is none)."""
    name = env.get("name", "?")
    if env.get("schedules"):
        return None, f"stage '{name}': a schedule trigger is not understood"
    triggers = _Triggers(started=False, predecessors=[], tags=[], has_artifact=False)
    for cond in env.get("conditions") or []:
        cname = str(cond.get("name", ""))
        ctype = _condition_type(cond)
        if ctype is None:
            return None, (f"stage '{name}': condition '{cname}' of type "
                          f"'{cond.get('conditionType')}' is not understood")
        if ctype == _EVENT:
            if cname.lower() != _RELEASE_STARTED:
                return None, f"stage '{name}': event condition '{cname}' is not understood"
            triggers.started = True
        elif ctype == _ENV_STATE:
            triggers.predecessors.append(cname)
        else:
            if triggers.has_artifact:
                return None, (f"stage '{name}': condition '{cname}' adds a second artifact "
                              "source, which is not understood")
            alias, no_alias = primary
            if alias is None:
                return None, f"stage '{name}': artifact condition '{cname}': {no_alias}"
            if cname != alias:
                return None, (f"stage '{name}': artifact condition '{cname}' is not on the primary "
                              f"artifact '{alias}', which is not understood")
            tags, why = _artifact_tags(cond.get("value"))
            if why:
                return None, f"stage '{name}': artifact condition '{cname}' {why}"
            triggers.has_artifact = True
            triggers.tags = tags
    if triggers.has_artifact and not triggers.started and not triggers.predecessors:
        alias = next(str(c.get("name", "")) for c in env.get("conditions") or []
                     if _condition_type(c) == _ARTIFACT)
        return None, (f"stage '{name}': artifact condition '{alias}' without a release-start "
                      "or stage trigger is not understood")
    return triggers, None


def _artifact_tags(value: Any) -> Tuple[List[str], Optional[str]]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        return [], "has a value that cannot be read"
    tags = parsed.get("tags", [])
    if tags is None:
        tags = []
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        return [], "has a tag filter that cannot be read"
    for tag in tags:
        t = tag.strip()
        if not t or any(ch in t for ch in "*?") or t[0] in "-!":
            return [], f"has a wildcard, exclude or empty tag filter '{tag}', which is not understood"
    return [t.strip() for t in tags], None


# ---- expected stages ------------------------------------------------------------------

def _ordered(release: Dict[str, Any]) -> List[Dict[str, Any]]:
    envs = list(release.get("environments") or [])
    return [e for _, e in sorted(enumerate(envs), key=lambda p: (p[1].get("rank", p[0]), p[0]))]


def _status(env: Dict[str, Any]) -> str:
    return str(env.get("status") or "")


def _waiting(env: Dict[str, Any]) -> bool:
    status = _status(env).lower()
    if status in _SUCCEEDED or status in _FAILED:
        return False
    approvals = list(env.get("preDeployApprovals") or []) + list(env.get("postDeployApprovals") or [])
    return any(str(a.get("status", "")).lower() == "pending" for a in approvals)


def _view(env: Dict[str, Any], expected: bool, reason: str) -> StageView:
    return StageView(name=str(env.get("name", "")), env_id=int(env.get("id") or 0),
                     status=_status(env), expected=expected, reason=reason,
                     waiting_for_approval=_waiting(env),
                     attempt=len(env.get("deploySteps") or []))


def _evaluate(release: Dict[str, Any], build_tags: Set[str]) -> Tuple[List[StageView], List[str]]:
    """Every stage with its expectedness, plus the reasons any stage cannot be read."""
    envs = _ordered(release)
    tags = {t.strip().lower() for t in build_tags}
    by_name = {str(e.get("name", "")): e for e in envs}
    unknowns: List[str] = []
    read: Dict[str, Optional[_Triggers]] = {}
    primary = _primary_alias(release)
    for env in envs:
        triggers, why = _read_triggers(env, primary)
        read[str(env.get("name", ""))] = triggers
        if why:
            unknowns.append(why)

    # name -> (expected, reason, readable)
    result: Dict[str, Tuple[bool, str, bool]] = {}
    visiting: Set[str] = set()

    def resolve(name: str) -> Tuple[bool, str, bool]:
        if name in result:
            return result[name]
        triggers = read[name]
        if triggers is None:
            result[name] = (False, "its triggers cannot be read", False)
            return result[name]
        if name in visiting:
            unknowns.append(f"stage '{name}': its stage conditions form a cycle, which is not understood")
            result[name] = (False, "its stage conditions form a cycle", False)
            return result[name]
        visiting.add(name)
        outcome = _decide(name, triggers)
        visiting.discard(name)
        result.setdefault(name, outcome)
        return result[name]

    def _decide(name: str, triggers: _Triggers) -> Tuple[bool, str, bool]:
        if not triggers.started and not triggers.predecessors:
            return False, "manual only (no automatic trigger)", True
        missing = [t for t in triggers.tags if t.lower() not in tags]
        if missing:
            return False, f"tag(s) {', '.join(missing)} not in the build tags", True
        if triggers.started:
            why = "starts with the release"
            return True, why + (f", tag(s) {', '.join(triggers.tags)}" if triggers.tags else ""), True
        for pred in triggers.predecessors:
            if pred not in by_name:
                unknowns.append(f"stage '{name}': condition '{pred}' names a stage that is not in "
                                "the release, which is not understood")
                return False, f"waits on '{pred}', which is not in the release", False
            expected, _, readable = resolve(pred)
            if not readable:
                return False, f"waits on '{pred}', which cannot be read", False
            if not expected:
                return False, f"waits on '{pred}', which is not expected", True
        return True, "after " + ", ".join(triggers.predecessors), True

    views = []
    for env in envs:
        expected, reason, _ = resolve(str(env.get("name", "")))
        views.append(_view(env, expected, reason))
    return views, unknowns


def expected_stages(release: Dict[str, Any], build_tags: Set[str]) -> List[StageView]:
    """Every stage of the release, in rank order, marked expected or not for these tags."""
    return _evaluate(release, build_tags)[0]


# ---- verdicts ---------------------------------------------------------------------

def _outcome(view: StageView) -> Tuple[str, str]:
    status = view.status.lower()
    if status in _SUCCEEDED:
        return PASSED, ""
    if status in _FAILED:
        return FAILED, f"stage '{view.name}' is {view.status}"
    if view.waiting_for_approval:
        return WAITING, f"stage '{view.name}' waits for an approval"
    if status in _UNFINISHED:
        return RUNNING, f"stage '{view.name}' is {view.status or 'not started'}"
    return UNKNOWN, f"stage '{view.name}' has status '{view.status}', which is not understood"


def _judge(stages: List[StageView], outcomes: List[Tuple[str, str]]) -> Verdict:
    for state in (UNKNOWN, FAILED, WAITING, RUNNING):
        found = [msg for s, msg in outcomes if s == state]
        if found:
            return Verdict(state, stages, "; ".join(found))
    return Verdict(PASSED, stages, "every expected stage succeeded")


def release_verdict(release: Dict[str, Any], build_tags: Set[str]) -> Verdict:
    """The verdict of a CI-triggered release: only the stages the build tags select count."""
    stages, unknowns = _evaluate(release, build_tags)
    if unknowns:
        return Verdict(UNKNOWN, stages, "; ".join(unknowns))
    expected = [s for s in stages if s.expected]
    if not expected:
        shown = ", ".join(sorted(build_tags)) or "none"
        return Verdict(NO_STAGES, stages, f"the build tags ({shown}) select no stage of this release")
    return _judge(stages, [_outcome(s) for s in expected])


def _run_dab(release: Dict[str, Any]) -> bool:
    var = (release.get("variables") or {}).get("run_dab")
    value = var.get("value") if isinstance(var, dict) else var
    if value is None:
        return True                       # the Onboarding default
    return str(value).strip().lower() != "false"


def _job_statuses(env: Dict[str, Any]) -> List[str]:
    steps = env.get("deploySteps") or []
    if not steps:
        return []
    statuses = []
    for phase in steps[-1].get("releaseDeployPhases") or []:
        for job in phase.get("deploymentJobs") or []:
            inner = job.get("job") if isinstance(job.get("job"), dict) else job
            statuses.append(str(inner.get("status", "")).lower())
    return statuses


def initiate_verdict(release: Dict[str, Any]) -> Verdict:
    """The verdict of an Onboarding release: both stages are expected. DAB passes
    when Azure DevOps reports it `succeeded`; if every job in it was skipped, only when
    run_dab is false (decision e). Every job skipped while run_dab is true is a failure."""
    envs = _ordered(release)
    if not envs:
        return Verdict(UNKNOWN, [], "the release has no stages")
    run_dab = _run_dab(release)
    stages: List[StageView] = []
    outcomes: List[Tuple[str, str]] = []
    for env in envs:
        name = str(env.get("name", ""))
        jobs = _job_statuses(env)
        all_skipped = bool(jobs) and all(j == "skipped" for j in jobs)
        status = _status(env).lower()
        # Spec 5.8: judged by the status Azure DevOps reports. Only a `succeeded` stage may
        # pass by run_dab=false; rejected / partiallySucceeded go through _outcome and fail.
        if name.strip().lower() in DAB_STAGES and all_skipped and status in _SUCCEEDED:
            if run_dab:
                view = _view(env, True, "every job was skipped although run_dab is true")
                outcomes.append((FAILED, f"stage '{name}': every job was skipped although run_dab is true"))
            else:
                view = _view(env, True, "every job skipped by run_dab=false (counts as a pass)")
                outcomes.append((PASSED, ""))
        else:
            view = _view(env, True, "Onboarding stage")
            outcomes.append(_outcome(view))
        stages.append(view)
    return _judge(stages, outcomes)
