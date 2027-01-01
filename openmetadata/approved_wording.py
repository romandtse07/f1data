"""List the descriptions people changed in OpenMetadata that dbt doesn't have, and suggestions still open.

    .venv\\Scripts\\python openmetadata\\approved_wording.py

dbt's next ingestion puts its own text back, so what is listed under "Published" has to go into the dbt
project first. An open suggestion can't be approved any more once a refresh changes its table.
Reads the manifest in DBT_TARGET (dbt/target by default) and only reads from OpenMetadata. What is
published and not in dbt is also saved in generated/, as a refresh is about to overwrite it.
"""

import json
import os
import sys
import time
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from bootstrap import APPROVERS_TEAM, BOT, get_or_none, members
from om_api import OpenMetadataApi, description_of

from f1data.openmetadata import bigquery_table_fqn


GENERATED = Path(__file__).resolve().parent / "generated"
# The dbt descriptions of the last ingestion from this machine, written by refresh.py after it.
LAST_INGESTED = GENERATED / "dbt_descriptions.json"
# A change is published right when its task is approved; comments can come later.
SAME_APPROVAL_MS = 60_000


class DbtText(NamedTuple):
    file: str
    text: str


class Wording(NamedTuple):
    """A published description someone other than the ingestion wrote, and dbt's for the same thing."""

    entity: str  # a table's FQN or a metric's name
    column: str | None
    text: str
    by: str
    at: int  # when it was published, epoch ms
    dbt: DbtText | None  # None: dbt doesn't have the table or metric


def dbt_descriptions(manifest: Mapping) -> dict[tuple[str, str | None], DbtText]:
    """Every description dbt has, by (table FQN or metric name, column or None)."""
    found = {}
    for node in [*manifest["nodes"].values(), *manifest["sources"].values()]:
        if node["resource_type"] not in ("model", "seed", "snapshot", "source"):
            continue
        fqn = bigquery_table_fqn(node["database"], node["schema"], node.get("alias") or node["identifier"])
        file = (node.get("patch_path") or node["original_file_path"]).rpartition("://")[2].replace("\\", "/")
        found[fqn, None] = DbtText(file, node.get("description") or "")
        for name, column in node["columns"].items():
            found[fqn, name] = DbtText(file, column.get("description") or "")
    for metric in manifest["metrics"].values():
        file = metric["original_file_path"].replace("\\", "/")
        found[metric["name"], None] = DbtText(file, metric.get("description") or "")
    return found


def _written_by_people(entity: Mapping) -> dict[str | None, tuple[str, int]]:
    """Who last changed each description and when, by column (None: the entity's own), the ingestion bot left out."""
    summary = (entity.get("changeDescription") or {}).get("changeSummary") or {}
    authors = {}
    for field, change in summary.items():
        if field == "description":
            column = None
        elif field.startswith("columns.") and field.endswith(".description"):
            column = field.removeprefix("columns.").removesuffix(".description")
        else:
            continue
        if change.get("changedBy") != BOT:
            authors[column] = change.get("changedBy", "?"), change.get("changedAt", 0)
    return authors


def described_entities(api, dbt: Mapping) -> list[tuple[str, dict]]:
    """(name as in dbt_descriptions, entity) of every table in dbt's datasets and every metric."""
    schemas = sorted({entity.rpartition(".")[0] for entity, _ in dbt if "." in entity})
    tables = [
        (table["fullyQualifiedName"], table) for schema in schemas
        for table in api._call(
            "GET", f"/v1/tables?databaseSchema={urllib.parse.quote(schema, safe='')}&fields=columns&limit=1000")["data"]
    ]
    return tables + [(m["name"], m) for m in api._call("GET", "/v1/metrics?limit=1000")["data"]]


def save_ingested(manifest: Mapping, path: Path = LAST_INGESTED) -> None:
    """Remember what dbt just wrote: OpenMetadata keeps naming the person when dbt's text is the same as theirs."""
    path.parent.mkdir(exist_ok=True)
    texts = [[name, column, dbt.text.strip()] for (name, column), dbt in dbt_descriptions(manifest).items()]
    path.write_text(json.dumps({"at": int(time.time() * 1000), "texts": texts}), encoding="utf-8")


class Ingested(NamedTuple):
    at: int  # epoch ms
    texts: dict[tuple[str, str | None], str]


def load_ingested(path: Path = LAST_INGESTED) -> Ingested:
    if not path.exists():
        return Ingested(0, {})
    saved = json.loads(path.read_text(encoding="utf-8"))
    return Ingested(saved["at"], {(name, column): text for name, column, text in saved["texts"]})


