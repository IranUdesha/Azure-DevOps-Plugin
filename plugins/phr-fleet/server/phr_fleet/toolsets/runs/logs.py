"""Why a run failed: failure issues and scrubbed log tails (spec 5.6). No MCP code.

``explain_build`` and ``explain_release`` return the error and warning **issues** Azure
DevOps recorded for each failed stage/job/task, and the step that failed first. Raw log
lines are read only with ``log_tail=True`` (the last ``LOG_TAIL_LINES`` of each failed
task's log). Every text from Azure DevOps (issue messages, log lines, names) goes through
``scrub_lines``, which masks credentials and caps each line. Masking is best effort:
release logs are known to print credentials. Nothing here is written to disk.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any, Dict, Iterable, List, Optional, Set

from ...core.redact import MASK, SECRET_VALUE_RE, is_secret_name, scrub
from . import rest

__all__ = ["MAX_LINE_CHARS", "LOG_TAIL_LINES", "scrub_lines", "secret_values_of_release",
           "explain_build", "explain_release"]

MAX_LINE_CHARS = 400
LOG_TAIL_LINES = 50
_MIN_SECRET_LEN = 4      # shorter values would mask ordinary words
_NO_CAP = 10 ** 9        # core.redact.scrub caps; we cap afterwards, at MAX_LINE_CHARS

# https://user:secret@host -> https://<masked>@host
# https://user:secret@host: _mask_url_creds scans each "://" segment once (no length bound).
_URL_SEGMENT_RE = re.compile(r"[^\s@]*")
_URL_USER_RE = re.compile(r"[^:/]*")      # a credential's user part: up to ":" or "/"
# Authorization: Bearer <token> / Basic <token>
_AUTH_RE = re.compile(r"(?P<pre>\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=\-]{8,}", re.I)
# Connection strings: Password=...; / Pwd=...;
_CONN_RE = re.compile(r"(?P<pre>\b(?:password|pwd)\s*=\s*)(?P<val>[^;]*)", re.I)
# key=value / key: value / key => value, key optionally quoted ("password": ...);
# the key is judged by _secret_key. Only the key and separator are matched here: the
# value's end is found in _mask_kv_pairs (closing quote, else ";" or end of line).
# The lookbehind stops a key from starting inside a word (else time is quadratic in the
# line length); ``-*`` takes ``-Password:``/``--token=``; a key may start with a digit
# (``2fa_token``); ``[\])]?`` takes the bracket form ``variables['dbpw'] => value`` and the
# macro form ``$(dbpw) => value``.
_KEY_RE = re.compile(r"(?P<q>[\"']?)(?<![\w.\-])-*(?P<key>[A-Za-z0-9_][\w.\-]*)(?P=q)[\])]?"
                     r"(?P<sep>\s*(?:=>|[:=])\s*)")
# A quoted value, honouring backslash-escaped quotes.
_QUOTED_RE = {"\"": re.compile(r'"((?:[^"\\]|\\.)*)"', re.S),
              "'": re.compile(r"'((?:[^'\\]|\\.)*)'", re.S)}
# <add key="DbPassword" value="..."/> (web.config appSettings): the name is in key=
_ADD_KEY_RE = re.compile(r"(?P<pre>\bkey\s*=\s*(?P<q>[\"'])(?P<name>[^\"']*)(?P=q)\s+value\s*=\s*"
                         r"(?P<q2>[\"']))(?P<val>[^\"']*)(?P=q2)")
_VALUE_ATTR_RE = re.compile(r"\s+value\s*=")
_KEY_TAIL_RE = re.compile(r"(pw|pwd|password|passwd|secret|token)$", re.I)   # variables.dbpw
# <Password>value</Password>, <DbPwd attr="1">value, <Pwd><![CDATA[value]]> (element name
# is a secret name). Only the opening tag is matched; _mask_xml masks the whole content up
# to the element's closing tag (found among the closing tags listed once per line, so the
# line is read in linear time), or to the end of the line when there is none.
_XML_TAG_RE = re.compile(r"<(?P<tag>[A-Za-z_][\w.\-:]*)(?:\s[^<>]*)?>")
_XML_CLOSE_RE = re.compile(r"</(?P<tag>[A-Za-z_][\w.\-:]*)\s*>")
# PowerShell parameters with a space before the value: -DbPassword "a b" / -ApiToken x.
# The lookbehind stops a parameter from starting inside a word (linear time).
_PS_PARAM_RE = re.compile(r"(?<![\w.\-])--?(?P<key>[A-Za-z_]\w*)[ \t]+")
_BARE_RE = re.compile(r"\S+")
_TOKEN_RE = re.compile(r"\s*")
# ConvertTo-SecureString "value" -AsPlainText (or -String value): the string argument.
_SECURESTRING_RE = re.compile(r"\bConvertTo-SecureString\b", re.I)
_COMMAND_END = "|;)}"
_CDATA_OPEN, _CDATA_CLOSE = "<![CDATA[", "]]>"
# Splits a core.redact.SECRET_VALUE_RE match into the keyword part (kept) and the value.
_SV_SPLIT_RE = re.compile(r"(?P<pre>.*?(?:password|pwd|secret|token|apikey|api_key|-p|--pass)"
                          r"\s*[:= ]\s*)(?P<val>.*)", re.I | re.S)

_FAILED = "failed"
_TYPE_RANK = {"Stage": 0, "Phase": 1, "Job": 2, "Task": 3}


# ------------------------------------------------------------------ scrubbing
def _url_cred_start(text: str, start: int, end: int) -> int:
    """Where ``user:secret`` begins in the segment ``text[start:end]`` (followed by ``@``),
    or -1. Tries ``start`` and then the place after each later ``://`` (as in
    ``https://h/p,https://u:p@h``), left to right. A user part is read up to the first ``:``
    or ``/``, which comes no later than the next ``://``, so the segment is read in linear time."""
    c = start
    while True:
        u = _URL_USER_RE.match(text, c, end).end()
        if u >= c and u < end - 1 and text[u] == ":":  # user (may be empty), ":", non-empty secret
            return c
        j = text.find("://", c, end)
        if j == -1:
            return -1
        c = j + 3


