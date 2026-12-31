"""Work through what people suggested in OpenMetadata, as the wording reviewer: descriptions, and requests for anything else.

    .venv\\Scripts\\python openmetadata\\suggestions.py                                  # list the open ones
    .venv\\Scripts\\python openmetadata\\suggestions.py comment TASK-00001 "PR: <link>"
    .venv\\Scripts\\python openmetadata\\suggestions.py approve TASK-00001 "Merged: <link>"
    .venv\\Scripts\\python openmetadata\\suggestions.py reject TASK-00001 "<why>"
    .venv\\Scripts\\python openmetadata\\suggestions.py cancel TASK-00001 "<what came of it>"
    .venv\\Scripts\\python openmetadata\\suggestions.py request "<title>" "<what, why, who asks>" --about gold.fact_laps

`--file <path>` takes the text from a file instead, as PowerShell changes quotes and backticks in an argument.

A request is for something that isn't there yet, such as a column or a source: an open task without a change in it,
approved once that is built. For descriptions, merging into dbt is the approval: `approve` refuses anything that isn't, word for word, in the dbt project on
origin/main. Reads OM_REVIEWER_JWT, and OM_REQUESTER_JWT for `request`, (bootstrap.py) from .env or the environment, and dbt's manifest in DBT_TARGET
(dbt/target by default) for which file describes what.
"""

import argparse
import html
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple

import yaml
from approved_wording import dbt_descriptions
from bootstrap import APPROVERS_TEAM, REQUESTER, REVIEWER, TOKEN_VAR
from om_api import OpenMetadataApi

from f1data.openmetadata import GOLD_DATASET, bigquery_table_fqn

ROOT = Path(__file__).resolve().parents[1]
MAIN = "origin/main"


class Change(NamedTuple):
    column: str | None  # None: the table's or metric's own description
    old: str
    new: str


class Request(NamedTuple):
    """An open task that asks for something, without a change that could be approved."""

    task: str
    about: str | None  # as Suggestion.entity; None: nothing that is there yet
    by: str
    title: str
    text: str
    comments: list[tuple[str, str]]


class Suggestion(NamedTuple):
    task: str  # TASK-00001
    task_id: str
    entity: str  # a table's FQN or a metric's name
    by: str
    revision: int
    changes: list[Change]
    other: list[str]  # what it changes besides descriptions
    outdated: bool  # what it changes was changed since, so OpenMetadata refuses to approve it
    comments: list[tuple[str, str]]  # (author, text)
    form: bool = False  # sent through the website's description form: a task with the text, not a held change


def _text(value) -> str:
    return html.unescape(value or "").strip()


def proposed(ops: list[Mapping]) -> tuple[list[Change], list[str]]:
    """The descriptions a change request changes, and anything else in it."""
    changes, other = [], []
    for op in ops:
        old, new = (json.loads(op[key]) if op.get(key) else None for key in ("baseValue", "value"))
        if op["field"] == "description":
            changes.append(Change(None, _text(old), _text(new)))
        elif op["field"] == "columns":
            # OpenMetadata holds the columns as one value.
            before, after = ({column["name"]: column for column in columns or []} for columns in (old, new))
            for name in sorted(before.keys() ^ after.keys()):
                other.append(f"column {name} added or removed")
            for name in [n for n in after if n in before]:
                was, now = before[name], after[name]
                if _text(was.get("description")) != _text(now.get("description")):
                    changes.append(Change(name, _text(was.get("description")), _text(now.get("description"))))
                other += [f"{key} of column {name}" for key in sorted(was.keys() | now.keys())
                          if key != "description" and was.get(key) != now.get(key)]
        else:
            other.append(op["field"])
    return changes, other


def _entity(about: Mapping) -> str:
    name = about.get("name") if about.get("type") == "metric" else about.get("fullyQualifiedName")
    return name or about.get("name") or "?"


def _comments(task: Mapping) -> list[tuple[str, str]]:
    return [((c.get("author") or {}).get("name", "?"), _text(c["message"])) for c in task.get("comments") or []]