def unmerged(api, manifest: Mapping, ingested: Ingested) -> list[Wording]:
    """What people changed in OpenMetadata and dbt says differently, or doesn't say.

    A text published before the last ingestion that dbt had by then was merged, so dbt's is the newer one.
    """
    dbt = dbt_descriptions(manifest)
    found = []
    for name, entity in described_entities(api, dbt):
        published = {None: description_of(entity), **{c["name"]: description_of(c) for c in entity.get("columns", [])}}
        for column, (author, at) in _written_by_people(entity).items():
            text = published.get(column, "")
            ours = dbt.get((name, column)) or (DbtText(dbt[name, None].file, "") if (name, None) in dbt else None)
            merged_before = text and at < ingested.at and ingested.texts.get((name, column)) == text
            if column in published and text != (ours.text.strip() if ours else "") and not merged_before:
                found.append(Wording(name, column, text, author, at, ours))
    return found


def suggestions(api, status: str) -> list[dict]:
    """The approval tasks for tables and metrics with this status: what about, by whom, decided when, the comments."""
    found = api._call("GET", f"/v1/tasks?status={status}&fields=about,createdBy,comments,resolution&limit=1000")["data"]
    return [
        {"entity": task["about"]["fullyQualifiedName"], "by": (task.get("createdBy") or {}).get("name", "?"),
         "at": (task.get("resolution") or {}).get("resolvedAt") or 0,
         "comments": [comment["message"] for comment in task.get("comments") or []]}
        for task in found
        if task.get("type") in ("RequestApproval", "DescriptionUpdate")  # held changes, and the website's form
        and (task.get("about") or {}).get("type") in ("table", "metric")
    ]


def report(wordings: list[Wording], approved: list[dict], waiting: list[dict]) -> str:
    lines = [f"Published in OpenMetadata, not in dbt: {len(wordings)}"]
    for w in wordings:
        lines += ["", f"{w.entity}{f', column {w.column}' if w.column else ''} (by {w.by})",
                  f"  file: {f'dbt/{w.dbt.file}' if w.dbt else 'not in dbt'}",
                  f"  published: {w.text or '(empty)'}", f"  dbt: {w.dbt.text.strip() if w.dbt and w.dbt.text.strip() else '(empty)'}"]
        theirs = [a for a in approved if (a["entity"], a["by"]) == (w.entity, w.by)]
        nearest = min(theirs, key=lambda a: abs(a["at"] - w.at), default=None)
        if nearest and abs(nearest["at"] - w.at) < SAME_APPROVAL_MS:
            lines += [f"  comment: {comment}" for comment in nearest["comments"]]
    lines += ["", f"Suggestions waiting for approval: {len(waiting)}"]
    for s in waiting:
        lines += [f"  {s['entity']} (by {s['by']})", *(f"    comment: {comment}" for comment in s["comments"])]
    return "\n".join(lines)


def without_approvers(api) -> bool:
    """Whether the approval team is there but empty: OpenMetadata then publishes every change unapproved."""
    team = get_or_none(api, f"/v1/teams/name/{APPROVERS_TEAM}?fields=users")
    return team is not None and not members(team)


def main() -> int:
    from refresh import HERE, read_env_file, settings

    env_file = HERE / ".env"
    conf = settings(dict(os.environ), read_env_file(env_file.read_text(encoding="utf-8")) if env_file.exists() else {}, {})
    if not conf.get("OM_BOT_JWT"):
        sys.exit("OM_BOT_JWT isn't set (openmetadata/.env or the environment)")
    api = OpenMetadataApi(conf["OM_HOST_PORT"], conf["OM_BOT_JWT"])
    manifest = json.loads((Path(conf["DBT_TARGET"]) / "manifest.json").read_text(encoding="utf-8"))
    wordings = unmerged(api, manifest, load_ingested())
    text = report(wordings, suggestions(api, "Approved"), suggestions(api, "Open"))
    sys.stdout.reconfigure(encoding="utf-8")  # the text is copied from here, and Windows' code page lacks some of it
    print(text)
    if wordings:
        GENERATED.mkdir(exist_ok=True)
        saved = GENERATED / f"approved_wording_{time.strftime('%Y%m%d_%H%M%S')}.txt"
        saved.write_text(text + "\n", encoding="utf-8")
        print(f"\nSaved to openmetadata/generated/{saved.name}")
    if without_approvers(api):
        print(f"\nWARNING: nobody is in the team {APPROVERS_TEAM}, so changes are published without approval. "
              "Rerun bootstrap.py, or add someone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
