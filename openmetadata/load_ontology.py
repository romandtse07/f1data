"""Load an ontology (Turtle) into OpenMetadata as a native ontology, bind it to tables and columns,
and activate it. The repo's file stays the master copy: change it, delete, and load again.

    .venv\\Scripts\\python openmetadata\\load_ontology.py NAME TTL [--bindings CSV] --dry-run
    .venv\\Scripts\\python openmetadata\\load_ontology.py NAME TTL [--bindings CSV]
    .venv\\Scripts\\python openmetadata\\load_ontology.py NAME --delete
    .venv\\Scripts\\python openmetadata\\load_ontology.py NAME --check-undo

The bindings CSV has the columns f1data.openmetadata.BINDING_COLUMNS. Reads OM_HOST_PORT,
OM_BOT_JWT and GCP_PROJECT from the environment (README.md).
"""
import argparse
import csv
import os
import sys
import urllib.error
import urllib.parse
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from push_lineage import DEFAULT_HOST, OpenMetadataApi
from rdflib import OWL, RDF, Graph

from f1data.ontology import ONTOLOGY_BASE
from f1data.openmetadata import (
    ConceptBinding,
    bigquery_table_fqn,
    binding_request,
    ontology_header,
    ontology_request,
    read_bindings,
)

DESCRIPTION = "Loaded from {file} in the f1data repository, the master copy: edit there and reload."
UNDO_CHECK_TTL = """@prefix t: <https://example.org/undo-check#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<https://example.org/undo-check> a owl:Ontology .
t:A a owl:Class . t:B a owl:Class ; rdfs:subClassOf t:A .
t:p a owl:DatatypeProperty ; rdfs:domain t:A ; rdfs:range <http://www.w3.org/2001/XMLSchema#string> .
"""


