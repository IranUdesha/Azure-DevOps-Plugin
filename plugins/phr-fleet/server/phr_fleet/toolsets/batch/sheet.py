"""The onboarding spreadsheet: read it, check it against Azure DevOps, write a blank template.

``read_sheet`` only parses (no Azure DevOps). Content problems are collected in
``Sheet.errors`` as (tab, row, message); it raises ValueError only when the file itself is
unusable (wrong type, too large, ';'-delimited CSV, missing tab or headers). Rows are numbered
as in Excel: the header is row 1, the first data row is row 2.

Secrets: only variable NAMES are accepted. A cell that looks like a credential is refused and
its value is never repeated in an error message.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from openpyxl import Workbook, load_workbook

from ...core.ado import AdoClient, AdoError
from ...core.naming import client_name
from ...core.redact import SECRET_NAME_STRICT, looks_secret_value, scrub
from ...core.settings import Settings
from ..clients.plans import STOPPED_ONBOARDING
from ..release.client_config import APPROVAL_MODES
from ..security.members import MAX_EMAILS, client_group, main_is_protected, not_in_org_message, org_user

MAX_BYTES = 5 * 1024 * 1024
MAX_TAB_ROWS = 50_000          # non-blank data rows per tab: a runaway-sheet guard
MAX_RAW_ROWS = 100_000         # rows read per tab, blank or not

CLIENTS_COLUMNS = ["client", "action", "sync", "deployment_group", "trigger_branch", "secrets",
                   "members", "allow_stage_removal", "allow_sync_loss", "notes"]
TABS: Dict[str, Tuple[List[str], List[str]]] = {   # tab -> (all columns, required columns)
    "Clients": (CLIENTS_COLUMNS, ["client", "action"]),
    "Variables": (["client", "name", "value"], ["client", "name", "value"]),
    "Approvals": (["client", "stage", "pre", "post", "mode"], ["client", "stage"]),
    "VariableGroups": (["client", "stage", "group_ids"], ["client", "stage", "group_ids"]),
}
_BAD_CLIENT = "client is empty or not a valid code or name (letters, digits and '-')"
_TRUE = {"yes", "true", "1"}
_FALSE = {"no", "false", "0"}
_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]+")
_EMAIL_RE = re.compile(r"[^@\s;]+@[^@\s;]+")
_INT_RE = re.compile(r"\d+(\.0+)?")


@dataclass
class ClientRow:
    row: int
    client: str
    action: Literal["onboard", "change", "members"]
    sync: bool
    deployment_group: Optional[str] = None
    trigger_branch: Optional[str] = None
    secrets: List[str] = field(default_factory=list)
    members: List[str] = field(default_factory=list)
    allow_stage_removal: bool = False
    allow_sync_loss: bool = False
    variables: Dict[str, str] = field(default_factory=dict)
    approvals: Dict[str, Dict[str, Any]] = field(default_factory=dict)       # {stage: {pre, post, mode}}
    variable_groups: Dict[str, List[int]] = field(default_factory=dict)
    # Sheet rows of the entries above, so live checks can point at them.
    approval_rows: Dict[str, int] = field(default_factory=dict, repr=False, compare=False)
    group_rows: Dict[str, int] = field(default_factory=dict, repr=False, compare=False)


@dataclass
class SheetError:
    tab: str
    row: int
    message: str


@dataclass
class Sheet:
    path: Path
    sha256: str
    rows: List[ClientRow] = field(default_factory=list)
    errors: List[SheetError] = field(default_factory=list)


# ----------------------------------------------------------------------- reading
def _cell(v: Any) -> str:
    """Normalise a cell to a stripped string: 12.0 -> '12', True -> 'true', None -> ''."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v).strip()


def _show(text: str) -> str:
    """A cell value safe to repeat in a message: never one that looks like a credential."""
    return "<value looks like a credential>" if looks_secret_value(text) else repr(text)


def _capped(rows: Any) -> List[List[Any]]:
    """Materialise rows, refusing a runaway sheet before it is all in memory."""
    out: List[List[Any]] = []
    for r in rows:
        out.append(list(r))
        if len(out) > MAX_RAW_ROWS:
            raise ValueError(f"a tab has more than {MAX_RAW_ROWS} rows")
    return out