def is_change(task: Mapping) -> bool:
    return task.get("type") == "RequestApproval" and bool((task.get("payload") or {}).get("changeRequestId"))


def form_change(task: Mapping) -> Change | None:
    """The description a task from the website's form proposes; None if it isn't one of a table, column or metric."""
    payload = task.get("payload") or {}
    if task.get("type") != "DescriptionUpdate" or not readable(task):
        return None
    path = payload.get("fieldPath") or ""
    column = path.removeprefix("columns.").removesuffix(".description").strip('"')
    if path != "description" and path != f"columns.{column}.description" and path != f'columns."{column}".description':
        return None
    return Change(None if path == "description" else column, _text(payload.get("currentDescription")),
                  _text(payload.get("newDescription") or payload.get("suggestedValue")))


def is_request(task: Mapping) -> bool:
    return not is_change(task) and not form_change(task) and task.get("category") in REQUESTED


def readable(task: Mapping) -> bool:
    return (task.get("about") or {}).get("type") in ("table", "metric")


def request(task: Mapping) -> Request:
    # The website's forms put what they ask for in the payload.
    text = _text(task.get("description")) or json.dumps(task.get("payload") or {}, ensure_ascii=False)
    return Request(task["taskId"], _entity(task["about"]) if task.get("about") else None,
                   (task.get("createdBy") or {}).get("name", "?"), _text(task.get("displayName")) or task["type"], text,
                   _comments(task))


def suggestion(api, task: Mapping) -> Suggestion:
    if change := form_change(task):
        return Suggestion(task["taskId"], task["id"], _entity(task["about"]), (task.get("createdBy") or {}).get("name", "?"),
                          0, [change], [], False, _comments(task), form=True)
    request = api._call("GET", f"/v1/changeRequests/{task['payload']['changeRequestId']}")
    changes, other = proposed(request["activeRevision"]["ops"])
    return Suggestion(
        task["taskId"], task["id"], _entity(task["about"]),
        request["requestedBy"], request["activeRevisionNumber"], changes, other, bool(request.get("conflicts")),
        _comments(task))


FIELDS = "fields=about,payload,comments,createdBy,assignees"
# The task categories people ask for things in; the others are OpenMetadata's own, such as failed tests.
REQUESTED = ("Custom", "MetadataUpdate")


def open_suggestions(api) -> tuple[list[Suggestion], list[Request], list[str]]:
    """The open suggestions, the requests, and the tasks that can't be read (their table was deleted, say)."""
    found, requests, unreadable = [], [], []
    for task in api._call("GET", f"/v1/tasks?status=Open&{FIELDS}&limit=1000")["data"]:
        if is_request(task):
            requests.append(request(task))
        if not is_change(task) and not form_change(task):
            continue
        if not readable(task):
            unreadable.append(f"{task['taskId']}: not about a table or metric that is still there")
            continue
        try:
            found.append(suggestion(api, task))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            unreadable.append(f"{task['taskId']}: its change request is gone")
    return found, requests, unreadable


def report(found: list[Suggestion], manifest: Mapping, requests: list[Request] = (),
           unreadable: list[str] = ()) -> str:
    dbt = dbt_descriptions(manifest)
    lines = [f"Open suggestions: {len(found)}"]
    for s in found:
        file = dbt[s.entity, None].file if (s.entity, None) in dbt else None
        lines += ["", f"{s.task}: {s.entity} (by {s.by}{', through the website form' if s.form else ''})", f"  file: {f'dbt/{file}' if file else 'not in dbt'}"]
        if file and not _is_yml(file):
            lines.append("  no yml describes it yet: add it to one, and run dbt parse once that is merged")
        for change in s.changes:
            ours = dbt.get((s.entity, change.column))
            lines += [f"  {f'column {change.column}' if change.column else 'description'}",
                      f"    now: {change.old or '(empty)'}", f"    suggested: {change.new or '(empty)'}"]
            if ours and ours.text.strip() not in (change.old, change.new):
                lines.append(f"    dbt has: {ours.text.strip() or '(empty)'}")
        lines += [f"  also changes: {what}" for what in s.other]
        if s.outdated:
            lines.append("  outdated: changed since, so it can't be approved, only sent again or rejected")
        lines += [f"  comment by {author}: {message}" for author, message in s.comments]
    lines += ["", f"Open requests: {len(requests)}"]
    for r in requests:
        lines += ["", f"{r.task}: {r.title} (by {r.by})", *([f"  about: {r.about}"] if r.about else []), f"  {r.text}"]
        lines += [f"  comment by {author}: {message}" for author, message in r.comments]
    if unreadable:
        lines += ["", "Can't be read, look at them in OpenMetadata:", *(f"  {what}" for what in unreadable)]
    return "\n".join(lines)