def _mask_url_creds(text: str) -> str:
    """``://user:secret@`` -> ``://<masked>@``. Each segment after ``://`` (up to whitespace
    or ``@``) is scanned once and the next search starts where it stopped: linear time.
    A segment ending at ``@`` is checked at every ``://`` inside it (_url_cred_start)."""
    out: List[str] = []
    pos = 0
    while True:
        i = text.find("://", pos)
        if i == -1:
            break
        start = i + 3
        end = _URL_SEGMENT_RE.match(text, start).end()
        c = _url_cred_start(text, start, end) if end < len(text) and text[end] == "@" else -1
        if c != -1:
            out.append(text[pos:c] + MASK + "@")
            pos = end + 1
        else:
            out.append(text[pos:end])
            pos = end
    out.append(text[pos:])
    return "".join(out)


def _secret_key(key: str) -> bool:
    return is_secret_name(key) or _KEY_TAIL_RE.search(key) is not None


def _value_end(text: str, start: int) -> tuple:
    """(value start, value end) after a separator: up to the closing quote for a quoted
    value, else up to the next ";" or the end of the line (spaces and commas included)."""
    if start < len(text) and text[start] in _QUOTED_RE:
        m = _QUOTED_RE[text[start]].match(text, start)
        if m is not None:
            return m.start(1), m.end(1)
    semi = text.find(";", start)
    return start, (len(text) if semi == -1 else semi)


def _mask_kv_pairs(text: str) -> str:
    out: List[str] = []
    pos = 0
    while True:
        m = _KEY_RE.search(text, pos)
        if m is None:
            break
        if not _secret_key(m.group("key")):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        vs, ve = _value_end(text, m.end())
        value = text[vs:ve]
        if (m.group("key").lower() == "key" and vs > m.end()
                and _VALUE_ATTR_RE.match(text, ve + 1)):
            out.append(text[pos:ve])   # key="Name" value="..." names a setting (_ADD_KEY_RE)
        elif not value.strip() or value.strip() == MASK:
            out.append(text[pos:ve])
        else:
            out.append(text[pos:vs] + MASK)
        pos = ve
    out.append(text[pos:])
    return "".join(out)


def _mask_add_key(m: "re.Match[str]") -> str:
    val = m.group("val")
    if not _secret_key(m.group("name")) or not val.strip() or val == MASK:
        return m.group(0)
    return m.group("pre") + MASK + m.group("q2")