def _load_tabs(path: Path, data: bytes) -> Dict[str, List[List[Any]]]:
    """Raw rows (header included) per known tab. Raises ValueError for an unusable file."""
    if path.suffix.lower() == ".csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("CSV must be UTF-8 encoded") from None
        try:
            rows = _capped(csv.reader(io.StringIO(text)))
        except csv.Error as e:
            raise ValueError(f"CSV is not readable: {e}") from None
        first = [_cell(c).lower() for c in (rows[0] if rows else [])]
        if "client" not in first and any(";" in c for c in first):
            raise ValueError("CSV looks semicolon-delimited: save it comma-separated (a .csv carries the "
                             "Clients tab only; use .xlsx for the other tabs)")
        return {"Clients": rows}
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ValueError("not a readable .xlsx workbook") from None
    try:
        by_name = {t.strip().lower(): t for t in wb.sheetnames}
        out: Dict[str, List[List[Any]]] = {}
        for tab in TABS:
            if tab.lower() in by_name:
                out[tab] = _capped(wb[by_name[tab.lower()]].iter_rows(values_only=True))
        return out
    finally:
        wb.close()


def _records(tab: str, raw: List[List[Any]]) -> List[Tuple[int, Dict[str, str]]]:
    """(excel row number, {column: normalised cell}) for each non-blank data row."""
    columns, required = TABS[tab]
    header = [_cell(c).lower() for c in (raw[0] if raw else [])]
    missing = [c for c in required if c not in header]
    if missing:
        raise ValueError(f"{tab} tab: missing column(s) {missing} in the header row")
    idx = {c: header.index(c) for c in columns if c in header}
    out: List[Tuple[int, Dict[str, str]]] = []
    for n, r in enumerate(raw[1:], start=2):
        rec = {c: _cell(r[i]) if i < len(r) else "" for c, i in idx.items()}
        if any(rec.values()):
            out.append((n, rec))
            if len(out) > MAX_TAB_ROWS:
                raise ValueError(f"{tab} tab has more than {MAX_TAB_ROWS} rows")
    return out


def _bool(text: str, default: bool) -> Optional[bool]:
    t = text.strip().lower()
    if not t:
        return default
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    return None


def _split(text: str) -> List[str]:
    return [p.strip() for p in text.split(";") if p.strip()]