def _is_yml(file: str) -> bool:
    return file.endswith((".yml", ".yaml"))


def _words(text: str) -> str:
    """Without its line breaks: yml wraps text, and keeps the breaks or not depending on how it's quoted."""
    return " ".join(text.split())


def main_file(path: str) -> str:
    """A file as it is on origin/main."""
    done = subprocess.run(["git", "show", f"{MAIN}:{path}"], cwd=ROOT, capture_output=True, encoding="utf-8", check=False)
    return done.stdout if done.returncode == 0 else ""


def _described(node, names: tuple[str, str], key: str = "") -> dict | None:
    """The entry called names[1] in a list called names[0], anywhere in a dbt yml."""
    if isinstance(node, dict):
        if key == names[0] and node.get("name") == names[1]:
            return node
        items = [(k, v) for k, v in node.items()]
    elif isinstance(node, list):
        items = [(key, v) for v in node]
    else:
        return None
    return next((found for k, v in items if (found := _described(v, names, k))), None)


def merged_text(manifest: Mapping, entity: str, column: str | None, read: Callable[[str], str] = main_file) -> str | None:
    """What the dbt project on origin/main says about a table, column or metric; None if nothing."""
    names = {metric["name"]: ("metrics", metric["name"]) for metric in manifest["metrics"].values()}
    lists = {"model": "models", "seed": "seeds", "snapshot": "snapshots", "source": "tables"}
    for node in [*manifest["nodes"].values(), *manifest["sources"].values()]:
        if node["resource_type"] in lists:
            fqn = bigquery_table_fqn(node["database"], node["schema"], node.get("alias") or node["identifier"])
            names[fqn] = (lists[node["resource_type"]], node["name"])
    described = dbt_descriptions(manifest).get((entity, None))
    if entity not in names or described is None or not _is_yml(described.file):
        return None
    entry = _described(yaml.safe_load(read(f"dbt/{described.file}")) or {}, names[entity])
    if entry and column:
        entry = next((c for c in entry.get("columns") or [] if c["name"] == column), None)
    return (entry.get("description") or "").strip() if entry else None


def not_merged(s: Suggestion, manifest: Mapping, read: Callable[[str], str] = main_file) -> list[str]:
    """Why a suggestion may not be approved; empty if everything in it is on origin/main."""
    reasons = [f"it also changes {what}, which isn't wording" for what in s.other]
    if not s.changes:
        reasons.append("it changes no description")
    for change in s.changes:
        merged = merged_text(manifest, s.entity, change.column, read)
        if merged is None or _words(merged) != _words(change.new):
            reasons.append(f"the text for {f'column {change.column}' if change.column else 'the description'} isn't in dbt on {MAIN}")
    return reasons


def resolve(api, s: Suggestion, approve: bool, comment: str) -> None:
    api._call("POST", f"/v1/tasks/{s.task_id}/resolve", {
        "transitionId": "approve" if approve else "reject", "resolutionType": "Approved" if approve else "Rejected",
        "comment": comment, **({} if s.form else {"changeRequestRevision": s.revision})})