def _closing_tags(text: str) -> Dict[str, List[int]]:
    """Start of every closing tag ``</name>`` in ``text``, by name (one pass)."""
    out: Dict[str, List[int]] = {}
    for m in _XML_CLOSE_RE.finditer(text):
        out.setdefault(m.group("tag"), []).append(m.start())
    return out


def _blank(value: str) -> bool:
    return not value.strip() or value.strip() == MASK


def _mask_xml(text: str) -> str:
    """The content of an element named like a secret, up to its closing tag, masked
    (``<Password><masked></Password>``); one CDATA section that is the whole content keeps
    its wrapper (``<Pwd><![CDATA[<masked>]]></Pwd>``). With no closing tag, the rest of the
    line is masked."""
    out: List[str] = []
    pos = 0
    closes: Optional[Dict[str, List[int]]] = None
    while True:
        m = _XML_TAG_RE.search(text, pos)
        if m is None:
            break
        if not _secret_key(m.group("tag")):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        if closes is None:
            closes = _closing_tags(text)
        vs = m.end()
        starts = closes.get(m.group("tag")) or []
        i = bisect_left(starts, vs)
        ve = starts[i] if i < len(starts) else len(text)
        value = text[vs:ve]
        inner = value[len(_CDATA_OPEN):-len(_CDATA_CLOSE)] if (
            len(value) >= len(_CDATA_OPEN) + len(_CDATA_CLOSE) and value.startswith(_CDATA_OPEN)
            and value.endswith(_CDATA_CLOSE)) else None
        if inner is not None and _CDATA_CLOSE not in inner:
            out.append(text[pos:vs] + (value if _blank(inner) else _CDATA_OPEN + MASK + _CDATA_CLOSE))
        elif _blank(value):
            out.append(text[pos:ve])
        else:
            out.append(text[pos:vs] + MASK)
        pos = ve
    out.append(text[pos:])
    return "".join(out)


def _mask_value_at(text: str, v: int) -> tuple:
    """(kept text with the value at ``v`` masked, end of what was read). A quoted value is
    masked inside its quotes (no closing quote: the rest of the line); a bare value up to
    the next whitespace. A value that is blank or already masked is kept."""
    if text[v] in _QUOTED_RE:
        q = _QUOTED_RE[text[v]].match(text, v)
        vs, ve = (q.start(1), q.end(1)) if q is not None else (v + 1, len(text))
    else:
        vs, ve = v, _BARE_RE.match(text, v).end()
    if _blank(text[vs:ve]):
        return text[v:ve], ve
    return text[v:vs] + MASK, ve


def _mask_ps_params(text: str) -> str:
    """``-DbPassword "a b"`` / ``-ApiToken x``: the value after a parameter named like a
    secret, separated by spaces, masked. A next parameter (``-Server``) is not a value."""
    out: List[str] = []
    pos = 0
    while True:
        m = _PS_PARAM_RE.search(text, pos)
        if m is None:
            break
        v = m.end()
        if v >= len(text) or text[v] == "-" or not _secret_key(m.group("key")):
            out.append(text[pos:v])
            pos = v
            continue
        masked, ve = _mask_value_at(text, v)
        out.append(text[pos:v] + masked)
        pos = ve
    out.append(text[pos:])
    return "".join(out)


def _mask_securestring(text: str) -> str:
    """``ConvertTo-SecureString "value" -AsPlainText``: the string argument (the first
    argument that is not a parameter, or the one after ``-String``) masked."""
    out: List[str] = []
    pos = 0
    while True:
        m = _SECURESTRING_RE.search(text, pos)
        if m is None:
            break
        out.append(text[pos:m.end()])
        pos = m.end()
        while True:                                   # read tokens up to the value
            v = _TOKEN_RE.match(text, pos).end()
            if v >= len(text) or text[v] in _COMMAND_END:
                out.append(text[pos:v])
                pos = v
                break
            if text[v] == "-":                        # a parameter (-AsPlainText, -String)
                e = _BARE_RE.match(text, v).end()
                out.append(text[pos:e])
                pos = e
                continue
            masked, ve = _mask_value_at(text, v)
            out.append(text[pos:v] + masked)
            pos = ve
            break
    out.append(text[pos:])
    return "".join(out)