def read_sheet(path: Path, *, max_rows: int) -> Sheet:
    """Parse a ``.xlsx`` or ``.csv`` sheet (no Azure DevOps). See the module docstring."""
    path = Path(path)
    if path.suffix.lower() not in (".xlsx", ".csv"):
        raise ValueError(f"unsupported file type {path.suffix!r}: use .xlsx or .csv (macro formats are refused)")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("file is larger than 5 MB")
    data = path.read_bytes()
    tabs = _load_tabs(path, data)
    if "Clients" not in tabs:
        raise ValueError("the workbook has no 'Clients' tab")
    sheet = Sheet(path=path, sha256=hashlib.sha256(data).hexdigest())
    err = lambda tab, row, msg: sheet.errors.append(SheetError(tab, row, msg))   # noqa: E731

    client_rows = _records("Clients", tabs["Clients"])
    if len(client_rows) > max_rows:
        raise ValueError(f"the Clients tab has {len(client_rows)} clients; at most {max_rows} are allowed per batch")

    # ---- Clients
    seen: Dict[str, List[int]] = {}
    invalid_clients: set = set()      # raw cells of Clients rows with an invalid name: reported once
    by_client: Dict[str, ClientRow] = {}
    for n, rec in client_rows:
        try:
            name = client_name(rec["client"])
        except ValueError:
            invalid_clients.add(rec["client"].strip().upper())
            err("Clients", n, _BAD_CLIENT)
            continue
        seen.setdefault(name, []).append(n)
        if len(seen[name]) > 1:
            continue
        before = len(sheet.errors)
        action = rec.get("action", "").lower()
        if action not in ("onboard", "change", "members"):
            err("Clients", n, "action must be 'onboard', 'change' or 'members'")
        flags: Dict[str, bool] = {}
        for col, default in (("sync", action == "change"), ("allow_stage_removal", False), ("allow_sync_loss", False)):
            if action == "members":     # none of these is read by a members row: refused below
                flags[col] = False
                continue
            val = _bool(rec.get(col, ""), default)
            if val is None:
                err("Clients", n, f"{col} must be yes/no/true/false/1/0 or empty")
            flags[col] = bool(val)
        dg = rec.get("deployment_group", "")
        if dg and _INT_RE.fullmatch(dg):
            dg = str(int(float(dg)))
        if action == "onboard" and not dg:
            err("Clients", n, "deployment_group is required for onboard")
        for col, text in (("deployment_group", dg), ("trigger_branch", rec.get("trigger_branch", ""))):
            if looks_secret_value(text):
                err("Clients", n, f"{col} looks like a credential and is refused")
        secrets: List[str] = []
        for s in _split(rec.get("secrets", "")):
            if not _NAME_RE.fullmatch(s) or looks_secret_value(s):
                err("Clients", n, "secrets must list variable names only; an entry is not a valid name "
                                  "(secret values are never accepted)")
            elif s not in secrets:
                secrets.append(s)
        members: List[str] = []
        texts = _split(rec.get("members", ""))
        if not all(_EMAIL_RE.fullmatch(t) for t in texts):
            err("Clients", n, "members must be ';'-separated email addresses")
        else:
            for t in texts:
                if t.casefold() not in {m.casefold() for m in members}:
                    members.append(t)
            if len(members) > MAX_EMAILS:
                err("Clients", n, f"{len(members)} members given; at most {MAX_EMAILS} per client")
        if members and action == "change":
            err("Clients", n, "members are not added by change rows: use action members")
        if action == "members":
            if not members and not texts:
                err("Clients", n, "members is required for action members")
            for col in ("deployment_group", "trigger_branch", "secrets", "sync", "allow_stage_removal",
                        "allow_sync_loss"):
                if rec.get(col, "").strip():
                    err("Clients", n, f"{col} is not used by action members")
        if len(sheet.errors) == before:
            row = ClientRow(row=n, client=name, action=action, sync=flags["sync"],  # type: ignore[arg-type]
                            deployment_group=dg or None, trigger_branch=rec.get("trigger_branch") or None,
                            secrets=secrets, members=members, allow_stage_removal=flags["allow_stage_removal"],
                            allow_sync_loss=flags["allow_sync_loss"])
            by_client[name] = row
            sheet.rows.append(row)
    for name, rows in seen.items():
        if len(rows) > 1:
            err("Clients", rows[1], f"duplicate client {name}: rows {', '.join(map(str, rows))}")
            if name in by_client:
                sheet.rows.remove(by_client.pop(name))

    def owner(tab: str, n: int, rec: Dict[str, str]) -> Optional[ClientRow]:
        try:
            name = client_name(rec["client"])
        except ValueError:
            if rec["client"].strip().upper() not in invalid_clients:
                err(tab, n, _BAD_CLIENT)
            return None
        if name not in seen:
            err(tab, n, f"client {name} is not listed in the Clients tab")
            return None
        row = by_client.get(name)      # None when its Clients row has errors: already reported
        if row is not None and row.action == "members":
            err(tab, n, f"client {name} has action members: only the Clients row is read")
            return None
        return row

    # ---- Variables
    for n, rec in _records("Variables", tabs["Variables"]) if "Variables" in tabs else []:
        row = owner("Variables", n, rec)
        name, value = rec["name"], rec["value"]
        if not _NAME_RE.fullmatch(name) or looks_secret_value(name):
            err("Variables", n, "variable name is empty or not a valid name (letters, digits, '_', '.', '-')")
            continue
        if SECRET_NAME_STRICT.search(name):
            err("Variables", n, f"variable {name} looks like a credential: list it in the Clients 'secrets' "
                                "column (name only); values are set in Azure DevOps")
        elif looks_secret_value(value):
            err("Variables", n, f"value of variable {name} looks like a credential and is refused")
        elif row is not None:
            if name in row.variables:
                err("Variables", n, f"variable {name} is listed twice for {row.client}")
            elif name in row.secrets:
                err("Variables", n, f"{name} is listed both as a variable and as a secret: list it once")
            else:
                row.variables[name] = value

    # ---- Approvals
    for n, rec in _records("Approvals", tabs["Approvals"]) if "Approvals" in tabs else []:
        row = owner("Approvals", n, rec)
        stage, mode = rec["stage"], (rec.get("mode") or "all").lower()
        entry: Dict[str, Any] = {"mode": mode}
        bad: List[str] = []
        if not stage:
            bad.append("stage is required")
        if mode not in APPROVAL_MODES:
            bad.append(f"mode must be one of {list(APPROVAL_MODES)}")
        for key in ("pre", "post"):
            text = rec.get(key, "")
            if text.lower() == "none":
                entry[key] = []                      # "none": automated, no approvers
            elif text:
                emails = _split(text)
                if not all(_EMAIL_RE.fullmatch(e) for e in emails):
                    bad.append(f"{key} must be ';'-separated email addresses")
                entry[key] = emails
        if bad:
            err("Approvals", n, "; ".join(bad))
        elif row is not None:
            if stage in row.approvals:
                err("Approvals", n, f"stage {_show(stage)} is listed twice for {row.client}")
            else:
                row.approvals[stage] = entry
                row.approval_rows[stage] = n

    # ---- VariableGroups
    for n, rec in _records("VariableGroups", tabs["VariableGroups"]) if "VariableGroups" in tabs else []:
        row = owner("VariableGroups", n, rec)
        stage, parts = rec["stage"], _split(rec["group_ids"])
        if not stage or not parts or not all(_INT_RE.fullmatch(p) and int(float(p)) > 0 for p in parts):
            err("VariableGroups", n, "stage is required and group_ids must be ';'-separated positive integers")
        elif row is not None:
            if stage in row.variable_groups:
                err("VariableGroups", n, f"stage {_show(stage)} is listed twice for {row.client}")
            else:
                row.variable_groups[stage] = [int(float(p)) for p in parts]
                row.group_rows[stage] = n
    return sheet