def publish(bot, about: Mapping, change: Change) -> None:
    """Write a merged description as the ingestion bot, as the next refresh would."""
    path = f"/v1/{'metrics' if about['type'] == 'metric' else 'tables'}/{about['id']}"
    where = "/description"
    if change.column:
        columns = [column["name"] for column in bot._call("GET", f"{path}?fields=columns")["columns"]]
        where = f"/columns/{columns.index(change.column)}/description"
    bot._call("PATCH", path, [{"op": "add", "path": where, "value": change.new}])


def withdraw_own(api, about: Mapping) -> None:
    """Take back changes held in the reviewer's own name: approving a form writes its text as the reviewer, which is
    held again when the published one is stored differently (with a "<" in it, say)."""
    for held in api._call("GET", f"/v1/changeRequests?entityId={about['id']}&statusGroup=open")["data"]:
        if held["requestedBy"] == REVIEWER.name:
            api._call("POST", f"/v1/changeRequests/{held['id']}/withdraw", {
                "expectedRevision": held["activeRevisionNumber"], "reason": "The same text is published already."})


def about_link(manifest: Mapping, name: str | None) -> str:
    """OpenMetadata's link to a table (gold.fact_laps) or a metric; to the gold dataset without a name, as
    OpenMetadata only lets a task be approved or rejected if it's about something (2.1.2)."""
    if name is None:
        schemas = {entity.rpartition(".")[0] for entity, _ in dbt_descriptions(manifest)}
        return f"<#E::databaseSchema::{next(s for s in sorted(schemas) if s.endswith(f'.{GOLD_DATASET}'))}>"
    found = [entity for entity, column in dbt_descriptions(manifest)
             if column is None and (entity == name or "." in name and entity.endswith(f".{name}"))]
    if len(found) != 1:
        sys.exit(f"{name} isn't a table (as in gold.fact_laps) or metric in dbt's manifest")
    return f"<#E::{'table' if '.' in found[0] else 'metric'}::{found[0]}>"


def file_request(api, title: str, text: str, about: str) -> str:
    task = api._call("POST", "/v1/tasks", {
        "category": "Custom", "type": "CustomTask", "displayName": title, "description": text,
        "assignees": [APPROVERS_TEAM], "about": about})
    return task["taskId"]


def wrong_action(task: Mapping, action: str) -> str | None:
    """Why this task can't be approved or rejected here; None if it can."""
    if is_change(task):
        if action == "cancel":
            return "is a held change, which only an admin can cancel: reject it, saying why"
        return None if readable(task) else "isn't about a table or metric that is still there: decide it in OpenMetadata"
    if form_change(task):
        return None
    if not is_request(task):
        return "is neither a suggestion nor a request"
    if action == "approve" and task["type"] != "CustomTask":
        return "comes from a form for changes, so approving it would apply them: cancel it, saying what came of it"
    return None


def add_comment(api, task: Mapping, comment: str) -> None:
    api._call("POST", f"/v1/tasks/{task['id']}/comments", {"message": comment})


def answer(api, task: Mapping, action: str, comment: str) -> str:
    """End a request, or cancel a form's suggestion; what OpenMetadata shows it as. One that isn't about anything can
    only be cancelled (2.1.2)."""
    if action in [transition["id"] for transition in task.get("availableTransitions") or []]:
        shown = "Approved" if action == "approve" else "Rejected"
        api._call("POST", f"/v1/tasks/{task['id']}/resolve", {
            "transitionId": action, "resolutionType": shown, "comment": comment})
        return shown
    api._call("POST", f"/v1/tasks/{task['id']}/close?comment={urllib.parse.quote(comment)}")
    return "Cancelled"


def assigned(task: Mapping) -> bool:
    return bool({who.get("name") for who in task.get("assignees") or []} & {APPROVERS_TEAM, REVIEWER.name})