def _q(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _get(api: OpenMetadataApi, path: str) -> dict | None:
    try:
        return api._call("GET", path)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _preview(ttl: str, file_name: str) -> dict:
    return {"data": ttl, "format": "turtle", "fileName": file_name}


def absolute_turtle(text: str) -> str:
    """The file with relative IRIs (the repo's own Turtle uses them) resolved against
    ONTOLOGY_BASE, as f1data.ontology.load does; the server would resolve them differently."""
    return Graph().parse(data=text, format="turtle", publicID=ONTOLOGY_BASE).serialize(format="turtle")


def _local(iri: str) -> str:
    return iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def import_ontology(api: OpenMetadataApi, name: str, ttl: str, file_name: str) -> dict:
    """Create the ontology and apply the file to it through one change set. Returns the ontology."""
    if _get(api, f"/v1/ontologies/name/{_q(name)}?include=all") is not None:
        raise SystemExit(f"ontology {name} exists already: --delete it first")
    header = ontology_header(Graph().parse(data=ttl, format="turtle"))
    ontology = api._call("POST", "/v1/ontologies",
                         ontology_request(name, header, DESCRIPTION.format(file=file_name)))
    try:
        _apply(api, ontology, ttl, file_name)
    except BaseException:
        api._call("DELETE", f"/v1/ontologies/{ontology['id']}?recursive=true&hardDelete=true")
        raise
    return ontology


def _apply(api: OpenMetadataApi, ontology: dict, ttl: str, file_name: str) -> None:
    preview = api._call("POST", f"/v1/ontologies/{ontology['id']}/imports/preview", _preview(ttl, file_name))
    change_set = api._call("POST", "/v1/ontologyChangeSets",
                           {**preview["changeSet"], "ontology": ontology["fullyQualifiedName"]})
    session = str(uuid.uuid4())
    lock = api._call("POST", "/v1/ontologyEditLocks/acquire", {
        "resourceType": "ontologyChangeSet", "resourceId": change_set["id"], "sessionId": session,
    })
    try:
        api._call("POST", f"/v1/ontologyChangeSets/{change_set['id']}/apply",
                  {"lease": {"sessionId": session, "version": lock.get("version", 0)}})
    finally:  # a successful apply releases the lock itself: then this is a 404
        try:
            api._call("DELETE", f"/v1/ontologyEditLocks/ontologyChangeSet/{change_set['id']}?sessionId={session}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise


def bind(api: OpenMetadataApi, name: str, bindings: list[ConceptBinding], project: str, out=None) -> int:
    """Bind each concept to its table and columns; reports and skips what fails. Returns failures."""
    out = out or sys.stdout
    concepts = {c["name"]: c["id"] for c in api._call("GET", f"/v1/ontologyConcepts?ontology={_q(name)}&limit=1000")["data"]}
    properties = {p["name"]: p["id"] for p in api._call("GET", f"/v1/ontologyProperties?ontology={_q(name)}&limit=1000")["data"]}
    failures = 0
    for b in bindings:
        dataset, table = b.table.split(".")
        found = _get(api, f"/v1/tables/name/{_q(bigquery_table_fqn(project, dataset, table))}")
        unknown = [p for p, _ in b.columns if p not in properties]
        if b.concept not in concepts or found is None or unknown:
            print(f"fail: {b.concept} {b.table}: unknown concept, table or properties {unknown}", file=out)
            failures += 1
            continue
        concept_id = concepts[b.concept]
        revision = api._call("GET", f"/v1/ontologyConcepts/{concept_id}/bindings")["revision"]
        columns = [(properties[p], column) for p, column in b.columns]
        try:
            api._call("PUT", f"/v1/ontologyConcepts/{concept_id}/bindings", binding_request(found["id"], columns, revision))
        except urllib.error.HTTPError as e:
            print(f"fail: {b.concept} {b.table}: HTTP {e.code} {e.read().decode(errors='replace')[:300]}", file=out)
            failures += 1
    return failures


def activate(api: OpenMetadataApi, ontology: dict, notes: str) -> None:
    """Capture the working content as a release and make it the active one."""
    state = api._call("GET", f"/v1/ontologies/{ontology['id']}/state")
    release = api._call("POST", f"/v1/ontologies/{ontology['id']}/releases", {
        "expectedWorkingRevision": state["workingRevision"],
        "expectedActivationRevision": state["activationRevision"],
        "expectedLatestReleaseRevision": state["lastReleaseRevision"],
        "versionBump": "minor",
        "releaseNotes": notes,
    })
    api._call("PUT", f"/v1/ontologies/{ontology['id']}/activation",
              {"releaseId": release["id"], "expectedActivationRevision": state["activationRevision"]})


def delete(api: OpenMetadataApi, name: str) -> bool:
    ontology = _get(api, f"/v1/ontologies/name/{_q(name)}?include=all")  # soft-deleted ones hold the name
    if ontology is None:
        return False
    api._call("DELETE", f"/v1/ontologies/{ontology['id']}?recursive=true&hardDelete=true")
    return True


def check_undo(api: OpenMetadataApi, name: str) -> list[str]:
    """Import a tiny ontology, hard-delete it, and list whatever survived."""
    throwaway = name + "_undo_check"
    ontology = import_ontology(api, throwaway, UNDO_CHECK_TTL, "undo-check.ttl")
    paths = [f"/v1/ontologies/{ontology['id']}"]
    for kind in ("ontologyConcepts", "ontologyProperties"):
        paths += [f"/v1/{kind}/{e['id']}" for e in api._call("GET", f"/v1/{kind}?ontology={_q(throwaway)}&include=all")["data"]]
    paths += [f"/v1/ontologyChangeSets/{e['id']}"
              for e in api._call("GET", f"/v1/ontologyChangeSets?ontologyId={ontology['id']}&include=all")["data"]]
    delete(api, throwaway)
    return [p for p in paths if _get(api, p + "?include=all") is not None]


def dry_run(api: OpenMetadataApi, ttl: str, file_name: str, bindings: list[ConceptBinding], project: str, out=None) -> int:
    """Print what the file would import and check every binding resolves. Writes nothing."""
    out = out or sys.stdout
    preview = api._call("POST", "/v1/ontologies/imports/preview", _preview(ttl, file_name))
    print(", ".join(f"{k}: {v}" for k, v in preview["counts"].items()), file=out)
    for group in preview.get("skippedStatements", {}).get("groups", []):
        print(f"skipped {group['count']} {group['reason']} {_local(group.get('predicate', ''))}: "
              f"{', '.join(_local(s) for s in group.get('subjects', []))}", file=out)
    graph = Graph().parse(data=ttl, format="turtle")
    classes = {_local(str(c)) for c in graph.subjects(RDF.type, OWL.Class)}
    props = {_local(str(p)) for kind in (OWL.DatatypeProperty, OWL.ObjectProperty) for p in graph.subjects(RDF.type, kind)}
    problems = 0
    for b in bindings:
        dataset, table = b.table.split(".")
        found = _get(api, f"/v1/tables/name/{_q(bigquery_table_fqn(project, dataset, table))}?fields=columns")
        columns = {c["name"] for c in found["columns"]} if found else set()
        wrong = ([f"concept {b.concept}"] if b.concept not in classes else []) + \
                ([f"table {b.table}"] if found is None else []) + \
                [f"property {p}" for p, _ in b.columns if p not in props] + \
                [f"column {c}" for _, c in b.columns if found is not None and c not in columns]
        if wrong:
            print(f"binding {b.concept} {b.table}: unknown {', '.join(wrong)}", file=out)
            problems += 1
    print(f"bindings: {len(bindings)}, columns: {sum(len(b.columns) for b in bindings)}, problems: {problems}", file=out)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name", help="the ontology's name in OpenMetadata")
    parser.add_argument("ttl", type=Path, nargs="?", help="the Turtle file to load")
    parser.add_argument("--bindings", type=Path, help="CSV of concept, table, property, column")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview and check bindings, write nothing")
    mode.add_argument("--delete", action="store_true", help="hard-delete the ontology and all it holds")
    mode.add_argument("--check-undo", action="store_true", help="check the delete on a throwaway")
    args = parser.parse_args(argv)

    env = os.environ
    needs_ttl = not (args.delete or args.check_undo)
    if needs_ttl and args.ttl is None:
        parser.error("give the Turtle file")
    missing = [v for v in ("OM_BOT_JWT",) + (("GCP_PROJECT",) if needs_ttl and args.bindings else ()) if not env.get(v)]
    if missing:
        parser.error(f"set {', '.join(missing)}")
    api = OpenMetadataApi(env.get("OM_HOST_PORT", DEFAULT_HOST), env["OM_BOT_JWT"])

    if args.delete:
        print("deleted" if delete(api, args.name) else f"no ontology {args.name}")
        return 0
    if args.check_undo:
        left = check_undo(api, args.name)
        print("delete removed everything" if not left else f"left after delete: {', '.join(left)}")
        return 1 if left else 0
    ttl = absolute_turtle(args.ttl.read_text(encoding="utf-8"))
    bindings = []
    if args.bindings:
        with args.bindings.open(encoding="utf-8-sig", newline="") as f:
            bindings = read_bindings(csv.DictReader(f))
    project = env.get("GCP_PROJECT", "")
    if args.dry_run:
        return 1 if dry_run(api, ttl, args.ttl.name, bindings, project) else 0
    ontology = import_ontology(api, args.name, ttl, args.ttl.name)
    failures = bind(api, args.name, bindings, project)
    if failures:  # never activate an incomplete release: fix the bindings, --delete and load again
        print(f"loaded {args.name}: {len(bindings) - failures} of {len(bindings)} bindings; not activated")
        return 1
    activate(api, ontology, f"Loaded from {args.ttl.name}" + (f" with {args.bindings.name}" if args.bindings else ""))
    print(f"loaded {args.name}: {len(bindings)} bindings, active release")
    return 0


if __name__ == "__main__":
    sys.exit(main())