# ------------------------------------------------------------------ live checks
def check_sheet_live(ado: AdoClient, settings: Settings, sheet: Sheet) -> List[SheetError]:
    """Check each row against Azure DevOps (read-only). Look-ups are cached per value."""
    errors: List[SheetError] = []
    memo: Dict[Tuple[str, Any], Tuple[bool, Any]] = {}

    def look(kind: str, key: Any, fn: Callable[[], Any]) -> Tuple[bool, Any]:
        if (kind, key) not in memo:
            try:
                memo[(kind, key)] = (True, fn())
            except (AdoError, ValueError) as e:
                memo[(kind, key)] = (False, scrub(str(e)))
        return memo[(kind, key)]

    def add(tab: str, row: int, msg: str) -> None:
        errors.append(SheetError(tab, row, msg))

    template_stages: Optional[List[str]] = None
    template_failed = False

    def stages() -> Optional[List[str]]:
        nonlocal template_stages, template_failed
        if template_stages is None and not template_failed:
            ok, val = look("rel", settings.release_template, lambda: ado.find_release_definition(settings.release_template))
            if ok and val:
                template_stages = [e["name"] for e in val.get("environments", [])]
            else:
                template_failed = True
                add("Clients", 0, f"cannot check stage names: release template {settings.release_template!r} "
                                  f"not available ({val if not ok else 'not found'})")
        return template_stages

    for r in sheet.rows:
        if settings.is_template(r.client):
            add("Clients", r.row, f"{r.client} is a template and cannot be a client row")
            continue
        if r.action == "members":      # no release definition is read or written by a members row
            ok, cg = look("group", r.client, lambda r=r: client_group(ado, settings, r.client))
            if not ok:
                add("Clients", r.row, f"could not check the group of {r.client}: {cg}")
            elif cg.group is None:
                add("Clients", r.row, f"group {cg.group_name} not found: finish onboarding first (group_plan_create)")
            else:   # members get repo rights: main must already be protected
                ok, protected = look("protected", r.client, lambda r=r: main_is_protected(ado, r.client))
                if not ok:
                    add("Clients", r.row, f"could not check the branch policies of {r.client}: {protected}")
                elif not protected:
                    add("Clients", r.row, f"branch policies are not on main of {r.client} yet: "
                                          "apply policy_plan_apply first")
        else:
            ok, rel = look("rel", r.client, lambda r=r: ado.find_release_definition(r.client))
            if not ok:
                add("Clients", r.row, f"could not check the release definition of {r.client}: {rel}")
            elif r.action == "change" and not rel:
                add("Clients", r.row, f"{r.client} has no release definition: use action onboard")
            elif r.action == "onboard" and rel:
                add("Clients", r.row, f"{r.client} already has a release definition: use action change. "
                                       + STOPPED_ONBOARDING.replace("onboarding plan id", "batch id"))

        dg = r.deployment_group
        if dg and looks_secret_value(dg):   # read_sheet refuses it already; never looked up or echoed
            add("Clients", r.row, f"deployment group {_show(dg)} is refused")
        elif dg:
            if dg.isdigit():
                ok, val = look("dg", dg, lambda dg=dg: ado.get_json(f"{ado.core}/distributedtask/deploymentgroups/{int(dg)}"))
            else:
                ok, val = look("dg", dg, lambda dg=dg: ado.get_deployment_group(dg))
            if not ok:
                add("Clients", r.row, f"deployment group {_show(dg)}: {val}")

        if r.action in ("onboard", "members"):
            for email in r.members:
                ok, user = look("member", email, lambda email=email: org_user(ado, email))
                if not ok:
                    add("Clients", r.row, user if email in user else f"{email}: {user}")
                elif user is None:
                    add("Clients", r.row, not_in_org_message(email, settings.org))

        for stage, entry in r.approvals.items():
            n = r.approval_rows[stage]
            known = stages()
            if known is not None and stage not in known:
                add("Approvals", n, f"stage {_show(stage)} does not exist in the template (stages: {known})")
            bad: List[str] = []
            for email in entry.get("pre", []) + entry.get("post", []):
                ok, val = look("id", email, lambda email=email: ado.resolve_identity(email))
                if not ok and email not in bad:
                    bad.append(email)
            if bad:
                add("Approvals", n, f"approver(s) not resolved: {', '.join(bad)}")

        for stage, ids in r.variable_groups.items():
            n = r.group_rows[stage]
            known = stages()
            if known is not None and stage not in known:
                add("VariableGroups", n, f"stage {_show(stage)} does not exist in the template (stages: {known})")
                continue
            bad = [i for i in ids if not look("vg", i, lambda i=i: ado.get_json(
                f"{ado.core}/distributedtask/variablegroups/{i}"))[0]]
            if bad:
                add("VariableGroups", n, f"variable group id(s) not found or not readable: {', '.join(map(str, bad))}")
    return errors