def approve(api, bot, task: Mapping, s: Suggestion, comment: str) -> None:
    """Publish a suggestion that not_merged let through."""
    if s.form:
        publish(bot, task["about"], s.changes[0])
    try:
        resolve(api, s, True, comment)
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
        # not_merged passed, so nothing is lost: dbt has the text.
        sys.exit(f"{s.task} can't be approved: its table changed since. The text is merged, so the next refresh "
                 "publishes it: reject the suggestion with that as the comment.")
    if s.form:
        try:
            withdraw_own(api, task["about"])
        except urllib.error.HTTPError as e:
            print(f"{s.task} is approved, but a change in {REVIEWER.name}'s name on {s.entity} is still open ({e}): "
                  "cancel it by hand as the admin")


def main(argv=None) -> int:
    from refresh import HERE, read_env_file, settings

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", nargs="?", default="list",
                        choices=("list", "comment", "approve", "reject", "cancel", "request"))
    parser.add_argument("task", nargs="?", help="TASK-..., as listed; the title of a new request")
    parser.add_argument("comment", nargs="?", help="what the person who suggested it gets to read; what a new request asks for")
    parser.add_argument("--file", type=Path, help="read the comment from this file (UTF-8): PowerShell changes quotes and backticks")
    parser.add_argument("--about", help="the table (gold.fact_laps) or metric a new request is about, if one fits")
    args = parser.parse_args(argv)
    if args.file and args.comment:
        parser.error("give the comment or --file, not both")
    comment = args.file.read_text(encoding="utf-8-sig").strip() if args.file else args.comment
    if args.action != "list" and not (args.task and comment):
        parser.error(f"{args.action} needs a {'title and a text' if args.action == 'request' else 'task and a comment'}")
    if args.about and args.action != "request":
        parser.error("--about goes with request")
    env_file = HERE / ".env"
    conf = settings(dict(os.environ), read_env_file(env_file.read_text(encoding="utf-8")) if env_file.exists() else {}, {})

    def client(token_var: str) -> OpenMetadataApi:
        token = conf.get(token_var) or os.environ.get(token_var)
        if not token:
            sys.exit(f"{token_var} isn't set: run bootstrap.py, which writes it")
        return OpenMetadataApi(conf["OM_HOST_PORT"], token)

    def manifest() -> dict:
        path = Path(conf["DBT_TARGET"]) / "manifest.json"
        if not path.exists():
            sys.exit(f"{path} isn't there: run dbt parse (dbt/README.md)")
        return json.loads(path.read_text(encoding="utf-8"))

    sys.stdout.reconfigure(encoding="utf-8")
    if args.action == "request":
        print(f"filed {file_request(client(REQUESTER.token_var), args.task, comment, about_link(manifest(), args.about))}")
        return 0
    api = client(REVIEWER.token_var)
    if args.action == "list":
        found, requests, unreadable = open_suggestions(api)
        print(report(found, manifest(), requests, unreadable))
        return 0
    task = api._call("GET", f"/v1/tasks/name/{urllib.parse.quote(args.task)}?{FIELDS}")
    if args.action == "comment":  # also on one that is decided
        add_comment(api, task, comment)
        print(f"commented on {args.task}")
        return 0
    if task["status"] != "Open":
        sys.exit(f"{args.task} is already {task['status']}")
    if refusal := wrong_action(task, args.action):
        sys.exit(f"{args.task} {refusal}")
    if not assigned(task):  # before anything is published
        sys.exit(f"{args.task} isn't assigned to the team {APPROVERS_TEAM}: comment on it, and end it by hand as the admin")
    if is_request(task) or args.action == "cancel":
        shown = answer(api, task, args.action, comment)
    else:
        s = suggestion(api, task)
        if args.action == "approve":
            subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=ROOT, check=True)
            if reasons := not_merged(s, manifest()):
                sys.exit(f"{args.task} not approved: " + "; ".join(reasons))
            approve(api, client(TOKEN_VAR) if s.form else None, task, s, comment)
        else:
            resolve(api, s, False, comment)
        shown = "Approved" if args.action == "approve" else "Rejected"
    # The comment of the decision isn't among the task's comments, where the person looks.
    add_comment(api, task, comment)
    print(f"{args.task} is now {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