def _mask_conn(m: "re.Match[str]") -> str:
    if MASK in m.group("val") or not m.group("val").strip():
        return m.group(0)
    return m.group("pre") + MASK


def _mask_secret_value(m: "re.Match[str]") -> str:
    text = m.group(0)
    split = _SV_SPLIT_RE.match(text)
    if split is None:
        return MASK
    if MASK in split.group("val") or not split.group("val").strip():
        return text
    return split.group("pre") + MASK


def _scrub_line(line: Any, values: List[str]) -> str:
    text = scrub(str(line), cap=_NO_CAP)               # the PAT from ADO_PAT
    for v in values:                                    # values of isSecret variables
        if v in text:
            text = text.replace(v, MASK)
    text = _mask_url_creds(text)
    text = _AUTH_RE.sub(lambda m: m.group("pre") + MASK, text)
    text = _CONN_RE.sub(_mask_conn, text)
    text = _ADD_KEY_RE.sub(_mask_add_key, text)
    text = _mask_xml(text)
    text = _mask_securestring(text)
    text = _mask_ps_params(text)
    text = _mask_kv_pairs(text)
    text = SECRET_VALUE_RE.sub(_mask_secret_value, text)
    return _cap(text)


def _cap(text: str) -> str:
    return text[:MAX_LINE_CHARS - 3] + "..." if len(text) > MAX_LINE_CHARS else text


def _values(secret_values: Iterable[str]) -> List[str]:
    vals = {v for v in secret_values or () if isinstance(v, str) and len(v) >= _MIN_SECRET_LEN}
    return sorted(vals, key=len, reverse=True)          # longest first: no partial leftovers


def scrub_lines(lines: List[str], secret_values: Set[str]) -> List[str]:
    """Each line with credentials masked (``core.redact.MASK``) and capped at MAX_LINE_CHARS.

    Masks: the PAT (``core.redact.scrub``); every value in ``secret_values`` (4+ chars);
    ``key=value`` / ``key: value`` / ``key => value`` (key optionally quoted, as in JSON)
    where ``key`` is a secret name, to the closing quote or else to ``;`` / end of line;
    XML elements named like a secret, to the closing tag (``<Password>...``); PowerShell
    ``-DbPassword "value"`` (space-separated) and ``ConvertTo-SecureString "value"``; connection-string
    ``Password=...;`` / ``Pwd=...;``; URL credentials and Bearer/Basic tokens; anything
    matching ``core.redact.SECRET_VALUE_RE`` (as ``looks_secret_value`` does).
    """
    values = _values(secret_values)
    return [_scrub_line(line, values) for line in lines]


def secret_values_of_release(release: Dict[str, Any]) -> Set[str]:
    """Values of ``isSecret`` variables the API returned (4+ chars), at any level.

    Azure DevOps normally leaves secret values out, so this is usually empty.
    """
    out: Set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "variables" and isinstance(v, dict):
                    for entry in v.values():
                        if isinstance(entry, dict) and entry.get("isSecret"):
                            val = entry.get("value")
                            if isinstance(val, str) and len(val) >= _MIN_SECRET_LEN:
                                out.add(val)
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(release)
    return out


def _issues(raw: Any, values: List[str]) -> List[Dict[str, Any]]:
    out = []
    for issue in raw or []:
        if not isinstance(issue, dict):
            continue
        out.append({"type": issue.get("type") or issue.get("issueType"),
                    "message": _scrub_line(issue.get("message") or "", values)})
    return out


def _summary(where: str, issues: List[Dict[str, Any]]) -> str:
    errors = [i for i in issues if str(i.get("type") or "").lower() == "error"]
    first = (errors or issues or [None])[0]
    text = f"{where}: {first['message']}" if first and first.get("message") else f"{where}: failed"
    return _cap(text)


def _start_key(start: Any, order: Any = 0) -> tuple:
    return (start or "~", order if isinstance(order, int) else 0)   # no start time: last