# --------------------------------------------------------------------- template
_INSTRUCTIONS = [
    "PHR-DEVOPS client onboarding sheet",
    "",
    "Fill the Clients tab (one row per client). Variables, Approvals and VariableGroups are optional and use one row per item.",
    "Every client named in another tab must also be listed in Clients. Fully blank rows are ignored.",
    "",
    "Clients tab",
    "client: a client code (RIL) or name (PHR-RIL). Listed once only. Never a template.",
    "action: onboard (create the client's repo, groups, CI and release), change (update an existing release) or",
    "members (add people to an existing client's group; use the client and members columns only).",
    "sync: yes or no. Only for change; default yes. Re-syncs the release from the template.",
    "deployment_group: name or id. Required for onboard.",
    "trigger_branch: branch that triggers the release (optional).",
    "secrets: names of secret variables, separated by ';'. NAMES only: secret VALUES are never accepted. Set the values in Azure DevOps.",
    "members: e-mail addresses separated by ';'. Onboard: added to the new client group as the last step. Action members: added to",
    "the existing client group. Not allowed on change rows. People must already be users of the Azure DevOps organization: the plugin never invites anyone.",
    "allow_stage_removal: yes or no (default no). Allows a sync to remove stages the template no longer has.",
    "allow_sync_loss: yes or no (default no). Allows a sync that loses stage secret variables or release-level variable groups.",
    "notes: free text, ignored.",
    "",
    "Variables tab: client, name, value. A name that looks like a credential (ends in password, token, secret, pwd, api key)",
    "is refused: list it in the secrets column instead. A value that looks like a credential is refused.",
    "An onboard row must give the client's own db_server_name, db_name, db_server_ip, dab_server_name, web_server_name,",
    "job_server_name, site_name and port: a new client never inherits the release template's. client_name defaults to the code.",
    "",
    "Approvals tab: client, stage (a stage name of the release template), pre and post (emails separated by ';',",
    "or 'none' for no approvers; empty leaves the template's approvers), mode: all (any order), any (any one approver) or sequence (in order).",
    "",
    "VariableGroups tab: client, stage, group_ids (variable group ids separated by ';').",
    "",
    "Allowed yes/no values: yes, no, true, false, 1, 0.",
    "Formulas are not evaluated: enter plain values (a formula without a saved result reads as empty).",
    "A deployment_group made only of digits is treated as a deployment group id, not a name.",
    "Files: .xlsx or .csv (a .csv holds the Clients tab only; comma-separated), at most 5 MB.",
]


def write_template(path: Path) -> Path:
    """Write a blank ``.xlsx`` template. Refuses to overwrite an existing file."""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError("the template is written as .xlsx: give a path ending in .xlsx")
    if path.exists():
        raise FileExistsError(f"{path} already exists; choose a new file name")
    wb = Workbook()
    wb.active.title = "Clients"
    for i, (tab, (columns, _)) in enumerate(TABS.items()):
        ws = wb.active if i == 0 else wb.create_sheet(tab)
        ws.append(columns)
    ins = wb.create_sheet("Instructions")
    for line in _INSTRUCTIONS:
        ins.append([line])
    ins.column_dimensions["A"].width = 140
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
