"""Load the core ontology into OpenMetadata as one glossary (a trial: core.ttl stays the master).

Classes, datatype properties and individuals become terms (f1data.openmetadata.glossary_terms);
object properties and other axioms are left out, and nothing links terms to tables yet.

    .venv\\Scripts\\python openmetadata\\load_ontology.py --dry-run     # print the terms
    .venv\\Scripts\\python openmetadata\\load_ontology.py               # create the glossary
    .venv\\Scripts\\python openmetadata\\load_ontology.py --delete      # hard-delete it, terms and all
    .venv\\Scripts\\python openmetadata\\load_ontology.py --check-undo  # prove the delete on a throwaway

Reads OM_HOST_PORT and OM_BOT_JWT from the environment (README.md).
"""
import argparse
import os
import sys
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from push_lineage import DEFAULT_HOST, OpenMetadataApi

from f1data import ontology
from f1data.openmetadata import (
    GLOSSARY,
    GlossaryTerm,
    glossary_term_fqns,
    glossary_term_request,
    glossary_terms,
)

DESCRIPTION = (
    "Trial load of the f1data core ontology: classes, datatype properties and individuals. "
    "The master copy is src/f1data/ontology/core.ttl in the repository; edit there, not here."
)


def _get(api: OpenMetadataApi, path: str) -> dict | None:
    try:
        return api._call("GET", path)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _quoted(fqn: str) -> str:
    return urllib.parse.quote(fqn, safe="")


def create(api: OpenMetadataApi, name: str, description: str, terms: list[GlossaryTerm]) -> int:
    if _get(api, f"/v1/glossaries/name/{_quoted(name)}?include=all") is not None:  # soft-deleted ones count: they hold the name
        raise SystemExit(f"glossary {name} exists already: --delete it first")
    api._call("POST", "/v1/glossaries", {"name": name, "description": description})
    fqns = glossary_term_fqns(terms, name)
    for term in terms:
        api._call("POST", "/v1/glossaryTerms", glossary_term_request(term, fqns, name))
    return len(terms)


def delete(api: OpenMetadataApi, name: str) -> bool:
    glossary = _get(api, f"/v1/glossaries/name/{_quoted(name)}?include=all")
    if glossary is None:
        return False
    api._call("DELETE", f"/v1/glossaries/{glossary['id']}?recursive=true&hardDelete=true")
    return True


def check_undo(api: OpenMetadataApi) -> list[str]:
    """Create a two-term throwaway glossary, hard-delete it, and list whatever survived."""
    name = GLOSSARY + "_undo_check"
    terms = [GlossaryTerm("Parent", None, "", None, "Throwaway.", ()),
             GlossaryTerm("Child", "Parent", "", None, "Throwaway.", ())]
    create(api, name, "Throwaway, for checking that a delete removes the terms.", terms)
    delete(api, name)
    left = [fqn for fqn in glossary_term_fqns(terms, name).values()
            if _get(api, f"/v1/glossaryTerms/name/{_quoted(fqn)}?include=all") is not None]
    if _get(api, f"/v1/glossaries/name/{_quoted(name)}?include=all") is not None:
        left.append(name)
    return left


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the terms, send nothing")
    mode.add_argument("--delete", action="store_true", help="hard-delete the glossary and its terms")
    mode.add_argument("--check-undo", action="store_true", help="check the delete on a throwaway")
    args = parser.parse_args(argv)

    if args.dry_run:
        terms = glossary_terms(ontology.load())
        for fqn in glossary_term_fqns(terms).values():
            print(fqn)
        print(f"terms: {len(terms)}")
        return 0
    if not os.environ.get("OM_BOT_JWT"):
        parser.error("set OM_BOT_JWT")
    api = OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), os.environ["OM_BOT_JWT"])
    if args.check_undo:
        left = check_undo(api)
        print("delete removed everything" if not left else f"left after delete: {', '.join(left)}")
        return 1 if left else 0
    if args.delete:
        print("deleted" if delete(api, GLOSSARY) else f"no glossary {GLOSSARY}")
        return 0
    print(f"created {GLOSSARY} with {create(api, GLOSSARY, DESCRIPTION, glossary_terms(ontology.load()))} terms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