# ---------------------------------------------------------------------- build
def explain_build(ado, build_id: int, *, log_tail: bool = False) -> Dict[str, Any]:
    """Failed timeline records (stage, job, task) of a build, with their issues.

    ``log_tail=True`` adds the scrubbed last LOG_TAIL_LINES of each failed task's log.
    """
    build = rest.get_build(ado, build_id) or {}
    records = (rest.get_build_timeline(ado, build_id) or {}).get("records") or []
    failed = [r for r in records if isinstance(r, dict) and r.get("result") == _FAILED]
    failed.sort(key=lambda r: (r.get("startTime") or "~", _TYPE_RANK.get(r.get("type"), 9),
                               r.get("order") if isinstance(r.get("order"), int) else 0))
    failures: List[Dict[str, Any]] = []
    first: Optional[tuple] = None
    for r in failed:
        name = _scrub_line(r.get("name") or "", [])
        entry: Dict[str, Any] = {"record": name, "type": r.get("type"),
                                 "issues": _issues(r.get("issues"), [])}
        if r.get("type") == "Task":
            if log_tail:
                log_id = (r.get("log") or {}).get("id")
                entry["log_tail"] = [] if log_id is None else scrub_lines(
                    rest.get_build_log_lines(ado, build_id, log_id, tail=LOG_TAIL_LINES), set())
            key = _start_key(r.get("startTime"), r.get("order"))
            if first is None or key < first[0]:
                first = (key, _summary(name, entry["issues"]))
        failures.append(entry)
    if first is None and failures:   # no failed task: the first failed stage or job
        first = (None, _summary(failures[0]["record"], failures[0]["issues"]))
    return {"build_id": build_id, "result": build.get("result"), "failures": failures,
            "first_failure": first[1] if first else None}


# -------------------------------------------------------------------- release
def explain_release(ado, release_id: int, *, stage: Optional[str] = None,
                    log_tail: bool = False) -> Dict[str, Any]:
    """Failed tasks (and failed jobs with no failed task) of a release, with their issues.

    ``stage`` keeps one stage (case-insensitive; unknown stage raises ValueError). Only the
    latest deployment attempt of each stage is read. ``log_tail=True`` adds the scrubbed
    last LOG_TAIL_LINES of each failed task's log.
    """
    release = rest.get_release(ado, release_id) or {}
    values = _values(secret_values_of_release(release))
    envs = [e for e in release.get("environments") or [] if isinstance(e, dict)]
    if stage is not None:
        envs = [e for e in envs if str(e.get("name", "")).lower() == stage.lower()]
        if not envs:
            names = ", ".join(str(e.get("name")) for e in release.get("environments") or [])
            raise ValueError(f"release {release_id} has no stage {stage!r} (stages: {names})")
    failures: List[Dict[str, Any]] = []
    first: Optional[tuple] = None
    for env in envs:
        steps = [s for s in env.get("deploySteps") or [] if isinstance(s, dict)]
        if not steps:
            continue
        step = max(steps, key=lambda s: s.get("attempt") if isinstance(s.get("attempt"), int) else 0)
        stage_name = _scrub_line(env.get("name") or "", values)
        for phase in step.get("releaseDeployPhases") or []:
            for dj in phase.get("deploymentJobs") or []:
                job = dj.get("job") or {}
                job_name = _scrub_line(job.get("name") or "", values)
                tasks = [t for t in dj.get("tasks") or [] if isinstance(t, dict)]
                bad = [t for t in tasks if t.get("status") == _FAILED]
                if not bad and job.get("status") == _FAILED:
                    entry = {"stage": stage_name, "job": job_name, "task": None,
                             "issues": _issues(job.get("issues"), values)}
                    if log_tail:
                        entry["log_tail"] = []
                    failures.append(entry)
                    key = _start_key(job.get("startTime"))
                    if first is None or key < first[0]:
                        first = (key, _summary(f"{stage_name} / {job_name}", entry["issues"]))
                for t in bad:
                    task_name = _scrub_line(t.get("name") or "", values)
                    entry = {"stage": stage_name, "job": job_name, "task": task_name,
                             "issues": _issues(t.get("issues"), values)}
                    if log_tail:
                        entry["log_tail"] = scrub_lines(rest.get_release_task_log_lines(
                            ado, release_id, env.get("id"), phase.get("id"), t.get("id"),
                            tail=LOG_TAIL_LINES), set(values))
                    failures.append(entry)
                    key = _start_key(t.get("startTime"))
                    if first is None or key < first[0]:
                        first = (key, _summary(f"{stage_name} / {job_name} / {task_name}",
                                               entry["issues"]))
    return {"release_id": release_id, "failures": failures,
            "first_failure": first[1] if first else None}
